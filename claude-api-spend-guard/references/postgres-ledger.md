# Postgres ledger (documented variant)

Use Postgres when more than one host runs the app. SQLite's `BEGIN IMMEDIATE` covers several processes on one machine. It does not cover a database file shared over a network filesystem.

**Status:** a template. `templates/postgres-ledger.ts` is checked against a recording fake: the prologue order, COMMIT and ROLLBACK, row mapping, and the BIGINT range check. It has **not** been run against a real Postgres server. Before you trust it, point `test/guard.test.ts`, `test/rollover.test.ts` and `test/property.test.ts` at it (the steps are at the end of this page).

## Schema

`templates/postgres-schema.sql` has four tables, with the same columns as the SQLite ledger:

- `spend_months`: one row per UTC month, holding the running totals and every flag.
- `spend_reservations`: one row per job. `job_id` is UNIQUE.
- `spend_charges`: append-only. One row per billed attempt.
- `spend_events`: append-only operator log.

Amounts are `BIGINT` micro-USD. node-postgres returns BIGINT as a string. The template converts it and refuses anything above 2^53 rather than rounding it.

## The transaction prologue

```sql
BEGIN;
SELECT pg_advisory_xact_lock($1::bigint);                                        -- 1
SELECT month_key FROM spend_months ORDER BY month_key DESC LIMIT 1 FOR UPDATE;   -- 2
-- the guard's reads and writes
COMMIT;   -- or ROLLBACK on any error; both locks are released either way
```

1. **Advisory lock.** One guard transaction at a time across every app instance that uses the same key. This makes "read the totals, check the cap, write the hold" atomic. Without it, two instances in READ COMMITTED can both read $9.90 of a $10 cap and both admit a $0.10 call.
2. **`FOR UPDATE` on the live month row.** It blocks any writer that skips the advisory lock, such as an admin script or a migration, from changing the totals mid-transaction.

The template also uses `FOR UPDATE` on `monthsAfter` and `getReservation`, the rows a settle rewrites.

Both locks are transaction-scoped (`_xact_`). A crashed process cannot leave them held.

## Why not SERIALIZABLE alone?

It would work, but every conflicting transaction then fails with a serialization error, and you have to retry it. The guard runs only a few short transactions per API call, so queueing them on one lock is simpler and never needs a retry loop. The cost is throughput: every guard operation in the budget runs one after another. That is fine at the scale where a monthly dollar cap matters.

## Using it

```ts
import pg from 'pg';                       // your dependency, not this skill's
import { PostgresLedger } from './postgres-ledger.ts';
import { SpendGuard } from '<path>/src/index.ts';

const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
const guard = new SpendGuard({ ledger: new PostgresLedger(pool, { lockKey: 7_314_002_026n }), prices, limits });
```

Pick one `lockKey` per budget and never change it while instances are running.

## Proving it against your database

1. Create a scratch database and run `templates/postgres-schema.sql`.
2. In `test/helpers.ts`, add a `'postgres'` entry to `LEDGER_KINDS` whose `makeLedger` truncates the four tables and returns a `PostgresLedger`.
3. Run `node --test test/guard.test.ts test/rollover.test.ts test/property.test.ts`.
4. For the multi-host case, adapt `test/sqlite-contention.test.ts` so each worker opens its own pool, and check that the month still ends at exactly the cap.

## Scaling notes

`reconcile` and `auditLedger` read every charge row. That is fine for thousands of calls a month. At millions, replace `listCharges` in those two paths with `SUM(...) GROUP BY month_key` queries.
