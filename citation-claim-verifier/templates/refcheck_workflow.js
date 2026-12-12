// Claim verification as a Claude Code Workflow script: one verifier agent per batch, then an independent
// challenger for every batch with doubtful verdicts. Batches run in parallel; each batch's challenge starts as
// soon as its own verify pass finishes.
//
// Use it only if your Claude Code has the Workflow tool. Otherwise follow the plain-subagent route in
// references/claim-verification-workflow.md: the prompts and outputs are the same.
//
// Run make_batches.py first, then start this script with the Workflow tool:
//   Workflow({ scriptPath: "/absolute/path/to/citation-claim-verifier/templates/refcheck_workflow.js",
//              args: { work: "/absolute/path/to/WORK", batches: ["batch_01", "batch_02"] } })
// (the batch names are in WORK/batches/manifest.json; pass args as a JSON object, not a string). Every agent writes
// its own verdict file under WORK/verdicts/, so an interrupted run can be resumed: `compile_report.py WORK --status`
// lists what is missing. A batch whose agent failed (no result, or an error such as a spent token budget) comes back
// with failed: true instead of stopping the whole run.

export const meta = {
  name: 'citation-claim-verification',
  description: 'Check that each cited source supports the sentence that cites it: a verifier per batch, then an independent challenger for every claim not fully supported',
  phases: [
    { title: 'Verify', detail: 'one verifier agent per batch' },
    { title: 'Challenge', detail: 'independent second reviewer for each batch with doubtful verdicts' },
  ],
}

const WORK = args.work
const BATCHES = args.batches

// Keep in sync with templates/verdict.schema.json (tests/test_workflow_mock.mjs checks this).
const SCHEMA = {
  "type": "object",
  "properties": {
    "batch": { "type": "string" },
    "pass": { "type": "string", "enum": ["verify", "challenge"] },
    "sources_checked": { "type": "integer" },
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "claim_id": { "type": "string" },
          "verdict": { "type": "string", "enum": ["supported", "partially_supported", "not_supported", "contradicted", "cannot_verify"] },
          "evidence": { "type": "string" },
          "evidence_location": { "type": "string" },
          "basis": { "type": "string", "enum": ["abstract", "full_text", "registry", "record_metadata"] },
          "problem": { "type": "string" },
          "suggested_fix": { "type": "string" }
        },
        "required": ["claim_id", "verdict", "evidence", "evidence_location", "basis"]
      }
    }
  },
  "required": ["batch", "pass", "results"]
}

phase('Verify')
const out = await pipeline(BATCHES,
  b => agent(`Read ${WORK}/prompts/verify_${b}.md and do exactly what it says. Write the verdict file it names before you return.`,
    { label: `verify:${b}`, phase: 'Verify', schema: SCHEMA }),
  (v, b) => {
    if (!v) return { batch: b, first: null, second: null, failed: 'verify' }
    const doubtful = v.results.filter(r => r.verdict !== 'supported')
    if (!doubtful.length) return { batch: b, first: v, second: null }
    return agent(`Read ${WORK}/prompts/challenge_${b}.md and do exactly what it says. The claims to re-check are: ${doubtful.map(r => r.claim_id).join(', ')}. Write the verdict file it names before you return.`,
      { label: `challenge:${b}`, phase: 'Challenge', schema: SCHEMA })
      .then(c => ({ batch: b, first: v, second: c, failed: c ? undefined : 'challenge' }),
        () => ({ batch: b, first: v, second: null, failed: 'challenge' }))
  })

// pipeline() turns an item into null when a stage throws (for example agent() once the token budget is spent).
const rows = out.map((o, i) => o ? {
  batch: o.batch,
  verified: o.first ? o.first.results.length : 0,
  doubtful: o.first ? o.first.results.filter(r => r.verdict !== 'supported').length : 0,
  challenged: o.second ? o.second.results.length : 0,
  ...(o.failed ? { failed: true } : {}),
} : { batch: BATCHES[i], verified: 0, doubtful: 0, challenged: 0, failed: true })
const failed = rows.filter(r => r.failed).map(r => r.batch)
log(`Verified ${rows.filter(r => r.verified).length} of ${BATCHES.length} batches; challenged ${rows.filter(r => r.challenged).length}` +
  (failed.length ? `; failed: ${failed.join(', ')} (rerun them, then compile_report.py WORK --status)` : ''))
return rows
