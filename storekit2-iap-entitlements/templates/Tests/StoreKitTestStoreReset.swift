import XCTest
import StoreKitTest

/// Resets the simulator's local StoreKit test store before purchase UI tests.
///
/// Purchases made by UI tests persist in the simulator's StoreKit test store between runs, so the next run
/// starts with everything already bought. A UI test cannot reset it: storekitd only accepts StoreKitTest calls
/// from a process "installed for development", and the UI-test runner (...uitests.xctrunner) never is. This
/// unit test runs inside the app (hosted test, get-task-allow in simulator builds), so it can.
///
/// Only for the UI-test strategy (a UI-test scheme whose Test action carries the .storekit file, like
/// App-UITests in templates/xcodegen-snippets.yml, which selects only this test from the unit-test target).
/// Run it first, in the same invocation as the UI tests:
///   xcodebuild test -scheme YourApp-UITests -destination 'platform=iOS Simulator,name=iPhone 17' \
///     -only-testing:YourAppTests/StoreKitTestStoreReset -only-testing:YourAppUITests/PurchaseUITests
final class StoreKitTestStoreReset: XCTestCase {
    @MainActor
    func testResetLocalStoreKitTestStore() throws {
        let session = try StoreKitTestSupport.makeSession(bundleOf: Self.self)
        session.resetToDefaultState()
        session.clearTransactions()
        // The test store's purchase confirmation sheet is system UI a UI-test runner cannot drive reliably.
        // With dialogs disabled (a setting storekitd keeps for this app), Buy completes by itself.
        session.disableDialogs = true
        session.askToBuyEnabled = false
        XCTAssertTrue(session.allTransactions().isEmpty, "StoreKit test store cleared")
    }
}
