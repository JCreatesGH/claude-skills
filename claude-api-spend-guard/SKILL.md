---
name: claude-api-spend-guard
description: >-
  Puts a hard monthly spending cap in front of an app's Claude API calls. A zero-dependency
  TypeScript gateway reserves each request's worst-case cost before dispatch, books the real usage
  after, and refuses work whenever the cost or the outcome is uncertain. It ships integer micro-USD
  pricing, memory and SQLite ledgers plus a documented Postgres variant, month rollover rules, an
  Admin API reconcile script, and property tests. Use when someone says "cap my Claude API spend",
  "my Anthropic bill can't exceed $X a month", "budget guard for LLM calls", "stop the app before
  it overspends", "reserve tokens before calling Claude", or "reconcile our ledger with the
  Anthropic cost report", or before letting an unattended job, cron or public feature call the API.
---

# Claude API spend guard

## What this does and why

An app that calls the Claude API can spend money in ways a simple "check the total, then call" misses: two requests read the same remaining budget at once, a timeout bills a call you thought failed, the SDK retries a call you already paid for, a refusal can be billed with no answer, a cache write costs more than plain input, the month rolls over with calls still in flight. This skill gives the app a single gateway that holds the cap through all of that:

1. **Reserve.** Price the request's worst case (counted input x 1.15 + the full `max_tokens`, at cache-write rates when caching is asked for) and book it as a hold inside one ledger transaction, only if `spent + held + worst <= the line for this priority`.
2. **Dispatch** with SDK retries off and a hard deadline.
3. **Settle by outcome.** Commit actual usage, release only when the API definitely did not bill, and keep the hold when nobody knows.
4. **Fail closed.** An overcharge, an unpriceable model, a ledger inconsistency or a reconcile mismatch stops all spending until an operator clears it after a healthy reconcile.

The code is generalized from a budget guard written while shipping a portfolio of indie apps. It is plain TypeScript that Node runs directly. It has no dependencies and does not import the Anthropic SDK.

## Inputs

- Node 22.18 or newer. Type stripping is on by default there; older 22.x releases need `--experimental-strip-types`. `node:sqlite` prints an ExperimentalWarning, which `--disable-warning=ExperimentalWarning` hides. Tested on Node v22.22.3.
- The models you call, with prices you have checked yourself. `src/example-prices.ts` was checked on 2026-12-12 and is an example only.
- Your limits: hard, stop, emergency and soft lines in micro-USD.
- An API key created in the app's own Console workspace (`ANTHROPIC_API_KEY`). The adapter template leaves credential lookup to the SDK; if it finds none, calls return `count_failed` and nothing is reserved.
- For production: a ledger (SQLite on one host, Postgres across hosts). For reconcile: an Admin API key and the workspace id.

## The workflow

### 1. Run the tests and the demo

```bash
cd claude-api-spend-guard
node --disable-warning=ExperimentalWarning --test          # 129 tests, about 4 s
node --disable-warning=ExperimentalWarning examples/quickstart.ts
```

### 2. Copy the module into the app

Copy `src/` (for example to `src/spend-guard/`) and `scripts/`, plus the tests you want to keep. Then copy `templates/anthropic-provider.ts` to the one place that is allowed to import `@anthropic-ai/sdk`.

### 3. Write your own price registry

```ts
import { createPriceRegistry } from './spend-guard/price-registry.ts';
export const PRICES = createPriceRegistry({
  'claude-opus-5-5': { inputMicroPerMTok: 4_000_000, outputMicroPerMTok: 20_000_000, cacheWrite5mMultiplier: 1.25,
    cacheWrite1hMultiplier: 2, cacheReadMultiplier: 0.05, batchDiscount: 0.5, verifiedAt: 'YYYY-MM-DD',
    source: 'https://platform.claude.com/docs/en/about-claude/pricing' },
});
```

Copy every number from the pricing page on the day you set `verifiedAt`. List only the models you call: an unknown model is refused, and that is the safe failure. See `references/pricing.md`.

### 4. Build the guard and the gateway

```ts
const guard = new SpendGuard({
  ledger: new SqliteLedger('./data/spend.db'),
  prices: PRICES,
  // Example: $50 hard, $45 stop, $40 emergency, $30 soft.
  limits: { hardMicro: 50_000_000, stopMicro: 45_000_000, emergencyMicro: 40_000_000, softMicro: 30_000_000 },
});
const claude = new SpendGateway({
  guard, client: createAnthropicProvider(), timeoutMs: 120_000, onAlert: notifyOps,
  workspaceDefaultInferenceGeo: 'global',   // 'us' if the workspace's default inference geo is US-only
});
```

