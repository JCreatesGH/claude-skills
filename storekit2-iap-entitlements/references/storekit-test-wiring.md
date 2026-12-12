# Wiring StoreKit testing into a project

StoreKit Testing in Xcode has two entry points, and both depend on one daemon (storekitd) accepting your app.
Commands below run from your project root; `SKILL_DIR` is this skill's folder.

| Entry point | Who uses it | Configured by |
|---|---|---|
| Scheme StoreKit configuration (Run and/or Test action) | You pressing Run; UI tests | Edit Scheme > Options > StoreKit Configuration, or XcodeGen `run.storeKitConfiguration` |
| `SKTestSession(contentsOf:)` in a test | Unit tests hosted in the app | The test itself |

## 1. Make the app "installed for development"

storekitd serves StoreKitTest only to a process that carries `get-task-allow`. Without it there is no error to
catch: the session object is created, every call fails with `SKInternalErrorDomain Code=3`, and StoreKit talks to
the real App Store. storekitd logs `<bundle id> is not installed for development`.

Xcode usually adds the entitlement itself when it signs a Debug simulator build with a development identity, so
check before changing anything: run the StoreKit tests once. Only if `StoreKitTestSupport.makeSession` fails with
its "did not attach" message, or `storekitd_diagnose.sh` reports `is not installed for development` for your app,
pick the option that matches how you sign (all three are in `templates/xcodegen-snippets.yml`). Do not apply
one by default: option A replaces your entitlements file in simulator builds, which can silently drop iCloud or
App Group entitlements there.

| Your setup | Use | Watch out |
|---|---|---|
| Team signing, and the diagnose script still reports the refusal for your app | `CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*] = Simulator.entitlements` | It replaces the normal file in simulator builds: copy your other entitlements (iCloud, App Groups) into `Simulator.entitlements`, or simulator builds silently lose them |
| No team, no entitlements file ("Sign to Run Locally") | `CODE_SIGN_ENTITLEMENTS = Simulator.entitlements` in Debug only | Release must have no value |
| You ad-hoc sign simulator builds yourself (custom script) | `LD_ENTITLEMENTS_SECTION[sdk=iphonesimulator*]` and `LD_ENTITLEMENTS_SECTION_DER[sdk=iphonesimulator*]` | Never put `get-task-allow` in the ad-hoc signature: launch fails with "Launchd job spawn failed". Make the `.der` with `scripts/make_entitlements_der.sh` |

Verify that device builds are untouched:

```bash
xcodebuild -showBuildSettings -scheme App -configuration Release -sdk iphoneos | grep CODE_SIGN_ENTITLEMENTS
# must print your normal entitlements file, never Simulator.entitlements
```

After exporting for App Store Connect: unzip `App.ipa` and pass `--app Payload/App.app` to
`"$SKILL_DIR/scripts/storekit_gate.py"`. It checks that the signature has no `get-task-allow`, that no `.storekit`
file was copied into the bundle and that no debug flag string is in it. Do not point it at the `.app` inside the
`.xcarchive` or a Debug build: those are development-signed, always carry `get-task-allow`, and the gate reports
their signature check as SKIP.

## 2. Choose one strategy per scheme

**Unit tests own the session (recommended for logic).** Tests call `StoreKitTestSupport.makeSession`, which loads
a temporary copy of the `.storekit` file bundled into the test target, resets it, disables dialogs and fails the
test if the session's storefront is empty (the refusal symptom). The scheme's Test action must have NO StoreKit
configuration, or the two compete and product loading stalls:

```bash
python3 "$SKILL_DIR/scripts/patch_xcodegen_scheme.py" App.xcodeproj/xcshareddata/xcschemes/App.xcscheme --remove-from-test-action
```

