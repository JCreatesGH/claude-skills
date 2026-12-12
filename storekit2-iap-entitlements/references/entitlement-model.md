# The entitlement model in `EntitlementService`

StoreKit 2 on the device, no server. This is what the template does and why.

## Sources of truth

| API | What it gives | Used for |
|---|---|---|
| `Transaction.currentEntitlements` | Latest transaction per non-consumable, auto-renewable (subscribed or in grace period) and non-renewing subscription. Excludes refunded and revoked ones and consumables. Works offline from StoreKit's signed local store. | Reconciliation: the authoritative set |
| `Transaction.updates` | Transactions created outside the purchase call: other devices, Ask to Buy approvals, offer codes, App Store purchases, renewals, refunds and revocations. Replays unfinished transactions once at launch. | Immediate grant or relock |
| `Product.purchase()` result | The transaction for a purchase made in the app | Immediate grant |
| `Transaction.unfinished` | Transactions not yet finished (killed mid-purchase, consumables bought while closed) | Delivery at launch |
| `AppStore.sync()` | Forces a sync with the App Store; may show a sign-in sheet | Restore Purchases button only |

## Rules (in `EntitlementCore.swift`, tested by `EntitlementCoreTests`)

Walk (`currentEntitlements`): grant when verified, in the catalog, not revoked and not `isUpgraded`. No expiry
check: StoreKit already decides grace periods.

Update (`Transaction.updates`), following Apple's sample:

| Transaction | Effect |
|---|---|
| unverified | ignore (then reconcile) and never finish |
| `revocationDate` set | relock this `originalID` |
| expired (`expirationDate` in the past) | ignore |
| `isUpgraded` | ignore |
| otherwise | grant now, keyed by `originalID` |

Ledger (`EntitlementLedger`):

- Grants are stored per product and per `originalID`, so a family copy and an own purchase are separate sources.
  A product relocks only when no source remains.
- A grant from an update waits until a reconciliation lists it, or until it expires. A reconciliation that does
  not list it yet does not remove it (`currentEntitlements` can lag seconds behind the update).
- Every reconciliation takes a ticket. A result older than the newest applied change is dropped and re-read.
  This is what stops an old empty walk from overwriting a new purchase.
- The next known expiry schedules a reconciliation, because expiry produces no transaction.

## Lifecycle

1. `init` starts the `Transaction.updates` listener on a detached task before anything else, then reconciles and
   drains `Transaction.unfinished`. Create the service at app launch (`EntitlementService.shared`), not when the
   paywall opens: an update reaches only listeners that are already iterating.
2. Until `hasReconciled` is true (usually milliseconds), hide paid content rather than showing it locked and
   flashing. Never delete or hide what the customer made.
3. Every `didBecomeActive` reconciles again (refunds, family changes and expiry while in the background).
4. Purchase: verified entitlement transactions are granted, finished, then reconciled. Consumables are delivered
   once per transaction ID, then finished. Unverified results unlock nothing and are left unfinished.
5. Restore: `AppStore.sync()`, then reconcile. If the customer owns something afterwards, say "restored" even
   when sync failed offline.

## Family Sharing

- Only non-consumables and auto-renewable subscriptions can be shared, and turning sharing on in App Store
  Connect cannot be undone.
- Family members' transactions have `ownershipType == .familyShared` and arrive through the same APIs.
- When the purchaser stops sharing or leaves the family, the member's transaction is revoked. Keyed by
  `originalID`, this does not touch a copy the member bought themselves.

## Offline behavior

- `currentEntitlements` works offline. A customer who bought before keeps access on a plane.
- `Product.products(for:)` needs the network. The paywall shows a calm "unavailable" state with Try again; owned
  features never depend on it.
- `AppStore.sync()` fails offline; the restore outcome falls back to what the local store shows.

## Debug unlock

`StoreCatalog.debugUnlockArgument` (`-debugUnlockAll`) treats everything as entitled, for screenshots and
content QA. It is declared and read only inside `#if DEBUG`; the gate checks both the source and the Release bundle.

## Consumables with value

The template's consumables are tips that unlock nothing. If yours carry value (coins), persist the new balance
and the transaction ID in one write inside `onConsumableDelivered`, skip IDs already credited, and remember
Guideline 3.1.1: purchased credits may not expire.
