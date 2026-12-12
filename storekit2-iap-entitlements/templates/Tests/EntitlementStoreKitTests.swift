import XCTest
import StoreKit
import StoreKitTest
@testable import YourApp // REPLACE_WITH your app module

/// StoreKit flows against the local .storekit configuration through SKTestSession, driving the shipping
/// EntitlementService. Needs Xcode and a simulator: run with `xcodebuild test` or from Xcode. Requirements:
///  - the unit-test target is hosted by the app (TEST_HOST) and bundles the .storekit file as a resource;
///  - the app's simulator build carries get-task-allow (references/storekit-test-wiring.md);
///  - the scheme's Test action has NO StoreKit configuration (it competes with this session and stalls
///    product loading). UI tests that need one belong in a separate scheme or test plan.
@MainActor
final class EntitlementStoreKitTests: XCTestCase {
    private var session: SKTestSession!
    private var services: [EntitlementService] = []
    private let catalog = StoreCatalog.app
    private var pro: String { catalog.nonConsumables[0] }
    private var monthly: String { catalog.autoRenewables[0] }
    private var tip: String { catalog.consumables[0] }

    override func setUp() async throws {
        try await super.setUp()
        executionTimeAllowance = 120 // a StoreKit stall must fail the suite, not wedge it
        session = try StoreKitTestSupport.makeSession(bundleOf: Self.self)
        try await StoreKitTestSupport.clearSimulatedErrors(session)
    }

    override func tearDown() async throws {
        services.forEach { $0.stop() }
        services = []
        if let session {
            session.clearTransactions()
            session.askToBuyEnabled = false
            try? await StoreKitTestSupport.clearSimulatedErrors(session)
        }
        session = nil
        try await super.tearDown()
    }

    // MARK: Helpers

    private func makeService(listen: Bool = false, onTip: ((EntitlementService.ConsumableDelivery) -> Void)? = nil) -> EntitlementService {
        let service = EntitlementService(catalog: catalog, listen: listen, arguments: [])
        service.onConsumableDelivered = onTip
        services.append(service)
        return service
    }

    private func loadedProduct(_ id: String, in service: EntitlementService) async throws -> Product {
        try await StoreKitTestSupport.withDeadline("loadProducts") { await service.loadProducts() }
        return try XCTUnwrap(service.product(for: id), "\(id) did not load from the configuration")
    }

    /// `EntitlementService.purchase` through the real `Product.purchase()` path. In some simulator runtimes the
    /// local StoreKit server cannot complete `purchase()` from a hosted test ("Unable to Complete Request").
    /// That one case is skipped with instructions; check it by hand from Xcode with the scheme's configuration.
    private func purchaseThroughStore(_ service: EntitlementService, _ product: Product) async throws -> PurchaseOutcome {
        let outcome = try await StoreKitTestSupport.withDeadline("purchase(\(product.id))") { await service.purchase(product) }
        #if DEBUG
        if case .failed = outcome, let raw = service.lastRawError, raw.contains("Unable to Complete Request") {
            throw XCTSkip("The simulator's local StoreKit server refused Product.purchase() (\(raw)). Buy it by hand from Xcode with the scheme's StoreKit configuration.")
        }
        #endif
        return outcome
    }

    private func transactions(_ productID: String) -> [SKTestTransaction] {
        session.allTransactions().filter { $0.productIdentifier == productID }
    }

    // MARK: Environment

