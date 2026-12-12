# Operator runbook

## Before launch: a provider-side backstop

The guard is your app's cap. Anthropic's spend limit is the backstop for when the guard is wrong or bypassed.

1. In the Claude Console, create a workspace used only by this app, and an API key in it that is used nowhere else.
2. Set that workspace's monthly spend limit to your hard limit (`hardMicro`), which sits above the stop line. The guard stops at the stop line, and the provider limit catches anything that gets past the guard. If the workspace limit is hit, the API returns HTTP 400 `invalid_request_error` with no `error_code`, which the gateway reports as `provider_rejected` (released, nothing charged). The guard does not block on it, so alert on a run of `provider_rejected` results and call `guard.setPaused(true, 'workspace limit')` until next month. The gateway helps: after 5 `provider_rejected` results in a row (`rejectedStreakThreshold`) it calls `onAlert` and `onRejectedStreak(count, lastDetail)`. Do not match on the error message text.
3. Create an Admin API key (or a Workload Identity Federation rule with the `org:admin` scope) for the reconcile job only. Keep it in a secrets manager, not in the app's environment.
4. Note the workspace id (`wrkspc_...`). The reconcile script filters on it.

## Daily: reconcile

```bash
ANTHROPIC_ADMIN_KEY=... node --disable-warning=ExperimentalWarning scripts/reconcile-costs.ts \
  --sqlite ./data/spend.db --workspace REPLACE_WITH_WORKSPACE_ID
```

- Run it every few hours. The cost data refreshes within about 4 hours of usage, and can take up to 24.
- Exit 0 means healthy. Exit 1 means discrepancy or unavailable, and the app is now refusing calls. Exit 2 means bad arguments, or `--sqlite` without `ANTHROPIC_ADMIN_KEY` (a job that lost its secret must not look green).
- A 429, a 5xx or a network error is retried 3 times (1 s, 2 s, 4 s, or `retry-after` if longer) before the run records `unavailable`.
- After the first healthy run, set `reconciliationMaxAgeMs` on the guard to about twice the interval. If the job stops running, calls are refused (`reconciliation_stale`) instead of going on unchecked.
- `--dry-run` prints the provider figure and changes nothing. Use it first.
- `--lag-minutes` (default 60) counts ledger charges only up to `data_refreshed_at` minus the lag, because the docs warn that data before that time can also be partial. If you see small, short-lived discrepancies, raise it.

## When the app refuses calls

Run `guard.summary()` (expose it on an admin-only route) and look at `mode`.

| Mode | Meaning | What to do |
|---|---|---|
| `conserve` / `emergency` | Spend crossed the soft or emergency line; low-priority work is refused | Nothing, unless the lines are wrong. Low-priority features should show their fallback. |
| `exhausted` | The stop line is reached | Wait for next month, or raise `stopMicro` (and the provider limit) on purpose. |
| `cooling_down` | A 429 rate limit; ends on its own | Nothing. If it repeats, request a higher rate limit. |
| `provider_spend_limit` | The tier or contract spend cap (429 with a spend-limit `error_code`) or a billing error (402) was hit; blocked until next UTC month | Reconcile now. If the provider figure is well above the ledger, something outside the guard is spending: see "Discrepancy". After topping up credits or raising the limit: `guard.clearProviderSpendLimit('what changed')`. If the provider still refuses, the next call blocks again. |
| `reconciliation` | The last reconcile was `unavailable` or `discrepancy`, or none is recent enough (`reconciliationMaxAgeMs`) | Fix the reconcile job and run it again. |
| `fail_closed` | A tripwire fired. `summary().failClosed` has the first cause | See below. |
| `paused` | An owner paused spending | `guard.setPaused(false, note)` |

## Fail-closed: how to clear it

1. Read `failClosed.reason` and `failClosed.note`, and `ledger.transaction(tx => tx.listEvents(50))`.
2. Fix the cause:
   - `overcharge`: a call cost more than its worst case. Check the price registry against the pricing page, check for options the estimator does not know, and check the alerts for a response that reported `inference_geo: "us"` on a hold priced without it (set `workspaceDefaultInferenceGeo: 'us'`).
   - `pricing_unknown`: the API answered with a model or option the registry cannot price. Add a verified entry.
   - `ledger_error`: run `auditLedger`. A charge for a released reservation means a call that looked unbilled was billed: find which error class it came from.
   - `reconciliation`: see "Discrepancy".
3. Run a reconcile. Clearing needs a **healthy reconcile made after the trip**.
4. `guard.clearFailClosed('what you fixed')`.

No admin key? Read month-to-date cost for the workspace in the Console, convert it to micro-USD (`usdToMicro('12.34')`), and call `guard.reconcile(micro, { note: 'read from console' })`.

## Discrepancy

- **Provider above the upper bound:** something spends outside the guard, or the guard priced too low. Usual causes: another app or script using the same workspace or key, Console playground use, server tools or fast mode priced wrong, a stale registry, or a workspace `default_inference_geo` of `us` (requests without `inference_geo` then bill at 1.1x). The commit prices from `usage.inference_geo` when the response reports it, and the gateway alerts when the hold did not; if your adapter drops that field, the ledger runs about 10% low. Set `workspaceDefaultInferenceGeo: 'us'`. Find the cause before clearing.
- **Provider below the lower bound:** the ledger over-counts. Usual causes: Priority Tier requests (zero token cost in the report), unbilled refusals (see `billedRefusalCategories`), or a lag that is too short.

## Uncertain reservations

`guard.listOpenReservations()` shows each one, with its note. For each:

- If you can confirm the request in the Console logs or by its request id, and it was not billed: `finalizeUncertain(id, 'released_by_provider')`.
- Otherwise leave it. The sweep charges it in full after 24 hours, which is the safe answer.

Run `guard.sweepStale()` every few minutes from a timer or cron. It never frees money.

## Month end

Nothing to do. The first operation after midnight UTC opens the new month and carries open holds and blocking flags (see `design.md`, R1 to R6). A provider spend-limit block clears at the new month. A fail-closed trip does not.

## Ledger outage

If the database is unavailable, settlements queue in memory and the gateway refuses new calls (`ledger_error`) until they are written. If the process restarts during the outage, the queued settlements are lost, but their holds are still in the ledger, so the sweep will charge them in full. Reconcile after an outage.
