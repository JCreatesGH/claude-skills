# App Store Connect checklist for in-app purchases

In order. Each item says what goes wrong if you skip it. Field limits were checked against App Store Connect
help in December 2026; re-check anything that looks different on screen.

## Before any product exists

- [ ] **Paid Apps Agreement active**, with tax forms and banking complete (Business section). Without it, products
      do not load in sandbox or production and `Product.products(for:)` returns nothing.
- [ ] **Small Business Program** enrolled if eligible (15% commission). Enrollment applies going forward, so do it
      before the first sale.
- [ ] **Privacy Policy URL** filled in on the app (App Information). It is a separate, required field, and the
      same page must be live: reviewers open it.

## Products

- [ ] Product IDs are final. A product ID can never be reused once created, even after deletion. Allowed: letters,
      numbers, hyphens, periods, underscores, up to 100 characters.
- [ ] Reference name (internal) up to 64 characters.
- [ ] Display name 2 to 30 characters, description up to 45, per localization. Once the item is approved, changes to these
      go through review again, so get them right first. `check_storekit_config.py lint` warns on lengths.
- [ ] Price set; availability set (check countries for every new subscription before submitting).
- [ ] **Family Sharing** decided per product. Only non-consumables and auto-renewable subscriptions; once on, it
      cannot be turned off.
- [ ] **Review screenshot** uploaded for each item (review only, not shown on the store). Observed: a 1242 x 2688
      image was accepted where a 1320 x 2868 one was refused.
- [ ] **Review notes** on the item: exact path to the purchase screen.

## Subscriptions

- [ ] Subscription group created, with a **group localization** (display name). Without it, Add for Review is not
      available for the subscriptions in it.
- [ ] Levels ordered inside the group (highest value first); upgrades, downgrades and crossgrades follow this order.
- [ ] Each subscription: duration (at least 7 days for auto-renewable, Guideline 3.1.2(a)), price, localizations,
      review screenshot, availability.
- [ ] Introductory offer (free trial, pay as you go or pay up front) if any. The paywall must show the offer's
      length, its price, and the price after it, in the same block (`SubscriptionCopy.renewalTerms` with
      `IntroTerms`; `PaywallView` maps all three payment modes).
- [ ] Billing grace period considered (Subscriptions > settings). `currentEntitlements` keeps access during it.

## App metadata for subscriptions (Guideline 3.1.2)

- [ ] App description contains price and period for each plan, the auto-renewal statement, a Terms of Use (EULA)
      link and a privacy policy link. `validate_store_copy.py --subscription` checks this.
- [ ] If you use your own Terms of Use instead of Apple's standard EULA, add it as a custom EULA in App
      Information and link the same page everywhere.

## Submission

- [ ] The **first item of each type** (consumable, non-consumable, auto-renewable, non-renewing) goes in the same
      submission as a new app version. A new subscription goes with its group.
- [ ] App review notes say where the store is, that Restore and the legal links are on the same screen, and
      whether sign-in is needed. Leave "Sign-in required" unchecked if the app has no accounts.
- [ ] If an item cannot be reached in the build (for example, gated by country or by content), say why in the
      review notes (Guideline 2.1(b)).
- [ ] Release build checked: after exporting for App Store Connect, unzip App.ipa and pass
      `storekit_gate.py ... --app Payload/App.app` (an archive's own `.app` is development-signed and always
      carries `get-task-allow`).

## After approval

- [ ] Offer codes (subscriptions, and since iOS 16.3 also consumables, non-consumables and non-renewing): created
      under the item's Offer Codes section. Create sandbox codes to test redemption first. IAP promo codes can
      no longer be created (since 2026-03-26; existing ones work until they expire); offer codes replace them.
- [ ] Watch for refunds and revocations reaching `Transaction.updates` in production (the app relocks, never
      deletes data).
- [ ] Price changes for subscriptions follow Apple's consent rules; check them before raising a price.

## Example review notes

```
Example Plus is an auto-renewable subscription (monthly and yearly, one group) and Pro Unlock is a one-time
non-consumable. Both are on Settings > Upgrade (the star button on the home screen). Restore Purchases and the
Terms of Use and Privacy Policy links are on the same screen and stay visible if products fail to load.
Everything else is free and needs no account. Tips (Settings > Tip Jar) are consumables and unlock nothing.
```
