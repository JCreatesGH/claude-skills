#!/usr/bin/env node
/**
 * Compare the ledger with what Anthropic says this UTC month cost, and record the result.
 *
 *   ANTHROPIC_ADMIN_KEY=REPLACE_WITH_ADMIN_KEY node scripts/reconcile-costs.ts \
 *     --sqlite ./data/spend.db --workspace REPLACE_WITH_WORKSPACE_ID
 *
 *   --sqlite <path>      ledger to update (omit with --dry-run)
 *   --workspace <id>     only count this workspace (or set ANTHROPIC_WORKSPACE_ID). Strongly advised.
 *   --legacy             use the legacy daily cost_report instead of /analytics/cost
 *   --lag-minutes <n>    count ledger charges only up to data_refreshed_at minus n minutes (default 60)
 *   --dry-run            fetch and print the provider figure, change nothing
 *
 * No ANTHROPIC_ADMIN_KEY: prints status "not_configured" and changes nothing. That exits 2 when
 * --sqlite was given (a scheduled job that lost its secret must fail loudly) and 0 for a bare run.
 * A 429, a 5xx or a network error is retried 3 times with backoff (retry-after is honored, up to
 * 60 s) before the figure counts as unavailable.
 * Provider figure unavailable: records "unavailable", which blocks new calls until a healthy run.
 * Exit codes: 0 healthy (or dry run, or not_configured without --sqlite), 1 discrepancy or
 * unavailable, 2 bad usage or --sqlite without ANTHROPIC_ADMIN_KEY.
 *
 * Endpoint and response shape follow platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api
 * as read on 2026-12-12 (beta header analytics-usage-cost-2026-08-24). Not yet run against the live API.
 */
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SpendGuard, type ReconcileResult } from '../src/guard.ts';
import { centsToMicro } from '../src/money.ts';
import { createPriceRegistry } from '../src/price-registry.ts';

export const API_BASE = 'https://api.anthropic.com';
export const API_VERSION = '2026-10-21';
export const ANALYTICS_BETA = 'analytics-usage-cost-2026-08-24';
const USER_AGENT = 'claude-api-spend-guard-reconcile/1.0';
const HOUR = 3_600_000;
const MAX_RETRY_WAIT_MS = 60_000;

export type FetchFn = (
  url: string,
  init: { headers: Record<string, string>; signal?: AbortSignal },
) => Promise<{ status: number; headers?: { get(name: string): string | null }; json(): Promise<unknown> }>;

export interface ProviderCost {
  providerMicro: number | null;
  /** The figure is complete up to here. */
  asOf: string | null;
  source: 'analytics' | 'legacy';
  detail: string;
}

export interface FetchCostOptions {
  adminKey: string;
  workspaceId?: string | null;
  now?: Date;
  fetchFn?: FetchFn;
  legacy?: boolean;
  baseUrl?: string;
  timeoutMs?: number;
  maxPages?: number;
  /** Retries after a 429, a 5xx or a network error. Default 3. */
  retries?: number;
  /** Injected by tests. Default: setTimeout. */
  sleep?: (ms: number) => Promise<void>;
}

const isoSeconds = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');

function monthStartMs(now: Date): number {
  return Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1);
}

type Json = Record<string, unknown>;
const asObj = (v: unknown): Json | null => (v !== null && typeof v === 'object' && !Array.isArray(v) ? (v as Json) : null);

class CostError extends Error {
  readonly status: number | null;
  /** A 429, a 5xx or a network error: worth another attempt. */
  readonly retryable: boolean;
  readonly retryAfterMs: number | null;
  constructor(message: string, status: number | null = null, retryable = false, retryAfterMs: number | null = null) {
    super(message);
    this.status = status;
    this.retryable = retryable;
    this.retryAfterMs = retryAfterMs;
  }
}

function retryAfterMs(headers: { get(name: string): string | null } | undefined): number | null {
  const raw = typeof headers?.get === 'function' ? headers.get('retry-after') : null;
  if (raw === null || raw === undefined) return null;
  if (/^\d+(\.\d+)?$/.test(raw)) return Math.ceil(Number(raw) * 1000);
  const at = Date.parse(raw);
  return Number.isNaN(at) ? null : Math.max(0, at - Date.now());
}

