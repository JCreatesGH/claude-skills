# claude-api-spend-guard

> A hard monthly spending cap for apps that call the Claude API. Every request reserves its worst-case cost first, settles to the real cost after, and the app stops spending when anything is uncertain.

This is an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills). Claude loads it when you ask to cap or budget your app's Claude API spend, or to reconcile your own ledger with Anthropic's cost report. Full instructions are in [`SKILL.md`](SKILL.md).

## What it gives you

- **One gateway for every Claude call.** It counts tokens, reserves the worst case, dispatches with SDK retries off and a deadline, and settles by outcome: success, billed refusal, unbilled rejection, 429 cool-down, spend cap reached, billing error, or uncertain. It never throws. Requests whose cost it cannot bound (server tools, `thread`, server-side compaction) are refused before anything is spent.
- **Money that adds up.** Integer micro-USD in BigInt math, always rounded up. Prices carry a `verifiedAt` date, and an unknown model is refused rather than guessed.
- **A ledger that cannot be raced.** An in-memory reference implementation, a SQLite ledger (`node:sqlite`, `BEGIN IMMEDIATE`) tested with four threads on one file, and a Postgres template (advisory lock + `SELECT ... FOR UPDATE`).
- **Month-end rules.** Holds in flight carry into the new month. Calls that straddle midnight are charged to both months. A clock that jumps backwards never reopens an old month.
- **Fail-closed tripwires.** Overcharge, an unpriceable model, a ledger inconsistency or a reconcile mismatch stops all spending until a person clears it after a healthy reconcile.
- **Reconcile against Anthropic's numbers.** A script reads the Admin API cost endpoint (`/v1/organizations/analytics/cost`), retries transient errors, and compares the figure with the ledger's lower and upper bounds.
- **Guards for the guard.** A check that only one file imports the Anthropic SDK, and seeded random-interleaving property tests with no dependencies.

## Quick start

```bash
node --disable-warning=ExperimentalWarning --test                    # run all tests (Node 22.18+)
node --disable-warning=ExperimentalWarning examples/quickstart.ts    # fake provider, no key, no cost
```

```ts
import { SpendGuard, SpendGateway } from './spend-guard/index.ts';
import { SqliteLedger } from './spend-guard/sqlite-ledger.ts';

const guard = new SpendGuard({
  ledger: new SqliteLedger('./data/spend.db'),
  prices: PRICES, // your own registry, checked against the pricing page
  limits: { hardMicro: 50_000_000, stopMicro: 45_000_000, emergencyMicro: 40_000_000, softMicro: 30_000_000 },
});
const claude = new SpendGateway({ guard, client: createAnthropicProvider() });

const r = await claude.call({ jobId: 'report:42:v1', priority: 1, body: { model: 'claude-opus-5-5', max_tokens: 1500, messages } });
if (!r.ok) showFallback(r.reason);
```

## Files

| Path | What it is |
| --- | --- |
| `SKILL.md` | The workflow, gotchas and operating rules |
| `src/` | The module: money math, price registry, ledgers, guard, gateway, error classifier, audit |
| `scripts/reconcile-costs.ts` | Admin API cost report vs. ledger; records healthy, discrepancy or unavailable |
| `scripts/check-sdk-imports.ts` | Fails CI when a second file imports the Anthropic SDK |
| `templates/anthropic-provider.ts` | The one SDK adapter (`maxRetries: 0`), to copy into your app (tested against a stub, not the real SDK) |
| `templates/postgres-ledger.ts`, `postgres-schema.sql` | Multi-host ledger (template, not tested against a real server) |
| `examples/quickstart.ts` | Runnable demo with a scripted fake provider |
| `references/` | Design and rollover rules, outcome table, pricing notes, Postgres notes, operator runbook |
| `test/` | `node --test` suites, including property and SQLite contention tests |

## Requirements

- Node.js 22.18 or newer. No npm packages. Tested on v22.22.3.
- For production use: your own verified price registry, a dedicated Claude Console workspace with its own spend limit and API key, and (for reconcile) an Admin API key.
- The bundled prices were checked on 2026-12-12 and are examples. Check them again before you rely on them.
