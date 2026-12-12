# Pre-submission audit: REPLACE_WITH_APP_NAME REPLACE_WITH_VERSION (build REPLACE_WITH_BUILD)

Verdict: **REPLACE_WITH_READY / NOT READY**. Any FAIL row means do not submit until it is fixed.
MANUAL rows were checked by hand and say how.

| # | Area | Check | Result | Reason (one line) |
|---|---|---|---|---|
| 1 | Copy (2.3.7) | Price words in name, subtitle, keywords, promo, What's New, page promo, IAP names | PASS | `lint_listing.py` and `asc_preflight.py`: none |
| 2 | Copy | Field limits (keywords in bytes) | PASS | keywords 98/100 bytes |
| 3 | Screenshots (2.3.7) | OCR of uploaded frames | PASS | `ocr_price_words.swift`: 16 images, 0 FAIL |
| 4 | Screenshots | Forensics checklist (alerts, status bar, debug state, right app, iPad layout) | MANUAL | read all 16 frames |
| 5 | Binary (2.1(a)) | Usage descriptions in the BUILT Info.plist for every privacy-sensitive API | PASS | `inspect_app.sh --src` |
| 6 | Binary | Privacy manifest covers required-reason APIs | PASS | UserDefaults, FileTimestamp declared |
| 7 | Binary | Debug launch arguments absent from Release (canary on an optimized build found every one); flags of 15 bytes or fewer checked in source | PASS | 0 hits for 2 long flags; 2 short flags gated in `LaunchFlags.swift` |
| 8 | Binary | get-task-allow false, distribution profile, codesign verify (exported .ipa) | PASS | |
| 9 | Purchases (3.1.2) | Paywall: title, price, length; EULA and privacy links outside the product list; iPad below the fold; network off | MANUAL | screenshot evidence attached |
| 10 | Purchases (3.1.2) | Terms of Use (EULA) link in the stored description, or a custom EULA; privacy URL in App Information | PASS | standard EULA link in every locale |
| 11 | Purchases (2.1(b)) | Every IAP and subscription sold in every app territory; trial coverage | PASS | |
| 12 | Purchases | IAP review screenshots, states READY_TO_SUBMIT | PASS | |
| 13 | Differentiation (4.3(a)) | First-minute difference on iPad, original icon, metadata leads with it, sibling overlap | PASS | `--sibling`: 1 shared keyword |
| 14 | Claims | Every claim checked against the facts sheet, skeptic pass done | PASS | 3 findings, 2 survived, both fixed |
| 15 | Review notes | Tap paths walked on a fresh install; Kids 1.3 block if Kids | MANUAL | |
| 16 | App Store Connect | Build VALID and attached, version matches, copyright, content rights, release type, category, age rating questionnaire complete, price schedule, availability, review contact | PASS | `asc_preflight.py` |
| 17 | App Store Connect | App Privacy Published; web-only declarations answered (regulated medical device for Health & Fitness and Medical apps); agreements | MANUAL | |
| 18 | URLs | Privacy, support, marketing and description links return 200; privacy and support pages name the app | PASS | |
| 19 | Submissions | No rejected submission open (or: resubmit on it, do not create a new one) | PASS | |

## Blocking items
1. REPLACE_WITH_EXACT_FIX (field, file or frame; the replacement text).

## Next steps
- If everything passes: REPLACE_WITH_SUBMIT_STEPS (Add for Review on the version page, add custom
  pages and first purchases to the same draft submission, Submit for Review).
- After a rejection: Update Review on the version and each rejected item, then Resubmit to App
  Review ([../references/resubmission.md](../references/resubmission.md)).

The example values in the table show the expected level of detail; replace them.
