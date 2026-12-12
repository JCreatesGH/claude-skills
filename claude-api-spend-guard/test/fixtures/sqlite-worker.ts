/**
 * Worker for sqlite-contention.test.ts: one thread = one process-like writer on the shared file.
 * `node --test` also loads every file under test/, so this does nothing outside a worker thread.
 */
import { isMainThread, parentPort, workerData } from 'node:worker_threads';
import { EXAMPLE_PRICES } from '../../src/example-prices.ts';
import { SpendGuard, type GuardLimits } from '../../src/guard.ts';
import { SqliteLedger } from '../../src/sqlite-ledger.ts';

async function run(): Promise<void> {
  const { file, worker, jobs, limits } = workerData as { file: string; worker: number; jobs: number; limits: GuardLimits };
  const ledger = new SqliteLedger(file, { busyTimeoutMs: 20_000 });
  const guard = new SpendGuard({ ledger, prices: EXAMPLE_PRICES, limits });
  let admitted = 0;
  let refused = 0;
  for (let i = 0; i < jobs; i += 1) {
    // Each job's worst case is exactly $0.10 (5000 output tokens at $20/MTok).
    const r = await guard.reserve({ jobId: `w${worker}-${i}`, priority: 3, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: 5000 } });
    if (!r.ok) {
      refused += 1;
      continue;
    }
    admitted += 1;
    if (i % 3 === 0) await guard.release(r.reservation.id);
    else await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: 5000 } }]);
  }
  ledger.close();
  parentPort!.postMessage({ admitted, refused });
}

if (!isMainThread) await run();
