// Runs templates/refcheck_workflow.js against a stub Workflow runtime (no agents are started).
//   node --test tests/test_workflow_mock.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const src = readFileSync(join(here, '..', 'templates', 'refcheck_workflow.js'), 'utf8')
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor

function stripDescriptions(x) {
  if (Array.isArray(x)) return x.map(stripDescriptions)
  if (x && typeof x === 'object') {
    const out = {}
    for (const [k, v] of Object.entries(x)) if (!['description', 'title', '$schema'].includes(k)) out[k] = stripDescriptions(v)
    return out
  }
  return x
}

async function run(args, answers) {
  const calls = []
  const logs = []
  const phases = []
  const agent = async (prompt, opts) => {
    calls.push({ prompt, ...opts })
    return answers(prompt, opts)
  }
  // Like the real runtime: a stage that throws turns that item into null and skips its remaining stages.
  const pipeline = (items, ...stages) => Promise.all(items.map(async (it, i) => {
    let v = it
    try {
      for (const st of stages) v = await st(v, it, i)
    } catch {
      return null
    }
    return v
  }))
  const body = src.replace(/^export const meta/m, 'const meta')
  const fn = new AsyncFunction('args', 'agent', 'pipeline', 'phase', 'log', body + '\n')
  const result = await fn(args, agent, pipeline, p => phases.push(p), m => logs.push(m))
  return { result, calls, logs, phases }
}

const verdict = (id, v) => ({ claim_id: id, verdict: v, evidence: 'q', evidence_location: 'abstract', basis: 'abstract' })

test('meta block is a plain object literal', () => {
  const m = src.match(/export const meta = (\{[\s\S]*?\n\})/)
  assert.ok(m, 'meta found')
  const meta = new Function('return ' + m[1])()
  assert.equal(meta.name, 'citation-claim-verification')
  assert.equal(meta.phases.length, 2)
})

test('SCHEMA matches templates/verdict.schema.json', () => {
  const m = src.match(/const SCHEMA = (\{[\s\S]*?\n\})/)
  assert.ok(m, 'SCHEMA found')
  const fromJs = JSON.parse(m[1])
  const fromFile = stripDescriptions(JSON.parse(readFileSync(join(here, '..', 'templates', 'verdict.schema.json'), 'utf8')))
  assert.deepEqual(fromJs, fromFile)
})

test('challenges only batches with doubtful verdicts and only those claims', async () => {
  const { result, calls, logs, phases } = await run({ work: '/w', batches: ['batch_01', 'batch_02'] }, (prompt, opts) => {
    if (opts.label === 'verify:batch_01') return { batch: 'batch_01', pass: 'verify', results: [verdict('U1.S1', 'supported'), verdict('U2.S1', 'partially_supported')] }
    if (opts.label === 'verify:batch_02') return { batch: 'batch_02', pass: 'verify', results: [verdict('U3.S2', 'supported')] }
    if (opts.label === 'challenge:batch_01') return { batch: 'batch_01', pass: 'challenge', results: [verdict('U2.S1', 'supported')] }
    throw new Error('unexpected agent ' + opts.label)
  })
  assert.deepEqual(phases, ['Verify'])
  assert.deepEqual(calls.map(c => c.label).sort(), ['challenge:batch_01', 'verify:batch_01', 'verify:batch_02'])
  const ch = calls.find(c => c.label === 'challenge:batch_01')
  assert.match(ch.prompt, /\/w\/prompts\/challenge_batch_01\.md/)
  assert.match(ch.prompt, /U2\.S1/)
  assert.doesNotMatch(ch.prompt, /U1\.S1/)
  assert.equal(ch.phase, 'Challenge')
  assert.ok(calls.every(c => c.schema && c.schema.required.includes('results')))
  assert.deepEqual(result, [
    { batch: 'batch_01', verified: 2, doubtful: 1, challenged: 1 },
    { batch: 'batch_02', verified: 1, doubtful: 0, challenged: 0 },
  ])
  assert.match(logs[0], /Verified 2 of 2 batches; challenged 1/)
})

test('a failed verifier (null result) does not crash the run', async () => {
  const { result } = await run({ work: '/w', batches: ['batch_01'] }, () => null)
  assert.deepEqual(result, [{ batch: 'batch_01', verified: 0, doubtful: 0, challenged: 0, failed: true }])
})

test('a stage that throws (spent budget) is reported, not a crash at the end', async () => {
  const { result, logs } = await run({ work: '/w', batches: ['batch_01', 'batch_02'] }, (prompt, opts) => {
    if (opts.label === 'verify:batch_01') throw new Error('token budget spent')
    if (opts.label === 'verify:batch_02') return { batch: 'batch_02', pass: 'verify', results: [verdict('U3.S2', 'supported')] }
    throw new Error('unexpected agent ' + opts.label)
  })
  assert.deepEqual(result, [
    { batch: 'batch_01', verified: 0, doubtful: 0, challenged: 0, failed: true },
    { batch: 'batch_02', verified: 1, doubtful: 0, challenged: 0 },
  ])
  assert.match(logs[0], /failed: batch_01/)
})

test('a challenger that throws keeps the verify result and marks the batch failed', async () => {
  const { result } = await run({ work: '/w', batches: ['batch_01'] }, (prompt, opts) => {
    if (opts.label === 'verify:batch_01') return { batch: 'batch_01', pass: 'verify', results: [verdict('U2.S1', 'not_supported')] }
    throw new Error('token budget spent')
  })
  assert.deepEqual(result, [{ batch: 'batch_01', verified: 1, doubtful: 1, challenged: 0, failed: true }])
})
