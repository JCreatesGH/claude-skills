import Foundation

// Pure rules behind EntitlementService. Foundation only, no StoreKit, so every rule here is unit-tested
// without a StoreKit session (EntitlementCoreTests.swift), and the same file also runs on macOS.
//
// The model, in one paragraph: StoreKit's verified transactions are the only source of truth. A
// reconciliation reads `Transaction.currentEntitlements` (works offline: StoreKit keeps its own signed,
// device-bound store). A verified `Transaction.updates` event acts at once (unlock or relock) without waiting
// for the next reconciliation, because `currentEntitlements` can take many seconds to answer on a busy device.
// Ordering tickets stop a slow snapshot that started before an update from undoing it. Grants are tracked by
// the transaction's originalID, so revoking one copy (a Family Sharing copy, an old refund) does not relock a
// product the customer still owns through another transaction. Nothing here is ever persisted.

/// What a product is for. Consumables (tips) never grant access and never appear in currentEntitlements.
enum ProductKind: String, Sendable, CaseIterable {
    case nonConsumable
    case autoRenewable
    case consumable
}

/// The fields of a StoreKit `Transaction` that decide access.
struct TransactionFact: Equatable, Sendable {
    var productID: String
    var originalID: UInt64
    var revocationDate: Date? = nil
    var expirationDate: Date? = nil
    var isUpgraded: Bool = false
}

/// productID -> originalID -> expiry (`.distantFuture` when the transaction has no expiration date).
typealias GrantMap = [String: [UInt64: Date]]

enum EntitlementRules {
    /// Filter for `Transaction.currentEntitlements`: verified, a product this app sells, not revoked, not upgraded.
    /// The expiration date is deliberately NOT checked here. StoreKit already leaves expired subscriptions out of
    /// currentEntitlements and keeps the ones in a billing grace period, whose expirationDate is already past.
    static func currentEntitlementGrants(_ fact: TransactionFact, isVerified: Bool, known: Set<String>) -> Bool {
        isVerified && known.contains(fact.productID) && fact.revocationDate == nil && !fact.isUpgraded
    }

    enum UpdateEffect: Equatable, Sendable { case grant, revoke, ignore }

    /// Decision for one `Transaction.updates` event, following Apple's documented listener: revoked removes access,
    /// expired or upgraded does nothing (the next reconciliation decides), anything else grants.
    /// Unverified and unknown products never change anything.
    static func updateEffect(_ fact: TransactionFact, isVerified: Bool, known: Set<String>, now: Date) -> UpdateEffect {
        guard isVerified, known.contains(fact.productID) else { return .ignore }
        if fact.revocationDate != nil { return .revoke }
        if let expiry = fact.expirationDate, expiry <= now { return .ignore }
        if fact.isUpgraded { return .ignore }
        return .grant
    }
}

/// In-memory entitlement state plus the ordering rules. One instance lives inside EntitlementService.
struct EntitlementLedger: Equatable, Sendable {
    /// Product IDs the customer has access to right now.
    private(set) var entitled: Set<String> = []
    /// Grants from `Transaction.updates` that `currentEntitlements` has not listed yet. Cleared when a
    /// reconciliation lists the product, when the transaction is revoked, or when its expiry passes.
    private(set) var waitingUpdateGrants: GrantMap = [:]
    /// Every transaction known to grant each entitled product (last reconciliation plus waiting update grants).
    private(set) var sources: GrantMap = [:]
    /// False until the first reconciliation has been applied. Hide paid content until then; never delete it.
    private(set) var hasReconciled = false
    private(set) var ticketsIssued = 0
    private(set) var ticketApplied = 0

    init() {}

    /// Every reconciliation takes a ticket before it starts reading `currentEntitlements`.
    mutating func beginReconciliation() -> Int {
        ticketsIssued += 1
        return ticketsIssued
    }

