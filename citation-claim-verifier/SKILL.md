---
name: citation-claim-verifier
description: >-
  Checks the citations in a manuscript, report, grant, slide text or AI-written document: confirms each reference
  exists and matches its DOI/PMID, flags retractions, corrections and expressions of concern, then has agents grade
  whether each cited source actually supports the sentence citing it (supported, partially supported, not supported,
  contradicted, cannot verify), with an independent second reviewer for every doubtful claim. Use when someone asks to
  "check my references", "verify these citations", "are any of these papers retracted", "does this source really say
  that", "fact-check the citations in this AI draft", "find fabricated or hallucinated references", "audit the
  reference list before submission", or "re-check only what changed after revisions". Works on .md, .txt and .docx
  (numbered, author-year, footnote, identifier and Zotero/Mendeley citations) using free public APIs:
  PubMed, Crossref, Europe PMC, DataCite and ClinicalTrials.gov. Python 3.9+ standard library only.
---

# Citation claim verifier

## What it does and why

Two different things go wrong with citations, and they need different tools:

1. **The reference is wrong.** It does not exist (a common failure of AI-written text), its DOI points to another
   paper, the year or first author is off, or the paper has been retracted. These are mechanical facts:
   `check_citations.py` looks every source up and compares it with what was typed.
2. **The reference is real but does not say what the sentence says.** This is the more common failure in careful
   human writing: a number rounded up, "most" becoming "all", an association becoming a cause, a subgroup result
   stated for everyone. Only reading catches it, so agents compare each citing clause with the source's abstract or
   open-access full text, quote their evidence, and a second, independent agent re-checks every claim the first did
   not find fully supported.

On one long human-written review (about 180 sources, 480 checked citing sentences), the first pass found about 12
percent of claims partially supported (overstated) and **no** fabricated references. One run is not a benchmark, but
expect overstatement to be the main finding in human-written work, and fabrication in unreviewed AI output.

## Inputs and prerequisites

- One or more documents: `.md`, `.txt` or `.docx`. For PDF or slides, export to .docx or text first (`.pptx` is not
  read directly). The reference list must be in the same file or passed as another file.
- Python 3.9 or newer. No packages to install. Network access to the public APIs listed above.
- Optional environment variables (none are required, and nothing personal is sent by default):
  - `CITECHECK_MAILTO`: a contact address for Crossref's polite pool and NCBI. **Unset by default**; set it only if
    you want your address sent.
  - `NCBI_API_KEY`: raises the PubMed limit from about 3 to 10 requests per second.
  - `CITECHECK_HOME` (cache and rate-limit locks, default `~/.cache/citation-claim-verifier`),
    `CITECHECK_CACHE_DAYS` (default 7), `CITECHECK_NO_CACHE=1`, `CITECHECK_LOG` (search log path for `litsearch.py`).
- For the claim stage: the ability to run subagents (Claude Code subagents or the Workflow tool), or patience to run
  the batch prompts one at a time.

## Workflow

Paths below are relative to this skill's folder; `WORK` is any empty directory for the run.

1. **Extract** every citation, the sentence and clause that make it, and the reference list:
   ```bash
   python3 scripts/extract_citations.py paper.docx --out WORK/citations.json
   ```
   Read the linkage problems it prints (markers with no entry, author-year citations that match nothing, uncited
   entries). Add `--paren-numbers` only if the document cites as `(1, 2)`.
2. **Check the references mechanically:**
   ```bash
   python3 scripts/check_citations.py WORK/citations.json --out WORK
   ```
   Writes `WORK/mechanical_report.md` (errors first) and `WORK/sources.json`, and logs every lookup to
   `WORK/search_log.jsonl`. Exit 0: no errors. Exit 1: at least one source has an error (a non-existent
   identifier, a possible fabricated reference, a DOI and PMID that disagree, typed details that contradict the
   record, or a retraction). Exit 2: the run is incomplete because a database lookup failed; the reports are still
   written, affected sources carry a `lookup` warning, and you should rerun later (answers that arrived are cached).
   What each check means and how to fix it: [`references/checks-and-fixes.md`](references/checks-and-fixes.md).
3. **Batch the claims** (whole sources per batch, prompts written for you):
   ```bash
   python3 scripts/make_batches.py WORK                 # options: --skip-tables --skip-docs --skip-context --max-uses
   ```