### 5. Send every call through the gateway

```ts
const r = await claude.call({ jobId: `digest:${user.id}:${day}`, priority: 1, body: { model, max_tokens: 1500, messages } });
if (!r.ok) return showFallback(r.reason);   // never retry 'uncertain'; retry released outcomes with a NEW jobId
```

`priority` decides how far into the budget a call may go: 0-1 stop at the soft line, 2 at the emergency line, 3 at the stop line.

### 6. Enforce the single SDK importer

```bash
node scripts/check-sdk-imports.ts --root . --allow src/provider/anthropic.ts
```

Leave out `--dir` so the whole repository is scanned (`node_modules`, `dist`, `build` and `coverage` are skipped); add `--dir` only to narrow a monorepo to one package. Add it to CI, or copy `test/sdk-import-guard.test.ts`. A second file with a client is a way around the cap.

### 7. Schedule the sweep and the reconcile

Call `guard.sweepStale()` every few minutes. Run the reconcile every few hours:

```bash
ANTHROPIC_ADMIN_KEY=... node --disable-warning=ExperimentalWarning scripts/reconcile-costs.ts \
  --sqlite ./data/spend.db --workspace REPLACE_WITH_WORKSPACE_ID --dry-run   # then drop --dry-run
```

The script retries a 429, a 5xx or a network error 3 times before it records `unavailable`. With `--sqlite` and no `ANTHROPIC_ADMIN_KEY` it exits 2, so a job that lost its secret shows as failed. Once the first healthy reconcile is in, set `reconciliationMaxAgeMs` on the guard to about twice the interval (for example `12 * 3_600_000` for a 6-hour schedule): if the job stops running, calls are refused instead of going on unchecked. With it set, calls are also refused until the first healthy reconcile.

### 8. Set the provider-side backstop

Give the app its own Console workspace and key, and set that workspace's monthly spend limit to your hard limit. When that limit is hit, the API answers HTTP 400, not 429 (see the gotchas), so wire `onRejectedStreak` or `onAlert` to someone who can pause the app. See `references/runbook.md`.

## Gotchas

