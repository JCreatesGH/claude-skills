import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { EXAMPLE_PRICES, EXAMPLE_PRICE_TABLE } from '../src/example-prices.ts';
import { centsToMicro, ceilDiv, decimalToScaled, fits, microToUsd, ratioPpmCeil, ratioPpmFloor, usdToMicro } from '../src/money.ts';
import {
  PricingUnknownError,
  actualMicro,
  canonicalModelId,
  createPriceRegistry,
  getModelPrice,
  isModelPriced,
  worstCaseMicro,
  type ModelPrice,
} from '../src/price-registry.ts';

describe('money', () => {
  test('usdToMicro parses decimals exactly and rounds as asked', () => {
    assert.equal(usdToMicro('12.5'), 12_500_000);
    assert.equal(usdToMicro('0.000001'), 1);
    assert.equal(usdToMicro('0.0000019', 'down'), 1);
    assert.equal(usdToMicro('0.0000011', 'up'), 2);
    assert.equal(usdToMicro('0.0000015', 'nearest'), 2);
    assert.equal(usdToMicro('1e-3'), 1000);
    assert.equal(usdToMicro('.5'), 500_000);
    assert.equal(usdToMicro(0.1), 100_000);
    assert.throws(() => usdToMicro('-1'), RangeError);
    assert.throws(() => usdToMicro('abc'), TypeError);
    assert.throws(() => usdToMicro(Number.NaN), TypeError);
    assert.throws(() => usdToMicro('1e30'), RangeError);
  });

  test('microToUsd keeps at least two decimals', () => {
    assert.equal(microToUsd(12_500_000), '12.50');
    assert.equal(microToUsd(1), '0.000001');
    assert.equal(microToUsd(0), '0.00');
  });

  test('Admin API cents strings become micro-USD, rounded up', () => {
    assert.equal(centsToMicro('41280.000000'), 412_800_000); // $412.80
    assert.equal(centsToMicro('0.000001'), 1); // a millionth of a cent rounds up to one micro-USD
    assert.equal(centsToMicro('1'), 10_000);
    assert.throws(() => centsToMicro('-5'), TypeError);
  });

  test('ratio conversion absorbs float noise but never rounds a real excess down', () => {
    assert.equal(ratioPpmCeil(1.15, 'x'), 1_150_000n); // 1.15 * 1e6 is 1150000.0000000002 in binary
    assert.equal(ratioPpmCeil(1.1, 'x'), 1_100_000n);
    assert.equal(ratioPpmCeil(1.0000011, 'x'), 1_000_002n);
    assert.equal(ratioPpmFloor(0.5, 'x'), 500_000n);
    assert.equal(ceilDiv(10n, 3n), 4n);
    assert.equal(decimalToScaled('41280.000000', 4, 'up'), 412_800_000n);
  });

  test('fits refuses anything malformed', () => {
    assert.equal(fits(1, 1, 1, 3), true);
    assert.equal(fits(1, 1, 2, 3), false);
    assert.equal(fits(1, -1, 2, 3), false);
    assert.equal(fits(1, 0.5, 0, 3), false);
    assert.equal(fits(Number.NaN, 0, 0, 3), false);
  });
});

