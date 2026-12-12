# app-store-review-preflight

> A read-only audit to run before every App Store submission. It checks what is actually uploaded and built, and ends in a PASS/FAIL table.

This is an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills). Claude loads it when you say you are about to submit or resubmit an iOS app, ask whether a build is safe to send to App Review, or want a listing, screenshots or review notes audited. Full instructions in [`SKILL.md`](SKILL.md).

Every check comes from a real rejection or near miss while shipping a portfolio of indie iOS apps: a "Free forever" screenshot caption (2.3.7), a camera usage string missing from the built product that the simulator hid (2.1(a)), paywall legal links that were not in the purchase flow (3.1.2), a subscription terms block, with its Terms of Use link, that never reached App Store Connect, a purchase sold in one country only (2.1(b)), template look-alikes (4.3(a)), and a Kids Category information request (1.3).

## What it gives you

- **`asc_preflight.py`**: reads one app from the App Store Connect API (GET only) and reports build, version fields, category, age rating and whether every age rating question is answered, every localization's copy and every purchase's stored display name, the Terms of Use (custom EULA or a link in the description), review contact, screenshots, custom product pages, price schedule, availability, in-app purchase and subscription state, review screenshots and territory parity, open review submissions, and whether every listing URL returns 200 (privacy and support pages must also name the app). Stdlib Python; signs the ES256 token with `cryptography` if installed, otherwise with `openssl`. Exit 2 means a setup problem, never a FAIL.
- **`lint_listing.py`**: the same copy rules offline, on your listing source: field limits (keywords in UTF-8 bytes), price words where Apple reads them as price references, the Terms of Use link subscription apps need (plus recommended terms wording in English), keyword hygiene, custom page keywords, placeholders, forbidden names, and overlap with your other apps.
- **`inspect_app.sh`**: inspects a built `.app`, `.xcarchive` or `.ipa`: usage descriptions versus the privacy-sensitive APIs your binaries import and your source calls, required-reason API symbols per binary versus the manifest that covers it (a framework's own, or the app's), ATT/IDFA symbols, debug launch arguments left in Release (with a canary mode, and a WARN for short Swift flags that optimized builds hide from `strings`), test bundles, entitlements, get-task-allow, codesign and the provisioning profile.
- **`ocr_price_words.swift`**: Apple Vision OCR over screenshots, flagging price words, visible prices and names you list, by region (caption band or in frame).
- **References**: a rejection catalog, a usage-key and required-reason map, a listing-claims audit method (facts sheet, one reviewer per claim source, a skeptic per finding), 4.3(a) differentiation guidance, the resubmission flow, and API notes.

## Quick start

```bash
S=~/.claude/skills/app-store-review-preflight/scripts

# 1. Offline: lint your listing source (format: examples/listing.example.json)
python3 "$S/lint_listing.py" listing.json --max-caption-words 6

# 2. What is stored in App Store Connect (read-only)
export ASC_KEY_ID=REPLACE_WITH_KEY_ID ASC_ISSUER_ID=REPLACE_WITH_ISSUER_ID
python3 "$S/asc_preflight.py" REPLACE_WITH_APP_ID --download-shots shots/ --dump-listing asc-listing.json

# 3. What is in the uploaded screenshots
swift "$S/ocr_price_words.swift" --dashes shots/

# 4. What is in the built product. First prove the flag scan on an optimized build
#    with the #if DEBUG gate removed (see SKILL.md step 6), then run it on the release.
"$S/inspect_app.sh" Canary/App.app --src Sources --canary
"$S/inspect_app.sh" App.ipa --src Sources
```

Then follow steps 7 to 11 in `SKILL.md` (paywall on iPad, differentiation, claims audit, review notes on a fresh install) and fill in [`templates/pass-fail-table.md`](templates/pass-fail-table.md).

## You supply the secrets

Nothing account-specific is in this folder. The App Store Connect API key (`AuthKey_<id>.p8`), its key ID and issuer ID come from your environment. Keep the `.p8` out of every repository and never paste it into a chat. All example values are placeholders (`REPLACE_WITH_...`, `com.example.app`, `example.com`).

## Files

| Path | Purpose |
| --- | --- |
| `SKILL.md` | The workflow, gotchas and operating principles. |
| `scripts/asc_preflight.py` | Read-only App Store Connect audit. |
| `scripts/lint_listing.py` | Offline listing-copy linter (shared rules). |
| `scripts/inspect_app.sh` | Built-product inspector. |
| `scripts/ocr_price_words.swift` | Screenshot OCR for price words. |
| `references/rejection-catalog.md` | Per guideline: what happened, how to detect it, the fix. |
| `references/usage-api-map.md` | API to usage key, required-reason API categories, debug-flag pattern. |
| `references/claims-audit.md` | Facts sheet, reviewer and skeptic passes, screenshot forensics checklist. |
| `references/differentiation-4-3a.md` | What overlapped, what helped, what did not, portfolio check. |
| `references/resubmission.md` | Update Review then Resubmit, and the special cases. |
| `references/asc-api-notes.md` | Auth, safety properties and API quirks. |
| `templates/` | Review notes, facts sheet, PASS/FAIL table. |
| `examples/` | A clean listing and one seeded with problems. |
| `tests/` | Offline tests for every script. |

## Requirements

macOS with the Xcode command-line tools (`plutil`, `codesign`, `nm`, `otool`, `strings`, `swift`), Python 3.9 or later, and `openssl` (the stock LibreSSL works) or the `cryptography` package. The OCR script needs macOS 13 or later. Nothing to install.

## How it was tested

```bash
python3 -m unittest discover -s tests -v   # linter (22) and preflight (34) tests, offline
bash tests/test_inspect_app.sh             # builds tiny bundles with clang and swiftc; 48 checks
bash tests/test_ocr.sh                     # renders screenshots from SVG with sips; 26 checks
```

- The preflight tests run against a fake App Store Connect that serves canned responses, and sign real ES256 tokens with a throwaway key, verified by `openssl` (OpenSSL 3 and LibreSSL), with and without `cryptography`. They also check that an unreachable API and an unreadable key exit 2 and that a non-JSON answer counts as a setup error, not as FAIL rows.
- The preflight was also run once, read-only, against a live app (25 GET requests, all rows sensible), before the age rating, custom EULA, purchase-localization, approved-version keyword and screenshot-placement checks were added. Those, and the draft-only paths (custom page keyword reads, `MISSING_METADATA` purchases, an open rejected submission), are covered by the fake API only; the endpoint paths come from Apple's API documentation.
- The inspector was run on synthetic bundles (an Objective-C app, frameworks with their own manifests, a Swift binary built with `-O` and `-Onone`) and on a real development-signed `.xcarchive`. It has not been run on an App Store-signed `.ipa` here; the `.ipa` rules are tested with an ad-hoc-signed synthetic one.
- The OCR script was run on synthetic renders, not on real uploads.
