import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { EXAMPLE_PRICES } from '../src/example-prices.ts';
import { SpendGuard } from '../src/guard.ts';
import { MemoryLedger } from '../src/ledger.ts';
import { SqliteLedger } from '../src/sqlite-ledger.ts';
import { ANALYTICS_BETA, fetchMonthToDateCost, runReconcile, type FetchFn } from '../scripts/reconcile-costs.ts';
import { LIMITS } from './helpers.ts';

const NOW = new Date('2026-03-10T12:34:00.000Z');
const noSleep = async () => undefined;
const SCRIPT = fileURLToPath(new URL('../scripts/reconcile-costs.ts', import.meta.url));

interface Call { url: URL; headers: Record<string, string> }

/** A fetch that serves the given pages in order and records what was asked. 'throw' simulates a network error. */
function fakeFetch(pages: Array<{ status?: number; body?: unknown; headers?: Record<string, string> } | 'throw'>): { fetchFn: FetchFn; calls: Call[] } {
  const calls: Call[] = [];
  const queue = pages.slice();
  const fetchFn: FetchFn = async (url, init) => {
    calls.push({ url: new URL(url), headers: init.headers });
    const next = queue.shift() ?? { status: 500, body: {} };
    if (next === 'throw') throw new TypeError('fetch failed');
    return { status: next.status ?? 200, headers: new Headers(next.headers ?? {}), json: async () => next.body };
  };
  return { fetchFn, calls };
}

const row = (cents: string) => ({ starting_at: '2026-03-01T00:00:00Z', ending_at: '2026-03-10T12:00:00Z', group: {}, cost: { currency: 'USD', amount: cents, list_amount: cents, requests: 3 } });

test('analytics/cost: headers, params, paging, cents to micro-USD, data_refreshed_at as asOf', async () => {
  const { fetchFn, calls } = fakeFetch([
    { body: { data: [row('41280.000000')], has_more: true, next_page: 'page_2', data_refreshed_at: '2026-03-10T09:00:00Z' } },
    { body: { data: [row('0.500000')], has_more: false, next_page: null, data_refreshed_at: '2026-03-10T09:00:00Z' } },
  ]);
  const cost = await fetchMonthToDateCost({ adminKey: 'test-admin-key', workspaceId: 'wrkspc_example', now: NOW, fetchFn });
  assert.equal(cost.providerMicro, 412_800_000 + 5_000);
  assert.equal(cost.asOf, '2026-03-10T09:00:00Z');
  assert.equal(calls.length, 2);
  const first = calls[0]!;
  assert.equal(first.url.pathname, '/v1/organizations/analytics/cost');
  assert.equal(first.url.searchParams.get('starting_at'), '2026-03-01T00:00:00Z');
  assert.equal(first.url.searchParams.get('ending_at'), '2026-03-10T12:00:00Z');
  assert.deepEqual(first.url.searchParams.getAll('workspace_ids[]'), ['wrkspc_example']);
  assert.equal(first.headers['anthropic-beta'], ANALYTICS_BETA);
  assert.equal(first.headers['anthropic-version'], '2026-10-21');
  assert.equal(first.headers['x-api-key'], 'test-admin-key');
  assert.match(first.headers['user-agent'] ?? '', /^claude-api-spend-guard-reconcile\//);
  assert.equal(calls[1]!.url.searchParams.get('page'), 'page_2');
});

test('analytics/cost: empty data with null data_refreshed_at means nothing has landed yet (zero)', async () => {
  const { fetchFn } = fakeFetch([{ body: { data: [], has_more: false, next_page: null, data_refreshed_at: null } }]);
  const cost = await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn });
  assert.equal(cost.providerMicro, 0);
  assert.equal(cost.asOf, '2026-03-01T00:00:00Z');
});

