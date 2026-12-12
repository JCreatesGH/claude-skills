/**
 * Seeded random-interleaving property tests (no fast-check). A failure prints the seed and step;
 * rerun one case with SPEND_GUARD_SEED=<seed> node --test test/property.test.ts
 *
 * Part A drives the guard directly through random operations across month boundaries.
 * Part B fires many concurrent gateway calls at a fake provider that answers in a random order.
 * Both check after every step: spent + reserved <= stop line, the ledger audit is clean, and the
 * guard never tripped fail-closed (the generators never overcharge).
 */
import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { auditTx } from '../src/audit.ts';
import { SpendGateway } from '../src/gateway.ts';
import { resolveLimits, spentMicro, type Charge, type SpendGuard } from '../src/guard.ts';
import { MemoryLedger, type LedgerTx } from '../src/ledger.ts';
import type { CacheTtl, WorstCaseInput } from '../src/price-registry.ts';
import type { ProviderClient, ProviderMessage } from '../src/provider.ts';
import { LIMITS, makeGuard, makeLedger, sdkError, type LedgerKind } from './helpers.ts';

/** mulberry32: tiny, fast, good enough to shuffle test operations. */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const HOUR = 3_600_000;
const MODELS = ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'] as const;
const FALLBACK = 'claude-opus-4-8';
const FIXED = process.env.SPEND_GUARD_SEED ? [Number(process.env.SPEND_GUARD_SEED)] : null;
const seeds = (base: number, n: number) => FIXED ?? Array.from({ length: n }, (_, i) => base + i);

async function checkInvariants(tx: LedgerTx, where: string): Promise<void> {
  const stop = resolveLimits(LIMITS).stopMicro;
  for (const m of await tx.listMonths()) {
    assert.ok(spentMicro(m) + m.reservedMicro <= stop, `${where}: month ${m.monthKey} spent ${spentMicro(m)} + reserved ${m.reservedMicro} > stop ${stop}`);
    assert.equal(m.failClosedReason, null, `${where}: fail-closed (${m.failClosedReason}) ${m.failClosedNote}`);
  }
  assert.deepEqual(await auditTx(tx), [], `${where}: audit`);
}

interface Plan {
  jobId: string;
  costs: WorstCaseInput[];
}

/** Usage that can never exceed the worst case the plan reserved. */
function usageWithin(r: () => number, c: WorstCaseInput): Charge['usage'] {
  const prompt = Math.floor(r() * (c.inputTokens + 1));
  const cached = c.cache && c.cache !== 'none';
  let read = 0;
  let write5 = 0;
  let write1 = 0;
  if (cached) {
    read = Math.floor(r() * (prompt + 1));
    const writes = Math.floor(r() * (prompt - read + 1));
    if (c.cacheTtl === '5m') write5 = writes;
    else {
      write5 = Math.floor(r() * (writes + 1));
      write1 = writes - write5;
    }
  }
  const input = prompt - read - write5 - write1;
  const out = Math.floor(r() * (c.maxOutputTokens + 1));
  const usage: Charge['usage'] = { input_tokens: input, output_tokens: out, cache_read_input_tokens: read, cache_creation_input_tokens: write5 + write1 };
  if (r() < 0.7) usage.cache_creation = { ephemeral_5m_input_tokens: write5, ephemeral_1h_input_tokens: write1 };
  else if (write5 > 0) {
    // Without the split everything is priced at the 1h rate, which a 5m reservation does not cover.
    usage.cache_creation = { ephemeral_5m_input_tokens: write5, ephemeral_1h_input_tokens: write1 };
  }
  return usage;
}

