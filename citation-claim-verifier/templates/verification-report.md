# Citation check: REPLACE_WITH_DOCUMENT_TITLE

<!--
Cover summary for co-authors, editors or a client. compile_report.py writes the detailed report
(WORK/verification_report.md); this page is the short version that goes on top of it.
Fill every number from WORK/summary.json and WORK/open_items.json. Do not round in your favour, do not drop
"cannot verify" claims, and do not call the document "verified": say what was checked and what is still open.
-->

**Checked:** REPLACE_WITH_DATE. **Documents:** REPLACE_WITH_FILE_NAMES. **Round:** 1 (full check) / 2 (delta re-check after fixes).

## Bottom line

REPLACE_WITH_ONE_OR_TWO_SENTENCES, for example: "All 46 references exist and match their identifiers except two;
one cited paper has been retracted and must be replaced. 6 of 88 citing sentences overstate their source; suggested
rewordings are below. 3 claims need a full text we could not get."

## Numbers

| | Count |
| --- | --- |
| Reference entries / distinct sources | N / N |
| Sources with mechanical errors (do not resolve, wrong details, retracted) | N |
| Sources with warnings (correction, expression of concern, year or journal mismatch) | N |
| Citing sentences (uses) | N |
| Claim-checked | N |
| Supported | N |
| Partly supported (overstated or imprecise) | N |
| Not supported or contradicted | N |
| Cannot verify without full text | N |
| Not checked (and why) | N (REPLACE_WITH_REASONS, e.g. "table rows checked by dual extraction") |

## Must fix before submission

1. REPLACE: retracted / non-existent / mismatched references, each with the replacement or the action.
2. REPLACE: claims that are not supported or are contradicted, each with the suggested wording.

## Should fix

- REPLACE: partly supported claims (scope, numbers, certainty), with suggested wording.
- REPLACE: corrections and expressions of concern to read and mention where relevant.

## Needs full text

- REPLACE: source, the claim, and what to look for in the full text.

## How this was checked

References were extracted from the documents and each source was looked up in PubMed, Crossref, Europe PMC, DataCite
or ClinicalTrials.gov; typed author, year, title, journal and identifiers were compared with the record, and
retraction, correction and expression-of-concern notices were collected from PubMed and Crossref (which includes
Retraction Watch data). For each citing sentence, an AI reviewer compared the clause with the source's abstract or
open-access full text and quoted its evidence; a second, independent reviewer re-checked every claim the first did
not find fully supported. Every database query is in the attached search log.

This is a review aid. Verdicts quote their evidence so they can be checked quickly; they are not a guarantee, and
claims marked "cannot verify" have not been checked against the paper.