4. **Run the claim checks**, one verifier agent per batch in parallel, then an independent challenger for each batch
   with doubtful verdicts. Each agent gets one line: `Read WORK/prompts/verify_batch_01.md and do exactly what it
   says.` With the Workflow tool, run the bundled script instead:
   `Workflow({ scriptPath: "<this skill>/templates/refcheck_workflow.js", args: { work: "/abs/WORK", batches: ["batch_01", "batch_02"] } })`
   (batch names are in `WORK/batches/manifest.json`). Full procedure, resume and cost notes:
   [`references/claim-verification-workflow.md`](references/claim-verification-workflow.md). Agents follow
   [`references/evidence-rules.md`](references/evidence-rules.md).
5. **Compile:**
   ```bash
   python3 scripts/compile_report.py WORK --status      # what is still pending
   python3 scripts/compile_report.py WORK --title "Paper title"
   ```
   `--status` checks every verdict file against its batch (all claim ids answered, every doubtful claim challenged).
   The compile writes `WORK/verification_report.md`, `final_results.json`, `open_items.json` and `summary.json`, and
   exits 1 while anything is open. For a short cover note to co-authors, fill in `templates/verification-report.md`.
6. **Fix, then re-check only what changed:** replace sources with entries generated by `scripts/cite_format.py`
   (never typed by hand), apply the suggested rewordings, then rerun steps 1 to 3 in a new `WORK2` with
   `make_batches.py WORK2 --previous WORK/final_results.json`. Unchanged claims keep their verdict, even when an
   inserted or removed reference renumbered their markers.

Ad-hoc lookups for people and agents: `scripts/litsearch.py` (`fetch PMID`, `doi DOI`, `trial NCT...`,
`fulltext PMCID`, `pubmed "query"`, `epmc`, `crossref`, `ctgov`, `related`, `citedby`, `log`). Run
`export CITECHECK_LOG=WORK/search_log.jsonl` first: without it, lookups are logged to `./search_log.jsonl` in the
current directory. The agent prompts already set it. Endpoints, limits and retraction signals:
[`references/apis-and-rate-limits.md`](references/apis-and-rate-limits.md).

See `examples/` for two small documents (a retracted paper, a fabricated reference, a mismatched PMID, an
overstated claim, a wrong year) and `examples/sample_output/` for the reports they produce.

## Gotchas

- **Judge from the record, never from memory.** An agent that "knows" a famous paper will wave through a sentence
  the paper does not support. The prompts forbid memory and require a verbatim quote of 50 words or fewer; the
  compile step flags evidence that is missing or too long to be a quote.
- **The second reviewer must be independent.** Asking the same agent "are you sure?" mostly gets agreement. The
  challenger is a fresh agent, told it did not make the first calls, that re-reads the source and fetches the open
  full text. Its verdict is final.
- **Crossref search always returns a hit.** It ranks; it never says "no match". A made-up reference still gets a
  confident-looking top result. A search hit is accepted only when the title is near-identical and the author or
  year agrees; otherwise the reference is reported as not found, with the closest candidate shown.
- **A Crossref 404 is not proof of fabrication.** arXiv, Zenodo and many datasets use DataCite DOIs. The check
  falls through to the doi.org handle API and DataCite before calling a DOI non-existent.
- **Retractions hide in several places.** PubMed CommentsCorrections, the "Retracted Publication" type, Crossref
  `updated-by` (including Retraction Watch data) and a "RETRACTED:" title prefix. All are collected and merged; the
  title prefix is stripped before comparing titles, or every retracted paper would also fail the title check.
- **Online-first vs issue year.** A December online paper in a January issue has two honest years. Either passes;
  one year off is a warning, not an error. The PubMed record-creation date is never treated as a publication date.
- **The DOI is often only in PubMed's ArticleIdList,** and typed DOIs carry junk (`https://doi.org/`, trailing
  periods, upper case). Both are handled; without that, real references show as mismatches.
- **A failed lookup is not a missing record.** If PubMed or ClinicalTrials.gov is down or keeps answering 429, a
  naive checker reports "NOT FOUND" and the reference looks fabricated. Failed lookups become `lookup` warnings, the
  run exits 2, and nothing is called missing until a lookup actually answered.
- **A URL does not make a reference a web page.** Made-up journal articles in AI drafts often carry a plausible
  publisher link. An entry with volume/issue/pages ("2019;393(10180):1321" or "68(4), 712") is searched as an
  article, and web entries are searched too, so a hallucinated paper with a URL still fails.
