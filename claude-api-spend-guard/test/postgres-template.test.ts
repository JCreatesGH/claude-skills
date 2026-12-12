/**
 * The Postgres ledger template against a recording fake. This checks the transaction prologue and
 * the statements it sends; it does NOT prove the SQL runs on a real server.
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { PostgresLedger, type PgClient, type PgPool } from '../templates/postgres-ledger.ts';

function recordingPool(rowsFor: (sql: string) => Array<Record<string, unknown>> = () => []) {
  const log: Array<{ sql: string; values?: unknown[] }> = [];
  let released = 0;
  const client: PgClient = {
    async query(sql, values) {
      log.push({ sql, values });
      return { rows: rowsFor(sql) };
    },
    release() {
      released += 1;
    },
  };
  const pool: PgPool = { connect: async () => client };
  return { pool, log, releasedCount: () => released };
}

test('every transaction takes the advisory lock and locks the live month row first', async () => {
  const { pool, log, releasedCount } = recordingPool();
  const ledger = new PostgresLedger(pool, { lockKey: 42n });
  const out = await ledger.transaction(async (tx) => {
    assert.equal(await tx.latestMonth(), null);
    return 'done';
  });
  assert.equal(out, 'done');
  assert.deepEqual(log.slice(0, 3).map((l) => l.sql), [
    'BEGIN',
    'SELECT pg_advisory_xact_lock($1::bigint)',
    'SELECT month_key FROM spend_months ORDER BY month_key DESC LIMIT 1 FOR UPDATE',
  ]);
  assert.deepEqual(log[1]!.values, ['42']);
  assert.equal(log.at(-1)!.sql, 'COMMIT');
  assert.equal(releasedCount(), 1);
});

test('a throw rolls back and still releases the connection', async () => {
  const { pool, log, releasedCount } = recordingPool();
  const ledger = new PostgresLedger(pool);
  await assert.rejects(ledger.transaction(async () => { throw new Error('boom'); }), /boom/);
  assert.equal(log.at(-1)!.sql, 'ROLLBACK');
  assert.equal(releasedCount(), 1);
});

test('rows map both ways: BIGINT strings, timestamptz Dates, upserts with one parameter per column', async () => {
  const monthRow = {
    month_key: '2026-03', created_at: new Date('2026-03-01T00:00:00Z'), updated_at: new Date('2026-03-02T00:00:00Z'),
    committed_micro: '1500000', reserved_micro: '0', reported_micro: null, reported_as_of: null, owner_limit_micro: null,
    paused: false, fail_closed_reason: null, fail_closed_at: null, fail_closed_note: null, cooldown_until: null,
    spend_limit_at: null, recon_status: 'never', recon_at: null, recon_note: null,
  };
  const { pool, log } = recordingPool((sql) => (sql.startsWith('SELECT * FROM spend_months WHERE month_key = $1') ? [monthRow] : []));
  const ledger = new PostgresLedger(pool);
  await ledger.transaction(async (tx) => {
    const m = await tx.getMonth('2026-03');
    assert.equal(m?.committedMicro, 1_500_000);
    assert.equal(m?.createdAt, '2026-03-01T00:00:00.000Z');
    await tx.putMonth({ ...m!, committedMicro: 1_600_000 });
  });
  const upsert = log.find((l) => l.sql.startsWith('INSERT INTO spend_months'))!;
  assert.match(upsert.sql, /ON CONFLICT \(month_key\) DO UPDATE SET/);
  assert.equal(upsert.values?.length, 17);
  assert.equal(upsert.values?.[3], 1_600_000);
});

test('a BIGINT beyond 2^53 is refused rather than rounded', async () => {
  const { pool } = recordingPool(() => [{ month_key: '2026-03', committed_micro: '9007199254740993', reserved_micro: '0', paused: false, recon_status: 'never', created_at: new Date(), updated_at: new Date() }]);
  const ledger = new PostgresLedger(pool);
  await assert.rejects(ledger.transaction((tx) => tx.latestMonth()), RangeError);
});
