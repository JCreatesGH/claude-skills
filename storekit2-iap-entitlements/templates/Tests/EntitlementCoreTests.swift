import XCTest
@testable import YourApp // REPLACE_WITH your app module

/// The pure rules behind EntitlementService. No StoreKit session needed, so these run everywhere and never skip.
@MainActor
final class EntitlementCoreTests: XCTestCase {
    private let product = "com.example.app.pro"
    private let sub = "com.example.app.plus.monthly"
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private var known: Set<String> { [product, sub] }

    private func fact(_ id: String, _ originalID: UInt64, revoked: Bool = false,
                      expires: Date? = nil, upgraded: Bool = false) -> TransactionFact {
        TransactionFact(productID: id, originalID: originalID, revocationDate: revoked ? now : nil,
                        expirationDate: expires, isUpgraded: upgraded)
    }

    /// A transaction for the non-consumable.
    private func fact(_ originalID: UInt64, revoked: Bool = false) -> TransactionFact {
        fact(product, originalID, revoked: revoked)
    }

    // MARK: Filters

    func testOnlyVerifiedKnownUnrevokedNotUpgradedTransactionsGrant() {
        XCTAssertTrue(EntitlementRules.currentEntitlementGrants(fact(1), isVerified: true, known: known))
        XCTAssertFalse(EntitlementRules.currentEntitlementGrants(fact(1), isVerified: false, known: known), "unverified")
        XCTAssertFalse(EntitlementRules.currentEntitlementGrants(fact(1, revoked: true), isVerified: true, known: known), "refunded")
        XCTAssertFalse(EntitlementRules.currentEntitlementGrants(fact("com.example.other", 1), isVerified: true, known: known), "foreign")
        XCTAssertFalse(EntitlementRules.currentEntitlementGrants(fact(sub, 1, upgraded: true), isVerified: true, known: known), "upgraded")
        // Billing grace period: StoreKit lists it although expirationDate is past. Do not second-guess it.
        XCTAssertTrue(EntitlementRules.currentEntitlementGrants(fact(sub, 1, expires: now.addingTimeInterval(-3600)), isVerified: true, known: known))
    }

    func testUpdateEffectFollowsApplesListenerRules() {
        let rules = EntitlementRules.self
        XCTAssertEqual(rules.updateEffect(fact(1), isVerified: true, known: known, now: now), .grant)
        XCTAssertEqual(rules.updateEffect(fact(1, revoked: true), isVerified: true, known: known, now: now), .revoke)
        XCTAssertEqual(rules.updateEffect(fact(sub, 1, expires: now.addingTimeInterval(-1)), isVerified: true, known: known, now: now), .ignore, "expired")
        XCTAssertEqual(rules.updateEffect(fact(sub, 1, expires: now.addingTimeInterval(60)), isVerified: true, known: known, now: now), .grant)
        XCTAssertEqual(rules.updateEffect(fact(sub, 1, upgraded: true), isVerified: true, known: known, now: now), .ignore, "upgraded")
        XCTAssertEqual(rules.updateEffect(fact(1), isVerified: false, known: known, now: now), .ignore, "unverified")
        XCTAssertEqual(rules.updateEffect(fact("com.example.other", 1), isVerified: true, known: known, now: now), .ignore, "foreign")
    }

    // MARK: Ledger

    func testNothingIsEntitledOrReconciledAtStart() {
        let ledger = EntitlementLedger()
        XCTAssertFalse(ledger.hasReconciled)
        XCTAssertTrue(ledger.entitled.isEmpty)
    }

    func testUpdateGrantUnlocksAtOnceAndWaitsUntilCurrentEntitlementsListsIt() {
        var ledger = EntitlementLedger()
        ledger.applyUpdate(fact(7), effect: .grant)
        XCTAssertEqual(ledger.entitled, [product], "unlocked without waiting for a reconciliation")

        // currentEntitlements has not caught up yet: still entitled, still waiting.
        XCTAssertTrue(ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [:], now: now))
        XCTAssertEqual(ledger.entitled, [product])
        XCTAssertEqual(ledger.waitingUpdateGrants[product]?.keys.sorted(), [7])