- **SDK retries bill twice.** The TypeScript SDK retries up to twice by default, timeouts included. Set `maxRetries: 0` on the client and on each request. Otherwise one reservation pays for up to three calls.
- **The tier spend cap is a 429, and your own workspace limit is a 400.** A 429 `rate_limit_error` with `error.details.error_code: "enforced_spend_limit_reached"` is the tier's monthly cap. If you read every 429 as "wait and retry", the app hammers a closed door all month, so the gateway blocks until the next UTC month instead. A spend limit you set yourself (organization or workspace) returns HTTP 400 `invalid_request_error` with no `error_code`, which the gateway reports as `provider_rejected` (released, nothing charged) and does not block on. After 5 in a row it calls `onAlert` and `onRejectedStreak`; if it is the limit, pause with `guard.setPaused(true, note)` until the limit resets. Do not match on the message text, which the error docs advise against.
- **A 402 is billing, not the cap.** An empty prepaid balance or a failed payment returns 402 `billing_error`. The gateway returns `provider_billing` and blocks all calls. After you fix billing, call `guard.clearProviderSpendLimit('what changed')`; otherwise the block lasts until the next UTC month. The same call lifts a tier-cap block early once you move to a higher tier.
- **A timeout is not a failure.** The request may have run and billed. The hold stays `uncertain` until a late result, an operator's word, or the 24 hour sweep charges it in full. Never auto-retry an uncertain call.
- **Refusals can cost money.** `stop_reason: "refusal"` arrives with HTTP 200 and no answer. A refusal mid-output is billed, and so is one before any output in some categories, so the gateway charges every refusal by default. See `billedRefusalCategories`.
- **Fallbacks bill every attempt.** With `fallbacks`, top-level `usage` covers only the final attempt. The real cost is in `usage.iterations`. The hold must cover the requested model plus each fallback model.
- **Server tools break the `max_tokens` bound.** Per the API reference, a request with server tools can call the model more than once, so `output_tokens` can exceed `max_tokens`, and web search adds $10 per 1,000 searches. The gateway refuses server tools, computer use and unknown tool types rather than under-reserve. Anthropic-defined client tools that run in your process (`bash_*`, `text_editor_*`, `memory_*`) are one normal call each and are allowed.
- **Threads and compaction bill history you did not count.** A `thread` continue request sends only the new messages, and `count_tokens` does not support threads, so the count covers a few tokens while the server bills the whole stored conversation. Server-side compaction (`context_management.edits` of a `compact_*` type, or `compaction`) bills a summarization call over the whole history as its own `usage.iterations` entry. The gateway refuses both: send the full conversation, and compact in your own code.
- **Caching costs more up front.** A cache write is 1.25x (5 minutes) or 2x (1 hour) the input price. Reserving at the hit price under-reserves the first call. The guard reserves at the write rate.
- **US-only inference and fast mode are multipliers.** `inference_geo` costs 1.1x on 4.6+ models; `speed: "fast"` on Opus 5.5 costs 2x. A registry entry without the modifier refuses the request. A workspace `default_inference_geo` of `us` applies 1.1x even when the request omits `inference_geo` (organizations that used the legacy opt-out were switched to it); set `workspaceDefaultInferenceGeo: 'us'` so the hold matches. The commit always prices from `usage.inference_geo` in the response, and alerts when the hold was priced without it.
- **Forced `tool_choice` returns 400** on Opus 5.5, Sonnet 5.5, Fable 5.2/5.1 and Mythos 5.2/5.1. The gateway releases 400s, so this costs nothing, but every call fails. Use `tool_choice: auto` with `strict: true` and check that the tool was called, or use `output_config.format`.
- **Shared workspaces break reconcile.** The cost report counts everything in the workspace: playground use, other apps, Priority Tier commitments (zero token cost there). Any of these makes a discrepancy that fails the app closed.
- **The cost report lags 4 to 24 hours.** Use `data_refreshed_at` as the as-of time (the script does, minus a lag). A month-to-date figure from 10 minutes ago does not exist.
- **No count, no call.** `count_tokens` rejects server tools, the MCP connector, and image or document blocks with a `url` or `file` source. The gateway then returns `count_failed` and reserves nothing. Send images and PDFs as base64.
- **One SQLite connection per file per process.** A second `SqliteLedger` on the same file in the same thread blocks the thread on a lock its sibling holds. Separate processes are fine.

## Operating principles

- Release a hold only when the API definitely did not bill; otherwise keep it.
- Every number is an integer micro-USD that rounds up. A price is never guessed: unknown models and options are refused.
- The gateway never throws. Every result says what happened to the money.
- Fail-closed is cleared by a person, after a healthy reconcile, with a note.
- Prices in this skill are examples with a date. Re-verify them before relying on them.

## What is and is not tested

Tested here with `node --test`: the money math, every outcome path, rollover R1 to R6, both ledgers, seeded random-interleaving properties (and a check that they fail when the ledger lock is removed), four threads contending on one SQLite file, the import guard, the reconcile script (paging, retries, filters, exit codes) against a mocked API, and the adapter template against a stub package with the SDK's surface. **Not** tested here: the live Admin API, the live Messages API, the real `@anthropic-ai/sdk` (the template follows its docs and its GitHub source as read on 2026-12-12), and a real Postgres server. See `references/postgres-ledger.md`.

## Files

- `src/`: `money.ts`, `price-registry.ts`, `example-prices.ts`, `ledger.ts` (interface and MemoryLedger), `sqlite-ledger.ts`, `guard.ts`, `gateway.ts`, `provider.ts`, `audit.ts`, `index.ts`
- `scripts/reconcile-costs.ts`, `scripts/check-sdk-imports.ts`
- `templates/anthropic-provider.ts`, `templates/postgres-ledger.ts`, `templates/postgres-schema.sql`
- `examples/quickstart.ts`
- `references/design.md`: the gate, states, rollover rules, fail-closed and reconcile math
- `references/outcome-settlement.md`: every outcome, the SDK error mapping, and retries
- `references/pricing.md`: example prices with date, what is refused, what skews reconcile
- `references/postgres-ledger.md`: advisory lock + `SELECT ... FOR UPDATE`
- `references/runbook.md`: backstop setup, modes, clearing fail-closed, discrepancies
