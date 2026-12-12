/**
 * EXAMPLE PRICES. Re-verify every entry before you rely on it.
 *
 * Copied from https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-12 (Claude API,
 * first-party, global routing). Prices change, models retire, and partner platforms (Bedrock,
 * Vertex AI) price separately. Before shipping: open the pricing page, compare every number below,
 * update verifiedAt, and delete the models you do not call. A model missing from your registry is
 * refused, which is the safe failure.
 *
 * Units: micro-USD per million tokens. $4 / MTok = 4_000_000.
 */
import { createPriceRegistry, type ModelPrice } from './price-registry.ts';

const CHECKED = '2026-12-12';
const SOURCE = 'https://platform.claude.com/docs/en/about-claude/pricing';

const standard = {
  cacheWrite5mMultiplier: 1.25,
  cacheWrite1hMultiplier: 2,
  batchDiscount: 0.5,
  verifiedAt: CHECKED,
  source: SOURCE,
} as const;

export const EXAMPLE_PRICE_TABLE: Record<string, ModelPrice> = {
  // $4 in / $20 out; cache hit 0.05x ($0.20); fast mode $8 / $40 (2x).
  'claude-opus-5-5': {
    ...standard,
    inputMicroPerMTok: 4_000_000,
    outputMicroPerMTok: 20_000_000,
    cacheReadMultiplier: 0.05,
    modifiers: { usOnlyInference: 1.1, fastMode: 2 },
  },
  // $2 in / $10 out; cache hit 0.05x ($0.10).
  'claude-sonnet-5-5': {
    ...standard,
    inputMicroPerMTok: 2_000_000,
    outputMicroPerMTok: 10_000_000,
    cacheReadMultiplier: 0.05,
    modifiers: { usOnlyInference: 1.1 },
  },
  // $0.10 in / $0.50 out up to 100K prompt tokens; $0.50 / $2.50 above (input + cache read + cache write).
  'claude-haiku-5-5': {
    ...standard,
    inputMicroPerMTok: 100_000,
    outputMicroPerMTok: 500_000,
    longContext: { thresholdTokens: 100_000, inputMicroPerMTok: 500_000, outputMicroPerMTok: 2_500_000 },
    cacheReadMultiplier: 0.1,
    modifiers: { usOnlyInference: 1.1 },
  },
  // $5 in / $25 out; cache hit 0.1x. A common fallback target.
  'claude-opus-4-8': {
    ...standard,
    inputMicroPerMTok: 5_000_000,
    outputMicroPerMTok: 25_000_000,
    cacheReadMultiplier: 0.1,
    modifiers: { usOnlyInference: 1.1 },
  },
  // $2 in / $10 out; cache hit 0.1x ($0.20).
  'claude-sonnet-5': {
    ...standard,
    inputMicroPerMTok: 2_000_000,
    outputMicroPerMTok: 10_000_000,
    cacheReadMultiplier: 0.1,
    modifiers: { usOnlyInference: 1.1 },
  },
};

/** A frozen registry of the example prices. Fine for tests and demos; verify before production. */
export const EXAMPLE_PRICES = createPriceRegistry(EXAMPLE_PRICE_TABLE);
