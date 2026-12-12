# Listing claims audit

Every sentence a reviewer or customer reads must be true of the build you are submitting:
description, subtitle, promotional text, What's New, screenshot captions, custom product page
promo text, review notes, and the support or privacy page the listing links to. Scripts cannot
check meaning, so this part is done by reading, with a second reader whose job is to prove the
first one wrong.

Why bother: run on 14 listing drafts that had already been through careful writing, one reviewer
per app found false or unverifiable claims in most of them. Examples, generalized:

- "Unlimited categories" in an app that has a fixed set of ten.
- "One toggle switches every unit to metric" when half the screens stayed imperial.
- A keypad said to accept six input formats; the custom keypad had no key to type two of them.
- Review notes promising a "Load sample data" button in Settings. On a fresh install Settings
  showed "Remove sample data" instead, and tapping it deleted the seeded data.
- Review notes promising populated report screens from the sample-data button, when the button
  only seeded a list and the reports stayed empty.
- "Logs X in four fields" when the fourth field was something else.
- A payout formula on screenshot 1 that did not reproduce its own result.
- A caption, "Every entry logged and scheduled", over a frame showing a calculator.
- "Four friends" in a caption over an iPad frame showing six.

After the fixes, everything submitted from that batch was approved.

## Step 1: build a facts sheet from the code

Use [../templates/facts-sheet.md](../templates/facts-sheet.md). Fill it from the shipped source
and the built product (`inspect_app.sh` output), never from the old listing. Include: device
families and orientations, minimum OS, age rating, ads, accounts, network use and exactly when
it happens, every in-app purchase and exactly what it unlocks, counts (levels, items, presets),
supported formats and units, and a **Not claimed** list of things you could not verify
(accessibility audit, iCloud sync, Game Center, device-only features).

## Step 2: one reviewer per claim source

Split the work so each reader holds one source in mind and checks it against the code:

| Claim source | Where to read it |
|---|---|
| Description, subtitle, promo, What's New | `asc_preflight.py --dump-listing` output (what is stored, not the draft) |
| Screenshot captions and visible UI text | `asc_preflight.py --download-shots DIR`, then `ocr_price_words.swift --text DIR` and look at every frame |
| Custom product page promo text | the dumped listing, `customPages` |
| Review notes | the dumped listing, `reviewNotes` |
| Linked pages | the support and privacy URLs |

Each reviewer lists every factual claim, then for each one: the code location that makes it
true (file and line), or the reason it is false, or "unverifiable". Counts, units, formats,
"all", "every", "unlimited", "no", "never" and "only" deserve the most suspicion.

With Claude Code this runs well as parallel subagents. A reviewer prompt that worked:

> You are auditing the App Store listing for one iOS app before submission. Facts sheet:
> <path>. Source root: <path>. Claim source: <the text>. List every factual claim in it.
> For each claim, open the code and decide TRUE (cite file:line), FALSE (say what the code
> actually does) or UNVERIFIABLE. Check review-note tap paths against a fresh install: what
> does the first launch show before any data exists? Report only FALSE and UNVERIFIABLE
> claims, each with a replacement sentence that the code supports.

## Step 3: a skeptic per finding

Give each finding to a second reader whose only job is to disprove it: find the code path, the
setting or the device where the claim is true after all. Keep only findings that survive. This
removes the confident-but-wrong findings that would otherwise cost an extra build.

> Here is a finding from a listing audit: <finding>. Try to prove it wrong. Read the code
> yourself; do not trust the finding's citations. If any reasonable reading of the claim is
> true for this build, say REFUTED and why. Otherwise say CONFIRMED.

## Step 4: fix the text, then keep the notes in sync

Fix the listing text, not the build, unless the claim is the product. If the review notes say
"the description is unchanged" or "same words", and you changed the words, change the notes too.
If an approved description already carries a claim the code does not support, fix it in the
next update, or sooner if it could mislead a buyer. Never keep a false claim because a reviewer
is unlikely to catch it.

## Screenshot forensics checklist

Read every uploaded frame, not the render folder. Each item below reached a live listing or a
draft at least once:

- [ ] Price words or a visible StoreKit price anywhere in the frame (OCR flags both).
- [ ] A system alert or notification banner over the content. A notification permission request
      at first launch stayed on screen over the next app opened on the same simulator and ended
      up in three apps' iPad screenshots. Skip permission prompts in capture mode.
- [ ] Status bar: 9:41, full signal and battery (`xcrun simctl status_bar <udid> override --time 9:41 --batteryLevel 100`),
      and no "back to other app" breadcrumb in the corner (press Home before capturing).
- [ ] The right app. A capture script that photographed whatever was frontmost on a shared
      simulator uploaded two frames from other apps. Capture on a fresh simulator with only
      this app installed, and record a manifest (file name plus hash) of what the pipeline made.
- [ ] Debug or staged state: debug overlays, debug speed, staged handles or names, a "DEMO DATA"
      banner, "Sample" badges on rows. Frames must show Release behavior.
- [ ] A stale version string on an About or menu screen ("Version 1.0" on a 1.1.1 submission).
- [ ] Dated content that is out of date (last year's rate or price table).
- [ ] Raw floats, broken arithmetic, empty states, disabled-looking controls, half-empty panels.
- [ ] iPad-only layout bugs (a button wrapping off a sheet), and iPad frames made by upscaling
      iPhone crops (they look soft next to native frames).
- [ ] Credits or text naming private people.
- [ ] Captions that claim more than the frame shows (counts especially).
- [ ] Paid or locked content without an "In-App Purchase" label.
- [ ] Alpha channel or wrong size: `sips -g pixelWidth -g pixelHeight -g hasAlpha *.png`.
      At most 10 per set.
- [ ] Icon: an original mark, not a stock SF Symbol on a gradient, and not a flat placeholder.
      A blank icon once reached an archive because the only check looked at the PNG color type.

## Portfolio mode

For several apps on one account, add one more reader who sees all the listings at once and
looks for the overlaps in [differentiation-4-3a.md](differentiation-4-3a.md). Start with
`lint_listing.py app.json --sibling other.json ...` for the mechanical part.
