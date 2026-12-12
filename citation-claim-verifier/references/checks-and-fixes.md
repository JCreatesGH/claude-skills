# Mechanical checks: what each one means and how to fix it

`check_citations.py` gives every source a status: **error** (fix before anything else), **warn** (look at it),
**ok**, or **unchecked** (nothing was looked up: a web page with `--no-search`). The table in `mechanical_report.md`
lists each check's result and detail. This file explains them.

Exit codes: 0 no errors, 1 at least one error, 2 incomplete (a lookup failed; rerun later).

## Linkage problems (from `extract_citations.py`)

| Problem | Meaning | Fix |
| --- | --- | --- |
| `citation [7] at ... has no reference entry 7` (error) | a numbered marker points past the list | add the entry or renumber |
| `(Smith 2021) at ... has no matching entry in the reference list` (error) | no author-date entry with that surname and year | usually a wrong year or a missing entry; the mechanical check of the nearest entry often shows the real year |
| `(Smith 2020) at ... matches 2 reference entries; add a/b suffixes` (warn) | two Smith 2020 entries without suffixes | add 2020a / 2020b in the text and the list |
| `reference N is listed but never cited` (warn) | an entry no marker points to | delete it or cite it; some styles allow uncited further-reading lists |
| `reference list has two entries numbered N` (warn) | duplicate numbering in the list | renumber |
| `note marker [^n] ... has no note text` (error) | a footnote marker without its footnote | restore the note |
| `numbered citations are not in order of first appearance` (info) | first citations are not 1, 2, 3 in order | Vancouver and AMA expect first-appearance order; renumber if the journal requires it |
| `superscript N after X ... treated as an exponent; confirm it is not a citation` (info) | a superscript number after a number or a short unit (10³, m²) was read as an exponent, not a citation | nothing, if it is an exponent; if it is a citation, put the marker after a word or use [N] |
| `numbered citations found but no reference list was detected` (error) | no recognizable list heading | use a heading such as References, Bibliography, Works Cited, Literature Cited, Sources or Endnotes, or pass the file that holds the list |

## Source checks

| Check | Result | Meaning | Fix |
| --- | --- | --- | --- |
| `resolves` | fail | the PMID, DOI, PMCID or NCT number does not exist anywhere looked (for a DOI: not in Crossref, and doi.org does not know it) | treat as a possible fabrication: find the real work with `litsearch.py` and rebuild the entry with `cite_format.py`, or remove the citation |
| `resolves` | warn | the DOI is registered at doi.org but neither Crossref nor DataCite has metadata (some small agencies), or doi.org could not be reached | open `https://doi.org/<doi>` and check by hand |
| `found_by_search` | pass | a reference without identifiers was matched to a database record (title and author or year agree) | consider adding the DOI or PMID to the entry |
| `found_by_search` | fail | no record with a matching title and author or year in Crossref or Europe PMC | **possible fabricated or badly garbled reference.** The closest candidate is shown; if it is the intended work, fix the entry; if nothing is close, the reference probably does not exist |
| `found_by_search` | warn | a book, report or preprint was not found | these are often missing from the indexes; check the publisher or repository by hand |
| `found_by_search` | warn | a web source (a URL and no volume/issue/pages) was not found in Crossref or Europe PMC | normal for real web pages: open the URL and confirm it exists and still says what is cited; consider an archived copy. An entry that looks like a journal article is searched as an article, whatever its URL |
| `found_by_search` | warn (`--no-search`) | a reference without identifiers was not searched | add a DOI or PMID, or rerun without `--no-search`; it is not evidence of fabrication either way |
| `found_by_search` | info (`--no-search`) | a web source that was not searched | open the URL |
| `lookup` | warn | a database lookup failed after retries (host down, repeated 429, unreadable answer); the run exits 2 | rerun `check_citations.py` later; answers that did arrive are cached. Nothing is reported as "not found" because of a failed lookup |
| `ids_agree` | fail | the typed DOI and PMID point to different works | one of them belongs to another paper; keep the one whose title matches and rebuild the entry |
| `first_author` | fail | the typed first author is not among the record's first four authors | a classic sign of a wrong identifier or a reference mixed from two papers |
| `first_author` | warn | the typed first author is in the record but not first | author order typed wrong |
| `year` | fail | the typed year is not the issue year or the online year, and not one off | wrong year or wrong work |
| `year` | warn | one year off | usually online-first vs issue year; pick the one your style requires (AMA and Vancouver use the issue year) |
| `title` | fail / warn | title similarity below 0.75 / below 0.9 | below 0.75 usually means the wrong work; 0.75 to 0.9 is often a typo or a shortened title |
| `journal` | warn | the typed journal does not match the record's name or abbreviation | a typo, a wrong abbreviation, or the wrong work; never an error alone |
| `duplicate` | warn | one document lists the same work twice | merge the entries and renumber |
| `notice` | fail | **retracted, partially retracted or withdrawn** (PubMed, Crossref, Retraction Watch data, or a "RETRACTED:" title) | do not cite it as evidence. Replace it, or cite it only to discuss the retraction, and say so. "RetractedandRepublishedIn" means a corrected version was republished: cite that version |
| `notice` | warn | expression of concern, correction/erratum (including "CorrectedandRepublishedIn"), or update | read the notice: an erratum may change the very number you cite. An expression of concern means the findings are in doubt; say so or use another source |
| `notice` | warn ("Cited item is itself a notice") | the cited item is itself a retraction notice or erratum | usually a mix-up: cite the article it refers to (and the notice if relevant) |
| `preprint` | warn / info | a preprint; warn when a published version exists | cite the peer-reviewed version when there is one, and check the numbers did not change |
| `trial_status` | info | the registered trial is withdrawn, terminated or suspended | make sure the text does not imply results that do not exist |
| `abstract` | info | the record has no abstract | claim checks will need the full text; expect `cannot_verify` unless it is open access |
| `full_text` | info | an open-access full text exists | the agents fetch it when the abstract is not enough |

## Why some citing sentences are not claim-checked

`make_batches.py` records a reason for every citing use it skips:

- **source not resolved**: no record to read. Fix the reference first.
- **a database lookup failed**: rerun `check_citations.py`, then `make_batches.py`.
- **reference metadata does not match its identifier**: the record may be a different paper, so checking the
  sentence against it would be meaningless. Fix the reference first (or use `--include-mismatched` if you know the
  identifier is right and the typed details are wrong).
- **table row / excluded document / excluded context**: you asked for it with `--skip-tables`, `--skip-docs` or
  `--skip-context`.
- **unchanged since previous round**: delta re-check; the earlier verdict is carried forward.

A retracted source is still claim-checked. Every claim citing it is listed first under "Claims that need changes",
whatever its verdict, with "source RETRACTED" next to the verdict, and "Fix first" lists where the source is cited.

## Building entries that cannot be wrong

Do not type replacement references. Look the work up, then generate the entry:

```bash
python3 scripts/litsearch.py pubmed '"example therapy"[tiab] AND randomized controlled trial[pt]' --tag replacement
python3 scripts/cite_format.py 12345678 10.1000/example.doi --style ama
```

`cite_format.py` flags retracted works and expressions of concern next to the entry it prints, and exits 1 if any
identifier is not found (also with `--json`, where a missing identifier is `null`). Vancouver output shortens page
ranges the NLM way (1204-1222 becomes 1204-22); AMA output writes them in full.
