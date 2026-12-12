# REPLACE_WITH_APP_NAME REPLACE_WITH_VERSION: facts sheet

Built from the shipped code and the built product on REPLACE_WITH_DATE. Every claim in the
listing, captions, custom pages, review notes and linked web pages must match this file. If a
claim is not here, verify it in the code or remove it.

## Identity
- Bundle ID: com.example.app. Version REPLACE_WITH_VERSION (build REPLACE_WITH_BUILD).
- Devices: REPLACE_WITH_IPHONE_IPAD (UIDeviceFamily from `inspect_app.sh`). Orientations:
  REPLACE_WITH_ORIENTATIONS. Minimum OS: REPLACE_WITH_MIN_OS.
- Age rating: REPLACE_WITH_RATING, because REPLACE_WITH_REASON. Kids Category: REPLACE_WITH_YES_NO.

## Money
- Price to download: REPLACE_WITH_PRICE.
- In-app purchases (must match App Store Connect, the `.storekit` file, the listing and the notes):
  | Product ID | Type | Price (USD) | Unlocks exactly | Where in the app |
  |---|---|---|---|---|
  | com.example.app.REPLACE | REPLACE | REPLACE | REPLACE | REPLACE_WITH_TAP_PATH |
- Trials and intro offers: REPLACE_WITH_OFFER_AND_TERRITORIES (only claim a trial that exists in
  App Store Connect for every territory you claim it in).

## Privacy and network
- Ads: REPLACE. Accounts or sign-in: REPLACE. Analytics or tracking: REPLACE. Third-party SDKs: REPLACE.
- Network use, and exactly when: REPLACE_WITH_LIST (for example: only when the user taps
  "Rate", "Tip" or a support link).
- Permissions requested, when, and what happens if denied: REPLACE.
- App Privacy answers: REPLACE_WITH_SUMMARY (must match the privacy manifest).
- Data storage: REPLACE_WITH_WHERE (device only, iCloud, server).

## What the app does (with counts)
- REPLACE_WITH_FEATURE: REPLACE_WITH_DETAIL (REPLACE_WITH_COUNT, for example 24 levels, 10 parameters).
- Units and formats supported: REPLACE_WITH_EXACT_LIST (and which screens do not convert).
- First launch on a fresh install shows: REPLACE_WITH_DESCRIPTION. Sample data path: REPLACE.

## Not claimed (unverified or not true)
- REPLACE_WITH_ITEMS (for example: accessibility audit, iCloud sync, Game Center, device-only
  features you could not test on a simulator).