    /// Applies a `currentEntitlements` snapshot read under `ticket`. Returns false and changes nothing when an
    /// update or a newer reconciliation was applied while this snapshot was being read: it is stale.
    @discardableResult
    mutating func applyReconciliation(ticket: Int, found: GrantMap, now: Date) -> Bool {
        guard ticket > ticketApplied else { return false }
        ticketApplied = ticket
        var waiting: GrantMap = [:]
        for (product, grants) in waitingUpdateGrants where found[product] == nil {
            let live = grants.filter { $0.value > now }
            if !live.isEmpty { waiting[product] = live }
        }
        var merged = found.filter { !$0.value.isEmpty }
        for (product, grants) in waiting {
            merged[product, default: [:]].merge(grants) { current, _ in current }
        }
        waitingUpdateGrants = waiting
        sources = merged
        entitled = Set(merged.keys)
        hasReconciled = true
        return true
    }

    /// Applies one verified `Transaction.updates` event for a known product. It takes a ticket and marks it
    /// applied, so every reconciliation that started earlier is now stale and will be read again.
    mutating func applyUpdate(_ fact: TransactionFact, effect: EntitlementRules.UpdateEffect) {
        guard effect != .ignore else { return }
        ticketsIssued += 1
        ticketApplied = ticketsIssued
        let product = fact.productID
        let id = fact.originalID
        switch effect {
        case .grant:
            let expiry = fact.expirationDate ?? .distantFuture
            waitingUpdateGrants[product, default: [:]][id] = expiry
            sources[product, default: [:]][id] = expiry
            entitled.insert(product)
        case .revoke:
            waitingUpdateGrants[product]?[id] = nil
            if waitingUpdateGrants[product]?.isEmpty == true { waitingUpdateGrants[product] = nil }
            sources[product]?[id] = nil
            if sources[product]?.isEmpty == true { sources[product] = nil }
            // Relock only when no other known transaction still grants the product. With nothing known at all
            // the product is relocked (fail safe).
            if sources[product] == nil { entitled.remove(product) }
        case .ignore:
            break
        }
    }

    /// The next moment a known grant expires, so the service can reconcile then. Expiries in the past (billing
    /// grace period) and non-expiring grants are ignored.
    func nextExpiry(after now: Date) -> Date? {
        sources.values.flatMap { $0.values }.filter { $0 > now && $0 != .distantFuture }.min()
    }
}

// MARK: - Outcomes shown to the customer

enum PurchaseOutcome: Equatable, Sendable {
    case purchased          // verified, delivered, transaction finished
    case pending            // Ask to Buy or Strong Customer Authentication: nothing unlocked yet
    case cancelled          // the customer closed the sheet: not an error, show nothing alarming
    case unverified         // StoreKit could not verify it: nothing unlocked, transaction not finished
    case failed(String)     // a fixed, calm sentence; never raw system text
}

enum RestoreOutcome: Equatable, Sendable {
    case restored
    case nothingToRestore
    case cancelled
    case failed(String)

    enum SyncResult: Equatable, Sendable { case ok, cancelled, failed(String) }

    /// `AppStore.sync()` can fail offline or be cancelled while StoreKit's local signed store already holds the
    /// purchase. Report what the customer actually has: if anything is entitled afterwards, it is restored.
    static func resolve(sync: SyncResult, ownsSomethingAfter: Bool) -> RestoreOutcome {
        if ownsSomethingAfter { return .restored }
        switch sync {
        case .ok: return .nothingToRestore
        case .cancelled: return .cancelled
        case .failed(let message): return .failed(message)
        }
    }
}

/// The note shown after the offer code sheet closes. The sheet's success only means it closed, so the result
/// comes from what was entitled before and after a reconciliation.
enum RedeemOutcome: Equatable, Sendable {
    case unlocked(Set<String>)  // these products were not entitled before and are now
    case noChange               // closed without error and nothing new yet (cancelled, or a gift still on its way)
    case failed                 // the sheet reported an error and nothing new is entitled

    static func resolve(sheetSucceeded: Bool, before: Set<String>, after: Set<String>) -> RedeemOutcome {
        let new = after.subtracting(before)
        if !new.isEmpty { return .unlocked(new) }
        return sheetSucceeded ? .noChange : .failed
    }

