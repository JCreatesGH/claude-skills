# storekit2-iap-entitlements

> A tested StoreKit 2 purchase layer for SwiftUI iOS apps: entitlements, a 3.1.2-ready paywall, local-store tests and release checks, no server.

This is an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills). Claude loads it when you
ask to add in-app purchases, a subscription, a paywall, a tip jar or offer codes to an iOS app, or when StoreKit
tests misbehave. Full instructions are in [`SKILL.md`](SKILL.md). Everything also works by hand.

## What it gives you

- **`EntitlementService`**: one `@MainActor` source of truth for non-consumables, auto-renewable subscriptions and
  consumable tips. Verified transactions only, a `Transaction.updates` listener started at launch, refunds and
  revocations, Family Sharing by `originalID`, restore via `AppStore.sync()`, offline behavior that never locks
  out a paying customer, and a DEBUG-only unlock that cannot reach Release.
- **`PaywallView`, `TipJarView`, `OfferCodeRedeemButton`**: title, period and price per plan, renewal terms in a
  readable size (with free-trial and discounted introductory offers spelled out), Restore and the Terms and
  Privacy links outside the product section so they render when StoreKit fails.
- **Tests**: 22 pure entitlement-rule tests (run on macOS, no simulator) and 18 `SKTestSession` tests (purchase,
  refund, Ask to Buy, out-of-app transactions, cancel, failure, unverified, restore online and offline,
  subscription lapse, tips) that fail if the session is silently connected to the real App Store.
- **Scripts** (Python 3.9 stdlib and bash, all tested):

  | Script | Does |
  |---|---|
  | `storekit_gate.py` | Release gate: catalog vs `.storekit`, `REPLACE_WITH` markers, hard-coded prices, restore path, 3.1.2 links, URL host allow-list, debug flags, save-model fields, the exported bundle (no `.storekit`, no flag string, no `get-task-allow`) |
  | `check_storekit_config.py` | Lints a `.storekit` file, compares it to an expected product table, checks copies are identical |
  | `validate_store_copy.py` | Listing limits (keywords in bytes), prices in name/subtitle, the subscription disclosure block, live links |
  | `patch_xcodegen_scheme.py` | Checks and fixes scheme StoreKit paths, adds or removes the Test-action configuration |
  | `storekitd_diagnose.sh` | Reads storekitd's simulator log and names the cause (read-only) |
  | `make_entitlements_der.sh` | Builds the DER twin of an entitlements file for `LD_ENTITLEMENTS_SECTION_DER` |
  | `swift_check.sh` | Type-checks app and test Swift against the iOS Simulator SDK and runs the pure tests |

- **References**: the gotcha catalog (symptom, cause, fix), StoreKit test wiring, the entitlement model, an App Store
  Connect checklist, a sandbox/TestFlight/Xcode testing matrix, and the review guidelines that shape an IAP design.

## Quick start

Run from your project root, with `SKILL_DIR` set to this folder.

```bash
export SKILL_DIR=~/.claude/skills/storekit2-iap-entitlements   # wherever you put this skill
# 1. copy templates/App/*.swift into your app; fill StoreCatalog.swift and every REPLACE_WITH
mkdir -p App/Store && cp "$SKILL_DIR"/templates/App/*.swift App/Store/
# 2. copy templates/Example.storekit, rename the IDs, lint it
python3 "$SKILL_DIR/scripts/check_storekit_config.py" lint App/Resources/App.storekit
# 3. one test strategy per scheme (references/storekit-test-wiring.md), then check the scheme
python3 "$SKILL_DIR/scripts/patch_xcodegen_scheme.py" App.xcodeproj/xcshareddata/xcschemes/App.xcscheme --check
# 4. copy templates/Tests/*.swift into the unit-test target, then
"$SKILL_DIR/scripts/swift_check.sh" --app App/Store --tests AppTests/Store
xcodebuild test -scheme App -destination 'platform=iOS Simulator,name=iPhone 17'
#    only if makeSession fails ("did not attach"): give simulator builds get-task-allow (wiring reference)
# 5. before release (and again with --app Payload/App.app from the exported .ipa)
python3 "$SKILL_DIR/scripts/storekit_gate.py" --sources App --storekit App/Resources/App.storekit --catalog App/Store/StoreCatalog.swift
python3 "$SKILL_DIR/scripts/validate_store_copy.py" listing.md --subscription --check-urls
```

Run this skill's own tests with `scripts/run_tests.sh` (add `--all` for the network and negative Swift tests).

## Requirements

- iOS 17.0+ deployment target, SwiftUI, Xcode 15.3 or later (Swift 5.10). Only Xcode 26 (iOS 26.2 SDK,
  Swift 6.2 in Swift 5 and 6 modes) was used to type-check.
- Python 3.9+ with no packages. macOS tools: `xcrun`, `codesign`, `plutil`, `derq` (all ship with macOS or Xcode).
- For App Store use: the Paid Apps Agreement with tax and banking complete.

## Honest limits

- The `SKTestSession` tests need Xcode and a simulator; they were type-checked here, not run. The XcodeGen
  snippet was not run through XcodeGen.
- No server: no App Store Server Notifications, no cross-platform entitlements, no receipt validation service.
  StoreKit 2's signed transactions are enough for a single-platform app without accounts.
- App Store Connect behavior and review outcomes change. The references say when each rule was checked.

## License

MIT, like the rest of this repository.