        // Listed now: confirmed, no longer carried by the update.
        XCTAssertTrue(ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [product: [7: .distantFuture]], now: now))
        XCTAssertEqual(ledger.entitled, [product])
        XCTAssertTrue(ledger.waitingUpdateGrants.isEmpty)
    }

    func testRefundOfTheOnlyTransactionRelocks() {
        var ledger = EntitlementLedger()
        ledger.applyUpdate(fact(7), effect: .grant)
        ledger.applyUpdate(fact(7, revoked: true), effect: .revoke)
        XCTAssertTrue(ledger.entitled.isEmpty)
        XCTAssertTrue(ledger.waitingUpdateGrants.isEmpty)
        XCTAssertTrue(ledger.sources.isEmpty)
    }

    func testRevokedFamilyCopyDoesNotRelockTheCustomersOwnPurchase() {
        var ledger = EntitlementLedger()
        // Own purchase (1) plus a Family Sharing copy (2), both listed by currentEntitlements.
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(),
                                   found: [product: [1: .distantFuture, 2: .distantFuture]], now: now)
        ledger.applyUpdate(fact(2, revoked: true), effect: .revoke)
        XCTAssertEqual(ledger.entitled, [product])
        XCTAssertEqual(ledger.sources[product]?.keys.sorted(), [1])
    }

    func testReplayedRevocationOfAnOldRefundDoesNotRelockANewPurchase() {
        var ledger = EntitlementLedger()
        ledger.applyUpdate(fact(4), effect: .grant)                 // new purchase
        ledger.applyUpdate(fact(3, revoked: true), effect: .revoke) // replay of an old, refunded one
        XCTAssertEqual(ledger.entitled, [product])
        XCTAssertEqual(ledger.waitingUpdateGrants[product]?.keys.sorted(), [4])
    }

    func testRevocationWithNothingKnownFailsSafe() {
        var ledger = EntitlementLedger()
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [:], now: now)
        ledger.applyUpdate(fact(9), effect: .grant)
        ledger.applyUpdate(fact(9, revoked: true), effect: .revoke)
        XCTAssertTrue(ledger.entitled.isEmpty)
    }

    func testIgnoredUpdateChangesNothingAndTakesNoTicket() {
        var ledger = EntitlementLedger()
        let ticket = ledger.beginReconciliation()
        ledger.applyUpdate(fact(sub, 1, expires: now.addingTimeInterval(-1)), effect: .ignore)
        XCTAssertTrue(ledger.applyReconciliation(ticket: ticket, found: [:], now: now), "an ignored update must not make a snapshot stale")
    }

    // MARK: Ordering

    func testSlowSnapshotThatStartedBeforeAGrantCannotUndoIt() {
        var ledger = EntitlementLedger()
        let slow = ledger.beginReconciliation()            // launch reconciliation starts, StoreKit is slow
        ledger.applyUpdate(fact(7), effect: .grant)       // a redeemed code arrives meanwhile
        XCTAssertFalse(ledger.applyReconciliation(ticket: slow, found: [:], now: now), "stale snapshot rejected")
        XCTAssertEqual(ledger.entitled, [product])
    }

    func testSlowSnapshotThatStartedBeforeARefundCannotUndoIt() {
        var ledger = EntitlementLedger()
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [product: [1: .distantFuture]], now: now)
        let slow = ledger.beginReconciliation()            // still sees the purchase
        ledger.applyUpdate(fact(1, revoked: true), effect: .revoke)
        XCTAssertFalse(ledger.applyReconciliation(ticket: slow, found: [product: [1: .distantFuture]], now: now))
        XCTAssertTrue(ledger.entitled.isEmpty, "the refund stands")
    }

    func testAnOlderReconciliationFinishingLastIsDropped() {
        var ledger = EntitlementLedger()
        let older = ledger.beginReconciliation()
        let newer = ledger.beginReconciliation()
        XCTAssertTrue(ledger.applyReconciliation(ticket: newer, found: [product: [1: .distantFuture]], now: now))
        XCTAssertFalse(ledger.applyReconciliation(ticket: older, found: [:], now: now), "an older empty walk must not overwrite a purchase")
        XCTAssertEqual(ledger.entitled, [product])
    }

    func testAReconciliationStartedAfterAnUpdateWins() {
        var ledger = EntitlementLedger()
        ledger.applyUpdate(fact(7), effect: .grant)
        let after = ledger.beginReconciliation()
        XCTAssertTrue(ledger.applyReconciliation(ticket: after, found: [product: [7: .distantFuture]], now: now))
    }

    // MARK: Subscriptions and expiry

    func testWaitingSubscriptionGrantExpires() {
        var ledger = EntitlementLedger()
        ledger.applyUpdate(fact(sub, 5, expires: now.addingTimeInterval(60)), effect: .grant)
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [:], now: now)
        XCTAssertEqual(ledger.entitled, [sub], "still inside its period")
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(), found: [:], now: now.addingTimeInterval(61))
        XCTAssertTrue(ledger.entitled.isEmpty, "an expired update grant is dropped")
    }

    func testNextExpiryIgnoresPastAndNonExpiringGrants() {
        var ledger = EntitlementLedger()
        let soon = now.addingTimeInterval(600)
        ledger.applyReconciliation(ticket: ledger.beginReconciliation(),
                                   found: [product: [1: .distantFuture],
                                           sub: [2: soon, 3: now.addingTimeInterval(-60)]], now: now)
        XCTAssertEqual(ledger.nextExpiry(after: now), soon)
        XCTAssertNil(ledger.nextExpiry(after: soon))
    }

    // MARK: Outcomes

    func testRestoreReportsWhatTheCustomerActuallyHas() {
        XCTAssertEqual(RestoreOutcome.resolve(sync: .ok, ownsSomethingAfter: true), .restored)
        XCTAssertEqual(RestoreOutcome.resolve(sync: .ok, ownsSomethingAfter: false), .nothingToRestore)
        XCTAssertEqual(RestoreOutcome.resolve(sync: .failed("offline"), ownsSomethingAfter: true), .restored, "offline, but the local store has it")
        XCTAssertEqual(RestoreOutcome.resolve(sync: .failed("offline"), ownsSomethingAfter: false), .failed("offline"))
        XCTAssertEqual(RestoreOutcome.resolve(sync: .cancelled, ownsSomethingAfter: false), .cancelled)
        XCTAssertEqual(RestoreOutcome.resolve(sync: .cancelled, ownsSomethingAfter: true), .restored)
    }

    func testRedeemNoteComesFromOwnershipNotFromTheSheet() {
        XCTAssertEqual(RedeemOutcome.resolve(sheetSucceeded: true, before: [], after: [product]), .unlocked([product]))
        XCTAssertEqual(RedeemOutcome.resolve(sheetSucceeded: true, before: [], after: []), .noChange)
        XCTAssertEqual(RedeemOutcome.resolve(sheetSucceeded: false, before: [], after: []), .failed)
        XCTAssertEqual(RedeemOutcome.resolve(sheetSucceeded: true, before: [product], after: [product]), .noChange)
        // A code that lands a moment later upgrades the note; an unrelated change does not.
        XCTAssertEqual(RedeemOutcome.upgrade(shown: .noChange, before: [], now: [sub]), .unlocked([sub]))
        XCTAssertEqual(RedeemOutcome.upgrade(shown: .failed, before: [], now: [sub]), .unlocked([sub]))
        XCTAssertNil(RedeemOutcome.upgrade(shown: .noChange, before: [product], now: [product]))
        XCTAssertNil(RedeemOutcome.upgrade(shown: .unlocked([product]), before: [], now: [product, sub]))
        XCTAssertNil(RedeemOutcome.upgrade(shown: nil, before: [], now: [product]))
    }

    // MARK: Subscription wording

    func testWeeklyPeriodIsTheSameHoweverStoreKitSpellsIt() {
        XCTAssertEqual(BillingPeriod(value: 7, unit: .day).normalized, BillingPeriod(value: 1, unit: .week))
        XCTAssertEqual(BillingPeriod(value: 14, unit: .day).normalized, BillingPeriod(value: 2, unit: .week))
        XCTAssertEqual(BillingPeriod(value: 3, unit: .day).normalized, BillingPeriod(value: 3, unit: .day))
        XCTAssertEqual(BillingPeriod(value: 7, unit: .day).phrase, "week")
        XCTAssertEqual(BillingPeriod(value: 1, unit: .week).approximateDays, BillingPeriod(value: 7, unit: .day).approximateDays)
        XCTAssertEqual(BillingPeriod(value: 3, unit: .month).phrase, "3 months")
        XCTAssertEqual(BillingPeriod(value: 1, unit: .year).lengthPhrase, "1 year")
    }

    func testRenewalTermsStatePricePeriodAndRenewal() {
        let terms = SubscriptionCopy.renewalTerms(displayPrice: "$2.99", period: BillingPeriod(value: 1, unit: .month))
        XCTAssertTrue(terms.hasPrefix("$2.99 per month."))
        XCTAssertTrue(terms.contains("renews automatically"))
        XCTAssertTrue(terms.contains("24 hours"))
        XCTAssertTrue(terms.hasSuffix("Manage or cancel it any time in Settings > [your name] > Subscriptions."))
        XCTAssertFalse(terms.contains("\u{2014}"), "no em dash in customer-facing copy")
        XCTAssertEqual(SubscriptionCopy.priceLabel(displayPrice: "$2.99", period: BillingPeriod(value: 1, unit: .month)), "$2.99 / month")
    }

    // One case per introductory payment mode: 3.1.2 wants the offer's length and the price after it.

    func testFreeTrialOpensTheRenewalTerms() {
        let terms = SubscriptionCopy.renewalTerms(displayPrice: "$19.99", period: BillingPeriod(value: 1, unit: .year),
                                                  intro: .freeTrial(BillingPeriod(value: 7, unit: .day)))
        XCTAssertTrue(terms.hasPrefix("Free for 1 week, then $19.99 per year."), terms)
    }

    func testPayAsYouGoDiscountOpensTheRenewalTerms() {
        let terms = SubscriptionCopy.renewalTerms(displayPrice: "$2.99", period: BillingPeriod(value: 1, unit: .month),
                                                  intro: .payAsYouGo(price: "$0.99", period: BillingPeriod(value: 1, unit: .month), count: 3))
        XCTAssertTrue(terms.hasPrefix("$0.99 per month for 3 months, then $2.99 per month."), terms)
    }

    func testPayUpFrontDiscountOpensTheRenewalTerms() {
        let terms = SubscriptionCopy.renewalTerms(displayPrice: "$2.99", period: BillingPeriod(value: 1, unit: .month),
                                                  intro: .payUpFront(price: "$4.99", length: BillingPeriod(value: 3, unit: .month)))
        XCTAssertTrue(terms.hasPrefix("$4.99 for the first 3 months, then $2.99 per month."), terms)
    }
}
