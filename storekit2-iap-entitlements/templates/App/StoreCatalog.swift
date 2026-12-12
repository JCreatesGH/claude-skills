import Foundation

/// Every product the app sells, by kind, plus the links the paywall must show.
///
/// The product IDs must match App Store Connect and the `.storekit` configuration exactly
/// (`scripts/storekit_gate.py` checks the configuration against this file). A product ID can never be reused
/// once created in App Store Connect, even after deletion, so pick them deliberately.
struct StoreCatalog: Sendable {
    var nonConsumables: [String]
    var autoRenewables: [String]
    var consumables: [String]
    var privacyPolicyURL: URL
    var termsOfUseURL: URL

    // REPLACE_WITH your product IDs, in the order the paywall should list them.
    static let app = StoreCatalog(
        nonConsumables: ["com.example.app.pro"],
        autoRenewables: ["com.example.app.plus.monthly", "com.example.app.plus.yearly"],
        consumables: ["com.example.app.tip.small", "com.example.app.tip.large"],
        // REPLACE_WITH a privacy policy page that is live. App Review follows paywall links, and a dead or
        // invented domain on a subscription screen is a 3.1.2 rejection.
        privacyPolicyURL: URL(string: "https://example.com/privacy")!,
        // Apple's standard EULA. Replace only if you have your own Terms of Use and link it in App Store Connect.
        termsOfUseURL: URL(string: "https://www.apple.com/legal/internet-services/itunes/dev/stdeula/")!
    )

    #if DEBUG
    /// DEBUG-only launch argument that treats every product as entitled (screenshots, content QA).
    /// Declared and read only inside `#if DEBUG`, so the string is not even in a Release binary
    /// (`scripts/storekit_gate.py --app` checks that).
    static let debugUnlockArgument = "-debugUnlockAll"
    #endif

    /// All product IDs in paywall order.
    var allProductIDs: [String] { nonConsumables + autoRenewables + consumables }

    /// Products that grant access (everything except consumables).
    var entitlementProductIDs: Set<String> { Set(nonConsumables + autoRenewables) }

    func kind(of productID: String) -> ProductKind? {
        if nonConsumables.contains(productID) { return .nonConsumable }
        if autoRenewables.contains(productID) { return .autoRenewable }
        if consumables.contains(productID) { return .consumable }
        return nil
    }
}