- **Match words, not substrings.** "press" inside "blood pressure" once filed a Lancet article as a book, which
  turned "possible fabrication" into a soft warning. Kind detection uses word boundaries and a journal-citation signal.
- **A wrong identifier on one entry must not contaminate another.** Entries are merged before lookup only when their
  identifiers are identical, and after lookup only when neither has a metadata failure.
- **Example citations need only be examples.** "Tools such as X [4]" is supported if [4] is an X; it does not need
  to prove X is the best. Several sources on one sentence may each support part of it. See the special cases in the
  evidence rules before marking these down.
- **Derived numbers must be labelled.** A percentage the author calculated from a paper's counts is not "reported"
  by the paper. The rules treat an unlabelled derived number as partially supported, with the fix being to say
  "calculated from".
- **Re-check deltas, not everything.** A second full pass costs as much as the first and re-litigates settled
  claims. `--previous` carries forward any claim whose source and clause text are unchanged. Citation markers are
  ignored in that comparison: inserting one reference at [1] in the sample renumbers every later marker, and
  comparing raw clauses would send 7 unchanged sentences back for checking instead of only the new one.
- **Skip table rows that were already checked another way.** Data tables cite the same source on every row; if the
  numbers were dual-extracted, `--skip-tables` roughly halves the work.
- **Agents must not browse.** PubMed and publisher pages refuse automated fetches, browser-driven agents can hang for
  a long time, and web search from many parallel agents is slow, rate-limited and often blocked by publisher pages.
  The prompts restrict agents to `litsearch.py` and file reads.
- **Many agents, one rate limit.** Spacing per host is enforced across processes with a file lock, so 20 agents
  calling `litsearch.py` together stay under NCBI's limit instead of each getting HTTP 429. Crossref's public pool
  also allows one request in flight at a time, so its lock is held for the whole request.
- **Each agent writes its own verdict file.** A crashed or timed-out agent loses one batch, not the run;
  `compile_report.py --status` tells you which to rerun. It compares claim ids, not counts, so an agent that
  answered the wrong ids or skipped doubtful claims is not marked done; and if `make_batches.py` is rerun with a
  different batch layout, old verdicts are moved to `verdicts.prev/` instead of being read as current.
- **Every new reference must come from a logged lookup.** When fixing, find replacements with `litsearch.py` (logged)
  and build entries with `cite_format.py`, which also flags retracted works. A hand-typed replacement is how new
  errors get in.

## Operating principles

- A claim that cites a retracted source is an open item even when the sentence matches the paper; the report lists
  it first, with where it is cited.
- The report is a review aid, not a certificate. Verdicts quote their evidence so a person can confirm them quickly;
  say what was checked and what was not (skipped, not checked, cannot verify) and never call a document "verified".
- Report counts honestly: first-pass and final verdicts side by side, skipped claims with reasons, and every
  `cannot_verify` on the retrieval list.
- Never invent or "fix up" a citation from memory. Never present example or simulated data as results.
- Do not edit the user's documents during checking; produce the report and suggested wording, and let the user (or
  a separate, explicit fix pass) change the text.
- Read-only, public APIs only, with a generic User-Agent and no personal data unless the user sets `CITECHECK_MAILTO`.
  Nothing is submitted, posted or sent anywhere.

## What was and was not tested

Tested here on Python 3.9: an offline unit suite (`tests/test_offline.py`, 35 tests on synthetic fixtures, including
a generated .docx with direct and style-based superscripts, a footnote, a Zotero field and a table, a simulated
ClinicalTrials.gov and PubMed outage, malformed verdict files and a renumbered delta round); live smoke tests
(`CITECHECK_LIVE=1`, `tests/test_live.py`) against a retracted paper (PMID 9500320), a fabricated DOI, a DataCite DOI
and a trial record; the full pipeline on `examples/`, including a delta round after inserting a reference at [1] (1
claim to verify, 10 carried forward); and the Workflow script against a stub runtime
(`node --test tests/test_workflow_mock.mjs`, including a stage that throws). The sample verdicts were written by a
single session playing both reviewer roles, to exercise the pipeline.

Not tested here: a real parallel Workflow or subagent run; a real service outage (only simulated); EndNote field
codes and `fldSimple` citation fields in .docx (Zotero/Mendeley CSL fields are handled; others fall back to their
visible text); Windows (no `fcntl`, so the rate limit and Crossref's one-request-at-a-time rule are per process
there). PDF and .pptx are not read directly.
