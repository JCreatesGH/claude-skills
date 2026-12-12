# Guideline 4.3(a): making each app genuinely distinct

4.3 exists so the store is not filled with copies. The only durable answer is to ship apps that
are actually different from each other and from what is already on the store, and to describe
that difference honestly. Nothing here is about getting a look-alike app past review; the
tactics that try (below) are what the rule is designed to catch, and they make things worse.

## What the rejection letter says versus what triggered it

The letter is boilerplate: the app "shares a similar binary, metadata, and/or concept" with apps
"submitted by other developers". In practice the comparison that mattered was the developer's
**own catalog**. Several apps built from one template and submitted the same week were rejected
within the same minute. Reviewers open the seller's other apps and compare them side by side.

Apple staff describe the test as the feature set across binary, metadata and concept. A failed
resubmission came back with wording close to "your app still provides the same feature set".
Answer that sentence, not the guideline number.

## What actually overlapped

Code was not the problem: service classes in the rejected apps were 5 to 17 percent similar,
which is normal for any two StoreKit apps. What matched was what a reviewer sees:

- the same genre word in two app names;
- the same first keyword in four of five apps;
- the same three-beat subtitle shape;
- the same in-app purchase ladder in every app (a weekly pass, a named cosmetic, a pack, the
  same Family Sharing policy);
- near-verbatim review-notes openings;
- an achievement name shared by four of five apps, and colliding cosmetic names;
- the same recurring weekly leaderboard;
- spec documents generated from one template, which quietly copied the same example score into
  three apps' screenshots;
- in a utility, an icon that was a stock SF Symbol on a gradient, which read as template output.

## What helped

These are the changes in the submission that was approved after a 4.3(a), plus the ones that
kept later utility apps clear:

1. **One premise, one app.** Withdraw or shelve close siblings rather than staggering them.
   Send the remaining, genuinely distinct apps to review one at a time and learn from each
   verdict before the next. Leave a live app that has the most to lose untouched while others
   are in question.
2. **The difference is on the first screen.** The distinctive capability is visible in the first
   minute on an iPad, with seeded data showing it working, not three taps deep and not an empty
   shell. Add a unit test that the seed still produces that first screen.
3. **The metadata leads with it.** Name, subtitle, first screenshot and first line of the
   description say what the app does that others do not. Drop the generic genre word from the
   name and keywords if it is what files the app next to its siblings.
4. **An original icon** made for this app.
5. **Distinct product names.** In-app purchase display names are hard to change after
   submission (a colliding product name needed a new product ID), so name them distinctly the
   first time.
6. **Review notes that answer 4.3 directly**: what the user does that no sibling or common app
   in the category does, the source files that implement it, exact tap paths to see it, what
   was removed or renamed, and how it differs from the developer's other apps. Keep it under
   4,000 characters. Template: [../templates/review-notes.md](../templates/review-notes.md).
7. **Say the consolidation out loud** in the Resolution Center reply if siblings were withdrawn.

## What did not help

- Replacing the app inside a rejected record with a completely different app (new genre, art,
  name, purchases): rejected under 4.3(a) again.
- From public reports on the Apple Developer Forums: re-skins, renames, new screenshots, new
  art and bolted-on features did not clear 4.3 on their own, and binary-only changes (a
  stripped engine template) did not either. What reversed rejections there was a clear,
  enumerable list of user-facing differences in Resolution Center replies, followed when
  needed by an App Review Board appeal.

## Do not

- Do not move the same app to a new bundle ID, a new reverse-DNS prefix or a second developer
  account. That reads as evasion and is the fastest way to turn an app rejection into an
  account problem.
- Do not resubmit unchanged, and do not resubmit near-identical apps at all, whether in a burst
  or spaced out. Make each one distinct or shelve it.
- Do not swap an approved, differentiating subtitle or keyword set for generic category terms on
  an app that has 4.3 history. An audit once caught a listing refresh doing this and making
  sibling apps look more alike (more shared keywords, mirrored custom product pages). It was
  rolled back before submission.
- Do not quote statistics like "4.3 is N% of rejections" or "N% of appeals are denied". The ones
  in circulation come from SEO and vendor blogs with no source. Use only figures Apple publishes.
- Do not argue code originality or source-overlap percentages. Apple never sees the source.

## Portfolio check before each submission

1. Inventory every app on the account (live, in review, rejected, planned): name, subtitle,
   keywords, category, purchase table, review-notes opening, achievement and cosmetic names,
   the core thing the user does, and the template it came from.
2. Run the mechanical overlap check:
   `python3 scripts/lint_listing.py app.json --sibling a.json --sibling b.json`
   It warns on shared keywords (3 or more by default), the same first keyword, shared name
   words, identical subtitles, shared 4-word description phrases (10 percent of the shorter
   text by default; one pair at 12.6 percent was flagged as the closest siblings in a
   portfolio), identical review-note openings and shared purchase names. The thresholds are
   review aids, not Apple's numbers.
3. Decide which app owns which premise. If two apps share a premise, only one goes forward.
4. For the app going forward, write the user-facing difference as a short list and check that it
   appears in the name or subtitle, the first screenshot and the first line of the description.

## After a 4.3 rejection

1. Read the letter for what changed. A different guideline means you are out of 4.3 territory.
2. Make real product and metadata changes first. Then reply in the Resolution Center with the
   enumerated user-facing differences and what changed, and resubmit on the same submission
   ([resubmission.md](resubmission.md)).
3. If the same 4.3 comes back after real changes, an App Review Board appeal (one per rejection)
   is the next step. Stop and rethink the app before a third attempt.
4. Record the approved metadata, so later listing or SEO work cannot quietly undo it.
