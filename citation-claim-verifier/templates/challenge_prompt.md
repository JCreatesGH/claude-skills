# Citation claim check, {{BATCH}}: challenge pass

You are the independent second reviewer of citation checks. **You did not make the first judgements**, and you should
not assume they are right in either direction.

**Batch file:** {{BATCH_FILE}} (sources with their records and abstracts, and every claim in this batch)
**First reviewer's results:** {{VERDICT_FILE}}

Re-check **only the claims whose first verdict is not `supported`**. For each one:

1. Read the source again as if seeing it for the first time. Fetch the open-access full text whenever the source has
   `open_access_pmcid`, even if the first reviewer did not; it often settles what the abstract cannot:
   `{{LITSEARCH}} fulltext PMCxxxxxxx --out "{{FULLTEXT_DIR}}/PMCxxxxxxx.txt"`
   Do not use a web browser or web search.
2. Follow the rules in {{EVIDENCE_RULES}}, including the special cases (example citations, several sources on one
   sentence, derived numbers, registry records).
3. Give your own verdict with your own verbatim evidence (50 words or fewer) and its location. Agree with the first
   reviewer only where your own reading leads there. A `cannot_verify` that the full text settles should become a real
   verdict.
4. For anything other than `supported`, give the most faithful corrected sentence the source does support, or say what
   kind of source would be needed, or `remove the citation`.

**Output.** Write this JSON to `{{CHALLENGE_FILE}}`, then return the same JSON. Include only the claims you re-checked.

```json
{
  "batch": "{{BATCH}}",
  "pass": "challenge",
  "sources_checked": 0,
  "results": [
    {
      "claim_id": "U0001.S0001",
      "verdict": "partially_supported",
      "evidence": "verbatim quote, 50 words or fewer",
      "evidence_location": "full text, Results",
      "basis": "full_text",
      "problem": "what the sentence says that the source does not",
      "suggested_fix": "a corrected sentence the source supports"
    }
  ]
}
```

Do not edit the documents being checked.
