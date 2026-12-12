# Claim verification with parallel agents

The mechanical checks (does the reference exist, do its details match, is it retracted) are deterministic and run in
`check_citations.py`. Whether a source *supports the sentence that cites it* needs reading, so it is done by agents:
one verifier per batch, then an independent challenger for every claim the verifier did not find fully supported.

This file covers how to run that stage, how to resume it, and how to re-check after edits.

## 1. Prepare

```bash
python3 scripts/extract_citations.py manuscript.docx supplement.md --out WORK/citations.json
python3 scripts/check_citations.py WORK/citations.json --out WORK
python3 scripts/make_batches.py WORK                       # add --skip-tables etc. as needed (below)
```

If `check_citations.py` exits 2, a database lookup failed: rerun it before batching. Otherwise claims whose source
could not be looked up at all are skipped with the reason "a database lookup failed", and sources that were only
partly looked up are checked against whatever record did arrive.

`make_batches.py` writes, per batch:

- `WORK/batches/batch_NN.json`: whole sources (record, abstract, notices, typed reference) with the claims that cite them;
- `WORK/prompts/verify_batch_NN.md` and `WORK/prompts/challenge_batch_NN.md`: complete prompts with absolute paths
  filled in, so an agent needs nothing else;
- `WORK/batches/manifest.json`: batch names and claim counts.

Batches hold whole sources (an agent reads each abstract once for all the sentences that cite it) and are packed
first-fit decreasing, 30 claims and 12 sources per batch by default. Smaller batches finish faster and fail smaller;
larger ones cost fewer agent start-ups. 20 to 40 claims per batch has worked well.

### What to leave out

- `--skip-tables`: table rows that cite a source for extracted numbers. Use it only if those numbers were checked
  another way (for example dual data extraction against the papers). In one large evidence review, skipping
  already-checked table rows roughly halved the number of claims to read.
- `--skip-docs name.md`: documents that are not being revised.
- `--skip-context REGEX`: sentences of a known kind, for example `"^Table \d+ source"`.

Uses whose reference does not resolve, or whose typed details contradict its identifier, are skipped automatically:
fix the reference first. Uses citing a retracted source are still checked (the claim may also be wrong), and the
report says to replace the source either way.

## 2. Run the agents

### Option A: Claude Code Workflow tool

If your Claude Code has the Workflow tool, `templates/refcheck_workflow.js` runs every batch in parallel and starts
each batch's challenge as soon as its verify pass finishes. Start it with absolute paths, and pass `args` as a JSON
object, not as a string:

```text
Workflow({
  scriptPath: "/absolute/path/to/citation-claim-verifier/templates/refcheck_workflow.js",
  args: { work: "/absolute/path/to/WORK", batches: ["batch_01", "batch_02", "batch_03"] }
})
```

(Batch names come from `WORK/batches/manifest.json`.) The script only challenges batches that have doubtful verdicts
and passes the challenger the list of claim ids to re-check. It returns one row per batch; a batch whose agent
returned nothing or threw (for example once a token budget is spent) comes back with `failed: true` instead of
stopping the run. Rerun those batches, then check with `compile_report.py WORK --status`.

### Option B: plain subagents

Start one subagent per batch with this brief, all in the same message so they run in parallel:

```text
Read WORK/prompts/verify_batch_01.md and do exactly what it says. Write the verdict file it names before you return.
```

When they finish, run `python3 scripts/compile_report.py WORK --status`. It lists the batches that need a challenge
(only those with doubtful verdicts). Start one subagent per such batch:

```text
Read WORK/prompts/challenge_batch_01.md and do exactly what it says. Write the verdict file it names before you return.
```

### Option C: one agent, no parallelism

The same prompts work run one after another in a single session. Slower, same result.

### Keep the challenger independent

The challenger must not be the agent that made the first call, and its prompt tells it so. It re-reads the source
(fetching the open-access full text even if the first reviewer did not) and gives its own verdict and its own
evidence. Its verdict is final. In practice the challenge pass both catches overstatements the first pass missed and
upgrades first-pass doubts that the full text settles, so it is worth its cost.

## 3. Brief agents for tools that work

Put this (or the equivalent) in every agent brief; the generated prompts already contain it.

- Use only `scripts/litsearch.py` and file reads. **No web browser and no web search.** PubMed and many publisher
  pages refuse automated fetches, browser-driven agents can hang for a long time waiting on a page, and web search
  from many parallel agents is slow, rate-limited and often blocked by publisher pages.
- `litsearch.py` throttles per host across processes, so 10 or 20 agents can call it at once without tripping NCBI's
  or Crossref's limits.
