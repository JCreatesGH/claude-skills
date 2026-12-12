import Foundation
import StoreKit
import Combine
#if canImport(UIKit)
import UIKit
#endif

/// Single source of truth for what the customer has paid for. StoreKit 2, no server.
///
/// - Authority: only verified transactions (`VerificationResult.verified`) for a product in `StoreCatalog` that
///   are not revoked and not upgraded grant access. Unverified transactions never unlock and are never finished.
/// - No cache of our own: StoreKit keeps a signed, device-bound transaction store, so `currentEntitlements`
///   answers offline. The state below is in memory only and rebuilt at launch, after every `Transaction.updates`
///   event, after every purchase or restore, and whenever the app becomes active. Persisting your own copy is how
///   an offline or signed-out launch gets written down as "owns nothing" (a shipped bug this design prevents).
/// - Updates act at once: a verified update unlocks (redeemed offer code, Ask to Buy approval, purchase on another
///   device) or relocks (refund, revocation) immediately, then a reconciliation confirms it. Waiting for
///   `currentEntitlements` instead held unlocks back 3 to 31 s on a busy device.
/// - Family Sharing: grants are tracked per originalID, so a revoked family copy, or a replayed revocation of an
///   old refund, does not relock a product the customer still owns through another transaction.
/// - Until `hasReconciled` is true (milliseconds after launch) hide paid content; never delete user data.
/// - Consumables (tips) never appear in `currentEntitlements`. They are delivered from the purchase result,
///   `Transaction.updates` and `Transaction.unfinished`, once per transaction ID, then finished.
/// - DEBUG only: the launch argument in `StoreCatalog.debugUnlockArgument` treats every product as entitled.
///   It is read inside `#if DEBUG` and cannot exist in a Release build.
///
/// Write `StoreKit.Transaction`, not `Transaction`, in any file that also imports SwiftUI: SwiftUI has its own
/// `Transaction` type and the bare name is ambiguous there.
@MainActor
final class EntitlementService: ObservableObject {
    static let shared = EntitlementService()

    // MARK: Published state

    /// Product IDs with a verified, unrevoked entitlement right now (non-consumables and active subscriptions).
    @Published private(set) var entitledProductIDs: Set<String> = []
    /// True once the first reconciliation with StoreKit's local transaction store has been applied.
    @Published private(set) var hasReconciled = false
    @Published private(set) var lastReconciled: Date?

    enum ProductLoadState: Equatable { case idle, loading, loaded, unavailable }
    @Published private(set) var productLoadState: ProductLoadState = .idle
    /// Loaded products in `StoreCatalog` order.
    @Published private(set) var products: [Product] = []
    @Published private(set) var purchasingProductID: String?
    @Published private(set) var isRestoring = false

    struct ConsumableDelivery: Equatable, Sendable {
        let productID: String
        let transactionID: UInt64
        let quantity: Int
    }

    let catalog: StoreCatalog
    let debugUnlockAll: Bool

    /// Called once per consumable transaction, before it is finished. For a tip jar, say thanks. If a consumable
    /// carries value (coins, credits), persist the balance and `transactionID` in the same write and skip IDs you
    /// already credited: StoreKit can deliver an unfinished transaction again after a crash or relaunch.
    var onConsumableDelivered: ((ConsumableDelivery) -> Void)?

    #if DEBUG
    /// Raw text of the last StoreKit error, for logs and tests only. Never shown to customers.
    private(set) var lastRawError: String?
    #endif

    private var ledger = EntitlementLedger()
    private var deliveredConsumables: Set<UInt64> = []
    nonisolated(unsafe) private var updatesTask: Task<Void, Never>?
    private var expiryTask: Task<Void, Never>?
    private var cancellables: Set<AnyCancellable> = []

    /// - Parameter listen: start the `Transaction.updates` listener, the launch reconciliation and the
    ///   foreground re-check. Pass false in unit tests that drive `refresh()` themselves.
    init(catalog: StoreCatalog = .app, listen: Bool = true, arguments: [String] = ProcessInfo.processInfo.arguments) {
        self.catalog = catalog
        #if DEBUG
        debugUnlockAll = arguments.contains(StoreCatalog.debugUnlockArgument)
        #else
        debugUnlockAll = false
        #endif
        if listen { start() }
    }

    deinit { updatesTask?.cancel() }