function randomCosts(r: () => number): WorstCaseInput[] {
  const model = MODELS[Math.floor(r() * MODELS.length)]!;
  const cacheRoll = r();
  const cache = cacheRoll < 0.6 ? 'none' : 'write';
  const ttls: CacheTtl[] = ['5m', '1h', 'unknown'];
  const base: WorstCaseInput = {
    model,
    inputTokens: Math.floor(r() < 0.1 ? r() * 150_000 : r() * 8_000),
    maxOutputTokens: 1 + Math.floor(r() < 0.1 ? r() * 30_000 : r() * 2_000),
    cache,
    cacheTtl: cache === 'none' ? undefined : ttls[Math.floor(r() * ttls.length)],
  };
  return model === 'claude-opus-5-5' && r() < 0.2 ? [base, { ...base, model: FALLBACK }] : [base];
}

async function runGuardCase(kind: LedgerKind, seed: number, steps: number, coverage: Map<string, number>): Promise<void> {
  const r = rng(seed);
  const pick = <T>(xs: T[]): T | undefined => (xs.length ? xs[Math.floor(r() * xs.length)] : undefined);
  const hit = (k: string) => coverage.set(k, (coverage.get(k) ?? 0) + 1);
  const { guard, clock, ledger } = makeGuard(kind);
  clock.set('2026-03-20T00:00:00.000Z');
  clock.advance(Math.floor(r() * 11 * 24 * HOUR));
  const plans = new Map<string, Plan>();
  let jobSeq = 0;

  // Start from a random amount already spent this month.
  const startDollars = [0, 3.9, 5.9, 7.9][Math.floor(r() * 4)]!;
  if (startDollars > 0) {
    const tokens = Math.round(startDollars * 50_000);
    const res = await guard.reserve({ jobId: 'seed-spend', priority: 3, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: tokens, safety: 1 } });
    assert.ok(res.ok, `seed ${seed}: seeding spend`);
    await guard.commit(res.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: tokens } }]);
  }

  for (let step = 0; step < steps; step += 1) {
    const where = `${kind} seed ${seed} step ${step}`;
    const roll = r();
    const open = await guard.listOpenReservations();
    const reserved = open.filter((x) => x.status === 'reserved');
    const uncertain = open.filter((x) => x.status === 'uncertain');
    const before = (await guard.summary()).monthKey;

    if (roll < 0.34) {
      const reuse = r() < 0.05 && plans.size > 0;
      const jobId = reuse ? pick([...plans.keys()])! : `job-${seed}-${++jobSeq}`;
      const costs = randomCosts(r);
      const batch = r() < 0.1;
      const res = await guard.reserve({ jobId, priority: Math.floor(r() * 4), cost: costs.map((c) => ({ ...c, batch })), batch });
      if (res.ok) {
        plans.set(jobId, { jobId, costs });
        hit('reserve_ok');
      } else hit(`reserve_${res.reason}`);
    } else if (roll < 0.56) {
      const target = pick(r() < 0.8 ? reserved : uncertain);
      if (target) {
        const plan = plans.get(target.jobId)!;
        const charges = plan.costs.map((c) => ({ model: c.model, usage: usageWithin(r, c) }));
        const res = await guard.commit(target.id, r() < 0.3 ? charges.slice(-1) : charges);
        assert.ok(res.ok && !res.overcharge, `${where}: commit overcharged`);
        hit(target.status === 'uncertain' ? 'late_commit' : 'commit');
        if (target.monthKey !== before) hit('settled_after_rollover');
      }
    } else if (roll < 0.64) {
      const target = pick(reserved);
      if (target && (await guard.markUncertain(target.id, 'random timeout'))) hit('uncertain');
    } else if (roll < 0.72) {
      const target = pick(reserved);
      if (target && (await guard.release(target.id))) hit('release');
    } else if (roll < 0.78) {
      const target = pick(uncertain);
      if (target) {
        const outcome = r() < 0.6 ? 'committed_max' : 'released_by_provider';
        if (await guard.finalizeUncertain(target.id, outcome)) hit(`finalize_${outcome}`);
      }
    } else if (roll < 0.83) {
      const s = await guard.sweepStale();
      if (s.markedUncertain) hit('sweep_uncertain');
      if (s.committedMax) hit('sweep_max');
    } else if (roll < 0.85) {
      await guard.recordProviderLimit('rate_limit', Math.floor(r() * 120_000));
      hit('rate_limit');
    } else if (roll < 0.87) {
      clock.advance(-Math.floor(r() * 2 * HOUR));
      hit('clock_back');
    } else {
      const span = r();
      clock.advance(span < 0.6 ? Math.floor(r() * 30 * 60_000) : span < 0.9 ? Math.floor(r() * 12 * HOUR) : Math.floor(r() * 9 * 24 * HOUR));
    }
    const after = (await guard.summary()).monthKey;
    if (after !== before) hit('month_crossed');
    await ledger.transaction((tx) => checkInvariants(tx, where));
  }
  const all = await ledger.transaction((tx) => tx.listCharges());
  if (all.some((c) => c.straddle && c.carriedThrough > c.monthKey)) hit('straddle_carried');
  ledger.close?.();
}

