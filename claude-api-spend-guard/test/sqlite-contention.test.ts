/**
 * Four threads, four SQLite connections, one database file, a $2 cap and $0.10 jobs. BEGIN
 * IMMEDIATE must serialize them: the month ends at exactly $2.00 committed, never a cent over,
 * and the audit is clean. Threads stand in for separate processes (each has its own connection).
 */
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { Worker } from 'node:worker_threads';
import { auditLedger } from '../src/audit.ts';
import { SqliteLedger } from '../src/sqlite-ledger.ts';

test('concurrent writers on one SQLite file never overspend', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'spend-guard-sqlite-'));
  const file = join(dir, 'spend.db');
  const limits = { hardMicro: 2_000_000, stopMicro: 2_000_000, emergencyMicro: 2_000_000, softMicro: 2_000_000 };
  try {
    // Create the schema once up front so the workers do not race on CREATE TABLE.
    new SqliteLedger(file).close();
    const results = await Promise.all(
      [0, 1, 2, 3].map(
        (worker) =>
          new Promise<{ admitted: number; refused: number }>((resolve, reject) => {
            const w = new Worker(new URL('./fixtures/sqlite-worker.ts', import.meta.url), { workerData: { file, worker, jobs: 40, limits } });
            w.once('message', resolve);
            w.once('error', reject);
          }),
      ),
    );
    const admitted = results.reduce((s, r) => s + r.admitted, 0);
    const refused = results.reduce((s, r) => s + r.refused, 0);
    assert.equal(admitted + refused, 160);
    assert.ok(refused > 0, 'the cap was reached');
    const ledger = new SqliteLedger(file);
    try {
      assert.deepEqual(await auditLedger(ledger), []);
      const month = await ledger.transaction((tx) => tx.latestMonth());
      assert.equal(month?.committedMicro, 2_000_000);
      assert.equal(month?.reservedMicro, 0);
    } finally {
      ledger.close();
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
