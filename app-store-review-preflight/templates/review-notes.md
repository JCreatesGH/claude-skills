# App Review notes template

Paste into App Store Connect > the version > App Review Information > Notes. Limit 4,000
characters (check with `lint_listing.py`; one draft was cut off mid-sentence at the limit).
Every tap path must be walked on a **fresh install of the release build** before you paste it.
Delete the sections that do not apply. Plain text: App Store Connect shows no formatting.

The contact name, phone and email go in the contact fields, not here, and must be real.

```text
WHAT THE APP IS
REPLACE_WITH_APP_NAME is REPLACE_WITH_ONE_SENTENCE_WHAT_IT_DOES. What makes it different:
REPLACE_WITH_THE_THING_NO_TEMPLATE_APP_IN_THIS_CATEGORY_DOES, shown on the first screen.
It is implemented in REPLACE_WITH_SOURCE_FILES (original code, not a template).
There is no login and no account.

HOW TO REVIEW (fresh install)
1. Launch. REPLACE_WITH_WHAT_THE_FIRST_LAUNCH_SHOWS (onboarding steps, permission prompts and
   when they appear).
2. To see populated screens: REPLACE_WITH_EXACT_SAMPLE_DATA_PATH. On a fresh install the
   REPLACE_WITH_TAB screen is empty and shows a "REPLACE_WITH_BUTTON_LABEL" button. Tap it.
   It adds REPLACE_WITH_WHAT_IT_ADDS, labeled Sample. Screens that need more history:
   REPLACE_WITH_SCREENS_AND_HOW_TO_FILL_THEM.
3. The core feature: REPLACE_WITH_TAP_PATH.
4. REPLACE_WITH_ORIENTATION_OR_IPAD_NOTES (for example: landscape only; on iPad it runs
   letterboxed when held upright).

IN-APP PURCHASES
- REPLACE_WITH_PRODUCT_NAME (REPLACE_WITH_TYPE, REPLACE_WITH_LENGTH): unlocks
  REPLACE_WITH_EXACTLY_WHAT. Where: REPLACE_WITH_TAP_PATH. Restore Purchases is beside Buy.
- The Terms of Use and Privacy Policy links sit under the product list and stay visible if the
  products fail to load.

PERMISSIONS
- REPLACE_WITH_PERMISSION: asked when the user taps REPLACE_WITH_BUTTON, used to
  REPLACE_WITH_PURPOSE. The app works without it: REPLACE_WITH_FALLBACK.

DATA
REPLACE_WITH_TRUE_STATEMENT (for example: all data stays on the device; no analytics, no ads,
no third-party SDKs; the art and sound are original).

KIDS CATEGORY (GUIDELINE 1.3)
- Third-party analytics: No. REPLACE_WITH_DETAIL
- Third-party advertising: No. REPLACE_WITH_DETAIL
- Data shared with third parties: No. REPLACE_WITH_DETAIL
- Other user or device data collected: No. REPLACE_WITH_DETAIL
Purchases and every external link are behind a parental gate: REPLACE_WITH_HOW_TO_PASS_IT
(for example: type the number shown in words; the task changes after each miss).

DIFFERENCE FROM OUR OTHER APPS (only if the account has similar apps)
REPLACE_WITH_ENUMERATED_USER_FACING_DIFFERENCES. REPLACE_WITH_WHAT_WAS_REMOVED_OR_RENAMED.

THIS UPDATE (only for updates)
REPLACE_WITH_WHAT_CHANGED. If the binary is unchanged and only the listing changed, say so:
"This version changes the App Store listing only (REPLACE_WITH_FIELDS). The binary is the
approved build's code."
```

## Rules that came from rejections and near misses

- Verify every tap path against the final build on a fresh install. Several drafts promised a
  sample-data button that did not exist on first launch, or described what it fills in wrongly.
- If the notes say "the description is unchanged" and you changed it, fix the notes.
- Answer the Kids 1.3 questions up front if the app is in the Kids Category; an automated
  information request paused one review.
- Name the mechanism and the source files when the app has, or could draw, a 4.3(a).
- Never invent contact details, and never put a demo password in the notes; use the demo
  account fields if a login exists.
