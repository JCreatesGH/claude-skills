---
name: storekit2-iap-entitlements
description: Adds a tested StoreKit 2 purchase layer to a SwiftUI iOS app with no server, covering non-consumable unlocks, auto-renewable subscriptions, tip-jar consumables and offer codes. It ships an entitlement service (currentEntitlements, a Transaction.updates listener started at launch, verification, refunds and revocations, Family Sharing, restore, offline), a paywall that meets Guideline 3.1.2, a .storekit file, SKTestSession unit tests, and scripts that catch the failures that reached real customers. Use when asked to "add in-app purchases", "add a subscription" or "a paywall", "unlock Pro", "add a tip jar", "support offer codes", "restore purchases", "fix StoreKit tests" (Code=3, "not installed for development", tests that hit the real App Store), "wire a .storekit file into XcodeGen", or "get IAPs through App Review" (3.1.1, 3.1.2, 2.1(b)).
---

# StoreKit 2 entitlements for SwiftUI apps

Gives an iOS 17+ SwiftUI app one source of truth for what the customer paid for, a compliant paywall, tests that
run against Xcode's local store, and release checks. Learned shipping a portfolio of indie iOS apps: every rule
here exists because its absence shipped a bug or drew a rejection.

What it gets right that ad hoc code usually does not:

- **No entitlement cache of your own.** StoreKit's signed local store answers offline. A saved "owned" list is how
  an offline launch gets written down as "owns nothing" and locks out paying customers.
- **Updates act at once and safely.** A verified `Transaction.updates` event unlocks or relocks immediately, keyed by
  `originalID` (family copies, replayed refunds), and a ticketed reconciliation stops an old empty walk from
  undoing a new purchase.
- **Tests that cannot silently talk to the real App Store.** `SKTestSession` does not throw when storekitd refuses
  it; the support code fails the test instead.

## Inputs and prerequisites

- A SwiftUI app with an iOS 17.0+ deployment target, Xcode 15.3 or later (Swift 5.10, for `nonisolated(unsafe)`).
  Only Xcode 26 (Swift 6.2, in Swift 5 and 6 modes) was used to type-check here.
- Product IDs and kinds. For App Store use: the Paid Apps Agreement, tax and banking complete.
- Python 3.9+ (scripts are stdlib only). XcodeGen is optional; snippets are provided.

## Workflow

Run commands from your project root. `SKILL_DIR` is this skill's folder (for example
`export SKILL_DIR=~/.claude/skills/storekit2-iap-entitlements`); scripts are `$SKILL_DIR/scripts/...`.