describe('price registry', () => {
  test('worst case: padded input + full max_tokens, rounded up', () => {
    // 1000 counted -> 1150 padded. 1150 * $4/M + 500 * $20/M = $0.0046 + $0.01 = 14_600 micro-USD.
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { model: 'claude-opus-5-5', inputTokens: 1000, maxOutputTokens: 500 }), 14_600);
    // A single token still costs at least one micro-USD.
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { model: 'claude-haiku-5-5', inputTokens: 1, maxOutputTokens: 0, safety: 1 }), 1);
  });

  test('a hoped-for cache read is reserved at the cache WRITE rate; unknown TTL at the 1h rate', () => {
    const base = { model: 'claude-opus-5-5', inputTokens: 100_000, maxOutputTokens: 0, safety: 1 };
    const plain = worstCaseMicro(EXAMPLE_PRICES, base);
    assert.equal(plain, 400_000);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, cache: 'read', cacheTtl: '5m' }), 500_000);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, cache: 'write', cacheTtl: '1h' }), 800_000);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, cache: 'read' }), 800_000);
  });

  test('long-context rates kick in when the PADDED input crosses the threshold', () => {
    // 90_000 counted * 1.15 = 103_500 > 100_000, so Haiku 5.5 bills $0.50/$2.50.
    const long = worstCaseMicro(EXAMPLE_PRICES, { model: 'claude-haiku-5-5', inputTokens: 90_000, maxOutputTokens: 1000 });
    assert.equal(long, Math.ceil(103_500 * 0.5 + 1000 * 2.5));
    const short = worstCaseMicro(EXAMPLE_PRICES, { model: 'claude-haiku-5-5', inputTokens: 80_000, maxOutputTokens: 1000 });
    assert.equal(short, Math.ceil(92_000 * 0.1 + 1000 * 0.5));
  });

  test('batch halves, US-only adds 10%, fast mode doubles; unpriced options throw', () => {
    const base = { model: 'claude-opus-5-5', inputTokens: 1000, maxOutputTokens: 500, safety: 1 };
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, base), 14_000);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, batch: true }), 7_000);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, usOnlyInference: true }), 15_400);
    assert.equal(worstCaseMicro(EXAMPLE_PRICES, { ...base, fastMode: true }), 28_000);
    assert.throws(() => worstCaseMicro(EXAMPLE_PRICES, { ...base, model: 'claude-sonnet-5-5', fastMode: true }), PricingUnknownError);
  });

  test('actual cost: cache reads at the model multiplier, writes by TTL, an unknown split at 1h', () => {
    const usage = { input_tokens: 1000, output_tokens: 100, cache_read_input_tokens: 10_000, cache_creation_input_tokens: 2000 };
    // Opus 5.5: 1000*4 + 10000*4*0.05 + 2000*4*2 + 100*20 = 4000 + 2000 + 16000 + 2000 = 24_000 (per-M units -> micro)
    assert.equal(actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', usage), 24_000 / 1);
    const split = { ...usage, cache_creation: { ephemeral_5m_input_tokens: 2000, ephemeral_1h_input_tokens: 0 } };
    assert.equal(actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', split), 4000 + 2000 + 10_000 + 2000);
    // Long context on actual usage counts input + cache read + cache write.
    const big = { input_tokens: 50_000, output_tokens: 0, cache_read_input_tokens: 60_000 };
    assert.equal(actualMicro(EXAMPLE_PRICES, 'claude-haiku-5-5', big), Math.ceil(50_000 * 0.5 + 60_000 * 0.5 * 0.1));
    assert.equal(actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', { input_tokens: 1000, output_tokens: 500 }, { batch: true }), 7_000);
  });

  test('unknown models and garbage usage are refused, not guessed', () => {
    assert.equal(isModelPriced(EXAMPLE_PRICES, 'claude-unknown-9'), false);
    assert.equal(isModelPriced(EXAMPLE_PRICES, '__proto__'), false);
    assert.equal(isModelPriced(EXAMPLE_PRICES, 'toString'), false);
    assert.throws(() => getModelPrice(EXAMPLE_PRICES, 'claude-unknown-9'), PricingUnknownError);
    assert.throws(() => actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', { input_tokens: -1 }), RangeError);
    assert.throws(() => actualMicro(EXAMPLE_PRICES, 'claude-opus-5-5', { input_tokens: 1.5 }), RangeError);
  });

  test('a dated id falls back to its alias only when the exact id is missing', () => {
    assert.equal(canonicalModelId('claude-opus-5-5-20260101'), 'claude-opus-5-5');
    assert.equal(isModelPriced(EXAMPLE_PRICES, 'claude-opus-5-5-20260101'), true);
  });

  test('the registry rejects malformed entries at startup', () => {
    const good: ModelPrice = EXAMPLE_PRICE_TABLE['claude-opus-5-5']!;
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, inputMicroPerMTok: 0 } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, inputMicroPerMTok: 1.5 } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, cacheWrite1hMultiplier: 1.1 } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, cacheReadMultiplier: 0 } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, batchDiscount: 1 } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'm-1': { ...good, verifiedAt: '2026-02-30' } }), RangeError);
    assert.throws(() => createPriceRegistry({ 'M 1': good }), RangeError);
    const reg = createPriceRegistry({ 'm-1': good });
    assert.ok(Object.isFrozen(reg.models));
    assert.ok(Object.isFrozen(reg.models['m-1']));
  });

  test('every example price carries a verifiedAt date and a source', () => {
    for (const [model, price] of Object.entries(EXAMPLE_PRICES.models)) {
      assert.match(price.verifiedAt, /^\d{4}-\d{2}-\d{2}$/, model);
      assert.match(price.source ?? '', /^https:\/\/platform\.claude\.com\//, model);
    }
  });
});
