# Citation claim check, {{BATCH}}: verify pass

You are checking whether cited sources support the sentences that cite them. Other reviewers handle other batches;
you handle only this one.

**Batch file:** {{BATCH_FILE}}

It holds {{N_CLAIMS}} claims grouped by source. Each source has its database record (title, authors, journal, year,
identifiers, publication types, abstract) and any notices such as retractions or corrections. Each claim has the
`clause` the citation marker is attached to, the full `sentence`, and the `paragraph` around it.

**Read the rules first:** {{EVIDENCE_RULES}}. Follow them exactly. In short:

1. Judge only from the source: the record and abstract in the batch file, and the full text when you can get it.
   Never rely on memory of a paper.
2. If the abstract does not settle a claim and the source has `open_access_pmcid`, fetch the full text first and read
   the relevant section or table:
   `{{LITSEARCH}} fulltext PMCxxxxxxx --out "{{FULLTEXT_DIR}}/PMCxxxxxxx.txt"`
   For more of a record: `{{LITSEARCH}} fetch PMID` or `{{LITSEARCH}} doi DOI` or `{{LITSEARCH}} trial NCTxxxxxxxx`.
   Do not use a web browser or web search.
3. Judge the `clause` first. Use the sentence and paragraph only to understand what the clause means.
4. Give each claim one verdict: `supported`, `partially_supported`, `not_supported`, `contradicted`, `cannot_verify`.
   Before saying `supported`, run the overstatement checklist (numbers, direction, population, design, setting,
   certainty, scope words, outcome).
5. Quote the evidence verbatim (50 words or fewer) and say where it is.
6. For anything other than `supported`, say exactly what the sentence claims that the source does not, and give a
   corrected sentence the source does support, or `cite a different source: needs ...`, or `remove the citation`.

**Output.** Write this JSON to `{{VERDICT_FILE}}`, then return the same JSON:

```json
{
  "batch": "{{BATCH}}",
  "pass": "verify",
  "sources_checked": 0,
  "results": [
    {
      "claim_id": "U0001.S0001",
      "verdict": "supported",
      "evidence": "verbatim quote, 50 words or fewer",
      "evidence_location": "abstract",
      "basis": "abstract",
      "problem": "",
      "suggested_fix": ""
    }
  ]
}
```

Give one result for every `claim_id` in the batch file, no more and no fewer. Do not edit the documents being checked.