interface HttpCtx {
  fetchFn: FetchFn;
  headers: Record<string, string>;
  timeoutMs: number;
  retries: number;
  sleep: (ms: number) => Promise<void>;
}

async function getJsonOnce(ctx: HttpCtx, url: string): Promise<Json> {
  let res;
  try {
    res = await ctx.fetchFn(url, { headers: ctx.headers, signal: AbortSignal.timeout(ctx.timeoutMs) });
  } catch (err) {
    throw new CostError(`request failed: ${err instanceof Error ? err.message : String(err)}`, null, true);
  }
  if (res.status < 200 || res.status >= 300) {
    const retryable = res.status === 429 || res.status >= 500;
    throw new CostError(`HTTP ${res.status}`, res.status, retryable, retryable ? retryAfterMs(res.headers) : null);
  }
  const body = asObj(await res.json().catch(() => null));
  if (!body) throw new CostError('response was not a JSON object');
  return body;
}

/** One GET, retried on 429 / 5xx / network errors with exponential backoff (1 s, 2 s, 4 s) or retry-after. */
async function getJson(ctx: HttpCtx, url: string): Promise<Json> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await getJsonOnce(ctx, url);
    } catch (err) {
      if (!(err instanceof CostError) || !err.retryable || attempt >= ctx.retries) throw err;
      const backoff = 1000 * 2 ** attempt;
      await ctx.sleep(Math.min(Math.max(err.retryAfterMs ?? backoff, backoff), MAX_RETRY_WAIT_MS));
    }
  }
}

/** Sum USD cost rows (amounts are decimal strings in cents). Any malformed row makes the whole figure unusable. */
function sumCents(rows: unknown[]): number {
  let micro = 0;
  for (const row of rows) {
    const r = asObj(row);
    const currency = r?.currency;
    const amount = r?.amount;
    if (currency !== 'USD' || typeof amount !== 'string') throw new CostError(`unexpected cost row: ${JSON.stringify(row).slice(0, 120)}`);
    micro += centsToMicro(amount);
    if (!Number.isSafeInteger(micro)) throw new CostError('cost total out of range');
  }
  return micro;
}

type Resolved = Required<Pick<FetchCostOptions, 'adminKey' | 'fetchFn' | 'baseUrl' | 'timeoutMs' | 'maxPages' | 'retries' | 'sleep'>> & { workspaceId: string | null; now: Date };

async function analyticsCost(o: Resolved): Promise<ProviderCost> {
  const start = monthStartMs(o.now);
  const end = Math.floor(o.now.getTime() / HOUR) * HOUR; // the API rounds both ends down to the hour anyway
  if (end <= start) return { providerMicro: 0, asOf: isoSeconds(start), source: 'analytics', detail: 'month is less than an hour old' };
  const params = new URLSearchParams({ starting_at: isoSeconds(start), ending_at: isoSeconds(end), limit: '1000' });
  if (o.workspaceId) params.append('workspace_ids[]', o.workspaceId);
  const headers = {
    'x-api-key': o.adminKey,
    'anthropic-version': API_VERSION,
    'anthropic-beta': ANALYTICS_BETA,
    'user-agent': USER_AGENT,
    accept: 'application/json',
  };
  const ctx: HttpCtx = { fetchFn: o.fetchFn, headers, timeoutMs: o.timeoutMs, retries: o.retries, sleep: o.sleep };
  for (let attempt = 0; attempt < 2; attempt += 1) {
    let micro = 0;
    let refreshed: unknown = null;
    let rows = 0;
    let page: string | null = null;
    try {
      for (let n = 0; n < o.maxPages; n += 1) {
        const q = new URLSearchParams(params);
        if (page) q.set('page', page);
        const body = await getJson(ctx, `${o.baseUrl}/v1/organizations/analytics/cost?${q}`);
        const data = Array.isArray(body.data) ? body.data : null;
        if (!data) throw new CostError('response has no data array');
        micro += sumCents(data.map((row) => asObj(row)?.cost));
        rows += data.length;
        refreshed = body.data_refreshed_at ?? refreshed;
        if (body.has_more !== true) {
          if (rows === 0 && refreshed === null) {
            // Documented: nothing has landed yet for any part of the range.
            return { providerMicro: 0, asOf: isoSeconds(start), source: 'analytics', detail: 'no data yet for this month' };
          }
          if (typeof refreshed !== 'string' || Number.isNaN(Date.parse(refreshed))) throw new CostError('data_refreshed_at missing');
          const asOf = Math.min(Date.parse(refreshed), end);
          return { providerMicro: micro, asOf: isoSeconds(asOf), source: 'analytics', detail: `${rows} row(s)` };
        }
        page = typeof body.next_page === 'string' ? body.next_page : null;
        if (!page) throw new CostError('has_more without next_page');
      }
      throw new CostError(`more than ${o.maxPages} pages`);
    } catch (err) {
      // 410: the cursor expired because the data refreshed mid-read. Start again once.
      if (err instanceof CostError && err.status === 410 && attempt === 0) continue;
      throw err;
    }
  }
  throw new CostError('cursor expired twice');
}

