/**
 * Price registry and cost math. Prices are integer micro-USD per million tokens, multipliers are
 * plain ratios converted to parts per million, and every result is rounded UP. An unknown model,
 * or a request option the registry has no price for, throws PricingUnknownError: the caller must
 * refuse the call, never guess.
 */
import { PPM, ceilDiv, isCount, ratioPpmCeil, ratioPpmFloor, toSafeNumber } from './money.ts';

export class PricingUnknownError extends Error {
  readonly model: string;
  readonly detail: string;
  constructor(model: string, detail: string) {
    super(`No verified price for ${JSON.stringify(model)}: ${detail}`);
    this.name = 'PricingUnknownError';
    this.model = model;
    this.detail = detail;
  }
}

/** Higher base rates that apply once a prompt passes a token threshold (Haiku 5.5 above 100K tokens). */
export interface LongContextPrice {
  /** Prompt tokens (input + cache read + cache write) strictly above this use the rates below. */
  thresholdTokens: number;
  inputMicroPerMTok: number;
  outputMicroPerMTok: number;
}

export interface ModelPrice {
  inputMicroPerMTok: number;
  outputMicroPerMTok: number;
  longContext?: LongContextPrice;
  /** 5-minute cache write, as a multiple of the input rate (1.25 on current models). */
  cacheWrite5mMultiplier: number;
  /** 1-hour cache write, as a multiple of the input rate (2 on current models). */
  cacheWrite1hMultiplier: number;
  /** Cache hit, as a multiple of the input rate (0.1, 0.05 or 0.025 depending on the model). */
  cacheReadMultiplier: number;
  /** Batch API discount on every token category (0.5 = half price). */
  batchDiscount: number;
  /**
   * Request options that change the price. A request that uses an option the model has no entry
   * for is refused with PricingUnknownError.
   */
  modifiers?: {
    /** US-only inference (`inference_geo`), for example 1.1. */
    usOnlyInference?: number;
    /** Fast mode (`speed: "fast"`), for example 2. */
    fastMode?: number;
  };
  /** Date (YYYY-MM-DD) someone last checked this entry against the official pricing page. */
  verifiedAt: string;
  /** Where it was checked. */
  source?: string;
}

export interface PriceRegistry {
  readonly models: Readonly<Record<string, Readonly<ModelPrice>>>;
}

export type CacheMode = 'none' | 'write' | 'read';
export type CacheTtl = '5m' | '1h' | 'unknown';

export interface PriceOptions {
  batch?: boolean;
  usOnlyInference?: boolean;
  fastMode?: boolean;
}

export interface WorstCaseInput extends PriceOptions {
  model: string;
  /** Input tokens as counted by count_tokens (an estimate; the safety factor pads it). */
  inputTokens: number;
  /** The request's max_tokens. Reserved in full. */
  maxOutputTokens: number;
  /**
   * 'write' or 'read' when the request carries cache_control. Both reserve at the cache WRITE
   * rate: a hoped-for cache hit is never priced in advance.
   */
  cache?: CacheMode;
  cacheTtl?: CacheTtl;
  /** Multiplier on the counted input tokens. Default 1.15. */
  safety?: number;
}

/** The usage object of a Messages API response (only the fields that cost money). */
export interface TokenUsage {
  input_tokens?: number | null;
  output_tokens?: number | null;
  cache_creation_input_tokens?: number | null;
  cache_read_input_tokens?: number | null;
  cache_creation?: {
    ephemeral_5m_input_tokens?: number | null;
    ephemeral_1h_input_tokens?: number | null;
  } | null;
}

export const DEFAULT_SAFETY = 1.15;
const MAX_TOKENS_PER_CALL = 1_000_000_000_000;
const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const DATED_SUFFIX = /-\d{8}$/;

function checkRate(value: unknown, what: string): number {
  if (!isCount(value) || value === 0) throw new RangeError(`${what} must be a positive integer (micro-USD per MTok), got ${String(value)}`);
  return value;
}

function checkRatio(value: unknown, what: string, min: number, max: number, minInclusive = true): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value > max || (minInclusive ? value < min : value <= min)) {
    throw new RangeError(`${what} must be a number in ${minInclusive ? '[' : '('}${min}, ${max}], got ${String(value)}`);
  }
  return value;
}

function checkDate(value: unknown, what: string): string {
  const m = typeof value === 'string' ? DATE.exec(value) : null;
  const d = m ? new Date(`${value}T00:00:00Z`) : null;
  if (!m || !d || Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== value) {
    throw new RangeError(`${what} must be a YYYY-MM-DD date, got ${String(value)}`);
  }
  return value as string;
}