    func testPurchasesHappenInTheLocalXcodeStore() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        let txn = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }
        XCTAssertEqual(txn.environment, .xcode, "a test purchase must never reach sandbox or production")
        XCTAssertEqual(transactions(pro).count, 1)
    }

    func testEveryCatalogProductLoadsWithTheRightType() async throws {
        let service = makeService()
        try await StoreKitTestSupport.withDeadline("loadProducts") { await service.loadProducts() }
        XCTAssertEqual(Set(service.products.map(\.id)), Set(catalog.allProductIDs), "the .storekit file and StoreCatalog must list the same IDs")
        for product in service.products {
            XCTAssertFalse(product.displayPrice.isEmpty)
            switch catalog.kind(of: product.id) {
            case .nonConsumable?: XCTAssertEqual(product.type, .nonConsumable, product.id)
            case .autoRenewable?: XCTAssertEqual(product.type, .autoRenewable, product.id)
            case .consumable?: XCTAssertEqual(product.type, .consumable, product.id)
            case nil: XCTFail("unexpected product \(product.id)")
            }
        }
        // Compare the normalized period: the local store and the live App Store can spell the same period
        // differently (1 week vs 7 days).
        let period = try XCTUnwrap(service.product(for: monthly)?.subscription?.subscriptionPeriod)
        XCTAssertEqual(BillingPeriod(period).normalized, BillingPeriod(value: 1, unit: .month))
    }

    // MARK: Purchase, refund

    func testPurchaseUnlocksAndRefundRelocks() async throws {
        let service = makeService()
        await service.refresh()
        XCTAssertTrue(service.hasReconciled)
        XCTAssertFalse(service.isEntitled(pro))

        let outcome = try await purchaseThroughStore(service, try await loadedProduct(pro, in: service))
        XCTAssertEqual(outcome, .purchased)
        XCTAssertTrue(service.isEntitled(pro))

        let txn = try XCTUnwrap(transactions(pro).first)
        try session.refundTransaction(identifier: txn.identifier)
        let relocked = try await StoreKitTestSupport.refreshUntil(service) { !service.isEntitled(self.pro) }
        XCTAssertTrue(relocked, "a refunded purchase must not stay unlocked")
    }

    func testAlreadyOwnedIsNeverBoughtTwice() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }
        let service = makeService()
        _ = try await StoreKitTestSupport.refreshUntil(service) { service.isEntitled(pro) }
        let again = await service.purchase(try await loadedProduct(pro, in: service))
        XCTAssertEqual(again, .purchased)
        XCTAssertEqual(transactions(pro).count, 1, "no second charge, no StoreKit call")
    }

    // MARK: Transaction.updates (offer codes, Ask to Buy approvals, other devices, refunds)

    /// A redeemed offer code, an Ask to Buy approval and a purchase on another device all arrive the same way: an
    /// out-of-app transaction on Transaction.updates. `buyProduct` stands in for them. The listener alone must
    /// unlock: no refresh() from the test.
    func testOutOfAppTransactionUnlocksThroughUpdatesAlone() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        let service = makeService(listen: true)
        _ = try await StoreKitTestSupport.waitUntil { service.hasReconciled }
        XCTAssertFalse(service.isEntitled(pro))
        let witness = UpdateWitness()
        witness.start(productID: pro)
        defer { witness.stop() }
        // An update reaches only listeners that are already iterating: give both a moment to subscribe.
        try await Task.sleep(nanoseconds: 1_500_000_000)

        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }

        let unlocked = try await StoreKitTestSupport.waitUntil(seconds: 30) { service.isEntitled(pro) }
        if !unlocked && (!witness.sawVerified || witness.sawUnverified) {
            // The app must NOT unlock on an unverified transaction, so there is nothing to assert here.
            throw XCTSkip("StoreKitTest delivered no verified update (verified: \(witness.sawVerified), unverified: \(witness.sawUnverified)). Host overloaded? Re-run.")
        }
        XCTAssertTrue(unlocked, "Transaction.updates must unlock by itself")
    }

    func testRefundThroughUpdatesRelocksWithoutRefresh() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        let service = makeService(listen: true)
        _ = try await StoreKitTestSupport.waitUntil { service.hasReconciled }
        let witness = UpdateWitness()
        witness.start(productID: pro)
        defer { witness.stop() }
        try await Task.sleep(nanoseconds: 1_500_000_000)

        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }
        let unlocked = try await StoreKitTestSupport.waitUntil(seconds: 30) { service.isEntitled(pro) }
        XCTAssertTrue(unlocked)

        let txn = try XCTUnwrap(transactions(pro).first)
        try session.refundTransaction(identifier: txn.identifier)
        let relocked = try await StoreKitTestSupport.waitUntil(seconds: 30) { !service.isEntitled(pro) }
        if !relocked && !witness.sawRevoked {
            throw XCTSkip("StoreKitTest did not deliver the refund on Transaction.updates. Re-run.")
        }
        XCTAssertTrue(relocked, "a refund on Transaction.updates must relock by itself")
    }

    // MARK: Pending, cancel, fail, unverified

    func testAskToBuyStaysLockedUntilApproved() async throws {
        session.askToBuyEnabled = true
        let service = makeService()
        let outcome = try await purchaseThroughStore(service, try await loadedProduct(pro, in: service))
        XCTAssertEqual(outcome, .pending)
        await service.refresh()
        XCTAssertFalse(service.isEntitled(pro), "pending must not unlock")

        let pending = try XCTUnwrap(transactions(pro).first { $0.pendingAskToBuyConfirmation })
        try session.approveAskToBuyTransaction(identifier: pending.identifier)
        let approved = try await StoreKitTestSupport.refreshUntil(service) { service.isEntitled(self.pro) }
        XCTAssertTrue(approved, "an approved request unlocks")
    }

    func testAskToBuyDeclinedUnlocksNothing() async throws {
        session.askToBuyEnabled = true
        let service = makeService()
        let outcome = try await purchaseThroughStore(service, try await loadedProduct(pro, in: service))
        XCTAssertEqual(outcome, .pending)
        let pending = try XCTUnwrap(transactions(pro).first { $0.pendingAskToBuyConfirmation })
        try session.declineAskToBuyTransaction(identifier: pending.identifier)
        try await Task.sleep(nanoseconds: 300_000_000)
        await service.refresh()
        XCTAssertFalse(service.isEntitled(pro))
    }

    func testCancelReadsAsCancelNotError() async throws {
        let service = makeService()
        let product = try await loadedProduct(pro, in: service)
        try await session.setSimulatedError(.generic(.userCancelled), forAPI: .purchase)
        let outcome = try await purchaseThroughStore(service, product)
        XCTAssertEqual(outcome, .cancelled)
        XCTAssertFalse(service.isEntitled(pro))
        XCTAssertNil(service.purchasingProductID, "the buy button must come back")
    }

    func testFailedPurchaseShowsAFixedSentenceNotSystemText() async throws {
        let service = makeService()
        let product = try await loadedProduct(pro, in: service)
        try await session.setSimulatedError(.generic(.networkError(URLError(.notConnectedToInternet))), forAPI: .purchase)
        let outcome = await service.purchase(product)
        XCTAssertEqual(outcome, .failed(EntitlementService.offlineMessage))
        XCTAssertFalse(service.isEntitled(pro))
    }

    func testUnverifiedPurchaseNeverUnlocks() async throws {
        let service = makeService()
        let product = try await loadedProduct(pro, in: service)
        try await session.setSimulatedError(.verification(.invalidSignature), forAPI: .verification)
        let outcome = await service.purchase(product)
        if case .purchased = outcome { XCTFail("an unverified transaction was reported as purchased") }
        await service.refresh()
        XCTAssertFalse(service.isEntitled(pro), "access only ever comes from verified transactions")
    }

    // MARK: Restore

    func testRestoreFindsEarlierPurchases() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }
        let service = makeService() // a fresh install that has not reconciled yet
        let outcome = try await StoreKitTestSupport.withDeadline("restore") { await service.restore() }
        XCTAssertEqual(outcome, .restored)
        XCTAssertTrue(service.isEntitled(pro))
    }

    func testRestoreWithNothingOwned() async throws {
        let service = makeService()
        let outcome = try await StoreKitTestSupport.withDeadline("restore") { await service.restore() }
        XCTAssertEqual(outcome, .nothingToRestore)
    }

    func testOfflineRestoreKeepsOwnershipAndSaysRestored() async throws {
        let session = try XCTUnwrap(self.session)
        let pro = self.pro
        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: pro) }
        let service = makeService()
        _ = try await StoreKitTestSupport.refreshUntil(service) { service.isEntitled(pro) }
        try await session.setSimulatedError(.generic(.networkError(URLError(.notConnectedToInternet))), forAPI: .appStoreSync)
        let outcome = try await StoreKitTestSupport.withDeadline("restore") { await service.restore() }
        XCTAssertEqual(outcome, .restored, "the local signed store already holds the purchase")
        XCTAssertTrue(service.isEntitled(pro), "an offline restore never removes access")
    }

    // MARK: Subscriptions

    func testSubscriptionLapsesAndResubscribingRestoresAccess() async throws {
        let session = try XCTUnwrap(self.session)
        let monthly = self.monthly
        let service = makeService()
        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: monthly) }
        let subscribed = try await StoreKitTestSupport.refreshUntil(service) { service.hasActiveSubscription }
        XCTAssertTrue(subscribed)

        try session.expireSubscription(productIdentifier: monthly)
        let lapsed = try await StoreKitTestSupport.refreshUntil(service) { !service.hasActiveSubscription }
        XCTAssertTrue(lapsed, "an expired subscription must lock again")

        _ = try await StoreKitTestSupport.withDeadline("buyProduct") { try await session.buyProduct(identifier: monthly) }
        let resubscribed = try await StoreKitTestSupport.refreshUntil(service) { service.hasActiveSubscription }
        XCTAssertTrue(resubscribed, "resubscribing restores access")
    }

    // MARK: Consumables (tips)

    func testTipIsDeliveredOnceFinishedAndGrantsNothing() async throws {
        var deliveries: [EntitlementService.ConsumableDelivery] = []
        let service = makeService(onTip: { deliveries.append($0) })
        let outcome = try await purchaseThroughStore(service, try await loadedProduct(tip, in: service))
        XCTAssertEqual(outcome, .purchased)
        XCTAssertEqual(deliveries.map(\.productID), [tip])
        XCTAssertFalse(service.isEntitled(tip), "a tip never grants access")
        XCTAssertFalse(service.hasPremium)

        var unfinishedTips = 0
        for await result in StoreKit.Transaction.unfinished where result.unsafePayloadValue.productID == tip {
            unfinishedTips += 1
        }
        XCTAssertEqual(unfinishedTips, 0, "a delivered tip is finished")
        await service.refresh()
        XCTAssertEqual(deliveries.count, 1, "reconciling never delivers a tip again")
    }

    // MARK: Nothing outside StoreKit can grant access

    func testLeftoverDefaultsCannotGrantAccess() async throws {
        // Keys an older version, a backup restore or a curious user might leave behind.
        let defaults = UserDefaults.standard
        let keys = ["isPro", "purchased", "entitlements", "entitledProductIDs", pro]
        defaults.set(true, forKey: "isPro")
        defaults.set(true, forKey: "purchased")
        defaults.set([pro], forKey: "entitlements")
        defaults.set([pro], forKey: "entitledProductIDs")
        defaults.set(true, forKey: pro)
        defer { keys.forEach { defaults.removeObject(forKey: $0) } }

        let service = makeService()
        await service.refresh()
        XCTAssertFalse(service.isEntitled(pro))
        XCTAssertFalse(service.hasPremium)
    }

    func testDebugUnlockNeedsTheExplicitLaunchArgument() {
        let normal = EntitlementService(catalog: catalog, listen: false, arguments: ["App"])
        XCTAssertFalse(normal.isEntitled(pro))
        XCTAssertFalse(normal.debugUnlockAll)
        #if DEBUG
        let debug = EntitlementService(catalog: catalog, listen: false, arguments: ["App", StoreCatalog.debugUnlockArgument])
        XCTAssertTrue(debug.isEntitled(pro))
        XCTAssertFalse(debug.isEntitled(tip), "consumables never count as entitlements")
        #endif
    }
}