    /// A redeemed product that lands a moment after the sheet closed (through Transaction.updates) upgrades a
    /// neutral or failed note to the success one. Returns nil when the note should stay as it is.
    static func upgrade(shown: RedeemOutcome?, before: Set<String>, now: Set<String>) -> RedeemOutcome? {
        guard let shown, shown == .noChange || shown == .failed else { return nil }
        let new = now.subtracting(before)
        return new.isEmpty ? nil : .unlocked(new)
    }
}

// MARK: - Subscription wording (Guideline 3.1.2: title, length, price per period)

enum PeriodUnit: String, Sendable { case day, week, month, year }

struct BillingPeriod: Equatable, Sendable {
    var value: Int
    var unit: PeriodUnit

    /// Whole weeks expressed in days become weeks. The live App Store reported a weekly product as "7 days"
    /// while the local StoreKit test store said "1 week", so compare and display the normalized form.
    var normalized: BillingPeriod {
        if unit == .day, value > 0, value % 7 == 0 { return BillingPeriod(value: value / 7, unit: .week) }
        return self
    }

    /// Approximate length in days, for comparisons and tests only.
    var approximateDays: Int {
        switch unit {
        case .day: return value
        case .week: return value * 7
        case .month: return value * 30
        case .year: return value * 365
        }
    }

    /// "week", "2 weeks", "month", "3 months", "year". English template text: localize before shipping.
    var phrase: String {
        let p = normalized
        return p.value == 1 ? p.unit.rawValue : "\(p.value) \(p.unit.rawValue)s"
    }

    /// "1 week", "3 days": a length, for trial wording.
    var lengthPhrase: String {
        let p = normalized
        return "\(p.value) \(p.unit.rawValue)\(p.value == 1 ? "" : "s")"
    }
}

/// An introductory offer the customer is eligible for, in the three payment modes App Store Connect offers.
/// Guideline 3.1.2 wants its length and what is charged after it, so a discount is shown as plainly as a trial.
enum IntroTerms: Equatable, Sendable {
    /// Nothing to pay for `length`.
    case freeTrial(BillingPeriod)
    /// `price` every `period`, `count` times (StoreKit: `.payAsYouGo`, `periodCount`).
    case payAsYouGo(price: String, period: BillingPeriod, count: Int)
    /// `price` once for the whole `length` (StoreKit: `.payUpFront`).
    case payUpFront(price: String, length: BillingPeriod)

    /// "Free for 1 week", "$0.99 per month for 3 months", "$4.99 for the first 3 months".
    var lead: String {
        switch self {
        case .freeTrial(let length):
            return "Free for \(length.lengthPhrase)"
        case .payAsYouGo(let price, let period, let count):
            let total = BillingPeriod(value: period.value * max(count, 1), unit: period.unit)
            return "\(price) per \(period.phrase) for \(total.lengthPhrase)"
        case .payUpFront(let price, let length):
            return "\(price) for the first \(length.lengthPhrase)"
        }
    }
}

enum SubscriptionCopy {
    /// Where customers manage or cancel a subscription on iPhone (Apple's support wording).
    static let cancelPath = "Settings > [your name] > Subscriptions"

    /// "2.99 USD / month" style price label for a subscription button. `displayPrice` comes from StoreKit.
    static func priceLabel(displayPrice: String, period: BillingPeriod) -> String {
        "\(displayPrice) / \(period.phrase)"
    }

    /// The renewal terms shown next to every subscription offer. Keep it readable: Dynamic Type `.footnote` on
    /// `.secondary`, never a fixed tiny size on a tertiary color (that was judged not "clear and conspicuous").
    /// With an introductory offer the sentence opens with it: "Free for 1 week, then $2.99 per month."
    static func renewalTerms(displayPrice: String, period: BillingPeriod, intro: IntroTerms? = nil) -> String {
        var lead = "\(displayPrice) per \(period.phrase)"
        if let intro {
            lead = intro.lead + ", then " + lead
        }
        return lead + ". Payment is charged to your Apple Account. The subscription renews automatically unless "
            + "you cancel it at least 24 hours before the end of the current period. Manage or cancel it any time in "
            + cancelPath + "."
    }
}
