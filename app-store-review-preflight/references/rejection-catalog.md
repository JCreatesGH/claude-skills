# Rejection catalog

One entry per failure that actually happened while shipping a portfolio of indie iOS
apps (or nearly happened and was caught by an audit). Each entry: what went wrong, how
to detect it before Apple does, and the fix. Guideline numbers are the ones Apple cited
in the rejection.

Contents: [2.3.7 price words](#237-price-words-in-metadata-and-screenshots) ·
[2.1(a) crash from a missing usage string](#21a-crash-on-the-reviewers-device-missing-usage-description) ·
[2.1 unfinished or silent breakage](#21-unfinished-features-and-silent-breakage) ·
[2.1(b) purchase did not go through](#21b-purchase-did-not-go-through-territory-mismatch) ·
[3.1.2 subscriptions](#312-subscription-information-and-legal-links) ·
[3.1.1 tips and external payments](#311-tips-and-external-payment-links) ·
[2.3.2 paid content in screenshots](#232-paid-content-in-screenshots) ·
[4.3(a) spam](#43a-spam-similar-binary-metadata-or-concept) ·
[1.3 Kids Category](#13-kids-category-information-request) ·
[App Store Connect gates](#app-store-connect-gates-that-block-add-for-review-or-fail-at-submit) ·
[Upload-time privacy manifest email](#itms-91053-missing-required-reason-declaration)

---

## 2.3.7 Price words in metadata and screenshots

**What happened.** Two apps were rejected for the word "free" in name, subtitle, keywords
or promotional text. Apple treats "free" as a price reference there; its rejection text
says price information belongs in the description. Then a screenshot caption reading
roughly "Free forever. Nothing locked." got an update of a live app rejected. Captions are
metadata, and reviewers read the text inside screenshots. In another app an in-app
"What's new" card with similar wording sat on the home screen and so landed in
screenshot 1. Three other live captions ("Every tool free", "Nothing locked", "Never
capped") passed review once and stayed latent rejections until the next update.

**Detect.**
- `lint_listing.py` on the listing source; `asc_preflight.py` on what is stored in App Store
  Connect (same rules). Fields: name, subtitle, keywords, promotional text, What's New,
  custom product page promo text, in-app purchase and subscription display names and
  descriptions (the preflight reads each product's stored localizations).
- Hyphenated compounds ("distraction-free", "hands-free") and "free up" are WARN rows, not
  FAIL: they are usually function words. "Cost-free", "subscription-free" and "free-to-play"
  stay FAIL.
- `ocr_price_words.swift` on what is actually uploaded (`asc_preflight.py --download-shots`),
  not on the screenshot plan. Plans and renders drifted in both directions.
- Before capturing, grep user-facing strings, because they end up in screenshots:
  `grep -rn -i '"[^"]*\bfree\b[^"]*"' Sources/` (also: no cost, sale, discount, price, $,
  unlimited, forever, locked).

**Fix.** Move price talk to the description. A function word of the app's domain passed
review ("Price a job before you go" on a quoting app); a word about what the app
costs did not. Re-render the caption band rather than recapturing the frame.

## 2.1(a) Crash on the reviewer's device: missing usage description

**What happened.** An app crashed on the reviewer's iPad because an `NS...UsageDescription`
key was missing. The simulator hid it: simulators have no camera, so the
`isSourceTypeAvailable(.camera)` fallback ran instead of the camera path that crashes on
hardware. The key was set in one place in the project but not in the built product.

**Detect.** `inspect_app.sh <App.app|.xcarchive|.ipa> --src <source root>` cross-checks the
privacy-sensitive APIs your binaries import and your source calls against the keys in the
**built** Info.plist. Map: [usage-api-map.md](usage-api-map.md). `PhotosPicker` and
`PHPickerViewController` need no key; almost everything else does.

**Fix.** Add the key (`INFOPLIST_KEY_NS...UsageDescription` in build settings, or the
Info.plist), rebuild, and confirm with `plutil -p <App.app>/Info.plist`. Tap every button
that opens a system surface (camera, photos, share, location) on a device or at least an
iPad simulator.

## 2.1 Unfinished features and silent breakage

**What happened / near misses.**
- Calling `AppTransaction.shared` on every launch raised the Apple Account sign-in sheet
  whenever no receipt was cached. A reviewer would see a sign-in prompt at launch. Check once
  per install, persist the result, and skip it in screenshot runs.
- SwiftUI faults ship silently unless you read the log. Two seen: a `.navigationDestination`
  inside a lazy container (hoist it to the `List`), and an SF Symbol name that does not exist.
  `xcrun simctl spawn <udid> log show --last 2m --predicate 'process == "<App>" AND messageType == fault'`
- A settings switch that could never work: an iCloud mirror toggle in a build with no iCloud
  entitlement. Every capability the listing, notes or UI promise must appear in the
  entitlements of the exported build (`inspect_app.sh` lists them). A Game Center key once went
  missing because export only signs in entitlements the archive itself requests.
- Visible stubs fail 2.1: a "Watch ad" button with no ad SDK, a trial claimed in the UI with no
  offer configured, "No ads" when ads are only flagged off, placeholder or lorem text.

**Fix.** Turn stubs off with feature flags pinned by tests; read the fault log after each
launch; keep the entitlement list and the promises in sync.

## 2.1(b) Purchase did not go through: territory mismatch

**What happened.** The in-app purchase and its free trial were available in the USA only,
while the app shipped worldwide. The reviewer's purchase failed.

**Detect.** `asc_preflight.py` compares the app's territories with each in-app purchase's and
subscription's, and warns when a free trial covers fewer territories than the subscription.

**Fix.** Price, availability, introductory offers and trials must cover every territory the app
sells in. Subscription availability defaults to zero countries: create it before any price.
Create the products in App Store Connect to match the `.storekit` file before sandbox testing,
or the app shows "store unavailable".

## 3.1.2 Subscription information and legal links

**What happened.** Two apps were rejected because the paywall had no working Terms of Use
(EULA) and Privacy Policy links inside the purchase flow. Links in the App Store description do
not satisfy this. Two more were rejected because the description's terms block, with its EULA
link, existed in the repo's listing doc but never reached App Store Connect.

**What Apple asks for.** Two places, and they are checked separately:
- **The app binary (the paywall):** the subscription's title, length and price, plus working
  links to the privacy policy and the Terms of Use.
- **The metadata:** a privacy policy URL in the Privacy Policy field, and a Terms of Use (EULA)
  link in the App Description **or** a custom EULA set in App Store Connect.

Price, period, auto-renew and cancellation wording in the description is not required by
3.1.2; it is still a good idea in English listings because it answers buyers' questions.

**Detect.**
- `lint_listing.py` / `asc_preflight.py` FAIL a subscription app whose description has no
  Terms of Use link, unless a custom EULA is set (the preflight reads
  `/v1/apps/{id}/endUserLicenseAgreement`). In other languages, a description with links but
  none recognizable as the EULA gets a WARN instead. English locales also get a WARN row for
  missing recommended wording (auto-renew, 24 hours, Settings, price, period). The preflight
  reads the description back from the API, which is the only proof it arrived, and fetches
  the privacy policy URL from App Information.
- By hand: open the paywall on an **iPad** simulator, scroll below the fold, and repeat with
  the network off so StoreKit fails to load.

**Fix.** The paywall shows title, price and length for every product; Restore sits beside Buy;
the legal links sit **outside** the product-loading section so they still render when
StoreKit fails. Show a free-trial line only when `isEligibleForIntroOffer` is true. Never
hard-code a price; use StoreKit's `displayPrice`.

## 3.1.1 Tips and external payment links

**What happened.** An app had a prior 3.1.1 rejection. A tip jar must use in-app purchase
(consumables). Outside the US storefront, no buttons or links to external payment; on the US
storefront 3.1.1(a) allows them, but check the current guideline text before relying on it.

## 2.3.2 Paid content in screenshots

Frames that show paid or locked content need an "In-App Purchase" label on the frame. Keep
store pages that show a StoreKit price out of screenshots entirely (OCR flags visible prices).

## 4.3(a) Spam: similar binary, metadata or concept

**What happened.** Several apps built from one template were rejected in the same minute.
A later attempt that put a completely different app into a rejected app record was rejected
under 4.3(a) again. Full detail, including what helped and what did not:
[differentiation-4-3a.md](differentiation-4-3a.md).

**Detect.** `lint_listing.py listing.json --sibling other-app/listing.json` reports shared
keywords, shared first keyword, shared words in names, identical subtitles, shared 4-word
phrases in descriptions, identical review-note openings and shared IAP names. Then answer by
hand: what does a reviewer see in the first minute, on an iPad, that a template app cannot show?

## 1.3 Kids Category information request

**What happened.** A Kids Category app got an automated Guideline 1.3 information request that
paused review.

**Prevent.** Answer the four questions up front in the review notes, each checked against the
code (imports, packages, networking, the privacy manifest): third-party analytics, third-party
advertising, data shared with third parties, any other user or device data collected. The
template is in [../templates/review-notes.md](../templates/review-notes.md).

**If it still arrives.** Reply in the submission's Messages thread with the same answers. Do not
resubmit and do not change the build.

Kids apps also need: purchases and every external link behind a parental gate that asks an
adult-level task each time; no price or Buy button where a child can tap it; no third-party
analytics, ads or tracking.

## App Store Connect gates that block Add for Review or fail at submit

| Gate | Symptom | Check |
|---|---|---|
| Content rights declaration or copyright unset | submit fails with a vague "cannot be reviewed" | `asc_preflight.py` |
| Age rating questionnaire missing the 2025 questions | App Store Connect blocks updates (answers were due by 2026-01-31) | `asc_preflight.py` reads the age rating declaration |
| Price schedule with an empty manual price list | `APP_PRICING_REQUIRED` at submit | `asc_preflight.py` |
| App Privacy answered but not **Published** | blocks submission; no API | by hand |
| Regulated medical device declaration (App Information > App Store Regulations & Permits), required for Health & Fitness and Medical apps in the EEA, UK and US since 2026 | Add for Review is blocked; web only | by hand; `asc_preflight.py` adds a targeted MANUAL row for those categories |
| Any other declaration on App Information left unanswered | Add for Review is blocked; web only | by hand |
| In-app purchase or subscription in `MISSING_METADATA` | usually no review screenshot | `asc_preflight.py` |
| IAP review screenshot at 1320x2868 portrait | rejected; 1290x2796 or 1242x2688 worked | by hand |
| First in-app purchase or first subscription (any type) | must be submitted with an app version, from the web UI | by hand |
| Custom product page keywords before the first release | refused (409) until the app is live | `asc_preflight.py` warns |
| Custom product page keyword not in the latest approved version's keywords | it cannot be assigned | `asc_preflight.py` compares against the approved version |
| Privacy URL pointing at a page that was never deployed | rejection waiting to happen | `asc_preflight.py` fetches every URL and checks the page names the app |
| Review notes at the 4,000-character limit | one draft was cut off mid-sentence | linter length row |
| `MARKETING_VERSION` differs from the App Store Connect version | build attaches to the wrong train | `asc_preflight.py` build row |
| Pending agreement in Business | nothing can be submitted | by hand |

A privacy URL check must look at the page, not the link: pretty-URL hosting rewrites `.html`
paths, and a page can return 200 while showing the wrong content.

## ITMS-91053 missing required-reason declaration

Not a review rejection but an email after upload: the binary uses a required-reason API
(UserDefaults, file timestamps, system boot time, disk space, active keyboards) that
`PrivacyInfo.xcprivacy` does not declare. A missed `NSURLCreationDateKey` would have caused one.
`inspect_app.sh` matches imported symbols per binary: an embedded framework against its own
manifest, the app's executable and extensions against the app's manifest plus the manifests in
top-level resource bundles (where statically linked SDKs ship theirs). Each FAIL row names the
binary, so you do not declare reasons for an SDK's calls in your own manifest.
