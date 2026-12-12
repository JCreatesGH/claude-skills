# citation-claim-verifier

> Check that every reference in a document exists, matches its identifier, is not retracted, and actually supports the sentence that cites it.

This is an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills). Claude loads it when you ask to check references, verify citations, find retracted or fabricated sources, or confirm that a source says what a sentence claims. Full instructions are in [`SKILL.md`](SKILL.md).

## What it gives you

- **Mechanical checks, no AI involved:** every PMID, DOI, PMCID and NCT number is resolved against PubMed, Crossref, Europe PMC, DataCite and ClinicalTrials.gov. Typed author, year, title and journal are compared with the record. References with no identifier are searched for (strictly, so a made-up reference is reported as not found rather than matched to something close), including entries that carry only a URL. Retractions, expressions of concern and corrections are collected from PubMed and Crossref, including Retraction Watch data. If a database is down, the run says it is incomplete (exit code 2) instead of calling the reference missing.
- **Claim checks by agents:** each citing clause is graded `supported`, `partially_supported`, `not_supported`, `contradicted` or `cannot_verify` from the source's abstract or open-access full text, with a verbatim quote as evidence and a suggested rewording. An independent second agent re-checks every claim the first did not find fully supported.
- **Reports you can act on:** a mechanical report (errors first), a verification report (what to fix, suggested wording, what needs the full text), JSON for automation, and a search log of every query for a methods section.
- **Cheap re-checks:** after edits, only new or reworded citing sentences are checked again. Renumbered citations (after you insert or remove a reference) are not re-checked.
- **Lookup and formatting helpers:** `litsearch.py` for rate-limited, logged searches, and `cite_format.py` to build AMA or Vancouver entries from the database record instead of typing them.

## Quick start

```bash
cd citation-claim-verifier
python3 scripts/extract_citations.py examples/sample_manuscript.md --out work/citations.json
python3 scripts/check_citations.py work/citations.json --out work       # writes work/mechanical_report.md
python3 scripts/make_batches.py work                                     # writes work/prompts/*.md
# run one agent per prompt: "Read work/prompts/verify_batch_01.md and do exactly what it says."
python3 scripts/compile_report.py work --status
python3 scripts/compile_report.py work --title "Sample"                  # writes work/verification_report.md
```

`work/` holds sentences from your document and the search log, so it is git-ignored (`.gitignore` in this folder). For your own lookups, `export CITECHECK_LOG=work/search_log.jsonl` first, or `litsearch.py` logs to `./search_log.jsonl` wherever you run it.

The sample manuscript contains a retracted paper, a fabricated reference, a PMID that belongs to a different paper, a reference with no identifiers, and two overstated claims. Its output is in [`examples/sample_output/`](examples/sample_output/).

## What's inside

| Path | Purpose |
| --- | --- |
| `SKILL.md` | Workflow, gotchas, operating principles, what was and was not tested. |
| `scripts/extract_citations.py` | Citations, citing sentences and reference lists from .md, .txt and .docx (numbered, author-year, footnotes, identifiers, Zotero/Mendeley fields). |
| `scripts/check_citations.py` | Resolves every source and runs the mechanical checks; writes `mechanical_report.md` and `sources.json`. |
| `scripts/make_batches.py` | Chooses which claims to check, packs them into batches, writes verifier and challenger prompts; delta re-checks. |
| `scripts/compile_report.py` | Validates agent verdict files and compiles the final report, open items and summary. |
| `scripts/litsearch.py` | Logged lookups: PubMed, Europe PMC (including open-access full text), Crossref, DataCite, ClinicalTrials.gov. |
| `scripts/cite_format.py` | AMA and Vancouver reference entries from PMIDs, DOIs or PMC IDs; flags retracted works. |
| `scripts/scholarly.py` | Shared HTTP layer: cross-process rate limiting, retries, disk cache, parsers, search log. |
| `references/evidence-rules.md` | The rules agents follow: verdict definitions, overstatement checklist, special cases. |
| `references/claim-verification-workflow.md` | Running the agents in parallel, resuming, fix pass, delta re-check, costs. |
| `references/checks-and-fixes.md` | What each mechanical check means and how to fix it. |
| `references/apis-and-rate-limits.md` | Endpoints, limits, retraction signals and the quirks that cause false alarms. |
| `templates/verify_prompt.md`, `templates/challenge_prompt.md` | Prompt templates that `make_batches.py` fills in. |
| `templates/verdict.schema.json` | JSON Schema for an agent's verdict file. |
| `templates/refcheck_workflow.js` | Claude Code Workflow script: parallel verify, then challenge. |
| `templates/verification-report.md` | Short cover summary for co-authors or editors. |
| `examples/` | Two small sample documents and the reports they produce. The sample verdicts were written by one session playing both reviewer roles. |
| `tests/` | Offline unit tests, opt-in live API tests, and a Node test for the Workflow script. |
| `.gitignore` | Keeps run folders (`work*/`), search logs and Python caches out of commits. |

## Requirements

- Python 3.9 or newer, standard library only. Nothing to install.
- Internet access to the public APIs (no accounts or keys needed). Optional: `NCBI_API_KEY` for faster PubMed access, `CITECHECK_MAILTO` to send a contact address to Crossref and NCBI (unset by default, so no personal data is sent).
- For the claim checks: an agent environment that can run subagents (for example Claude Code), or run the batch prompts one at a time.
- Node 18 or newer only if you want to run the Workflow script's test.

## Tests

```bash
python3 -m unittest discover -s tests -v                 # offline; live tests are skipped
CITECHECK_LIVE=1 python3 -m unittest tests.test_live -v  # about 15 small requests to the public APIs
node --test tests/test_workflow_mock.mjs
```

## Limits

The claim verdicts are an AI reviewer's reading with quoted evidence: a review aid, not a guarantee. Claims that need paywalled full text end as `cannot_verify` and go on a retrieval list. PDF and .pptx files are not read directly (export to .docx or text). On Windows (not tested) the rate limit applies per process only, so run fewer agents at once.

MIT licensed, like the rest of this repository.