async function legacyCost(o: Resolved): Promise<ProviderCost> {
  const start = monthStartMs(o.now);
  const midnight = Date.UTC(o.now.getUTCFullYear(), o.now.getUTCMonth(), o.now.getUTCDate());
  if (midnight <= start) return { providerMicro: 0, asOf: isoSeconds(start), source: 'legacy', detail: 'no complete day yet this month' };
  const params = new URLSearchParams({ starting_at: isoSeconds(start), ending_at: isoSeconds(midnight), bucket_width: '1d', limit: '31' });
  if (o.workspaceId) {
    params.append('workspace_ids[]', o.workspaceId);
    // Split rows by workspace so the strict filter below works even if the server ignores the filter.
    params.append('group_by[]', 'workspace_id');
  }
  const headers = { 'x-api-key': o.adminKey, 'anthropic-version': API_VERSION, 'user-agent': USER_AGENT, accept: 'application/json' };
  const ctx: HttpCtx = { fetchFn: o.fetchFn, headers, timeoutMs: o.timeoutMs, retries: o.retries, sleep: o.sleep };
  let micro = 0;
  let page: string | null = null;
  for (let n = 0; n < o.maxPages; n += 1) {
    const q = new URLSearchParams(params);
    if (page) q.set('page', page);
    const body = await getJson(ctx, `${o.baseUrl}/v1/organizations/cost_report?${q}`);
    if (!Array.isArray(body.data)) throw new CostError('response has no data array');
    for (const bucket of body.data) {
      const results = asObj(bucket)?.results;
      if (!Array.isArray(results)) throw new CostError('bucket without results');
      // Strict: a null workspace_id is the Default workspace (or an ungrouped total), never "this one".
      const mine = results.filter((r) => !o.workspaceId || asObj(r)?.workspace_id === o.workspaceId);
      micro += sumCents(mine);
    }
    if (body.has_more !== true) {
      // Daily buckets stop at the last UTC midnight, so that is where the figure is complete.
      return { providerMicro: micro, asOf: isoSeconds(midnight), source: 'legacy', detail: `${body.data.length} day bucket(s) on the last page` };
    }
    page = typeof body.next_page === 'string' ? body.next_page : null;
    if (!page) throw new CostError('has_more without next_page');
  }
  throw new CostError(`more than ${o.maxPages} pages`);
}

/** Month-to-date cost for the current UTC month. Never throws: failures come back with providerMicro null. */
export async function fetchMonthToDateCost(options: FetchCostOptions): Promise<ProviderCost> {
  const o = {
    adminKey: options.adminKey,
    workspaceId: options.workspaceId ?? null,
    now: options.now ?? new Date(),
    fetchFn: options.fetchFn ?? (globalThis.fetch as unknown as FetchFn),
    baseUrl: options.baseUrl ?? API_BASE,
    timeoutMs: options.timeoutMs ?? 20_000,
    maxPages: options.maxPages ?? 50,
    retries: options.retries ?? 3,
    sleep: options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms))),
  };
  const source = options.legacy ? 'legacy' : 'analytics';
  try {
    return options.legacy ? await legacyCost(o) : await analyticsCost(o);
  } catch (err) {
    return { providerMicro: null, asOf: null, source, detail: err instanceof Error ? err.message : String(err) };
  }
}

