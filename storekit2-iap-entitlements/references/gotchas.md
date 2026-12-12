# Gotchas: symptom, cause, fix

Each entry happened while shipping StoreKit 2 in a set of indie iOS apps (games and utilities, no server).
They are grouped by where they bite. "Checked by" names the script or test that catches it, where one does.

## Entitlement logic

**Paid content locked offline for customers who had paid.**
Cause: the app persisted its own "owned products" cache and rewrote it after every StoreKit walk. One launch
offline (or signed out, or before StoreKit answered) produced an empty walk, which was saved as "owns nothing".
Fix: no cache of your own. `Transaction.currentEntitlements` reads StoreKit's signed, device-bound store and
answers offline. Keep the entitled set in memory and rebuild it at launch. Never write entitlement booleans into
save files. Checked by: `storekit_gate.py --save-model`, `testLeftoverDefaultsCannotGrantAccess`.

**An unlock that showed for a moment and then vanished.**
Cause: two refreshes ran at once (launch plus foreground, or purchase plus listener). The older walk started
before the purchase, finished last, and overwrote the newer result with "nothing".
Fix: every reconciliation takes a ticket when it starts; a result whose ticket is older than the newest applied
change is dropped and the walk is repeated. `EntitlementLedger` does this. Checked by: `EntitlementCoreTests`
(stale snapshot, older reconciliation dropped).

**Redeemed offer codes and Ask to Buy approvals took 3 to 31 seconds to unlock.**
Cause: the listener only called `refresh()`, and `currentEntitlements` was slow on a busy device. Logs showed the
update reached the app within a second.
Fix: grant directly from a verified `Transaction.updates` transaction, then reconcile to confirm. A waiting grant
survives a reconciliation that does not list it yet, until it expires. Checked by:
`testOutOfAppTransactionUnlocksThroughUpdatesAlone`.

**A refund of a Family Sharing copy relocked a product the customer had also bought themselves.**
Cause: revocation was applied per product ID.
Fix: track grants per `originalID`. Relock a product only when no unrevoked source remains. The same rule makes a
replayed revocation of an old refund harmless. Checked by: `EntitlementCoreTests` (family copy, replayed revocation).

