---
name: app-store-review-preflight
description: >-
  Runs a read-only App Store Review audit on an iOS app before submission and ends in a
  PASS/FAIL table. It lints the listing copy and what is actually stored in App Store Connect
  (price words under 2.3.7, keyword limits in bytes, the Terms of Use link subscriptions need),
  OCRs the uploaded screenshots, inspects the built .app (usage descriptions that crash on a
  reviewer's iPad, privacy manifests per binary, debug launch flags, get-task-allow), and checks
  in-app purchase territories and review screenshots (2.1(b)), paywall legal links (3.1.2),
  4.3(a) differentiation, Kids 1.3, listing claims against the code, and the App Store Connect
  gates that block Add for Review (age rating questionnaire, declarations). Use when the user
  is about to submit or resubmit an iOS app or update, asks whether a build is safe to send to
  App Review, got a rejection and wants to verify the fix, or asks to audit an App Store
  listing, screenshots or review notes. It never submits or changes anything.
---

# App Store review preflight

## What this does and why

Claude knows the App Review Guidelines in general. What it does not know is how they fail in
practice: the word "free" in a screenshot caption, a camera fallback that hides a crash on the
simulator, legal links that vanish when StoreKit fails to load, a terms block that never reached
App Store Connect, a trial that only exists in one country. Every check here comes from a real
rejection or a near miss while shipping a portfolio of indie iOS apps.

The audit reads **what is actually uploaded and built**, not the plan: the copy stored in App
Store Connect, the screenshots as uploaded, the Info.plist inside the built product. Plans and
reality drifted in both directions every time. It is read-only from end to end: GET requests,
file inspection, OCR. Submitting stays a human decision.

## Inputs

- The app's numeric Apple ID (App Store Connect > App Information) and the version to audit.
- An App Store Connect API key in the environment (never print the `.p8`):
  `export ASC_KEY_ID=REPLACE_WITH_KEY_ID ASC_ISSUER_ID=REPLACE_WITH_ISSUER_ID`
  (plus `ASC_KEY_PATH` if the key is not in `~/.appstoreconnect/private_keys/`). Details:
  [references/asc-api-notes.md](references/asc-api-notes.md).
- The source tree and a built product: the exported `.ipa` (best), an `.xcarchive`, or a
  Release `.app`. For the canary check, an optimized build with the `#if DEBUG` gate around
  launch flags temporarily removed (or a Debug build with `SWIFT_OPTIMIZATION_LEVEL=-O`).
- The listing source as JSON if you keep one (format: [examples/listing.example.json](examples/listing.example.json)),
  and sibling apps' listings if the account has similar apps.
- macOS with the Xcode command-line tools, Python 3.9+, and `openssl` (or the `cryptography`
  package). No other installs.

## The workflow

Set `S=<path to this skill>/scripts`. Work through every step; record each result as a row of
[templates/pass-fail-table.md](templates/pass-fail-table.md).

1. **Identify the target.** Confirm the app ID, version string and build number. Check
   `MARKETING_VERSION` equals the App Store Connect version and the build number is higher than
   any build ever uploaded.
2. **Build the facts sheet from the code** ([templates/facts-sheet.md](templates/facts-sheet.md)):
   devices, minimum OS, age rating, ads, accounts, network use, every purchase and exactly what it
   unlocks, counts, units, what a fresh install shows. Every later claim is checked against it.
3. **Lint the listing source offline.**
   ```bash
   python3 "$S/lint_listing.py" listing.json --max-caption-words 6 --forbid "REPLACE_WITH_PRIVATE_NAME"
   ```
   Add `--typography` if your house style bans em dashes and curly quotes, and `--allow 'regex'`
   for a function word you have decided is fine ("price a job").
4. **Audit what is stored in App Store Connect.**
   ```bash
   python3 "$S/asc_preflight.py" "$APP_ID" --version 1.2.0 \
     --dump-listing asc-listing.json --download-shots shots/ --json asc-rows.json
   ```
   It runs the same lint rules on the stored copy and on every purchase's stored display name,
   then checks build, version fields, category, the age rating questionnaire, the Terms of Use
   (custom EULA or a link), review contact, screenshots, custom pages, price schedule,
   availability, every purchase's state, review screenshot and territories, open submissions
   and every URL. Exit 2 means a setup problem (key, network), not a FAIL.
5. **Screenshots.** OCR every uploaded frame, then read each one against the forensics checklist
   in [references/claims-audit.md](references/claims-audit.md#screenshot-forensics-checklist).
   ```bash
   swift "$S/ocr_price_words.swift" --dashes shots/
   ```
6. **The built product.** Prove the debug-flag scan on an optimized build with the `#if DEBUG`
   gate temporarily removed (Release configuration, or Debug with `SWIFT_OPTIMIZATION_LEVEL=-O`),
   then run it on the release product:
   ```bash
   "$S/inspect_app.sh" Canary/App.app --src Sources --canary    # must find every flag
   "$S/inspect_app.sh" App.ipa --src Sources                    # must not
   ```
   Optimized Swift compiles string literals of 15 bytes or fewer (`-resetSave`) into
   instructions, so the scan cannot see them in either run: those flags come back WARN, and you
   check their gate in source. FAIL rows: a privacy-sensitive API without its usage key in the
   BUILT Info.plist, a required-reason API not declared in the manifest that covers that binary
   (each framework's own, or the app's), a debug argument in Release, get-task-allow in an `.ipa`.
7. **Purchases, if any.** Open the paywall on an iPad simulator, scroll below the fold, then again
   with the network off: title, price and length for each product, Restore beside Buy, Terms of
   Use and Privacy links outside the product list. Confirm step 4 shows a Terms of Use link in
   the stored description (or a custom EULA), territory parity, review screenshots, and no
   trial promised where it is not offered.
8. **Differentiation (4.3(a)).** Answer in one paragraph: what does a reviewer see in the first
   minute on an iPad that a template app in this category cannot show? Check icon, subtitle,
   first screenshot and seed data. With sibling apps on the account:
   `python3 "$S/lint_listing.py" listing.json --sibling ../other/listing.json`.
   See [references/differentiation-4-3a.md](references/differentiation-4-3a.md).
9. **Claims audit.** One reviewer per claim source (description, captions, page promo, review
   notes), each checking claims against the code, then a skeptic per finding who tries to
   disprove it. Keep only survivors. Method and prompts:
   [references/claims-audit.md](references/claims-audit.md).
10. **Review notes and manual gates.** Walk every tap path in the notes on a fresh install of the
    release build ([templates/review-notes.md](templates/review-notes.md)). By hand: App Privacy
    reads Published, every declaration on App Information is answered (Health & Fitness and
    Medical apps: the regulated medical device declaration), no agreement is pending.
11. **Report.** The PASS/FAIL table with a one-line reason per row, the exact blocking items with
    replacement text, and next steps: the submit steps if everything passes, or Update Review then
    Resubmit after a rejection ([references/resubmission.md](references/resubmission.md)).

## Gotchas (each one cost a rejection or nearly did)

- **"Free" is a price reference** in name, subtitle, keywords, promotional text and What's New.
  Two apps were rejected for it. The description is the one field where price talk belongs.
  Compounds like "distraction-free" are only WARN rows: decide, then `--allow` them.
- **Captions are metadata.** A caption roughly reading "Free forever. Nothing locked." got a live
  app's update rejected under 2.3.7. "Nothing locked" and "Never capped" passed once and stayed
  latent. OCR the uploaded PNGs; on-screen strings like a "What's new" card end up in frame 1.
- **The simulator hides missing usage descriptions.** It has no camera, so the
  `isSourceTypeAvailable(.camera)` fallback ran and the reviewer's iPad crashed instead (2.1(a)).
  Check the built product's Info.plist, not the project.
- **Reviewers often use iPads.** Every rejection in this portfolio came from one. Walk onboarding,
  the core flow, the paywall and Settings links on an iPad simulator first.
- **Legal links must be inside the purchase flow** and render when StoreKit fails (3.1.2, two
  apps). Links in the App Store description do not replace them.
- **The Terms of Use link must be in the stored description,** unless a custom EULA is set in
  App Store Connect (3.1.2). Two apps were rejected because the terms block carrying it existed
  in the repo and never reached App Store Connect. Read it back from the API. Price, length and
  title belong in the paywall; the privacy URL belongs in the Privacy Policy field.
- **Territory parity.** A purchase and its trial sold only in the USA, in an app sold worldwide,
  became "purchase did not go through" (2.1(b)).
- **`AppTransaction.shared` on every launch** raises an Apple Account sign-in sheet when no receipt
  is cached. Check once per install and persist the answer.
- **Prices only render in the simulator under Xcode Run** with the scheme's StoreKit config.
  `simctl launch` hits the sandbox and raises a system sign-in sheet that outlives the app.
- **IAP review screenshots:** each product stays `MISSING_METADATA` until it has one, and a
  1320x2868 portrait one was rejected; 1290x2796 or 1242x2688 worked.
- **Vague "cannot be reviewed" at submit** came from a missing copyright or content rights
  declaration; `APP_PRICING_REQUIRED` from an empty price schedule.
- **Sample-data promises.** Several drafts' review notes described a sample-data button that a
  fresh install does not show. Walk the notes on a fresh install.
- **A 0-hit debug-string scan proves little.** The canary must find every flag in an
  optimized build first, or the grep may be broken. Even then, optimized Swift turns literals
  of 15 bytes or fewer into instruction immediates, so an ungated `-resetSave` reads 0 hits in
  Release. The inspector marks those WARN; check the gate in source.
- **Vision reads an em dash as "-".** OCR cannot catch an unspaced em dash; lint the caption
  text with `--typography` for that.
- **Do not trade an approved differentiating subtitle for generic search terms** on an app with
  4.3 history. A listing refresh that did this was caught and rolled back before submission.
- **Resubmit, do not recreate.** The rejected submission is locked to the API (409); use Update
  Review on the version and each rejected item, then Resubmit to App Review.

The full catalog with detection and fixes per guideline:
[references/rejection-catalog.md](references/rejection-catalog.md). Usage keys and
required-reason APIs: [references/usage-api-map.md](references/usage-api-map.md).

## Operating principles

- **Read-only.** The scripts issue GETs only (a test enforces it), send the API token only to
  Apple's API host, and never follow redirects with it. Never submit, click Add for Review,
  accept agreements or change App Store Connect fields as part of this skill; report and let the
  person act.
- **Never print, paste or commit the `.p8` key.** Keep it outside the repository.
- **Audit the uploaded and built artifacts,** then the source. When they disagree, the upload is
  what the reviewer sees.
- **FAIL means do not submit.** WARN needs a human decision written down. MANUAL rows say how
  they were checked.
- **Honesty over persuasion.** Remove any claim the code does not support. For 4.3(a), the goal
  is an app that is genuinely different and described accurately, never a look-alike that
  slips through; new bundle IDs, second accounts and re-skins are what the rule catches.
- **Distinct apps only, one sibling in review at a time.** Never submit near-identical apps; if
  two share a premise, ship one. Send genuinely distinct siblings one at a time so each verdict
  informs the next.

## Files

- `scripts/asc_preflight.py`: read-only App Store Connect audit (ES256 JWT via `cryptography` or
  `openssl`, stdlib otherwise). `--dump-listing`, `--download-shots`, `--json`.
- `scripts/lint_listing.py`: offline listing linter; the shared rule set the preflight imports.
- `scripts/inspect_app.sh`: built `.app`/`.xcarchive`/`.ipa` inspector.
- `scripts/ocr_price_words.swift`: Vision OCR of screenshots for price words and named terms.
- `references/`: rejection catalog, usage-API map, claims-audit method, 4.3(a) differentiation,
  resubmission flow, App Store Connect API notes.
- `templates/`: review notes, facts sheet, PASS/FAIL table.
- `examples/`: a clean listing and one seeded with problems. `tests/`: run them before trusting
  a change (see README).