test('analytics/cost: a 410 expired cursor restarts from the first page once', async () => {
  const { fetchFn, calls } = fakeFetch([
    { body: { data: [row('100')], has_more: true, next_page: 'p2', data_refreshed_at: '2026-03-10T08:00:00Z' } },
    { status: 410, body: { type: 'error' } },
    { body: { data: [row('300')], has_more: false, next_page: null, data_refreshed_at: '2026-03-10T09:00:00Z' } },
  ]);
  const cost = await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn });
  assert.equal(cost.providerMicro, 3_000_000);
  assert.equal(calls.length, 3);
  assert.equal(calls[2]!.url.searchParams.get('page'), null);
});

test('failures come back as an unavailable figure, never as zero', async () => {
  for (const pages of [
    [{ status: 401, body: {} }],
    [{ body: { data: [{ cost: { currency: 'EUR', amount: '1' } }], has_more: false, data_refreshed_at: '2026-03-10T09:00:00Z' } }],
    [{ body: { data: [row('12')], has_more: false, data_refreshed_at: null } }],
    [{ body: { nope: true } }],
  ]) {
    const { fetchFn, calls } = fakeFetch(pages);
    const cost = await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn, sleep: noSleep });
    assert.equal(cost.providerMicro, null, JSON.stringify(pages));
    assert.equal(calls.length, 1, 'a 401 or a malformed body is not retried');
  }
  const throwing: FetchFn = async () => { throw new Error('network down'); };
  assert.equal((await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn: throwing, sleep: noSleep })).providerMicro, null);
});

test('429, 5xx and network errors are retried 3 times with backoff, honoring retry-after', async () => {
  const waits: number[] = [];
  const sleep = async (ms: number) => { waits.push(ms); };
  const ok = { body: { data: [row('100')], has_more: false, data_refreshed_at: '2026-03-10T09:00:00Z' } };
  const flaky = fakeFetch([{ status: 429, headers: { 'retry-after': '7' } }, { status: 503 }, 'throw', ok]);
  const cost = await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn: flaky.fetchFn, sleep });
  assert.equal(cost.providerMicro, 1_000_000);
  assert.equal(flaky.calls.length, 4);
  assert.deepEqual(waits, [7_000, 2_000, 4_000], 'retry-after when it is longer than the backoff, else 1 s, 2 s, 4 s');

  waits.length = 0;
  const down = fakeFetch(['throw', 'throw', 'throw', 'throw', ok]);
  const gone = await fetchMonthToDateCost({ adminKey: 'k', now: NOW, fetchFn: down.fetchFn, sleep });
  assert.equal(gone.providerMicro, null, 'gives up after 1 try + 3 retries');
  assert.equal(down.calls.length, 4);
  assert.deepEqual(waits, [1_000, 2_000, 4_000]);
});

test('legacy cost_report: daily buckets up to the last UTC midnight, grouped and filtered by workspace', async () => {
  const { fetchFn, calls } = fakeFetch([
    {
      body: {
        data: [
          {
            results: [
              { amount: '250', currency: 'USD', workspace_id: 'wrkspc_example' },
              { amount: '999', currency: 'USD', workspace_id: 'wrkspc_other' },
              { amount: '999', currency: 'USD', workspace_id: null }, // the Default workspace
              { amount: '999', currency: 'USD' }, // an ungrouped row
            ],
          },
        ],
        has_more: false,
        next_page: null,
      },
    },
  ]);
  const cost = await fetchMonthToDateCost({ adminKey: 'k', workspaceId: 'wrkspc_example', now: NOW, fetchFn, legacy: true });
  assert.equal(cost.providerMicro, 2_500_000);
  assert.equal(cost.asOf, '2026-03-10T00:00:00Z');
  assert.equal(calls[0]!.url.pathname, '/v1/organizations/cost_report');
  assert.equal(calls[0]!.url.searchParams.get('bucket_width'), '1d');
  assert.deepEqual(calls[0]!.url.searchParams.getAll('group_by[]'), ['workspace_id']);
  assert.deepEqual(calls[0]!.url.searchParams.getAll('workspace_ids[]'), ['wrkspc_example']);
  assert.equal(calls[0]!.headers['anthropic-beta'], undefined);
});