**Upgrading from monthly to yearly briefly showed both, or showed neither.**
Cause: the upgraded-from transaction stays in the history with `isUpgraded == true`.
Fix: ignore transactions with `isUpgraded` in both the walk and the listener (Apple's sample does the same).

**A subscription that lapsed while the app stayed open kept its access.**
Cause: expiry creates no transaction, so nothing arrives on `Transaction.updates`.
Fix: schedule a reconciliation at the next known `expirationDate`, and reconcile when the app becomes active.
Do not compare expiry dates yourself in the walk: `currentEntitlements` already covers grace periods.

**Purchases were "lost" after the app was killed mid-purchase.**
Cause: the transaction was never finished, and the app only listened for new updates.
Fix: start the `Transaction.updates` listener at launch (it replays unfinished transactions once), and also walk
`Transaction.unfinished`. Finish only after delivery. Never finish an unverified transaction.

**A tip was thanked twice.**
Cause: an unfinished consumable is delivered again after a crash or relaunch.
Fix: dedupe by transaction ID before delivering; finish after. For coins or credits, persist the balance and the
transaction ID in the same write.

**Restore said "nothing to restore" offline to someone who owned everything.**
Cause: `AppStore.sync()` threw (offline) and the app reported failure.
Fix: after sync, look at what the customer owns now. If the local signed store already shows purchases, report
"restored" whatever sync said. Checked by: `testOfflineRestoreKeepsOwnershipAndSaysRestored`.

**Paid content was deleted or hidden from a refunded customer's saves.**
Cause: revocation handling removed user-created data.
Fix: revocation relocks the feature; it never deletes or hides what the customer made. Locked data stays readable.

## StoreKit testing

**Tests skipped quietly before release, then failed after release with "7 Day" periods, `notEntitled` and a real
sign-in sheet.**
Cause: `SKTestSession(contentsOf:)` does not throw when storekitd refuses it. Every session call fails
(`SKInternalErrorDomain Code=3`) and StoreKit falls through to the real App Store. Before the products went live the
lookups returned nothing (tests skipped); after release they returned production data.
Fix: give simulator builds `get-task-allow` (see storekit-test-wiring.md), and fail hard when the session's
`storefront` is empty after setup. Checked by: `testPurchasesHappenInTheLocalXcodeStore`,
`StoreKitTestSupport.makeSession`, `storekitd_diagnose.sh`.

**`get-task-allow` added, now the simulator will not launch the app ("Launchd job spawn failed").**
Cause: the project signs simulator builds itself, ad hoc, and the entitlement went into that signature.
Fix: link it into the binary with `LD_ENTITLEMENTS_SECTION` and `LD_ENTITLEMENTS_SECTION_DER` (what Xcode does
for simulator builds), generated with `make_entitlements_der.sh`.

**A shipped build carried the simulator entitlement.**
Cause: a plain `CODE_SIGN_ENTITLEMENTS` override instead of a simulator-only one.
Fix: `CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*]`, then confirm with
`xcodebuild -showBuildSettings -configuration Release -sdk iphoneos | grep CODE_SIGN_ENTITLEMENTS`.
Checked by: `storekit_gate.py --app Payload/App.app` on the exported .ipa (signature has no get-task-allow).
The archive's own `.app` is development-signed and always has it, so the gate skips that signature.

**UI purchase tests always fail with Code=3, whatever the entitlements.**
Cause: the UI-test runner is Xcode's prebuilt `*.xctrunner`, which is never "installed for development", so an
`SKTestSession` created inside a UI test is always refused.
Fix: UI tests rely on the scheme's Test action carrying the `.storekit` file. XcodeGen writes it only into the Run
action, so patch the scheme after generation (`patch_xcodegen_scheme.py --add-to-test-action`).

**Unit tests stalled on product loading after the scheme got a Test-action configuration.**
Cause: the scheme-level configuration and the test's own `SKTestSession` compete.
Fix: one strategy per scheme. Unit tests that build their own session need the Test action clean
(`--remove-from-test-action`). If you need both kinds of test, use two schemes.

**The scheme's StoreKit configuration loaded nothing, with no error.**
Cause: a wrong `identifier` path. Xcode resolves it against the workspace you open (for a directly opened
project, the implicit `App.xcodeproj/project.xcworkspace`), not against the scheme file. XcodeGen's default
`../../` is right for a directly opened project and `../` for a workspace. One of our projects "fixed" it to three
`../`, which by that rule points outside the project; the change that actually cured that project's stall was
removing the Test-action reference in the same commit.
Fix: `patch_xcodegen_scheme.py --check`, then confirm in Xcode: Edit Scheme > Run > Options > StoreKit
Configuration names your file.

**Purchases made the day before were still there in a "fresh" test.**
Cause: the simulator's local test store keeps transactions between runs.
Fix: `resetToDefaultState()` and `clearTransactions()` at the start of every test, and a dedicated reset test that
runs first for UI tests (`StoreKitTestStoreReset.swift`).

**The `.storekit` file changed by itself during tests.**
Cause: `SKTestSession` writes settings back to the file it loaded.
Fix: load a temporary copy (`StoreKitTestSupport.makeSession` does).

**Tests passed against products the app no longer sold.**
Cause: the test target had its own copy of the `.storekit` file, and it drifted.
Fix: bundle the canonical file into the test target (`buildPhase: resources`) or compare copies with
`check_storekit_config.py same`. Checked by: `storekit_gate.py --test-copy`.

**`xcrun simctl launch` shows real App Store prices.**
Cause: only Xcode's Run action attaches the scheme's `.storekit` file. `simctl launch` never does.
Fix: test local-store flows from Xcode or through `SKTestSession` in tests.

**`Product.purchase()` from a hosted unit test returns "Unable to Complete Request" or never returns.**
Cause: in some simulator runtimes storekitd cannot complete the sync with its local test server
("Did fail to synchronize due to missing response data" in its log).
Fix: re-run, run from Xcode, or try another runtime. The template tests skip with that exact reason instead of
passing; any other error still fails.

**"Device verification failed for transaction" under load.**
Cause: StoreKitTest's own signing check fails occasionally; the transaction arrives unverified.
Fix: the app must not unlock on it (it does not). A test that depends on it skips only when an independent
`Transaction.updates` witness saw no verified transaction.

## Compile-time

**`'Transaction' is ambiguous for type lookup`.**
Cause: SwiftUI has its own `Transaction` type. Any file importing both SwiftUI and StoreKit sees two.
Fix: write `StoreKit.Transaction` everywhere.

**A debug "unlock everything" switch reached a Release build.**
Cause: the flag was read outside `#if DEBUG`, or its string constant lived outside it.
Fix: declare and read it only inside `#if DEBUG`. Checked by: `storekit_gate.py` (debug check, and `--app`
searches the Release bundle for the string), `swift_check.sh` (type-checks both sides of `#if DEBUG`).

## App Store Connect and review

**Rejected under 3.1.2: subscription terms not conspicuous.**
Cause: renewal terms set in a fixed 10-point font in a tertiary color under the buy button.
Fix: Dynamic Type `.footnote` in `.secondary`, next to each offer, with price and period in the same block.

**Rejected under 3.1.2: missing information in the description.**
Cause: the App Store description did not state price, period, auto-renewal, the privacy policy link and the Terms
of Use (EULA) link. Checked by: `validate_store_copy.py --subscription`.

**Rejected under 3.1.2: the privacy policy link was dead.**
Cause: the paywall linked a domain that was never registered. Reviewers open the links.
Fix: link only pages that are live; `storekit_gate.py` allow-lists hosts and `validate_store_copy.py --check-urls`
fetches them.

**Terms and Privacy links disappeared when StoreKit failed.**
Cause: they lived inside the product list, which shows an error state when products do not load.
Fix: put Restore, Terms and Privacy outside the product-loading section (the `PaywallView` template does).

**The review screenshot upload for an in-app purchase was refused.**
Observed: the slot rejected a 1320 x 2868 (6.9-inch) image, although Apple's help says any supported screenshot
size works; a 1242 x 2688 (6.5-inch) image uploaded. Keep one at that size ready.

**"Add for Review" was unavailable for a new subscription.**
Cause: the subscription group had no localization (group display name).
Fix: add the group localization first.

**A new subscription could not be bought anywhere.**
Cause: availability was never set for it; check its countries before submitting.

**The first in-app purchase sat in "Waiting for Review" with no app update.**
Cause: the first item of each type (consumable, non-consumable, auto-renewable, non-renewing) must be submitted
with a new app version. A new subscription also needs its group in the same submission.

**Family Sharing turned on by mistake.**
It cannot be turned off again. Decide per product before you flip it.

**IAP promo codes can no longer be created (since 2026-03-26; existing ones work until they expire).**
Promo codes now cover only free copies of apps. For in-app purchases use offer codes (one-time-use or custom
codes; in-app redemption needs iOS 16.3 or later for non-subscription products). Sandbox offer codes exist for
testing.

**The offer-code sheet reported success but nothing unlocked.**
Cause: `.offerCodeRedemption` completion `.success` only means the sheet closed. The redemption, if any, arrives
on `Transaction.updates`, sometimes after the sheet is gone.
Fix: compare entitlements before and after, and keep listening (`OfferCodeRedeemButton`).