function validate(model: string, p: ModelPrice): ModelPrice {
  const at = `price for ${model}`;
  checkRate(p.inputMicroPerMTok, `${at}: inputMicroPerMTok`);
  checkRate(p.outputMicroPerMTok, `${at}: outputMicroPerMTok`);
  checkRatio(p.cacheWrite5mMultiplier, `${at}: cacheWrite5mMultiplier`, 1, 100);
  checkRatio(p.cacheWrite1hMultiplier, `${at}: cacheWrite1hMultiplier`, p.cacheWrite5mMultiplier, 100);
  checkRatio(p.cacheReadMultiplier, `${at}: cacheReadMultiplier`, 0, 1, false);
  checkRatio(p.batchDiscount, `${at}: batchDiscount`, 0, 0.99);
  checkDate(p.verifiedAt, `${at}: verifiedAt`);
  let longContext: LongContextPrice | undefined;
  if (p.longContext !== undefined) {
    const lc = p.longContext;
    if (!isCount(lc.thresholdTokens) || lc.thresholdTokens === 0) throw new RangeError(`${at}: longContext.thresholdTokens must be a positive integer`);
    checkRate(lc.inputMicroPerMTok, `${at}: longContext.inputMicroPerMTok`);
    checkRate(lc.outputMicroPerMTok, `${at}: longContext.outputMicroPerMTok`);
    if (lc.inputMicroPerMTok < p.inputMicroPerMTok || lc.outputMicroPerMTok < p.outputMicroPerMTok) {
      throw new RangeError(`${at}: long-context rates must not be below the base rates`);
    }
    longContext = Object.freeze({ ...lc });
  }
  let modifiers: ModelPrice['modifiers'];
  if (p.modifiers !== undefined) {
    const m: NonNullable<ModelPrice['modifiers']> = {};
    if (p.modifiers.usOnlyInference !== undefined) m.usOnlyInference = checkRatio(p.modifiers.usOnlyInference, `${at}: modifiers.usOnlyInference`, 1, 10);
    if (p.modifiers.fastMode !== undefined) m.fastMode = checkRatio(p.modifiers.fastMode, `${at}: modifiers.fastMode`, 1, 10);
    modifiers = Object.freeze(m);
  }
  const out: ModelPrice = {
    inputMicroPerMTok: p.inputMicroPerMTok,
    outputMicroPerMTok: p.outputMicroPerMTok,
    cacheWrite5mMultiplier: p.cacheWrite5mMultiplier,
    cacheWrite1hMultiplier: p.cacheWrite1hMultiplier,
    cacheReadMultiplier: p.cacheReadMultiplier,
    batchDiscount: p.batchDiscount,
    verifiedAt: p.verifiedAt,
  };
  if (longContext) out.longContext = longContext;
  if (modifiers) out.modifiers = modifiers;
  if (typeof p.source === 'string') out.source = p.source;
  return Object.freeze(out);
}

/** Validate and freeze a registry. Throws on any malformed entry, so a typo fails at startup. */
export function createPriceRegistry(models: Record<string, ModelPrice>): PriceRegistry {
  const table: Record<string, ModelPrice> = Object.create(null);
  for (const [model, price] of Object.entries(models)) {
    if (!/^[a-z0-9][a-z0-9.-]*$/.test(model)) throw new RangeError(`Bad model id in price registry: ${JSON.stringify(model)}`);
    table[model] = validate(model, price);
  }
  return Object.freeze({ models: Object.freeze(table) });
}

/** "claude-x-1-20260101" -> "claude-x-1". Lookups try the exact id first. */
export function canonicalModelId(model: string): string {
  return model.replace(DATED_SUFFIX, '');
}

function lookup(registry: PriceRegistry, model: unknown): ModelPrice | undefined {
  if (typeof model !== 'string' || model === '') return undefined;
  if (Object.hasOwn(registry.models, model)) return registry.models[model];
  const alias = canonicalModelId(model);
  if (alias !== model && Object.hasOwn(registry.models, alias)) return registry.models[alias];
  return undefined;
}

export function isModelPriced(registry: PriceRegistry, model: unknown): boolean {
  return lookup(registry, model) !== undefined;
}

export function getModelPrice(registry: PriceRegistry, model: string): ModelPrice {
  const price = lookup(registry, model);
  if (!price) throw new PricingUnknownError(String(model), 'model is not in the price registry');
  return price;
}

function tokens(value: unknown, what: string): bigint {
  if (value === undefined || value === null) return 0n;
  if (!isCount(value) || value > MAX_TOKENS_PER_CALL) throw new RangeError(`${what} must be a non-negative integer, got ${String(value)}`);
  return BigInt(value);
}

