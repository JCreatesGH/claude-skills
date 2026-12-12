import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { auditLedger } from '../src/audit.ts';
import { resolveLimits } from '../src/guard.ts';
import { LEDGER_KINDS, LIMITS, SMALL, makeGuard } from './helpers.ts';

/** A job whose worst case is exactly `dollars` (Opus 5.5 output at $20/MTok, no input). */
const costOf = (dollars: number) => ({ model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: dollars * 50_000 });

test('resolveLimits only lowers, and garbage resolves to zero', () => {
  assert.deepEqual(resolveLimits({ hardMicro: 10, stopMicro: 20, emergencyMicro: 30, softMicro: 40 }), { hardMicro: 10, stopMicro: 10, emergencyMicro: 10, softMicro: 10 });
  assert.deepEqual(resolveLimits(LIMITS, 5_000_000), { hardMicro: 10_000_000, stopMicro: 5_000_000, emergencyMicro: 5_000_000, softMicro: 4_000_000 });
  assert.deepEqual(resolveLimits({ hardMicro: Number.NaN, stopMicro: -1, emergencyMicro: 1.5, softMicro: 3 } as never), { hardMicro: 0, stopMicro: 0, emergencyMicro: 0, softMicro: 0 });
});

for (const kind of LEDGER_KINDS) {
  describe(`SpendGuard on the ${kind} ledger`, () => {
    test('reserve then commit books the actual cost and frees the hold', async () => {
      const { guard, ledger } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      assert.equal(r.reservation.maxMicro, 14_600);
      const c = await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 900, output_tokens: 100 } }], { requestId: 'req_1' });
      assert.ok(c.ok);
      assert.equal(c.chargedMicro, 5_600);
      assert.equal(c.overcharge, false);
      const s = await guard.summary();
      assert.equal(s.committedMicro, 5_600);
      assert.equal(s.reservedMicro, 0);
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('commit is exactly-once', async () => {
      const { guard } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      const usage = [{ model: 'claude-opus-5-5', usage: { input_tokens: 900, output_tokens: 100 } }];
      await guard.commit(r.reservation.id, usage);
      const again = await guard.commit(r.reservation.id, usage);
      assert.ok(again.ok && again.alreadySettled);
      assert.equal((await guard.summary()).committedMicro, 5_600);
    });

    test('one reservation per job id: a duplicate is refused and points at the original', async () => {
      const { guard } = makeGuard(kind);
      const first = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(first.ok);
      await guard.release(first.reservation.id);
      const dup = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.equal(dup.ok, false);
      assert.equal(!dup.ok && dup.reason, 'duplicate');
      assert.equal(!dup.ok && dup.reason === 'duplicate' && dup.reservation.id, first.reservation.id);
    });

    test('priority bands: low priority stops at the soft line, top priority at the stop line', async () => {
      const { guard } = makeGuard(kind);
      assert.ok((await guard.reserve({ jobId: 'a', priority: 0, cost: costOf(4) })).ok); // exactly the $4 soft line
      const low = await guard.reserve({ jobId: 'b', priority: 1, cost: costOf(1) });
      assert.equal(!low.ok && low.reason, 'budget');
      assert.equal(!low.ok && low.mode, 'conserve');
      assert.ok((await guard.reserve({ jobId: 'c', priority: 2, cost: costOf(2) })).ok); // up to $6
      assert.equal((await guard.reserve({ jobId: 'd', priority: 2, cost: costOf(1) })).ok, false);
      assert.ok((await guard.reserve({ jobId: 'e', priority: 3, cost: costOf(2) })).ok); // up to $8
      const over = await guard.reserve({ jobId: 'f', priority: 9, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: 1 } });
      assert.equal(!over.ok && over.reason, 'budget');
      assert.equal((await guard.summary()).mode, 'exhausted');
    });

    test('release only frees a reserved hold; uncertain needs finalizeUncertain', async () => {
      const { guard, ledger } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      assert.equal(await guard.markUncertain(r.reservation.id, 'timeout'), true);
      assert.equal(await guard.release(r.reservation.id), false);
      assert.equal((await guard.summary()).reservedMicro, 14_600);
      assert.equal(await guard.finalizeUncertain(r.reservation.id, 'committed_max'), true);
      const s = await guard.summary();
      assert.equal(s.reservedMicro, 0);
      assert.equal(s.committedMicro, 14_600);
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('a late result settles an uncertain reservation at its real cost', async () => {
      const { guard } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      await guard.markUncertain(r.reservation.id);
      const c = await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 10, output_tokens: 10 } }]);
      assert.ok(c.ok && c.chargedMicro === 240);
      assert.equal((await guard.summary()).reservedMicro, 0);
    });

    test('overcharge is booked in full and trips fail-closed', async () => {
      const { guard } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      const c = await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 1000, output_tokens: 5000 } }]);
      assert.ok(c.ok && c.overcharge);
      const s = await guard.summary();
      assert.equal(s.committedMicro, 104_000);
      assert.equal(s.mode, 'fail_closed');
      assert.equal(s.failClosed?.reason, 'overcharge');
      const next = await guard.reserve({ jobId: 'job-2', priority: 3, cost: SMALL });
      assert.equal(!next.ok && next.reason, 'fail_closed');
    });

    test('an unpriced answering model charges at least the hold and trips pricing_unknown', async () => {
      const { guard } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      const c = await guard.commit(r.reservation.id, [{ model: 'claude-mystery-1', usage: { input_tokens: 1, output_tokens: 1 } }]);
      assert.ok(c.ok && c.chargedMicro === 14_600);
      assert.equal((await guard.summary()).failClosed?.reason, 'pricing_unknown');
    });

    test('a charge for a released reservation is booked and trips ledger_error', async () => {
      const { guard, ledger } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'job-1', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      await guard.release(r.reservation.id);
      const c = await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 900, output_tokens: 100 } }]);
      assert.ok(c.ok && c.chargedMicro === 5_600);
      const s = await guard.summary();
      assert.equal(s.committedMicro, 5_600);
      assert.equal(s.failClosed?.reason, 'ledger_error');
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('fail-closed keeps the first cause and clears only after a healthy reconcile made after the trip', async () => {
      const { guard, clock } = makeGuard(kind);
      await guard.tripFailClosed('manual', 'first');
      await guard.tripFailClosed('overcharge', 'second');
      assert.equal((await guard.summary()).failClosed?.reason, 'manual');
      assert.equal((await guard.clearFailClosed('try')).ok, false);
      clock.advance(1000);
      const rec = await guard.reconcile(0);
      assert.equal(rec.status, 'healthy');
      assert.equal((await guard.clearFailClosed('checked the console')).ok, true);
      assert.equal((await guard.summary()).mode, 'normal');
    });

    test('pause and owner limit (rounded down, never above the stop line)', async () => {
      const { guard } = makeGuard(kind);
      await guard.setPaused(true);
      assert.equal((await guard.reserve({ jobId: 'a', priority: 3, cost: SMALL }) as { reason?: string }).reason, 'paused');
      await guard.setPaused(false);
      assert.equal(await guard.setOwnerLimit('1.0000019'), 1_000_001);
      assert.equal(await guard.setOwnerLimit('999'), LIMITS.stopMicro);
      await guard.setOwnerLimit('1');
      assert.ok((await guard.reserve({ jobId: 'a', priority: 3, cost: costOf(1) })).ok);
      assert.equal((await guard.reserve({ jobId: 'b', priority: 3, cost: { model: 'claude-opus-5-5', inputTokens: 0, maxOutputTokens: 1 } })).ok, false);
      await assert.rejects(guard.setOwnerLimit('ten dollars'), TypeError);
    });

    test('rate limit: cool-down is clamped, only ever extended, and ends on its own', async () => {
      const { guard, clock } = makeGuard(kind);
      await guard.recordProviderLimit('rate_limit', 30_000);
      await guard.recordProviderLimit('rate_limit', 5_000); // shorter: ignored
      let r = await guard.reserve({ jobId: 'a', priority: 3, cost: SMALL });
      assert.equal(!r.ok && r.reason, 'rate_limited');
      assert.equal(!r.ok && r.reason === 'rate_limited' && r.retryAfterMs, 30_000);
      clock.advance(30_001);
      r = await guard.reserve({ jobId: 'b', priority: 3, cost: SMALL });
      assert.ok(r.ok);
      await guard.recordProviderLimit('rate_limit', 10 * 3_600_000); // clamped to 1 hour
      clock.advance(3_600_001);
      assert.ok((await guard.reserve({ jobId: 'c', priority: 3, cost: SMALL })).ok);
    });

    test('provider spend limit blocks until the next UTC month', async () => {
      const { guard, clock } = makeGuard(kind);
      await guard.recordProviderLimit('spend_limit');
      clock.advance(10 * 24 * 3_600_000);
      assert.equal((await guard.reserve({ jobId: 'a', priority: 3, cost: SMALL }) as { reason?: string }).reason, 'provider_spend_limit');
      clock.set('2026-04-01T00:00:00.000Z');
      assert.ok((await guard.reserve({ jobId: 'b', priority: 3, cost: SMALL })).ok);
    });

    test('clearProviderSpendLimit lifts a spend-limit or billing block early, with a note', async () => {
      const { guard } = makeGuard(kind);
      assert.deepEqual(await guard.clearProviderSpendLimit('nothing to clear'), { ok: true, detail: 'no provider spend limit recorded' });
      await guard.recordProviderLimit('billing', null, '402 billing_error');
      assert.equal((await guard.summary()).mode, 'provider_spend_limit');
      assert.equal((await guard.clearProviderSpendLimit('')).ok, false);
      assert.equal((await guard.summary()).mode, 'provider_spend_limit', 'an empty note changes nothing');
      assert.equal((await guard.clearProviderSpendLimit('raised the workspace limit')).ok, true);
      const s = await guard.summary();
      assert.equal(s.spendLimitAt, null);
      assert.equal(s.mode, 'normal');
      assert.ok((await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL })).ok);
      const events = await guard.ledger.transaction((tx) => tx.listEvents(10));
      assert.ok(events.some((e) => e.kind === 'provider_spend_limit_cleared'));
    });

    test('reconcile: healthy inside tolerance, discrepancy trips, a missing figure blocks', async () => {
      const { guard, clock } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: costOf(1) });
      assert.ok(r.ok);
      await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: 25_000 } }]); // $0.50
      clock.advance(60_000);
      let rec = await guard.reconcile(540_000); // within $0.05
      assert.equal(rec.status, 'healthy');
      assert.equal(rec.lowerMicro, 500_000);
      assert.equal((await guard.summary()).spentMicro, 540_000); // provider figure is higher, so it wins
      rec = await guard.reconcile(null);
      assert.equal(rec.status, 'unavailable');
      assert.equal((await guard.reserve({ jobId: 'b', priority: 3, cost: SMALL }) as { reason?: string }).reason, 'reconciliation');
      rec = await guard.reconcile(500_000);
      assert.equal(rec.status, 'healthy');
      assert.ok((await guard.reserve({ jobId: 'c', priority: 3, cost: SMALL })).ok);
      rec = await guard.reconcile(2_000_000); // far above anything the ledger can explain
      assert.equal(rec.status, 'discrepancy');
      assert.equal((await guard.summary()).failClosed?.reason, 'reconciliation');
    });

    test('reconcile lower bound only counts charges up to asOf', async () => {
      const { guard, clock } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: costOf(1) });
      assert.ok(r.ok);
      const before = clock.now().toISOString();
      clock.advance(60_000);
      await guard.commit(r.reservation.id, [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: 25_000 } }]);
      const rec = await guard.reconcile(0, { asOf: before });
      assert.equal(rec.status, 'healthy');
      assert.equal(rec.lowerMicro, 0);
      assert.equal(rec.upperMicro, 500_000);
    });

    test('reconciliationMaxAgeMs refuses work until a recent healthy reconcile exists', async () => {
      const { guard, clock } = makeGuard(kind, { reconciliationMaxAgeMs: 6 * 3_600_000 });
      assert.equal((await guard.reserve({ jobId: 'a', priority: 3, cost: SMALL }) as { reason?: string }).reason, 'reconciliation_stale');
      await guard.reconcile(0);
      assert.ok((await guard.reserve({ jobId: 'b', priority: 3, cost: SMALL })).ok);
      clock.advance(6 * 3_600_000 + 1);
      assert.equal((await guard.reserve({ jobId: 'c', priority: 3, cost: SMALL }) as { reason?: string }).reason, 'reconciliation_stale');
    });

    test('pricing problems refuse the reservation without touching the ledger', async () => {
      const { guard } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: { model: 'claude-mystery-1', inputTokens: 1, maxOutputTokens: 1 } });
      assert.equal(!r.ok && r.reason, 'pricing_unknown');
      const bad = await guard.reserve({ jobId: 'b', priority: -1, cost: SMALL });
      assert.equal(!bad.ok && bad.reason, 'invalid');
      assert.equal((await guard.summary()).reservedMicro, 0);
    });

    test('fallback worst cases are summed into one hold and settled from per-attempt charges', async () => {
      const { guard, ledger } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: [SMALL, { ...SMALL, model: 'claude-opus-4-8' }] });
      assert.ok(r.ok);
      assert.equal(r.reservation.maxMicro, 14_600 + Math.ceil(1150 * 5 + 500 * 25));
      const c = await guard.commit(r.reservation.id, [
        { model: 'claude-opus-5-5', usage: { input_tokens: 1000, output_tokens: 0 } },
        { model: 'claude-opus-4-8', usage: { input_tokens: 1000, output_tokens: 200 } },
      ]);
      assert.ok(c.ok && c.chargedMicro === 4_000 + 5_000 + 5_000);
      assert.deepEqual(await auditLedger(ledger), []);
    });
  });
}