describe('property: random guard operations across months', () => {
  for (const [kind, base, n, steps] of [['memory', 20261117, 40, 150], ['sqlite', 20261201, 12, 120]] as const) {
    test(`${kind} ledger, ${FIXED ? 1 : n} seeds x ${steps} steps`, async () => {
      const coverage = new Map<string, number>();
      for (const seed of seeds(base, n)) await runGuardCase(kind, seed, steps, coverage);
      if (!FIXED) {
        for (const k of ['reserve_ok', 'reserve_budget', 'reserve_duplicate', 'reserve_rate_limited', 'commit', 'late_commit', 'uncertain', 'release',
          'finalize_committed_max', 'finalize_released_by_provider', 'sweep_uncertain', 'sweep_max', 'month_crossed', 'settled_after_rollover', 'clock_back', 'straddle_carried']) {
          assert.ok((coverage.get(k) ?? 0) > 0, `operation "${k}" never happened; the generator lost coverage (${JSON.stringify(Object.fromEntries(coverage))})`);
        }
      }
    });
  }
});

/** A provider whose calls wait until the test driver settles them, in a seeded random order. */
function randomOrderClient(r: () => number) {
  const pending: Array<{ body: Record<string, unknown>; resolve: (m: ProviderMessage) => void; reject: (e: unknown) => void }> = [];
  const client: ProviderClient = {
    async countTokens(body) {
      await new Promise((res) => setTimeout(res, Math.floor(r() * 3)));
      return Number(/n=(\d+)/.exec(JSON.stringify(body.messages))?.[1] ?? 0);
    },
    createMessage(body) {
      return new Promise((resolve, reject) => pending.push({ body, resolve, reject }));
    },
  };
  const settleOne = (): boolean => {
    if (pending.length === 0) return false;
    const [p] = pending.splice(Math.floor(r() * pending.length), 1);
    const counted = Number(/n=(\d+)/.exec(JSON.stringify(p!.body.messages))?.[1] ?? 0);
    const max = Number(p!.body.max_tokens);
    const usage = { input_tokens: Math.floor(r() * (counted + 1)), output_tokens: Math.floor(r() * (max + 1)) };
    const roll = r();
    if (roll < 0.55) p!.resolve({ model: String(p!.body.model), stop_reason: 'end_turn', content: [{ type: 'text', text: 'ok' }], usage, _request_id: 'req' });
    else if (roll < 0.62) p!.resolve({ model: String(p!.body.model), stop_reason: 'refusal', content: [], usage });
    else if (roll < 0.7) p!.reject(sdkError(529, 'overloaded_error'));
    else if (roll < 0.76) p!.reject(sdkError(429, 'rate_limit_error', { headers: { 'retry-after': '0' } }));
    else if (roll < 0.84) p!.reject(Object.assign(new Error('timed out'), { name: 'APIConnectionTimeoutError' }));
    else if (roll < 0.92) p!.reject(Object.assign(new Error('Connection error.'), { name: 'APIConnectionError', cause: { code: 'ECONNREFUSED' } }));
    else p!.reject(sdkError(undefined, 'api_error'));
    return true;
  };
  return { client, settleOne, pending };
}