/** The ppm factors for batch / US-only / fast. Throws PricingUnknownError for an unpriced option. */
function optionFactors(model: string, price: ModelPrice, opts: PriceOptions): bigint[] {
  const factors: bigint[] = [];
  if (opts.batch) factors.push(PPM - ratioPpmFloor(price.batchDiscount, 'batchDiscount'));
  if (opts.usOnlyInference) {
    const m = price.modifiers?.usOnlyInference;
    if (m === undefined) throw new PricingUnknownError(model, 'no US-only inference multiplier in the registry');
    factors.push(ratioPpmCeil(m, 'usOnlyInference'));
  }
  if (opts.fastMode) {
    const m = price.modifiers?.fastMode;
    if (m === undefined) throw new PricingUnknownError(model, 'no fast-mode multiplier in the registry');
    factors.push(ratioPpmCeil(m, 'fastMode'));
  }
  return factors;
}

function finish(numerator: bigint, divisor: bigint, factors: bigint[]): number {
  let n = numerator;
  let d = divisor;
  for (const f of factors) {
    n *= f;
    d *= PPM;
  }
  return toSafeNumber(ceilDiv(n, d), 'cost');
}

/**
 * Worst-case cost of one Messages call, in micro-USD:
 *   ceil( (ceil(input * safety) * inputRate * cacheWriteMultiplier + maxOutput * outputRate) * options )
 * Long-context rates apply when the padded input crosses the model's threshold.
 */
export function worstCaseMicro(registry: PriceRegistry, req: WorstCaseInput): number {
  const price = getModelPrice(registry, req.model);
  const input = tokens(req.inputTokens, 'inputTokens');
  const output = tokens(req.maxOutputTokens, 'maxOutputTokens');
  const safetyPpm = ratioPpmCeil(req.safety ?? DEFAULT_SAFETY, 'safety', 10);
  if (safetyPpm < PPM) throw new RangeError('safety must be at least 1');
  const padded = ceilDiv(input * safetyPpm, PPM);
  const long = price.longContext && padded > BigInt(price.longContext.thresholdTokens) ? price.longContext : undefined;
  const inRate = BigInt(long ? long.inputMicroPerMTok : price.inputMicroPerMTok);
  const outRate = BigInt(long ? long.outputMicroPerMTok : price.outputMicroPerMTok);
  const cache = req.cache ?? 'none';
  let inputPpm = PPM;
  if (cache === 'write' || cache === 'read') {
    const ttl = req.cacheTtl ?? 'unknown';
    inputPpm = ratioPpmCeil(ttl === '5m' ? price.cacheWrite5mMultiplier : price.cacheWrite1hMultiplier, 'cache write multiplier');
  } else if (cache !== 'none') {
    throw new RangeError(`Unknown cache mode: ${String(cache)}`);
  }
  const numerator = padded * inRate * inputPpm + output * outRate * PPM;
  return finish(numerator, PPM * PPM, optionFactors(req.model, price, req));
}

/**
 * Actual cost of one completed call from its usage object. Cache writes without a 5m/1h split
 * (or with an incomplete split) are priced at the 1-hour rate, the more expensive one.
 */
export function actualMicro(registry: PriceRegistry, model: string, usage: TokenUsage, opts: PriceOptions = {}): number {
  const price = getModelPrice(registry, model);
  if (usage === null || typeof usage !== 'object') throw new TypeError('usage must be an object');
  const input = tokens(usage.input_tokens, 'input_tokens');
  const output = tokens(usage.output_tokens, 'output_tokens');
  const read = tokens(usage.cache_read_input_tokens, 'cache_read_input_tokens');
  const written = tokens(usage.cache_creation_input_tokens, 'cache_creation_input_tokens');
  let write5m = 0n;
  let write1h = written;
  if (usage.cache_creation && typeof usage.cache_creation === 'object') {
    const s5 = tokens(usage.cache_creation.ephemeral_5m_input_tokens, 'ephemeral_5m_input_tokens');
    const s1 = tokens(usage.cache_creation.ephemeral_1h_input_tokens, 'ephemeral_1h_input_tokens');
    const total = written > s5 + s1 ? written : s5 + s1;
    write5m = s5;
    write1h = total - s5;
  }
  const prompt = input + read + write5m + write1h;
  const long = price.longContext && prompt > BigInt(price.longContext.thresholdTokens) ? price.longContext : undefined;
  const inRate = BigInt(long ? long.inputMicroPerMTok : price.inputMicroPerMTok);
  const outRate = BigInt(long ? long.outputMicroPerMTok : price.outputMicroPerMTok);
  const readPpm = ratioPpmCeil(price.cacheReadMultiplier, 'cacheReadMultiplier');
  const w5Ppm = ratioPpmCeil(price.cacheWrite5mMultiplier, 'cacheWrite5mMultiplier');
  const w1Ppm = ratioPpmCeil(price.cacheWrite1hMultiplier, 'cacheWrite1hMultiplier');
  const inputSide = inRate * (input * PPM + read * readPpm + write5m * w5Ppm + write1h * w1Ppm);
  const numerator = inputSide + output * outRate * PPM;
  return finish(numerator, PPM * PPM, optionFactors(model, price, opts));
}