test('runReconcile: not_configured without an admin key (exit 2 with --sqlite, 0 bare), and the CLI agrees', async () => {
  const r = await runReconcile({ argv: ['--sqlite', 'unused.db'], env: {} });
  assert.equal(r.exitCode, 2, 'a scheduled job that lost its key must not stay green');
  assert.equal(r.output.status, 'not_configured');
  const bare = await runReconcile({ argv: [], env: {} });
  assert.equal(bare.exitCode, 0);
  assert.equal(bare.output.status, 'not_configured');
  const cli = spawnSync(process.execPath, ['--disable-warning=ExperimentalWarning', SCRIPT, '--sqlite', 'unused.db'], { env: { PATH: process.env.PATH ?? '' }, encoding: 'utf8' });
  assert.equal(cli.status, 2, cli.stderr);
  assert.equal(JSON.parse(cli.stdout).status, 'not_configured');
  const cliBare = spawnSync(process.execPath, ['--disable-warning=ExperimentalWarning', SCRIPT], { env: { PATH: process.env.PATH ?? '' }, encoding: 'utf8' });
  assert.equal(cliBare.status, 0, cliBare.stderr);
  const bad = spawnSync(process.execPath, [SCRIPT, '--bogus'], { env: { PATH: process.env.PATH ?? '' }, encoding: 'utf8' });
  assert.equal(bad.status, 2);
});

test('runReconcile: healthy and discrepancy against a real ledger, with the lag applied', async () => {
  const ledger = new MemoryLedger();
  const guard = new SpendGuard({ ledger, prices: EXAMPLE_PRICES, limits: LIMITS, now: () => NOW });
  const res = await guard.reserve({ jobId: 'a', priority: 0, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: 50_000 } });
  assert.ok(res.ok);
  await guard.commit(res.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: 25_000 } }]); // $0.50 at 12:34

  const healthy = fakeFetch([{ body: { data: [row('50')], has_more: false, data_refreshed_at: '2026-03-10T12:00:00Z' } }]);
  let r = await runReconcile({ argv: ['--sqlite', 'x'], env: { ANTHROPIC_ADMIN_KEY: 'k' }, fetchFn: healthy.fetchFn, now: NOW, openGuard: () => guard });
  assert.equal(r.output.status, 'healthy');
  assert.equal(r.output.lowerMicro, 0, 'the charge at 12:34 is after data_refreshed_at minus the lag');
  assert.equal(r.exitCode, 0);

  const high = fakeFetch([{ body: { data: [row('5000')], has_more: false, data_refreshed_at: '2026-03-10T12:00:00Z' } }]);
  r = await runReconcile({ argv: ['--sqlite', 'x'], env: { ANTHROPIC_ADMIN_KEY: 'k' }, fetchFn: high.fetchFn, now: NOW, openGuard: () => guard });
  assert.equal(r.output.status, 'discrepancy');
  assert.equal(r.exitCode, 1);
  assert.equal((await guard.summary()).failClosed?.reason, 'reconciliation');
});

test('runReconcile: the default SQLite ledger records an unavailable figure and blocks', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'spend-guard-reconcile-'));
  try {
    const path = join(dir, 'spend.db');
    const down = fakeFetch([{ status: 503, body: {} }]);
    const r = await runReconcile({ argv: ['--sqlite', path], env: { ANTHROPIC_ADMIN_KEY: 'k' }, fetchFn: down.fetchFn, now: NOW, sleep: noSleep });
    assert.equal(r.output.status, 'unavailable');
    assert.equal(r.exitCode, 1);
    const ledger = new SqliteLedger(path);
    const guard = new SpendGuard({ ledger, prices: EXAMPLE_PRICES, limits: LIMITS, now: () => NOW });
    const blocked = await guard.reserve({ jobId: 'a', priority: 3, cost: { model: 'claude-opus-5-5', inputTokens: 1, maxOutputTokens: 1 } });
    assert.equal(!blocked.ok && blocked.reason, 'reconciliation');
    ledger.close();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