describe('property: concurrent gateway calls settled in random order', () => {
  test(`${FIXED ? 1 : 25} seeds x 40 concurrent calls`, async () => {
    for (const seed of seeds(7_000, 25)) {
      const r = rng(seed);
      let violation: string | null = null;
      const ledger = new MemoryLedger({
        // Random I/O-like pauses inside every transaction, so concurrent calls genuinely overlap.
        latency: () => new Promise((res) => (r() < 0.5 ? setImmediate(res) : res())),
        afterCommit: async (tx) => {
          try {
            await checkInvariants(tx, `gateway seed ${seed}`);
          } catch (err) {
            violation ??= err instanceof Error ? err.message : String(err);
          }
        },
      });
      const { guard, clock } = makeGuard('memory', { ledger });
      const { client, settleOne } = randomOrderClient(r);
      const gateway = new SpendGateway({ guard: guard as SpendGuard, client, maxConcurrent: 1 + Math.floor(r() * 6), timeoutMs: 60_000 });
      const calls = Array.from({ length: 40 }, (_, i) => {
        const counted = Math.floor(r() * 20_000);
        return gateway.call({
          jobId: `g-${seed}-${i}`,
          priority: Math.floor(r() * 4),
          body: {
            model: MODELS[Math.floor(r() * MODELS.length)]!,
            max_tokens: 1 + Math.floor(r() * 40_000),
            messages: [{ role: 'user', content: `n=${counted}` }],
          },
        });
      });
      let done = false;
      const all = Promise.all(calls).finally(() => { done = true; });
      while (!done) {
        await new Promise((res) => setTimeout(res, 0));
        if (r() < 0.7) settleOne();
        if (r() < 0.05) clock.advance(Math.floor(r() * 2 * 60_000));
      }
      const results = await all;
      assert.equal(violation, null, `seed ${seed}: ${violation}`);
      const charged = results.reduce((s, x) => s + (x.ok ? x.microUsd : x.microUsd ?? 0), 0);
      const s = await guard.summary();
      assert.equal(s.committedMicro, charged, `seed ${seed}: committed equals what the calls report`);
      assert.equal(s.failClosed, null);
      assert.equal(gateway.pendingSettlements, 0);
      assert.equal(gateway.inFlight, 0);
    }
  });
});

describe('property: reserves racing for the last dollars', () => {
  test(`${FIXED ? 1 : 20} seeds x 60 simultaneous reserves`, async () => {
    for (const seed of seeds(9_000, 20)) {
      const r = rng(seed);
      const ledger = new MemoryLedger({ latency: () => new Promise((res) => (r() < 0.5 ? setImmediate(res) : res())) });
      const { guard } = makeGuard('memory', { ledger });
      const results = await Promise.all(
        Array.from({ length: 60 }, (_, i) =>
          guard.reserve({ jobId: `race-${i % 55}`, priority: 3, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: 5_000 + Math.floor(r() * 20_000) } }),
        ),
      );
      const s = await guard.summary();
      assert.ok(s.reservedMicro <= LIMITS.stopMicro, `seed ${seed}: reserved ${s.reservedMicro} > stop`);
      assert.equal(s.reservedMicro, results.reduce((sum, x) => sum + (x.ok ? x.reservation.maxMicro : 0), 0));
      assert.equal(results.filter((x) => !x.ok && x.reason === 'duplicate').length >= 1, true, 'duplicate job ids are caught under contention');
      assert.deepEqual(await ledger.transaction((tx) => auditTx(tx)), []);
    }
  });
});

test('rng is deterministic', () => {
  const a = rng(42);
  const b = rng(42);
  for (let i = 0; i < 5; i += 1) assert.equal(a(), b());
  assert.notEqual(rng(1)(), rng(2)());
  assert.ok(makeLedger('memory'));
});