**UI tests use the scheme's store.** The UI-test runner (`*.xctrunner`) is a prebuilt Xcode binary that can never be
"installed for development", so `SKTestSession` inside a UI test always fails. Give UI tests their own scheme,
put the `.storekit` file in its Test action (XcodeGen writes only the Run action) and run `StoreKitTestStoreReset`
first, because the local store keeps purchases between runs (the snippet's `App-UITests` scheme selects only that
test from the unit-test target, ahead of the UI tests):

```bash
python3 "$SKILL_DIR/scripts/patch_xcodegen_scheme.py" App.xcodeproj/xcshareddata/xcschemes/App-UITests.xcscheme \
  --storekit App/Resources/App.storekit --add-to-test-action
```

Reported on Apple Developer Forums (2026): on the iOS 26.5 simulator runtime, `xcodebuild test` from the command
line does not load the scheme's StoreKit configuration. If UI purchase tests see the real store, pin CI to an
earlier runtime and confirm from Xcode. (Not confirmed against Apple's documentation.)

Need both? Use two schemes: `App` for unit tests and `App-UITests` for UI tests, as in
`templates/xcodegen-snippets.yml`. Copy `scripts/patch_xcodegen_scheme.py` into your repo (the snippet uses
`Tools/`) and run both patches from XcodeGen's `postGenCommand`, so every `xcodegen generate` re-applies them.

## 3. Get the scheme path right

The scheme stores `<StoreKitConfigurationFileReference identifier = "...">`. Xcode resolves it against the
workspace you open, not the scheme file:

- opening `App.xcodeproj` directly: relative to `App.xcodeproj/project.xcworkspace`, so a file at
  `App/Resources/App.storekit` next to the project is `../../App/Resources/App.storekit` (XcodeGen's default);
- opening `App.xcworkspace`: relative to it, so `../App/Resources/App.storekit` (XcodeGen: `schemePathPrefix: "../"`).

A wrong path fails silently. `patch_xcodegen_scheme.py --check` resolves it under that rule (`--workspace` for the
second case), `--fix-paths` rewrites it. The rule matches XcodeGen's documentation and every working scheme we
had; confirm in Xcode the first time (Edit Scheme > Run > Options shows the file name).

## 4. Keep one configuration file

- Exclude the `.storekit` file from the app target's sources: it must not be copied into the app.
- Bundle the same file into the unit-test target as a resource. If you keep a separate copy, compare it in CI:
  `python3 "$SKILL_DIR/scripts/check_storekit_config.py" same App/Resources/App.storekit AppTests/App.storekit`.
- `SKTestSession` writes settings back to the file it loaded; load a temporary copy (the support file does).
- Lint it: `python3 "$SKILL_DIR/scripts/check_storekit_config.py" lint App/Resources/App.storekit`.

## 5. When it still does not work

Run the failing test, then on the same simulator:

```bash
"$SKILL_DIR/scripts/storekitd_diagnose.sh" --last 5m --bundle-id com.example.app
# more than one simulator booted: add --device <UDID> (xcrun simctl list devices booted)
```

| storekitd says | Meaning |
|---|---|
| `is not installed for development` | Step 1 is missing for this process (or it is a UI-test runner: use the scheme strategy) |
| `SKInternalErrorDomain Code=3` with no line above | Two StoreKit test setups compete (step 2) |
| `Did fail to synchronize due to missing response data` | The local test server did not answer; a simulator runtime problem, re-run or use Xcode |
| `Device verification failed for transaction` | StoreKitTest's own signature check flaked; the app correctly refuses the unverified transaction |

Other rules that save time:

- `xcrun simctl launch` never attaches the scheme's `.storekit` file. Only Xcode's Run action does.
- Ask to Buy, refunds, expiry and renewal are driven from the session in tests (`askToBuyEnabled`,
  `refundTransaction`, `expireSubscription`, `forceRenewalOfSubscription`) or from Xcode's Debug > StoreKit >
  Manage Transactions window when running by hand.
- Simulated failures: `session.setSimulatedError(_:forAPI:)` (iOS 17 and later). The older
  `failTransactionsEnabled` is deprecated.
