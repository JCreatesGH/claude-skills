import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { auditLedger } from '../src/audit.ts';
import { EXAMPLE_PRICES } from '../src/example-prices.ts';
import { actualMicro } from '../src/price-registry.ts';
import { SpendGateway, type GatewayOptions } from '../src/gateway.ts';
import { MemoryLedger, type Ledger, type LedgerTx } from '../src/ledger.ts';
import type { ProviderClient, ProviderMessage } from '../src/provider.ts';
import { BODY, makeGuard, message, scriptedClient, sdkError } from './helpers.ts';

function setup(client: ProviderClient | null, extra: Partial<GatewayOptions> = {}, ledger?: Ledger) {
  const { guard, clock } = makeGuard('memory', ledger ? { ledger } : {});
  const alerts: string[] = [];
  const gateway = new SpendGateway({ guard, client, onAlert: (m) => alerts.push(m), ...extra });
  return { guard, clock, gateway, alerts };
}

/** A ledger whose transactions can be made to fail, to simulate a full disk or a dropped DB connection. */
class FaultyLedger implements Ledger {
  failing = false;
  readonly inner = new MemoryLedger();
  transaction<T>(fn: (tx: LedgerTx) => Promise<T>): Promise<T> {
    if (this.failing) return Promise.reject(new Error('simulated ledger outage'));
    return this.inner.transaction(fn);
  }
}

const waitFor = async (check: () => Promise<boolean>, ms = 2000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await check()) return;
    await new Promise((r) => setTimeout(r, 5));
  }
  throw new Error('condition not reached');
};

