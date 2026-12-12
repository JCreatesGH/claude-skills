# Design: how the cap holds

The guard answers one question before every call: can this request, at its worst, still fit under the line? It answers it inside a single ledger transaction, books the hold in the same transaction, and only then lets the call go out.

## Money

- Every amount is an integer number of micro-USD (`1 USD = 1_000_000`). Prices are micro-USD per million tokens, so `$4 / MTok` is `4_000_000`.
- Multipliers (1.25, 0.05, 1.15) become parts per million. Price multipliers round up; discounts round down. Every result rounds up. A float never touches an amount.
- Decimal strings are parsed digit by digit (`usdToMicro("12.50")`). Limits round down, charges round up.

## Worst case

```
paddedInput = ceil(countedInput * safety)          // safety defaults to 1.15
worst = ceil( (paddedInput * inputRate * cacheMult + max_tokens * outputRate) * batch * usOnly * fast )
```

- `countedInput` comes from `count_tokens`. That count is an estimate, so it is padded.
- Output is reserved at the full `max_tokens`. Thinking tokens count as output, so `max_tokens` bounds them too.
- If the request carries any `cache_control`, input is priced at the cache WRITE rate (1.25x for 5m, 2x for 1h or an unknown TTL). A cache hit is never assumed in advance.
- Long-context rates apply when the padded input crosses the model's threshold.
- With refusal fallbacks, the hold is the sum of the worst cases of the requested model and every fallback model.
- `usOnly` applies when the request sets `inference_geo` to anything but `global`, or leaves it out while `workspaceDefaultInferenceGeo` is `'us'`. The commit also applies it when the response reports `usage.inference_geo: "us"`.

## Reservation states

```
reserve -> reserved -+-> committed   usage arrived; charge = actual cost (refusals included)
                     +-> released    definitely not billed
                     +-> uncertain --+-> committed  late result, or committed_max (full hold)
                                     +-> released   only on the provider's word
```

- One reservation per `jobId`, ever. A second `reserve` with the same id returns `duplicate` and does not dispatch.
- `commit` is exactly-once. A second commit returns `alreadySettled: true` and changes nothing.
- A charge that arrives for a released reservation is booked (the money is real) and trips fail-closed with `ledger_error`.

## The gate

```
admit if  spent + reserved + worst <= ceiling(priority)
spent   = max(committed, provider-reported month-to-date)
```

Limits resolve lower-only, and anything malformed resolves to 0:

```
hard
stop      = min(stop, hard, ownerLimit)
emergency = min(emergency, stop)
soft      = min(soft, emergency)
```

Priority bands (defaults; change with `minPriority`):

| Priority | May spend up to |
|---|---|
| >= 3 (`minPriority.emergency`) | stop line |
| >= 2 (`minPriority.conserve`) | emergency line |
| >= 0 (`minPriority.normal`) | soft line |

The mode reported by `summary()` is the first that applies: `fail_closed`, `paused`, `provider_spend_limit`, `cooling_down`, `reconciliation`, then the budget mode from spent + reserved (`normal` below soft, `conserve`, `emergency`, `exhausted` at or above stop).

## Month rollover (UTC)

| Rule | What happens |
|---|---|
| R1 | The first operation in a new UTC month creates its row, atomically. A clock that steps backwards keeps using the newest month; an older month is never reopened. |
| R2 | A reservation belongs to the month it was made in, forever. |
| R3 | A new month starts with `reserved` = every open (reserved or uncertain) hold. Money in flight does not vanish at midnight. |
| R4 | On settle, the hold leaves its own month and every later month. The charge goes to its own month, and also to every later month when the reservation was made within 25 hours of month end (a straddler), because the provider may bill it on either side. |
| R5 | Owner limit, pause, fail-closed and reconciliation status carry into the new month. A provider spend-limit or billing block does not (an operator can also lift it earlier with `clearProviderSpendLimit(note)`). A rate-limit cool-down carries only while unexpired. |
| R6 | `sweepStale` and `finalizeUncertain('committed_max')` never free money. Defaults: `reserved` older than 1 hour (batch: 30 hours) becomes `uncertain`; `uncertain` for more than 24 hours is charged in full. |

Straddlers are counted twice on purpose. That over-counts the cap by at most one day's worth of late settles, in the safe direction.

## Fail-closed

Causes: `overcharge` (actual cost above the hold), `pricing_unknown` (a charge for a model or option the registry cannot price; booked at no less than the hold), `ledger_error` (a broken invariant, or a charge for a released reservation), `reconciliation` (provider figure outside the ledger's bounds), `manual`.

- The first cause is kept; later trips only add events.
- It blocks every call at every priority, and it carries into the next month.
- `clearFailClosed(note)` works only when the latest reconciliation is `healthy` and was made after the trip. No admin key? Read the month-to-date figure from the Console and pass it to `reconcile(micro)` by hand.

## Reconciliation

```
lower = this month's charges written up to asOf
upper = all this month's charges + straddling charges carried in + open holds
tol   = max($0.05, 1% of max(provider, upper))
healthy if lower - tol <= provider <= upper + tol
```

- `reconcile(null)` records `unavailable`. That blocks calls until a healthy reconcile.
- A discrepancy records `discrepancy` and trips fail-closed.
- Any valid provider figure (healthy or discrepancy) is stored as `reportedMicro`, and from then on `spent = max(committed, reported)`, so a high provider figure can only tighten the cap.
- `reconciliationMaxAgeMs` (off by default) refuses calls when the last healthy reconcile is too old.

## Concurrency

- Every guard operation is one `ledger.transaction`. MemoryLedger and SqliteLedger hold an in-process FIFO mutex. SqliteLedger also runs `BEGIN IMMEDIATE`, so separate processes queue on SQLite's write lock (busy timeout 5 s).
- The gateway caps calls in flight (default 4). A free slot goes to the highest priority waiter, then the oldest.
- `test/property.test.ts` checks this. When the MemoryLedger mutex was deleted as an experiment, the concurrent-gateway and reserve-race properties failed, so they do detect a missing lock.

## Audit

`auditLedger(ledger)` recomputes each month's `reserved` (open holds with month <= m) and `committed` (own charges plus straddlers carried through m) from the rows and lists every mismatch. The tests run it after every step; run it from a cron in production.