- Log every lookup to the run's log. The generated prompts call `litsearch.py` with `CITECHECK_LOG` set to
  `WORK/search_log.jsonl`. For your own ad-hoc calls (and in any brief you write by hand), run
  `export CITECHECK_LOG=WORK/search_log.jsonl` first: the default is `./search_log.jsonl` in the current directory,
  which scatters the log across folders and can leave search queries inside a project you later commit.
- Write the verdict file before returning. Each agent writes its own file, so a crashed or timed-out agent loses only
  its own batch, and `compile_report.py` still compiles everything else.
- Never edit the documents being checked.

Non-negotiables worth pasting into any brief that also asks agents to *fix* citations:

```text
- Never invent a citation. Every new or replacement reference must come from a logged lookup
  (scripts/litsearch.py, with CITECHECK_LOG=WORK/search_log.jsonl exported first), and its
  reference-list entry from scripts/cite_format.py.
- Never cite from memory. Judge support only from the record, abstract or full text in front of you.
- Log every search (litsearch.py does this). The log is part of the deliverable.
- Label derived numbers (a percentage you calculated, a pooled figure) as derived, and say from what.
- Never present simulated, example or placeholder data as results.
- Never submit, post or send anything outside this folder.
```

## 4. Compile, resume, fix

```bash
python3 scripts/compile_report.py WORK --status            # what is still missing
python3 scripts/compile_report.py WORK --title "My manuscript"
```

`--status` exits 1 while anything is pending, so it can gate a script. It compares each verdict file with its batch
file: a batch is done only when every claim id in the batch has a verify result and every doubtful claim has a
challenge result. A file with the right number of results but the wrong ids, or a challenger that skipped some
doubtful claims, shows as incomplete. A file that is not valid JSON or not an object with a `results` list shows as
malformed. The compile step validates every verdict file (malformed files, non-object results, unknown claim ids, bad
verdict values, missing or over-long evidence) and lists problems at the end of the report instead of failing.

If you rerun `make_batches.py` in the same WORK and the batches come out different, existing verdict files are moved
to `WORK/verdicts.prev/` (then `verdicts.prev2/`, and so on), because their batch names now point at other claims.

Outputs in WORK:

| File | Use |
| --- | --- |
| `verification_report.md` | the human report: summary, fix-first references (with where each is cited), claims that need changes (claims citing a retracted source first, whatever their verdict), retrieval list |
| `final_results.json` | one row per claim with first and final verdicts; the input to the next delta round |
| `open_items.json` | the to-do list: mechanical errors, claims to change, sources to retrieve |
| `summary.json` | counts for dashboards or CI |

### Fix pass

Work from `open_items.json`:

1. Mechanical errors first: replace retracted sources, correct or remove references that do not resolve, fix typed
   details that disagree with the identifier. `open_items.json` lists where each one is cited (`cited_at`), and every
   claim citing a retracted source is in `claims` with `source_retracted: true`. Build replacement entries with
   `cite_format.py`, never by hand.
2. Claims: apply the `suggested_fix` (usually narrowing a number, population, scope or certainty word) or cite a
   better source found with `litsearch.py`. If you cite a new source, its claims are new claims and get checked in
   the next round.
3. Retrieval list: get the full text (library access, the authors) and check those claims by hand, or rewrite the
   sentence so the abstract supports it.

### Delta re-check

After edits, check only what changed:

```bash
python3 scripts/extract_citations.py manuscript_v2.docx --out WORK2/citations.json
python3 scripts/check_citations.py WORK2/citations.json --out WORK2
python3 scripts/make_batches.py WORK2 --previous WORK/final_results.json
```

A claim is carried forward (not re-checked) when the same source is cited by the same clause text as last round.
Citation markers are left out of that comparison, so inserting or removing a reference (which renumbers every later
`[n]`) does not send unchanged sentences back for checking. Anything reworded, newly cited or moved to a different
source is checked again. Mechanical checks always rerun in full (they are cheap and retraction status can change:
add `--refresh` to bypass the cache).

## 5. What it costs

Each verifier reads one abstract per source and one clause per claim; full text only when needed. Rough guide from
test runs: a batch of 30 claims takes a few minutes, and the challenge pass touches 10 to 20 percent of claims. On
one long human-written review (about 180 sources, 480 checked citing sentences), the first pass found about 12 percent
partially supported (overstated) and none fabricated; after fixes and a second round, every remaining claim was
supported or listed for full-text retrieval. Treat these as one data point, not a benchmark.

## 6. Limits

- Verdicts are an AI reviewer's reading. They are good at catching overstatement and mismatched citations, and they
  quote their evidence so a person can check quickly, but the report is a review aid, not a certificate.
- Claims that need paywalled full text end as `cannot_verify` and go on the retrieval list.
- The parallel Workflow route was tested here only against a stub runtime (`tests/test_workflow_mock.mjs`); the
  prompts and file layout were exercised end to end by running the verify and challenge passes in a single session.
