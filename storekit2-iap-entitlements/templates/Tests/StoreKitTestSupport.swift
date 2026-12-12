import XCTest
import StoreKit
import StoreKitTest

/// Plumbing for SKTestSession tests that run inside the app (a unit-test target with the app as TEST_HOST).
///
/// Read this before trusting any green StoreKit test:
/// `SKTestSession(contentsOf:)` does NOT throw when storekitd refuses the session. Every later call fails
/// quietly (SKInternalErrorDomain Code=3 in the simulator log) and StoreKit falls through to the real App Store.
/// Before the app was live that looked like "no products" and the tests skipped. After release the real store
/// answered and the suite failed against production data (a weekly period reported as 7 days, purchases
/// returning notEntitled, a real Apple Account sign-in sheet). So `makeSession` FAILS, never skips, when the
/// session did not attach. An attached session reports the storefront from the configuration ("USA");
/// a refused one reports "".
enum StoreKitTestSupport {
    /// The .storekit file bundled into the TEST target as a resource (not into the app target).
    /// REPLACE_WITH your configuration's file name, without the extension.
    static let configurationName = "Example"

    static let attachFailure = """
        The StoreKit test session did not attach, so StoreKit in this process is talking to the real App Store. \
        Usual cause: the app under test lacks the get-task-allow entitlement in simulator builds, and storekitd \
        logs "<bundle id> is not installed for development". Check with scripts/storekitd_diagnose.sh, then see \
        references/storekit-test-wiring.md for the fix that matches how your simulator build is signed.
        """

    struct SessionDidNotAttach: Error, CustomStringConvertible { let description: String }
    struct DeadlineExceeded: Error, CustomStringConvertible { let description: String }

    /// A clean session: private temp copy of the configuration (SKTestSession writes back to its file, which
    /// churns version control and cloud-synced folders), default state, no transactions, purchase dialogs off,
    /// Ask to Buy off. Fails the test when storekitd refused the session.
    @MainActor
    static func makeSession(bundleOf testClass: AnyClass, file: StaticString = #filePath, line: UInt = #line) throws -> SKTestSession {
        guard let url = Bundle(for: testClass).url(forResource: configurationName, withExtension: "storekit") else {
            let message = "\(configurationName).storekit is not in the test bundle. Add it to the test target's Copy Bundle Resources."
            XCTFail(message, file: file, line: line)
            throw SessionDidNotAttach(description: message)
        }
        let copy = FileManager.default.temporaryDirectory
            .appendingPathComponent("\(configurationName)-\(UUID().uuidString).storekit")
        try FileManager.default.copyItem(at: url, to: copy)
        let session = try SKTestSession(contentsOf: copy)
        session.resetToDefaultState()
        session.clearTransactions()
        session.disableDialogs = true
        session.askToBuyEnabled = false
        guard !session.storefront.isEmpty else {
            XCTFail(attachFailure, file: file, line: line)
            throw SessionDidNotAttach(description: attachFailure)
        }
        return session
    }

    /// Clears every simulated error a test may have set (all nine `FailableStoreKitAPI` kinds in the iOS 26.2
    /// SDK). Simulated errors are kept by storekitd, not by the session object, so a test that sets one and fails
    /// early would poison the next test. If a later SDK adds a kind you use, clear it here too.
    @MainActor
    static func clearSimulatedErrors(_ session: SKTestSession) async throws {
        try await session.setSimulatedError(nil, forAPI: .loadProducts)
        try await session.setSimulatedError(nil, forAPI: .purchase)
        try await session.setSimulatedError(nil, forAPI: .verification)
        try await session.setSimulatedError(nil, forAPI: .appStoreSync)
        try await session.setSimulatedError(nil, forAPI: .subscriptionStatus)
        try await session.setSimulatedError(nil, forAPI: .appTransaction)
        try await session.setSimulatedError(nil, forAPI: .manageSubscriptions)
        try await session.setSimulatedError(nil, forAPI: .refundRequest)
        try await session.setSimulatedError(nil, forAPI: .offerCodeRedeem)
    }

    /// Runs a StoreKit call with a deadline. The simulator's local StoreKit server occasionally never answers;
    /// that fails the test with the call's name instead of wedging the whole run.
    @MainActor
    static func withDeadline<T: Sendable>(_ what: String, seconds: Double = 20,
                                          _ operation: @escaping @MainActor () async throws -> T) async throws -> T {
        let result: Result<T, Error>? = await withCheckedContinuation { continuation in
            let once = ResumeOnce<Result<T, Error>?>(continuation)
            Task { @MainActor in
                do { once.resume(.success(try await operation())) } catch { once.resume(.failure(error)) }
            }
            Task {
                try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                once.resume(nil)
            }
        }
        guard let result else {
            throw DeadlineExceeded(description: "\(what) did not finish within \(Int(seconds)) s (local StoreKit server did not answer)")
        }
        return try result.get()
    }

    /// Polls `condition` without doing anything else, for up to `seconds`. Use it to prove that the
    /// Transaction.updates listener alone did the work.
    @MainActor
    static func waitUntil(seconds: Double = 10, _ condition: @MainActor () -> Bool) async throws -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        while Date() < deadline {
            if condition() { return true }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        return condition()
    }

    /// Reconciles until `condition` holds. The test store applies a purchase, refund or expiry at once, but the
    /// app's view of it catches up a few hundred milliseconds later; reading too early is a harness fact.
    @MainActor
    static func refreshUntil(_ service: EntitlementService, seconds: Double = 8,
                             _ condition: @MainActor () -> Bool) async throws -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        repeat {
            await service.refresh()
            if condition() { return true }
            try await Task.sleep(nanoseconds: 200_000_000)
        } while Date() < deadline
        return condition()
    }
}

/// Resumes a continuation exactly once, whichever task gets there first.
final class ResumeOnce<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Value, Never>?

    init(_ continuation: CheckedContinuation<Value, Never>) { self.continuation = continuation }

    func resume(_ value: Value) {
        lock.lock()
        let pending = continuation
        continuation = nil
        lock.unlock()
        pending?.resume(returning: value)
    }
}

/// An independent listener on Transaction.updates. It tells a broken StoreKit test environment (no update at
/// all, or only unverified ones, both seen on an overloaded host) apart from a broken app listener.
final class UpdateWitness: @unchecked Sendable {
    private let lock = NSLock()
    private var verified = false
    private var unverified = false
    private var revoked = false
    private var task: Task<Void, Never>?

    func start(productID: String) {
        task = Task.detached(priority: .userInitiated) { [weak self] in
            for await update in StoreKit.Transaction.updates where update.unsafePayloadValue.productID == productID {
                self?.saw(update)
            }
        }
    }

    func stop() { task?.cancel() }

    private func saw(_ update: VerificationResult<StoreKit.Transaction>) {
        lock.lock(); defer { lock.unlock() }
        if case .verified(let txn) = update {
            verified = true
            if txn.revocationDate != nil { revoked = true }
        } else {
            unverified = true
        }
    }

    var sawVerified: Bool { lock.lock(); defer { lock.unlock() }; return verified }
    var sawUnverified: Bool { lock.lock(); defer { lock.unlock() }; return unverified }
    var sawRevoked: Bool { lock.lock(); defer { lock.unlock() }; return revoked }
}
