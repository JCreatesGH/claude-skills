# What to test where

| | Xcode StoreKit testing | Sandbox | TestFlight |
|---|---|---|---|
| Needs App Store Connect products | No (`.storekit` file) | Yes | Yes |
| Needs the Paid Apps Agreement | No | Yes | Yes |
| Signed by | Xcode (local) | App Store | App Store (uses the sandbox) |
| Charges money | No | No | No |
| Runs in CI without an account | Yes (`SKTestSession` unit tests; UI tests through the scheme's store, see note 1) | No | No |
| Subscription speed | Xcode time rate, or `expireSubscription` / `forceRenewalOfSubscription` | Per tester renewal rate; default 1 month = 5 minutes, up to 12 renewals | Renews daily, up to 6 times in a week, whatever the duration |
| Refunds, Ask to Buy, failures | Session calls or Debug > StoreKit > Manage Transactions | Sandbox account settings (interrupted purchases, renewal rate) | Sign in a Sandbox Apple Account (Settings > Developer) to use the sandbox settings |
| Offer codes | Supported in recent Xcode for all product types | Sandbox offer codes (one-time use) | Not covered by Apple's docs; test with sandbox codes on a development build |

Note 1. Reported on Apple Developer Forums (2026): on the iOS 26.5 simulator runtime, `xcodebuild test` from the
command line does not load the scheme's StoreKit configuration, so UI purchase tests in CI can see the real
store. Pin CI to an earlier runtime and confirm from Xcode. The `SKTestSession` unit tests do not depend on it.

## Xcode, automated (every change)

The template tests in `templates/Tests` cover, against the local store:

- purchase unlocks; refund relocks; already-owned products are not bought twice;
- an out-of-app transaction (as from another device or an offer code) unlocks through `Transaction.updates` alone;
- a refund through updates relocks without a manual refresh;
- Ask to Buy stays locked until approved, and a decline unlocks nothing;
- cancel reads as cancel, a failed purchase shows a fixed sentence (no system text), an unverified purchase never
  unlocks;
- restore finds earlier purchases, reports nothing to restore, and keeps ownership offline;
- a subscription lapses and resubscribing restores access;
- a tip is delivered once, finished, and grants nothing;
- leftover UserDefaults cannot grant access; the debug unlock needs its launch argument.

Run them with `xcodebuild test` or Xcode on a simulator. The first test fails (not skips) if the session is
connected to the real App Store, which is the failure this skill exists to prevent.

`scripts/swift_check.sh` type-checks app and test sources against the iOS Simulator SDK and runs the pure
entitlement-rule tests on macOS. It does not run `SKTestSession` tests.

## Xcode, by hand (before each release)

Run from Xcode with the scheme's StoreKit configuration attached:

1. Fresh install: paywall shows prices from the file, Terms and Privacy links open.
2. Make product loading fail (the StoreKit configuration editor can simulate errors in Xcode 15 and later):
   the paywall shows the unavailable state, and Restore and the legal links still show.
3. Buy each product. Kill the app during a purchase and relaunch: the purchase arrives.
4. Refund from Manage Transactions while the app is open: it relocks at once.
5. Set the time rate high, watch a subscription expire with the app in front.

## Sandbox (once per product setup change)

1. Sign in with a sandbox account on a device: Settings > Developer > Sandbox Apple Account (enable Developer Mode
   first; the entry appears after the first purchase attempt in a development-signed app). Never with a real account.
2. Products load with App Store Connect names and prices (proves IDs, agreement and availability).
3. Buy, restore on a second device, and check Family Sharing with a sandbox family if you enabled it.
4. Redeem a sandbox offer code from inside the app.
5. Metadata changes can take up to an hour to show in sandbox.

## TestFlight (release candidate)

TestFlight uses the sandbox, so the same checks apply with the real build: install, buy, restore, open every
legal link, and read the paywall in the largest Dynamic Type size.