1. **Decide the products.** Copy `"$SKILL_DIR"/templates/App/*.swift` into the app target (for example
   `App/Store/`) and fill `StoreCatalog.swift`: `nonConsumables`, `autoRenewables`, `consumables`, a live privacy
   policy URL, Terms of Use (Apple's standard EULA by default). Product IDs can never be reused; Family Sharing
   cannot be turned off once on. Gate quantity (more projects, themes), not a system capability (Guideline 4.10).
   Replace every `REPLACE_WITH` (catalog, paywall title and feature lists) and delete the marker: the gate fails
   while one is left.
2. **Wire the service.** Create it at launch, not when the paywall opens, so the listener catches replayed and
   out-of-app transactions:
   ```swift
   @main struct ExampleApp: App {
       @StateObject private var store = EntitlementService.shared
       var body: some Scene { WindowGroup { ContentView().environmentObject(store) } }
   }
   ```
   Gate with `store.hasPremium` or `store.isEntitled(id)`, and hide paid content until `store.hasReconciled`.
   Show `PaywallView(store:)`, `TipJarView(store:)`; Restore and the legal links are already outside the
   product section. In files importing SwiftUI write `StoreKit.Transaction`.
3. **Create the `.storekit` file.** Copy `"$SKILL_DIR/templates/Example.storekit"` next to your sources, rename
   the IDs to match the catalog, then lint it (add `--expect` with a table like `examples/products.expect.json`
   to pin it):
   ```bash
   python3 "$SKILL_DIR/scripts/check_storekit_config.py" lint App/Resources/App.storekit
   ```
4. **Pick one test strategy per scheme** ([references/storekit-test-wiring.md](references/storekit-test-wiring.md)):
   unit tests that own an `SKTestSession` need a Test action with no StoreKit file; UI tests need it in the Test
   action, so they get their own scheme (`templates/xcodegen-snippets.yml`). Fix and check the scheme:
   ```bash
   python3 "$SKILL_DIR/scripts/patch_xcodegen_scheme.py" App.xcodeproj/xcshareddata/xcschemes/App.xcscheme \
     --storekit App/Resources/App.storekit --remove-from-test-action --fix-paths
   python3 "$SKILL_DIR/scripts/patch_xcodegen_scheme.py" App.xcodeproj/xcshareddata/xcschemes/App.xcscheme --check
   ```
5. **Add the tests and run them once.** Copy `"$SKILL_DIR"/templates/Tests/*.swift` into the unit-test target,
   set `@testable import YourApp` and `StoreKitTestSupport.configurationName`, and bundle the `.storekit` file
   as a test resource. Type-check app and tests and run the pure rule tests without a simulator, then run
   everything on one:
   ```bash
   "$SKILL_DIR/scripts/swift_check.sh" --app App/Store --tests AppTests/Store
   xcodebuild test -scheme App -destination 'platform=iOS Simulator,name=iPhone 17'
   # if they fail or hang (use your bundle ID; add --device <UDID> when several simulators are booted):
   "$SKILL_DIR/scripts/storekitd_diagnose.sh" --last 5m --bundle-id com.example.app
   ```
   Only if `makeSession` fails with its "did not attach" message, or the diagnose script reports
   `is not installed for development` for your app, make simulator builds "installed for development": apply the
   option from the wiring reference that matches how you sign (`templates/Simulator.entitlements` plus one
   snippet option). Xcode usually does this itself, and option A replaces your entitlements file in simulator
   builds, so do not add it by default.
6. **Run the release gate** on sources, and again on the bundle you upload:
   ```bash
   python3 "$SKILL_DIR/scripts/storekit_gate.py" --sources App --storekit App/Resources/App.storekit \
     --catalog App/Store/StoreCatalog.swift --save-model App/Model/SaveData.swift --allow-host yoursite.com
   # after exporting for App Store Connect: unzip App.ipa and pass --app Payload/App.app (same flags)
   ```
7. **Check the listing copy** (limits, 2.3.7, the 3.1.2 subscription block, live links):
   ```bash
   python3 "$SKILL_DIR/scripts/validate_store_copy.py" listing.md --subscription --price '$2.99' --period month --check-urls
   ```
8. **Set up App Store Connect** with [references/app-store-connect-checklist.md](references/app-store-connect-checklist.md),
   test in sandbox per [references/testing-matrix.md](references/testing-matrix.md), and run the
   `app-store-review-preflight` skill for the full submission audit if you have it.

## Gotchas (full list with causes: [references/gotchas.md](references/gotchas.md))

- `SKTestSession(contentsOf:)` never throws when refused. Without `get-task-allow` every call fails with
  `SKInternalErrorDomain Code=3` and StoreKit uses the real App Store: tests skip before launch, fail after it.
- Gate the bundle you upload (`Payload/App.app` from the exported `.ipa`). The `.app` inside an `.xcarchive` is
  development-signed and always carries `get-task-allow` (Xcode strips it at export), so the gate only SKIPs it.
- Putting `get-task-allow` into an ad-hoc signature makes the simulator refuse to launch the app ("Launchd job
  spawn failed"). Use `LD_ENTITLEMENTS_SECTION[_DER]` in that setup.
- UI tests can never use `SKTestSession` (the `.xctrunner` is never "installed for development"): they need the
  scheme's Test action to carry the `.storekit` file. Unit tests with their own session need it absent.
- XcodeGen writes the StoreKit file only into the Run action. Scheme paths resolve against the opened workspace;
  a wrong path loads nothing and says nothing.
- `xcrun simctl launch` never attaches the `.storekit` file; only Xcode's Run action does.
- The simulator's local store keeps purchases between runs, and `SKTestSession` writes back to the file it
  loads: reset first, load a temp copy.
- Persisting entitlements locked paying customers out offline; concurrent refreshes let an old empty result win.
- Granting only after `currentEntitlements` delayed offer-code and Ask to Buy unlocks by up to 31 seconds.
- `.offerCodeRedemption` `.success` only means the sheet closed. Watch `Transaction.updates` for the result.
- Restore offline: if the local store shows purchases after a failed `AppStore.sync()`, report "restored".
- 3.1.2 rejections we got: terms in a fixed tiny font, description missing price/period/renewal/links, a dead
  privacy domain. Legal links must render even when products fail to load. An introductory discount (pay as you
  go, pay up front) needs its length and price stated like a free trial; `IntroTerms` covers all three modes.
- First IAP of each type ships with a new app version; a subscription group needs a localization before Add
  for Review; new subscriptions need availability set.

## Operating principles

- StoreKit is the only authority. Verified transactions only; never finish an unverified one; finish only after
  delivery. Unknown product IDs stay unfinished.
- Never delete or hide what a customer made when access ends. Relock new use, keep old work readable.
- Prices come from `Product.displayPrice`. Errors shown to customers are fixed sentences, never system text,
  and never claim "nothing was charged": after a network error the app cannot know.
- `AppStore.sync()` only from an explicit Restore tap (it can show a sign-in sheet).
- Debug unlocks live only inside `#if DEBUG`, and the gate checks the exported bundle for the flag string.
- Do not run purchase flows against production accounts, and never type real payment details into a test.

## What was verified, and what was not

- Verified here: every Swift template type-checks against the iOS 26.2 Simulator SDK (Swift 5 and 6, Debug and
  Release, default MainActor isolation, iOS 17 and current SDK); the 22 entitlement-rule tests run on macOS; all
  scripts have tests (`scripts/run_tests.sh --all`).
- Not run here: the `SKTestSession` tests need Xcode and a simulator (`xcodebuild test`); the `--app` check on a
  development- or distribution-signed bundle (tested with ad-hoc signatures and a simulated `codesign -dvv`);
  older Xcode versions; the XcodeGen snippet (no XcodeGen run). The scheme path rule follows XcodeGen's
  documentation and every working scheme we had; confirm it once in Xcode's scheme editor.

## Files

| Path | What |
|---|---|
| `templates/App/` | `EntitlementCore` (pure rules), `EntitlementService`, `StoreCatalog`, `PaywallView`, `OfferCodeRedeemButton`, `TipJarView` |
| `templates/Tests/` | `EntitlementCoreTests` (pure), `EntitlementStoreKitTests` (SKTestSession), support, store reset |
| `templates/Example.storekit`, `Simulator.entitlements`, `xcodegen-snippets.yml` | Configuration |
| `scripts/` | `storekit_gate.py`, `check_storekit_config.py`, `validate_store_copy.py`, `patch_xcodegen_scheme.py`, `storekitd_diagnose.sh`, `make_entitlements_der.sh`, `swift_check.sh`, `run_tests.sh` |
| `references/` | gotchas, storekit-test-wiring, entitlement-model, app-store-connect-checklist, testing-matrix, review-guidelines-for-iap |
| `examples/` | `store-listing.md` (listing with the subscription block and review notes), `products.expect.json` |