export interface RunOptions {
  argv: string[];
  env: Record<string, string | undefined>;
  fetchFn?: FetchFn;
  now?: Date;
  /** Injected by tests to skip real backoff waits. */
  sleep?: (ms: number) => Promise<void>;
  /** Opens the ledger; defaults to SqliteLedger. Injected by tests. */
  openGuard?: (sqlitePath: string, now: () => Date) => Promise<SpendGuard> | SpendGuard;
}

export interface RunResult {
  exitCode: number;
  output: Record<string, unknown>;
}

async function defaultGuard(path: string, now: () => Date): Promise<SpendGuard> {
  const { SqliteLedger } = await import('../src/sqlite-ledger.ts');
  // Reconcile never prices anything and never admits work, so an empty registry and zero limits are fine here.
  return new SpendGuard({ ledger: new SqliteLedger(path), prices: createPriceRegistry({}), limits: { hardMicro: 0, stopMicro: 0, emergencyMicro: 0, softMicro: 0 }, now });
}

export async function runReconcile(opts: RunOptions): Promise<RunResult> {
  let sqlite: string | null = null;
  let workspace: string | null = opts.env.ANTHROPIC_WORKSPACE_ID ?? null;
  let legacy = false;
  let dryRun = false;
  let lagMinutes = 60;
  const a = opts.argv;
  for (let i = 0; i < a.length; i += 1) {
    const next = () => {
      const v = a[++i];
      if (v === undefined) throw new Error(`${a[i - 1]} needs a value`);
      return v;
    };
    if (a[i] === '--sqlite') sqlite = next();
    else if (a[i] === '--workspace') workspace = next();
    else if (a[i] === '--legacy') legacy = true;
    else if (a[i] === '--dry-run') dryRun = true;
    else if (a[i] === '--lag-minutes') {
      lagMinutes = Number(next());
      if (!Number.isSafeInteger(lagMinutes) || lagMinutes < 0 || lagMinutes > 24 * 60) throw new Error('--lag-minutes must be 0..1440');
    } else throw new Error(`unknown argument ${a[i]}`);
  }
  const adminKey = opts.env.ANTHROPIC_ADMIN_KEY;
  if (!adminKey) {
    // With --sqlite this is a scheduled job that lost its secret: fail, so the scheduler shows it.
    return {
      exitCode: sqlite ? 2 : 0,
      output: { status: 'not_configured', detail: `ANTHROPIC_ADMIN_KEY is not set; nothing was changed${sqlite ? ' (no reconcile ran for this ledger)' : ''}` },
    };
  }
  if (!dryRun && !sqlite) throw new Error('pass --sqlite <path> (or --dry-run)');
  const now = opts.now ?? new Date();
  const cost = await fetchMonthToDateCost({ adminKey, workspaceId: workspace, now, fetchFn: opts.fetchFn, legacy, sleep: opts.sleep });
  const base = { source: cost.source, workspace: workspace ?? 'all workspaces', providerMicro: cost.providerMicro, providerAsOf: cost.asOf, detail: cost.detail };
  if (dryRun) return { exitCode: 0, output: { status: 'dry_run', ...base } };
  const guard = await (opts.openGuard ?? defaultGuard)(sqlite!, () => now);
  const asOf = cost.asOf ? new Date(Date.parse(cost.asOf) - lagMinutes * 60_000) : undefined;
  const result: ReconcileResult = await guard.reconcile(cost.providerMicro, { asOf, note: `${cost.source}: ${cost.detail}` });
  guard.ledger.close?.();
  return { exitCode: result.status === 'healthy' ? 0 : 1, output: { ...base, ...result } };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runReconcile({ argv: process.argv.slice(2), env: process.env })
    .then(({ exitCode, output }) => {
      console.log(JSON.stringify(output, null, 2));
      process.exitCode = exitCode;
    })
    .catch((err: unknown) => {
      console.error(err instanceof Error ? err.message : String(err));
      process.exitCode = 2;
    });
}