    /// Starts the listener as early as possible: an update reaches only listeners that are already iterating,
    /// and unfinished transactions are replayed to `Transaction.updates` once, right after launch.
    private func start() {
        // Detached at .utility, not .background: unlocks from redeemed codes and Ask to Buy approvals wait only
        // on this loop, and background work can be held back for a long time on a busy device.
        updatesTask = Task.detached(priority: .utility) { [weak self] in
            for await update in StoreKit.Transaction.updates {
                await self?.handle(update)
            }
        }
        Task { [weak self] in
            await self?.refresh()
            await self?.processUnfinished()
        }
        #if canImport(UIKit)
        // Refunds, Family Sharing changes, purchases on other devices and subscription expiry while away.
        NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)
            .sink { [weak self] _ in Task { @MainActor in await self?.refresh() } }
            .store(in: &cancellables)
        #endif
    }

    /// Stops listening (tests that create several services).
    func stop() {
        updatesTask?.cancel()
        updatesTask = nil
        expiryTask?.cancel()
        expiryTask = nil
        cancellables.removeAll()
    }

    // MARK: Queries

    func isEntitled(_ productID: String) -> Bool {
        guard let kind = catalog.kind(of: productID), kind != .consumable else { return false }
        return debugUnlockAll || entitledProductIDs.contains(productID)
    }

    var hasActiveSubscription: Bool { catalog.autoRenewables.contains { isEntitled($0) } }

    /// The usual premium gate: any non-consumable unlock or any active subscription.
    var hasPremium: Bool { catalog.entitlementProductIDs.contains { isEntitled($0) } }

    func product(for productID: String) -> Product? { products.first { $0.id == productID } }

    // MARK: Reconciliation

    /// Rebuilds the entitled set from StoreKit's verified current entitlements (works offline). When an update
    /// was applied while the snapshot was being read, that snapshot is stale and is read again (up to 3 times),
    /// so a caller that awaits this sees a reconciliation at least as new as its call.
    func refresh() async {
        for _ in 0..<3 {
            if await reconcileOnce() { return }
        }
    }

    private func reconcileOnce() async -> Bool {
        let ticket = ledger.beginReconciliation()
        let known = catalog.entitlementProductIDs
        var found: GrantMap = [:]
        for await result in StoreKit.Transaction.currentEntitlements {
            guard case .verified(let txn) = result else { continue } // never unlock on an unverifiable transaction
            let fact = Self.fact(txn)
            if EntitlementRules.currentEntitlementGrants(fact, isVerified: true, known: known) {
                found[fact.productID, default: [:]][fact.originalID] = fact.expirationDate ?? .distantFuture
            }
        }
        guard ledger.applyReconciliation(ticket: ticket, found: found, now: Date()) else { return false }
        publish()
        lastReconciled = Date()
        scheduleExpiryCheck()
        return true
    }

    /// Transaction.updates: purchases on other devices, Ask to Buy approvals, redeemed offer codes, renewals,
    /// refunds and revocations. Deliver first, then finish and reconcile in their own tasks, so the listener goes
    /// straight on to the next update (a refund right after a grant is never held behind a slow call).
    private func handle(_ update: VerificationResult<StoreKit.Transaction>) async {
        guard case .verified(let txn) = update else {
            Task { await self.refresh() } // never unlock or finish an unverified transaction
            return
        }
        switch catalog.kind(of: txn.productID) {
        case .consumable?:
            Task { await self.deliverConsumable(txn) }
        case .nonConsumable?, .autoRenewable?:
            let fact = Self.fact(txn)
            let effect = EntitlementRules.updateEffect(fact, isVerified: true, known: catalog.entitlementProductIDs, now: Date())
            ledger.applyUpdate(fact, effect: effect)
            publish()
            Task { await txn.finish() }
            Task { await self.refresh() }
        case nil:
            break // a product this version does not sell: leave it unfinished for a version that does
        }
    }

    /// Interrupted purchases (app killed mid-purchase) and consumables bought while the app was closed.
    private func processUnfinished() async {
        for await result in StoreKit.Transaction.unfinished {
            guard case .verified(let txn) = result, let kind = catalog.kind(of: txn.productID) else { continue }
            if kind == .consumable {
                await deliverConsumable(txn)
            } else {
                await txn.finish() // already delivered: refresh() ran first and reads currentEntitlements
            }
        }
    }

    private func deliverConsumable(_ txn: StoreKit.Transaction) async {
        if txn.revocationDate == nil, !deliveredConsumables.contains(txn.id) {
            deliveredConsumables.insert(txn.id)
            onConsumableDelivered?(ConsumableDelivery(productID: txn.productID, transactionID: txn.id, quantity: txn.purchasedQuantity))
        }
        await txn.finish()
    }

    private func publish() {
        if entitledProductIDs != ledger.entitled { entitledProductIDs = ledger.entitled }
        if hasReconciled != ledger.hasReconciled { hasReconciled = ledger.hasReconciled }
    }

    /// Expiry produces no transaction, so nothing arrives on Transaction.updates when a subscription lapses while
    /// the app stays in front. Reconcile at the next known expiry.
    private func scheduleExpiryCheck() {
        expiryTask?.cancel()
        guard let next = ledger.nextExpiry(after: Date()) else { return }
        let delay = max(1, next.timeIntervalSinceNow + 1)
        expiryTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            guard !Task.isCancelled else { return }
            await self?.refresh()
        }
    }

    static func fact(_ txn: StoreKit.Transaction) -> TransactionFact {
        TransactionFact(productID: txn.productID, originalID: txn.originalID, revocationDate: txn.revocationDate,
                        expirationDate: txn.expirationDate, isUpgraded: txn.isUpgraded)
    }

    // MARK: Products

    /// Loads every catalog product. Empty or failed means "unavailable": show a calm message and a Try again
    /// button, never a made-up price. Owned products keep working; they do not depend on this call.
    func loadProducts() async {
        if products.isEmpty { productLoadState = .loading }
        do {
            let order = catalog.allProductIDs
            let loaded = try await Product.products(for: order)
            products = loaded.sorted { (order.firstIndex(of: $0.id) ?? .max) < (order.firstIndex(of: $1.id) ?? .max) }
            productLoadState = products.isEmpty ? .unavailable : .loaded
        } catch {
            productLoadState = products.isEmpty ? .unavailable : .loaded
        }
    }

    // MARK: Purchase

    func purchase(_ product: Product) async -> PurchaseOutcome {
        let kind = catalog.kind(of: product.id)
        // An owned non-consumable or an active subscription is never bought twice: no StoreKit call at all.
        if kind != nil, kind != .consumable, entitledProductIDs.contains(product.id) { return .purchased }
        guard purchasingProductID == nil else { return .failed(Self.busyMessage) }
        purchasingProductID = product.id
        defer { purchasingProductID = nil }
        do {
            switch try await product.purchase() {
            case .success(let verification):
                guard case .verified(let txn) = verification else {
                    // Left unfinished on purpose: if it is genuine, StoreKit delivers it again once it verifies.
                    await refresh()
                    return .unverified
                }
                if kind == .consumable {
                    await deliverConsumable(txn)
                    return .purchased
                }
                let fact = Self.fact(txn)
                let effect = EntitlementRules.updateEffect(fact, isVerified: true, known: catalog.entitlementProductIDs, now: Date())
                ledger.applyUpdate(fact, effect: effect) // deliver first...
                publish()
                await txn.finish()                       // ...then finish
                await refresh()
                // Judge by what the customer has now, not by the update rule: a device clock ahead of a
                // subscription's expirationDate makes the rule say .ignore for a purchase StoreKit still lists.
                return entitledProductIDs.contains(product.id) ? .purchased : .failed(Self.genericStoreMessage)
            case .pending:
                return .pending // unlocks later through Transaction.updates
            case .userCancelled:
                return .cancelled
            @unknown default:
                return .failed(Self.genericStoreMessage)
            }
        } catch StoreKitError.userCancelled {
            return .cancelled // StoreKit can also throw a cancel instead of returning .userCancelled
        } catch {
            return .failed(friendlyMessage(for: error))
        }
    }

    // MARK: Restore

    /// Restore Purchases. Call only from an explicit tap: `AppStore.sync()` can show an Apple Account sign-in.
    func restore() async -> RestoreOutcome {
        guard !isRestoring else { return .failed(Self.busyMessage) }
        isRestoring = true
        defer { isRestoring = false }
        var sync: RestoreOutcome.SyncResult = .ok
        do {
            try await AppStore.sync()
        } catch StoreKitError.userCancelled {
            sync = .cancelled
        } catch {
            sync = .failed(friendlyMessage(for: error))
        }
        await refresh()
        return RestoreOutcome.resolve(sync: sync, ownsSomethingAfter: !entitledProductIDs.isEmpty)
    }

    // MARK: Customer-facing error text

    static let offlineMessage = "The App Store can't be reached right now. Check your internet connection and try again."
    static let purchasesNotAllowedMessage = "In-app purchases are turned off on this device. They can be allowed in Screen Time settings."
    static let notAvailableMessage = "This item isn't available in your country or region right now."
    static let genericStoreMessage = "The App Store couldn't finish this right now. Please try again later."
    static let busyMessage = "Another purchase is still in progress."

    /// A fixed, calm sentence for any StoreKit or network error. Raw system text (for example
    /// "The operation couldn't be completed. (NSURLErrorDomain error -1009.)") is never shown to customers.
    static func friendlyMessage(for error: Error) -> String {
        if let storeError = error as? StoreKitError {
            switch storeError {
            case .networkError: return offlineMessage
            case .notAvailableInStorefront: return notAvailableMessage
            default: return genericStoreMessage
            }
        }
        if let purchaseError = error as? Product.PurchaseError {
            switch purchaseError {
            case .purchaseNotAllowed: return purchasesNotAllowedMessage
            case .productUnavailable: return notAvailableMessage
            default: return genericStoreMessage
            }
        }
        if error is URLError || (error as NSError).domain == NSURLErrorDomain { return offlineMessage }
        return genericStoreMessage
    }

    private func friendlyMessage(for error: Error) -> String {
        #if DEBUG
        lastRawError = String(describing: error) + " | " + error.localizedDescription
        #endif
        return Self.friendlyMessage(for: error)
    }
}

extension BillingPeriod {
    /// Bridges StoreKit's period into the pure, testable type (see `BillingPeriod.normalized`).
    init(_ period: Product.SubscriptionPeriod) {
        let unit: PeriodUnit
        switch period.unit {
        case .day: unit = .day
        case .week: unit = .week
        case .month: unit = .month
        case .year: unit = .year
        @unknown default: unit = .month
        }
        self.init(value: period.value, unit: unit)
    }
}
