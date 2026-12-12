# Evidence rules for claim checks

These rules are what every verifier and challenger agent follows. They came out of checking several hundred citing
sentences in a real multi-document package; each special case below is there because reviewers got it wrong without it.

## Source of truth

- Judge **only from the source**: the record in the batch file (title, abstract, authors, journal, year, publication
  types, notices) and the full text when you can get it. **Never from memory of a paper**, even a famous one. Memory is
  how fabricated details get "confirmed".
- When the abstract does not settle a claim and the source has an open-access PMCID, **fetch the full text before
  deciding** (`litsearch.py fulltext PMCxxxxxxx --out FILE`). Full text, including tables, settles most cases that an
  abstract cannot.
- Do not browse the web and do not use web search. Publisher and PubMed HTML pages often refuse automated fetches, and
  browser tools can hang a background agent with no one there to answer a prompt.

## Verdicts

| Verdict | Use it when |
| --- | --- |
| `supported` | The source states it. Number, direction, population, design, setting, comparison and time frame all match. Paraphrase is fine; rounding is fine if it does not change the meaning. |
| `partially_supported` | The gist is right but a detail is wrong or overstated (see the checklist below). This was by far the most common failure in practice. |
| `not_supported` | The source does not say it: it is silent on the point or is about something else. |
| `contradicted` | The source says the opposite, or reports a result that conflicts (direction reversed, a null result cited as an effect). |
| `cannot_verify` | The claim may be in the full text, but only the abstract or record is available. Say exactly what would settle it ("Table 2 of the full text", "the Methods section on blinding"). |

## Overstatement checklist (check every one before saying `supported`)

1. **Numbers**: the value, unit, denominator and confidence interval are the source's, not recomputed or rounded into a different claim.
2. **Direction**: increase vs decrease, better vs worse, risk vs protection.
3. **Population**: adults vs children, a subgroup vs everyone, one country vs "worldwide".
4. **Design**: a randomized trial vs an observational study vs a review vs a model or simulation.
5. **Setting and time frame**: inpatient vs community, short-term vs long-term follow-up.
6. **Strength and certainty**: "may be associated with" in the source must not become "causes" or "proves". Removing the source's hedges is overstatement.
7. **Scope words**: "all", "every", "always", "never", "most", "eliminated". A source reporting a reduction does not support "eliminated".
8. **Outcome**: the outcome named in the sentence is the one the source measured, not a related one.

## Special cases

- **Example citations.** "A trial of X [ref]" or "such as [ref]" needs only that the source is such an example. Without
  this rule, reviewers over-flag these.
- **Several sources on one sentence** ([1-3]). Each source must support the part plausibly attributed to it, and the set
  must support the whole sentence. Flag a source that supports none of it.
- **Numbers the writer derived.** A number not in the source (a confidence interval computed from counts, a percentage
  from a table, a pooled figure) is `partially_supported` unless the sentence says it was derived. Suggested fix: label
  it ("calculated from the reported counts") or replace it with what the source reports.
- **Secondary citation.** A review cited for a primary study's number is `supported` only if the review states that
  number. Note "secondary citation" in the problem field when the primary study should be cited instead.
- **Retracted or corrected sources.** Judge support as usual, but if the batch file lists a retraction, the problem
  field must say "source is retracted: replace it". For a correction, check whether it changes the cited point.
- **Registry records** (ClinicalTrials.gov). Check against the registry fields: status, enrollment, dates, outcomes.
  Planned outcomes are not results. "The trial showed" needs posted results or a publication.
- **Guidelines.** Check the wording and strength of the recommendation ("recommends" vs "suggests", grade).
- **Quotations** must match the source word for word.
- **"Our previous work" and named authors.** Check the author list.

## Evidence and fixes

- `evidence`: a verbatim quotation from the source, **50 words or fewer**, that bears on the claim. Never paraphrase in
  this field. Leave it empty only when nothing in the source is relevant.
- `evidence_location`: abstract, title, full-text section name, "Table 2", or the registry field.
- `basis`: `abstract`, `full_text`, `registry` or `record_metadata`.
- `problem`: for anything other than `supported`, exactly what the sentence says that the source does not.
- `suggested_fix`: the most faithful corrected sentence that the source does support, keeping the writer's style; or
  `cite a different source: needs <what>`; or `remove the citation`.