describe('SpendGateway outcomes', () => {
  test('success: counts tokens, reserves, dispatches, commits the real cost', async () => {
    const client = scriptedClient([message()]);
    const { gateway, guard } = setup(client);
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.ok(r.ok);
    assert.equal(r.text, 'hello');
    assert.equal(r.microUsd, 5_600);
    assert.equal(r.requestId, 'req_test');
    assert.equal((client.counted[0] as Record<string, unknown>).max_tokens, undefined, 'count_tokens body drops max_tokens');
    const s = await guard.summary();
    assert.equal(s.committedMicro, 5_600);
    assert.equal(s.reservedMicro, 0);
  });

  test('a refusal is billed: the usage is committed and the call reports refusal', async () => {
    const client = scriptedClient([message({ stop_reason: 'refusal', content: [], usage: { input_tokens: 1000, output_tokens: 3 } })]);
    const { gateway, guard } = setup(client);
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(r.ok, false);
    assert.equal(!r.ok && r.reason, 'refusal');
    assert.equal(!r.ok && r.microUsd, 4_060);
    assert.equal((await guard.summary()).committedMicro, 4_060);
  });

  test('billedRefusalCategories: an empty refusal outside the billed categories is released', async () => {
    const refusal = (category: string | null, content: unknown[] = []) => message({ stop_reason: 'refusal', stop_details: { category }, content, usage: { input_tokens: 1000, output_tokens: 0 } });
    const client = scriptedClient([refusal('cyber'), refusal('bio'), refusal(null), refusal('cyber', [{ type: 'text', text: 'partial' }])]);
    const { gateway, guard } = setup(client, { billedRefusalCategories: ['bio', 'frontier_llm', 'reasoning_extraction'] });
    const charged: number[] = [];
    for (const id of ['a', 'b', 'c', 'd']) {
      const r = await gateway.call({ jobId: id, body: BODY });
      assert.equal(!r.ok && r.reason, 'refusal');
      charged.push(!r.ok ? r.microUsd ?? -1 : -1);
    }
    assert.deepEqual(charged, [0, 4_000, 0, 4_000]);
    const s = await guard.summary();
    assert.equal(s.committedMicro, 8_000);
    assert.equal(s.reservedMicro, 0);
  });

  test('pre-dispatch failure (connection refused) releases the hold', async () => {
    const err = Object.assign(new Error('Connection error.'), { name: 'APIConnectionError', cause: Object.assign(new Error('connect'), { code: 'ECONNREFUSED' }) });
    const { gateway, guard } = setup(scriptedClient([err]));
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'provider_pre_dispatch');
    const s = await guard.summary();
    assert.equal(s.reservedMicro, 0);
    assert.equal(s.committedMicro, 0);
  });

  test('a documented unbilled rejection (400) releases the hold', async () => {
    const { gateway, guard } = setup(scriptedClient([sdkError(400, 'invalid_request_error')]));
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'provider_rejected');
    assert.equal((await guard.summary()).reservedMicro, 0);
  });

  test('429 rate limit releases, cools down for retry-after, and refuses before counting', async () => {
    const client = scriptedClient([sdkError(429, 'rate_limit_error', { headers: { 'retry-after': '7' } }), message()]);
    const { gateway, clock } = setup(client);
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'rate_limited');
    assert.equal(!r.ok && r.retryAfterMs, 7_000);
    const blocked = await gateway.call({ jobId: 'job-2', body: BODY });
    assert.equal(!blocked.ok && blocked.reason, 'rate_limited');
    assert.equal(client.counted.length, 1, 'no count_tokens call while cooling down');
    clock.advance(7_001);
    assert.ok((await gateway.call({ jobId: 'job-3', body: BODY })).ok);
  });

  test('429 enforced_spend_limit_reached blocks until next month', async () => {
    const client = scriptedClient([sdkError(429, 'rate_limit_error', { code: 'enforced_spend_limit_reached' }), message()]);
    const { gateway, clock, alerts } = setup(client);
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'provider_spend_limit');
    assert.ok(alerts.some((a) => a.includes('spend limit')));
    clock.advance(5 * 24 * 3_600_000);
    assert.equal((await gateway.call({ jobId: 'job-2', body: BODY }) as { reason?: string }).reason, 'provider_spend_limit');
    clock.set('2026-04-01T00:00:00.000Z');
    assert.ok((await gateway.call({ jobId: 'job-3', body: BODY })).ok);
  });

  test('402 billing_error blocks as provider_billing until an operator clears it with a note', async () => {
    const client = scriptedClient([sdkError(402, 'billing_error'), message()]);
    const { gateway, guard, alerts } = setup(client);
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'provider_billing');
    assert.ok(alerts.some((a) => a.includes('clearProviderSpendLimit')));
    assert.equal((await guard.summary()).reservedMicro, 0, 'a 402 is released');
    assert.equal((await gateway.call({ jobId: 'job-2', body: BODY }) as { reason?: string }).reason, 'provider_spend_limit');
    assert.equal((await guard.clearProviderSpendLimit('  ')).ok, false, 'a note is required');
    assert.deepEqual(await guard.clearProviderSpendLimit('prepaid credits topped up'), { ok: true, detail: 'cleared' });
    assert.ok((await gateway.call({ jobId: 'job-3', body: BODY })).ok);
    const events = await guard.ledger.transaction((tx) => tx.listEvents(20));
    assert.ok(events.some((e) => e.kind === 'provider_billing'));
    assert.ok(events.some((e) => e.kind === 'provider_spend_limit_cleared' && e.detail.includes('topped up')));
  });

  test('your own workspace spend limit (400, no code) is released, and a run of them raises the streak alert', async () => {
    const limitHit = () => sdkError(400, 'invalid_request_error');
    const client = scriptedClient([limitHit(), limitHit(), message(), limitHit(), limitHit(), limitHit(), limitHit(), limitHit()]);
    const streaks: number[] = [];
    const { gateway, guard, alerts } = setup(client, { rejectedStreakThreshold: 5, onRejectedStreak: (n) => streaks.push(n) });
    const reasons: string[] = [];
    for (let i = 0; i < 8; i += 1) {
      const r = await gateway.call({ jobId: `job-${i}`, body: BODY });
      reasons.push(r.ok ? 'ok' : r.reason);
    }
    assert.deepEqual(reasons, ['provider_rejected', 'provider_rejected', 'ok', 'provider_rejected', 'provider_rejected', 'provider_rejected', 'provider_rejected', 'provider_rejected']);
    assert.deepEqual(streaks, [5], 'the success reset the count, so only the last five form a streak');
    assert.ok(alerts.some((a) => a.includes('5 provider_rejected results in a row')));
    const s = await guard.summary();
    assert.equal(s.mode, 'normal', 'the guard itself does not block on 400s');
    assert.equal(s.reservedMicro, 0);
  });

  test('a timeout after dispatch keeps the hold as uncertain', async () => {
    const { gateway, guard } = setup(scriptedClient([Object.assign(new Error('Request timed out.'), { name: 'APIConnectionTimeoutError' })]));
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'uncertain');
    const res = await guard.getReservation(!r.ok ? r.reservationId! : '');
    assert.equal(res?.status, 'uncertain');
    assert.equal((await guard.summary()).reservedMicro, 14_600);
  });

  test('the deadline fires on a hung client; a late result then books the real cost', async () => {
    let resolveLate!: (m: ProviderMessage) => void;
    const late = new Promise<ProviderMessage>((r) => { resolveLate = r; });
    const { gateway, guard, alerts } = setup(scriptedClient([() => late]), { timeoutMs: 20, graceMs: 10 });
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'uncertain');
    assert.ok(alerts.some((a) => a.includes('deadline')));
    resolveLate(message());
    const id = !r.ok ? r.reservationId! : '';
    await waitFor(async () => (await guard.getReservation(id))?.status === 'committed');
    const s = await guard.summary();
    assert.equal(s.committedMicro, 5_600);
    assert.equal(s.reservedMicro, 0);
  });

  test('requests the estimator cannot bound are refused before anything is spent', async () => {
    const client = scriptedClient([]);
    const { gateway } = setup(client);
    const server = await gateway.call({ jobId: 'a', body: { ...BODY, tools: [{ type: 'web_search_20260318', name: 'web_search' }] } });
    assert.equal(!server.ok && server.reason, 'unsupported_request');
    const stream = await gateway.call({ jobId: 'b', body: { ...BODY, stream: true } });
    assert.equal(!stream.ok && stream.reason, 'unsupported_request');
    const fallbackDefault = await gateway.call({ jobId: 'c', body: { ...BODY, fallbacks: 'default' } });
    assert.equal(!fallbackDefault.ok && fallbackDefault.reason, 'unsupported_request');
    const unpriced = await gateway.call({ jobId: 'd', body: { ...BODY, model: 'claude-mystery-1' } });
    assert.equal(!unpriced.ok && unpriced.reason, 'pricing_unknown');
    const fastSonnet = await gateway.call({ jobId: 'e', body: { ...BODY, model: 'claude-sonnet-5-5', speed: 'fast' } });
    assert.equal(!fastSonnet.ok && fastSonnet.reason, 'pricing_unknown');
    const tooBig = await gateway.call({ jobId: 'f', body: { ...BODY, max_tokens: 1_000_000 } });
    assert.equal(!tooBig.ok && tooBig.reason, 'invalid_request');
    const circular: Record<string, unknown> = { role: 'user' };
    circular.self = circular;
    const bad = await gateway.call({ jobId: 'g', body: { ...BODY, messages: [circular] } });
    assert.equal(!bad.ok && bad.reason, 'invalid_request');
    assert.equal(client.counted.length + client.sent.length, 0);
  });

  test('client tools (no type, type "custom", and Anthropic-defined bash / text editor / memory) are fine', async () => {
    const { gateway } = setup(scriptedClient([message(), message()]));
    const r = await gateway.call({ jobId: 'a', body: { ...BODY, tools: [{ name: 'lookup', input_schema: { type: 'object' } }, { type: 'custom', name: 'x', input_schema: { type: 'object' } }] } });
    assert.ok(r.ok);
    const anthropicDefined = [
      { type: 'bash_20250124', name: 'bash' },
      { type: 'text_editor_20250728', name: 'str_replace_based_edit_tool' },
      { type: 'memory_20250818', name: 'memory' },
    ];
    assert.ok((await gateway.call({ jobId: 'b', body: { ...BODY, tools: anthropicDefined } })).ok);
  });

  test('message threads and server-side compaction are refused before anything is counted or sent', async () => {
    const client = scriptedClient([]);
    const { gateway } = setup(client);
    const thread = await gateway.call({ jobId: 'a', body: { ...BODY, thread: { type: 'continue', previous_message_id: 'msg_example' } } });
    assert.equal(!thread.ok && thread.reason, 'unsupported_request');
    assert.match(!thread.ok ? thread.detail : '', /thread/);
    const edits = await gateway.call({ jobId: 'b', body: { ...BODY, context_management: { edits: [{ type: 'compact_20260112' }] } } });
    assert.equal(!edits.ok && edits.reason, 'unsupported_request');
    const onDemand = await gateway.call({ jobId: 'c', body: { ...BODY, compaction: { type: 'on_demand' } } });
    assert.equal(!onDemand.ok && onDemand.reason, 'unsupported_request');
    const computer = await gateway.call({ jobId: 'd', body: { ...BODY, tools: [{ type: 'computer_toolset_20260801' }] } });
    assert.equal(!computer.ok && computer.reason, 'unsupported_request');
    assert.equal(client.counted.length + client.sent.length, 0);
    // Context editing that only clears content is not compaction.
    const { gateway: g2 } = setup(scriptedClient([message()]));
    assert.ok((await g2.call({ jobId: 'e', body: { ...BODY, context_management: { edits: [{ type: 'clear_tool_uses_20250919' }] } } })).ok);
  });

  test('US-only inference from the workspace default: the response geo prices the commit, the option prices the hold', async () => {
    const usage = { input_tokens: 1000, output_tokens: 1000, inference_geo: 'us' };
    const body = { ...BODY, max_tokens: 1000 }; // no inference_geo: the workspace default applies
    const usCost = actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', usage, { usOnlyInference: true });
    assert.equal(usCost, 26_400, '1.1 x 24_000');

    // Without the option: the hold is priced at 1x (24_600), the commit at 1.1x, which is an overcharge.
    const plain = setup(scriptedClient([message({ usage })]));
    const r1 = await plain.gateway.call({ jobId: 'a', body });
    assert.ok(r1.ok);
    assert.equal(r1.microUsd, usCost, 'charged at 1.1x, not the 24_000 a request-only check would book');
    assert.equal(r1.overcharge, true);
    assert.ok(plain.alerts.some((a) => a.includes("workspaceDefaultInferenceGeo: 'us'")));
    assert.equal((await plain.guard.summary()).failClosed?.reason, 'overcharge');

    // With workspaceDefaultInferenceGeo: 'us' the hold carries the multiplier too.
    const us = setup(scriptedClient([message({ usage })]), { workspaceDefaultInferenceGeo: 'us' });
    const r2 = await us.gateway.call({ jobId: 'b', body });
    assert.ok(r2.ok);
    assert.equal(r2.microUsd, usCost);
    assert.equal(r2.overcharge, false);
    assert.equal((await us.guard.getReservation(r2.reservationId))?.maxMicro, us.guard.estimate({ model: 'claude-opus-5-5', inputTokens: 1000, maxOutputTokens: 1000, usOnlyInference: true }));
    assert.equal(us.alerts.length, 0);

    // An explicit inference_geo: "global" overrides the workspace default.
    const explicit = setup(scriptedClient([message({ usage: { input_tokens: 1000, output_tokens: 1000, inference_geo: 'global' } })]), { workspaceDefaultInferenceGeo: 'us' });
    const r3 = await explicit.gateway.call({ jobId: 'c', body: { ...body, inference_geo: 'global' } });
    assert.ok(r3.ok);
    assert.equal(r3.microUsd, 24_000);
    assert.equal((await explicit.guard.getReservation(r3.reservationId))?.maxMicro, 24_600);
  });

  test('a late result is priced from its response geo too', async () => {
    let resolveLate!: (m: ProviderMessage) => void;
    const late = new Promise<ProviderMessage>((r) => { resolveLate = r; });
    const { gateway, guard } = setup(scriptedClient([() => late]), { timeoutMs: 20, graceMs: 10, workspaceDefaultInferenceGeo: 'us' });
    const r = await gateway.call({ jobId: 'job-1', body: BODY });
    assert.equal(!r.ok && r.reason, 'uncertain');
    resolveLate(message({ usage: { input_tokens: 900, output_tokens: 100, inference_geo: 'us' } }));
    const id = !r.ok ? r.reservationId! : '';
    await waitFor(async () => (await guard.getReservation(id))?.status === 'committed');
    assert.equal((await guard.summary()).committedMicro, actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', { input_tokens: 900, output_tokens: 100 }, { usOnlyInference: true }));
  });

  test('offline, count failure, duplicate job, and budget refusals never dispatch', async () => {
    assert.equal((await setup(null).gateway.call({ jobId: 'a', body: BODY }) as { reason?: string }).reason, 'offline');

    const failingCount: ProviderClient = { countTokens: async () => { throw new Error('count down'); }, createMessage: async () => message() };
    const { gateway: g2, guard: guard2 } = setup(failingCount);
    assert.equal((await g2.call({ jobId: 'a', body: BODY }) as { reason?: string }).reason, 'count_failed');
    assert.equal((await guard2.summary()).reservedMicro, 0);

    const client = scriptedClient([message(), message()]);
    const { gateway } = setup(client);
    assert.ok((await gateway.call({ jobId: 'same', body: BODY })).ok);
    const dup = await gateway.call({ jobId: 'same', body: BODY });
    assert.equal(!dup.ok && dup.reason, 'duplicate');
    assert.equal(client.sent.length, 1);

    const client3 = scriptedClient([message()]);
    const { gateway: g3, guard: guard3 } = setup(client3);
    await guard3.setOwnerLimit('0.01');
    const budget = await g3.call({ jobId: 'b', body: { ...BODY, max_tokens: 1000 } });
    assert.equal(!budget.ok && budget.reason, 'budget');
    assert.equal(client3.counted.length, 0, 'the preview refuses before count_tokens');
  });

  test('cache_control reserves at the cache-write rate', async () => {
    const { gateway, guard } = setup(scriptedClient([message()]));
    const body = { ...BODY, system: [{ type: 'text', text: 'stable prefix', cache_control: { type: 'ephemeral' } }] };
    const r = await gateway.call({ jobId: 'a', body });
    assert.ok(r.ok);
    assert.equal((await guard.getReservation(r.reservationId))?.maxMicro, 1150 * 4 * 1.25 + 500 * 20);
    const r2 = await setup(scriptedClient([message()])).gateway.call({ jobId: 'b', body: { ...BODY, cache_control: { type: 'ephemeral', ttl: '1h' } } });
    assert.ok(r2.ok);
  });

  test('refusal fallbacks: the hold covers both models and usage.iterations is charged per attempt', async () => {
    const reply = message({
      model: 'claude-opus-4-8',
      usage: {
        input_tokens: 1000,
        output_tokens: 200,
        iterations: [
          { type: 'message', model: 'claude-opus-5-5', input_tokens: 1000, output_tokens: 0 },
          { type: 'fallback_message', model: 'claude-opus-4-8', input_tokens: 1000, output_tokens: 200 },
        ],
      },
    });
    const { gateway, guard } = setup(scriptedClient([reply]));
    const r = await gateway.call({ jobId: 'a', body: { ...BODY, fallbacks: [{ model: 'claude-opus-4-8' }] } });
    assert.ok(r.ok);
    assert.equal(r.microUsd, 4_000 + 10_000);
    assert.equal((await guard.getReservation(r.reservationId))?.maxMicro, 14_600 + 18_250);
  });

  test('fallbacks "default" works when the possible fallback models are declared', async () => {
    const { gateway, guard } = setup(scriptedClient([message()]), { defaultFallbackModels: ['claude-opus-4-8'] });
    const r = await gateway.call({ jobId: 'a', body: { ...BODY, fallbacks: 'default' } });
    assert.ok(r.ok);
    assert.equal((await guard.getReservation(r.reservationId))?.maxMicro, 14_600 + 18_250);
  });

  test('a ledger outage queues the settlement and refuses new calls until it is written', async () => {
    const ledger = new FaultyLedger();
    const client = scriptedClient([
      async () => {
        ledger.failing = true;
        return message();
      },
      message(),
    ]);
    const { gateway, guard, alerts } = setup(client, {}, ledger);
    const first = await gateway.call({ jobId: 'a', body: BODY });
    assert.ok(first.ok);
    assert.match(first.alert ?? '', /ledger write pending/);
    assert.equal(gateway.pendingSettlements, 1);
    assert.ok(alerts.some((a) => a.includes('queued')));
    const refused = await gateway.call({ jobId: 'b', body: BODY });
    assert.equal(!refused.ok && refused.reason, 'ledger_error');
    ledger.failing = false;
    const second = await gateway.call({ jobId: 'c', body: BODY });
    assert.ok(second.ok);
    assert.equal(gateway.pendingSettlements, 0);
    assert.equal((await guard.summary()).committedMicro, 11_200);
    assert.deepEqual(await auditLedger(ledger.inner), []);
  });

  test('waiting calls get the free slot by priority, then age', async () => {
    const order: string[] = [];
    let unblock!: () => void;
    const gate = new Promise<void>((r) => { unblock = r; });
    const client: ProviderClient = {
      countTokens: async () => 10,
      createMessage: async (body) => {
        const tag = String((body.metadata as { tag?: string } | undefined)?.tag);
        order.push(tag);
        if (tag === 'first') await gate;
        return message({ usage: { input_tokens: 10, output_tokens: 1 } });
      },
    };
    const { gateway } = setup(client, { maxConcurrent: 1 });
    const call = (tag: string, priority: number) => gateway.call({ jobId: tag, priority, body: { ...BODY, metadata: { tag } } });
    const first = call('first', 0);
    await waitFor(async () => order.length === 1);
    const low = call('low', 0);
    const high = call('high', 3);
    await new Promise((r) => setTimeout(r, 20));
    unblock();
    await Promise.all([first, low, high]);
    assert.deepEqual(order, ['first', 'high', 'low']);
  });
});
