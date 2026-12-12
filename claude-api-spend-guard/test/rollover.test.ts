import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { auditLedger } from '../src/audit.ts';
import { LEDGER_KINDS, SMALL, makeGuard } from './helpers.ts';

const HOUR = 3_600_000;
const usage = (output: number) => [{ model: 'claude-opus-5-5', usage: { input_tokens: 0, output_tokens: output } }];

for (const kind of LEDGER_KINDS) {
  describe(`month rollover on the ${kind} ledger`, () => {
    test('R1: the first operation of a UTC month opens it; a clock stepping back never reopens the old one', async () => {
      const { guard, clock } = makeGuard(kind);
      clock.set('2026-03-31T23:59:59.000Z');
      assert.equal((await guard.summary()).monthKey, '2026-03');
      clock.set('2026-04-01T00:00:00.000Z');
      assert.equal((await guard.summary()).monthKey, '2026-04');
      clock.set('2026-03-31T23:00:00.000Z'); // NTP step backwards
      assert.equal((await guard.summary()).monthKey, '2026-04');
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL });
      assert.ok(r.ok && r.reservation.monthKey === '2026-04');
    });

    test('R2 + R3: an open hold carries into the new month and stays in its own month', async () => {
      const { guard, clock, ledger } = makeGuard(kind);
      clock.set('2026-03-15T00:00:00.000Z');
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      clock.set('2026-04-01T00:00:01.000Z');
      const s = await guard.summary();
      assert.equal(s.monthKey, '2026-04');
      assert.equal(s.reservedMicro, 14_600);
      assert.equal((await guard.getReservation(r.reservation.id))?.monthKey, '2026-03');
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('R4: a settle after rollover removes the hold everywhere; a non-straddler charges only its own month', async () => {
      const { guard, clock, ledger } = makeGuard(kind, { staleReservedMs: 30 * 24 * HOUR });
      clock.set('2026-03-15T00:00:00.000Z');
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      clock.set('2026-04-02T00:00:00.000Z');
      await guard.summary();
      await guard.commit(r.reservation.id, usage(100));
      const april = await guard.summary();
      assert.equal(april.reservedMicro, 0);
      assert.equal(april.committedMicro, 0);
      const march = await ledger.transaction((tx) => tx.getMonth('2026-03'));
      assert.equal(march?.committedMicro, 2_000);
      assert.equal(march?.reservedMicro, 0);
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('R4: a straddler (reserved within 25h of month end) is charged to both months', async () => {
      const { guard, clock, ledger } = makeGuard(kind);
      clock.set('2026-03-31T20:00:00.000Z');
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL });
      assert.ok(r.ok);
      clock.set('2026-04-01T00:10:00.000Z');
      await guard.commit(r.reservation.id, usage(100));
      const april = await guard.summary();
      assert.equal(april.committedMicro, 2_000);
      const march = await ledger.transaction((tx) => tx.getMonth('2026-03'));
      assert.equal(march?.committedMicro, 2_000);
      // The provider may bill it in either month, so April reconcile counts it in the upper bound only.
      const rec = await guard.reconcile(2_000);
      assert.equal(rec.status, 'healthy');
      assert.equal(rec.lowerMicro, 0);
      assert.equal(rec.upperMicro, 2_000);
      assert.deepEqual(await auditLedger(ledger), []);
    });

    test('R5: owner limit, pause, fail-closed and unhealthy reconciliation carry; spend limit does not; cool-down only while unexpired', async () => {
      const { guard, clock } = makeGuard(kind);
      clock.set('2026-03-31T23:30:00.000Z');
      await guard.setOwnerLimit('3');
      await guard.recordProviderLimit('spend_limit');
      await guard.recordProviderLimit('rate_limit', 20 * 60_000); // until 23:50
      clock.set('2026-04-01T00:00:00.000Z');
      let s = await guard.summary();
      assert.equal(s.ownerLimitMicro, 3_000_000);
      assert.equal(s.spendLimitAt, null);
      assert.equal(s.cooldownUntil, null);
      assert.equal(s.mode, 'normal');

      await guard.recordProviderLimit('rate_limit', 30 * 60_000); // until 00:30 on April 1
      await guard.setPaused(true);
      await guard.reconcile(null);
      await guard.tripFailClosed('manual', 'drill');
      clock.set('2026-05-01T00:00:00.000Z');
      s = await guard.summary();
      assert.equal(s.paused, true);
      assert.equal(s.failClosed?.reason, 'manual');
      assert.equal(s.reconciliation.status, 'unavailable');
      assert.equal(s.cooldownUntil, null);
    });

    test('R5: an unexpired cool-down crosses the month boundary', async () => {
      const { guard, clock } = makeGuard(kind);
      clock.set('2026-03-31T23:59:00.000Z');
      await guard.recordProviderLimit('rate_limit', 5 * 60_000);
      clock.set('2026-04-01T00:01:00.000Z');
      const r = await guard.reserve({ jobId: 'a', priority: 3, cost: SMALL });
      assert.equal(!r.ok && r.reason, 'rate_limited');
    });

    test('R6: sweepStale never frees money', async () => {
      const { guard, clock, ledger } = makeGuard(kind);
      const r = await guard.reserve({ jobId: 'a', priority: 0, cost: SMALL });
      const b = await guard.reserve({ jobId: 'b', priority: 0, cost: SMALL, batch: true });
      assert.ok(r.ok && b.ok);
      clock.advance(HOUR + 1);
      assert.deepEqual(await guard.sweepStale(), { markedUncertain: 1, committedMax: 0 }); // the batch job has 30h
      clock.advance(24 * HOUR + 1);
      assert.deepEqual(await guard.sweepStale(), { markedUncertain: 0, committedMax: 1 });
      clock.advance(6 * HOUR);
      assert.deepEqual(await guard.sweepStale(), { markedUncertain: 1, committedMax: 0 });
      const s = await guard.summary();
      assert.equal(s.committedMicro, 14_600);
      assert.equal(s.reservedMicro, b.ok ? b.reservation.maxMicro : -1);
      assert.deepEqual(await auditLedger(ledger), []);
    });
  });
}
