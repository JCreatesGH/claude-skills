# App Store Connect API notes (read-only use)

What `asc_preflight.py` relies on, and the quirks that cost time.

## Key and token

- Create a key in App Store Connect > Users and Access > Integrations. A **team key** comes with
  an issuer ID; an **individual key** has none. The audit only reads, so use a key with the least
  access that can still see the app, its pricing and its purchases.
- The script reads `ASC_KEY_ID`, `ASC_ISSUER_ID` (unset for an individual key) and optionally
  `ASC_KEY_PATH`. Without `ASC_KEY_PATH` it looks for `AuthKey_<KEY_ID>.p8` in
  `./private_keys`, `~/private_keys`, `~/.private_keys` and `~/.appstoreconnect/private_keys`.
  Keep the `.p8` out of every repository; never print it or paste it into a chat.
- The token is a JWT signed with ES256: header `{"alg":"ES256","kid":KEY_ID,"typ":"JWT"}`,
  payload `{"iss":ISSUER,"iat":now,"exp":now+1140,"aud":"appstoreconnect-v1"}` (individual keys
  use `"sub":"user"` instead of `iss`). Apple rejects tokens that live longer than 20 minutes.
- Python's standard library cannot sign ES256. The script uses `cryptography` when it is
  importable and otherwise runs `openssl dgst -sha256 -sign <key>`, then converts the DER
  signature to the 64-byte `r||s` form JWS requires. Both paths are tested, including stock
  macOS LibreSSL. Set `OPENSSL=/path/to/openssl` to choose a binary.

## Safety properties of the script

- Every request is a GET; a test fails if the source contains any other method.
- The token is only sent to `api.appstoreconnect.apple.com`, and API redirects are not followed
  (urllib would otherwise copy the Authorization header to the redirect target).
- Listing URLs and screenshot downloads are fetched with no credentials.
- Setup problems exit 2, never 1 (which means "the listing has FAIL rows"): no key, a `.p8`
  that cannot be read, the API unreachable after retries, or a 200 that is not JSON (a captive
  portal or proxy).

## Quirks

- **Localizations through the parent.** Read version localizations as
  `/v1/appStoreVersions/{id}/appStoreVersionLocalizations`; the filtered top-level collection
  returned 403.
- **Categories are relationships** on `appInfos`, not attributes. Read them with
  `?include=primaryCategory`. One subcategory once did not stick despite a 200 on write; only a
  read-back proves it.
- **Two appInfos.** While an update is in progress an app has a live appInfo and an editable one.
  The script audits the editable one (name, subtitle, privacy URL, age rating).
- **Age rating questionnaire**: `/v1/appInfos/{id}/ageRatingDeclaration`. An attribute that is
  present and `null` was never answered. Apple added questions in 2025 (advertising, age
  assurance, messaging and chat, parental controls, user-generated content, health or wellness
  topics, guns or other weapons) and blocks updates until they are answered (due 2026-01-31).
  Some attributes may stay null: `kidsAgeBand`, the override fields and
  `developerAgeRatingInfoUrl`. Newer questions the script does not know get a WARN, not a FAIL.
- **Custom EULA**: `/v1/apps/{id}/endUserLicenseAgreement` returns data when a custom EULA is
  set. For 3.1.2 that replaces the Terms of Use link in the description.
- **Version state names.** Newer responses carry `appVersionState`, older ones `appStoreState`.
  The script reads either.
- **Screenshots** come from
  `/v1/appStoreVersionLocalizations/{id}/appScreenshotSets?include=appScreenshots`. Each
  screenshot's `imageAsset.templateUrl` has `{w}`, `{h}` and `{f}` placeholders; fill them with
  the asset's width, height and `png` to download the full-size upload. Every frame must read
  `assetDeliveryState.state == COMPLETE`; Apple can take minutes per image after upload.
- **`appScreenshotSets` is deprecated** in favor of App Asset Library placements
  (`GET /v1/appStoreVersionLocalizations/{id}/placements?filter[placementType]=APP_SCREENSHOT`).
  It still answered in a live run. When it returns an error or no frames, the script asks for
  placements before failing: if there are any, the row is a WARN (FAIL if a placement is in
  state `FAILED`) that says to verify in App Store Connect, because the script cannot size-check
  or download placements. That fallback is tested against the fake API only.
- **Custom product page keywords**: `/v1/appCustomProductPageLocalizations/{id}/searchKeywords`.
  Apple offers them from the latest approved version's keyword field, so the script compares
  against that version's keywords (not the draft's), and Apple refuses them before the first
  release.
- **Purchase display names**: `/v2/inAppPurchases/{id}/inAppPurchaseLocalizations` and
  `/v1/subscriptions/{id}/subscriptionLocalizations`. They show on the product page, so the
  script lints each stored name and description with the listing rules.
- **Pagination**: follow `links.next` (a full URL). Territory lists exceed one page at small limits.
- **Availability**: `/v1/apps/{id}/appAvailabilityV2`, then
  `/v2/appAvailabilities/{id}/territoryAvailabilities?include=territory`. In-app purchases:
  `/v2/inAppPurchases/{id}/inAppPurchaseAvailability` then `.../availableTerritories`.
  Subscriptions: `/v1/subscriptions/{id}/subscriptionAvailability` then `.../availableTerritories`.
- **Price schedule**: `/v1/appPriceSchedules/{appId}/manualPrices` must not be empty.
- **Review submissions**: `/v1/reviewSubmissions?filter[app]={appId}` (the filter is required).
- **Rate limit**: the API reports the hourly limit and what is left in the `X-Rate-Limit`
  response header; trust that over any number quoted online. In practice, four parallel web-UI
  sessions plus scripts exhausted it, so keep at most two going. A preflight of one app costs
  roughly 25 to 70 GETs, depending on the number of purchases and custom pages. The script
  retries 429, 500, 502, 503 and 504 twice with backoff (honoring a numeric `Retry-After`, up
  to 60 seconds), and retries connection errors twice before giving up with exit 2.
- **URL-encode** query strings (`filter%5Bapp%5D=...`); the script does it for you.

## What the API cannot tell you

App Privacy published state, web-only declarations on App Information, pending agreements, and
whether the build actually behaves. The preflight lists these as MANUAL rows.
