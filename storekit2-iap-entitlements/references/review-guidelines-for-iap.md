# App Review rules that shape an IAP design

Paraphrased from Apple's App Review Guidelines (checked December 2026). Read the current text before you argue
with a reviewer: https://developer.apple.com/app-store/review/guidelines/

## What you may sell, and how

- **3.1.1** Unlocking features or content inside the app uses in-app purchase. Purchased credits or currencies may
  not expire. Restorable purchases need a restore mechanism: a visible Restore Purchases button (on the paywall
  and in Settings, reachable by free users too).
- **3.1.2(a)** An auto-renewable subscription must give ongoing value and last at least seven days, available on
  all of the customer's devices.
- **4.10** You may not charge for built-in capabilities of the device or OS (push notifications, the camera, iCloud
  storage, Screen Time APIs and so on). Sell your own content or quantity (more themes, more projects, export
  formats), not access to a system feature.
- **5.1.1(ii)** Paid functionality must not depend on the customer granting access to data (location, contacts,
  photos). Design paid features that work with permissions declined.
- **5.1.1(v)** No account sign-in unless the app has significant account-based features. StoreKit 2 needs no
  account of your own; restore works through the Apple Account.
- **1.3 Kids Category** Purchasing opportunities only behind a parental gate.

## What the paywall must say (3.1.2(c) and Schedule 2 of the license agreement)

Before asking someone to subscribe, show for each plan:

- the title of the subscription and what the customer gets for the price;
- the length of the period and the price per period (from `Product.displayPrice`, never typed in);
- for a free trial or discount (pay as you go, pay up front): its length, its price, and what is charged after it;
- that it renews automatically until cancelled, and how to cancel;
- working links to the Terms of Use (Apple's standard EULA or your own) and the privacy policy, in the app and in
  the App Store metadata.

Make it readable. A rejection we got cited renewal terms set in a fixed 10-point font in a tertiary color; the
fix was Dynamic Type `.footnote` in `.secondary`, next to each offer. Keep the legal links outside the section
that depends on products loading, so they render even when StoreKit fails (reviewers sometimes test on networks
where it does).

Template sentence (`SubscriptionCopy.renewalTerms`):

```
Free for 1 week, then $2.99 per month. Payment is charged to your Apple Account. The subscription renews
automatically unless you cancel it at least 24 hours before the end of the current period. Manage or cancel it any
time in Settings > [your name] > Subscriptions.
```

A discount opens the same sentence with "$0.99 per month for 3 months, then" (pay as you go) or "$4.99 for the
first 3 months, then" (pay up front).

## What the reviewer must be able to do (2.1(b))

- Find and buy every submitted item in the build. If one cannot be reached (country, content gate), explain it in
  the review notes.
- Reach the store without an account, or get a demo account in the notes.
- Open the legal links and see live pages. A dead or invented privacy domain on a paywall is a 3.1.2 rejection.

## Design rules that keep you out of trouble

- Gate quantity, not capability: free users get the full app at a smaller size (some themes, a few projects);
  paid users get more of it.
- Never lock or delete what the customer already made when access ends (refund, lapse, family change). Relock new
  creation; keep existing work readable and exportable.
- Show errors as fixed, calm sentences. Never show raw system text ("NSURLErrorDomain error -1009").
- No fake urgency, no hidden close button, no pre-selected most expensive plan without saying so.
