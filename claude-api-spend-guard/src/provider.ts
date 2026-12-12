/**
 * The provider boundary. The gateway talks to an injected ProviderClient and never imports an SDK.
 * templates/anthropic-provider.ts shows the one adapter file that does import @anthropic-ai/sdk.
 *
 * Every failure is classified into one of six outcomes, and the outcome decides what happens to
 * the money:
 *   pre_dispatch  the request never left: release the hold
 *   rejected      the API refused it with a documented, unbilled error: release. This includes a
 *                 spend limit you set yourself (HTTP 400, no error_code), which the gateway counts
 *                 as a rejected streak rather than a block.
 *   rate_limit    429 rate limit: release and cool down
 *   spend_limit   the tier or contract spend cap (429 with an error_code): release and stop until
 *                 next month or clearProviderSpendLimit
 *   billing       402 billing_error (for example, prepaid credits ran out): release and stop until
 *                 clearProviderSpendLimit or next month
 *   uncertain     it may have run (timeout, dropped connection, anything unknown): keep the hold
 */
import type { CacheTtl, PriceOptions, TokenUsage } from './price-registry.ts';

export interface UsageIteration extends TokenUsage {
  type?: string;
  model?: string;
  inference_geo?: string | null;
}

export interface ProviderUsage extends TokenUsage {
  iterations?: UsageIteration[] | null;
  server_tool_use?: Record<string, unknown> | null;
  service_tier?: string | null;
  speed?: string | null;
  inference_geo?: string | null;
}

export interface ProviderMessage {
  id?: string;
  model: string;
  stop_reason: string | null;
  /** On a refusal: { category: "bio" | "cyber" | ... | null }. */
  stop_details?: { category?: string | null } | null;
  content: unknown[];
  usage: ProviderUsage;
  /** The SDK puts the request-id header here. */
  _request_id?: string | null;
}

/** Messages API request body (only the fields the gateway reads are typed). */
export interface MessageRequest {
  model: string;
  max_tokens: number;
  messages: unknown[];
  system?: unknown;
  tools?: unknown[];
  cache_control?: unknown;
  stream?: boolean;
  speed?: string;
  inference_geo?: string;
  fallbacks?: unknown;
  mcp_servers?: unknown;
  thread?: unknown;
  compaction?: unknown;
  context_management?: unknown;
  [key: string]: unknown;
}

export interface CallOptions {
  timeoutMs: number;
  signal: AbortSignal;
}

export interface ProviderClient {
  /** POST /v1/messages with SDK retries OFF. Resolve with the final message. */
  createMessage(body: MessageRequest, opts: CallOptions): Promise<ProviderMessage>;
  /** POST /v1/messages/count_tokens. Resolve with input_tokens. */
  countTokens(body: Record<string, unknown>, opts: CallOptions): Promise<number>;
}

export class ProviderPreDispatchError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = 'ProviderPreDispatchError';
  }
}

export class ProviderRejectedError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ProviderRejectedError';
    this.status = status;
  }
}

export class ProviderLimitError extends Error {
  readonly kind: 'rate_limit' | 'spend_limit';
  readonly retryAfterMs: number | null;
  readonly code: string | null;
  constructor(kind: 'rate_limit' | 'spend_limit', message: string, retryAfterMs: number | null = null, code: string | null = null) {
    super(message);
    this.name = 'ProviderLimitError';
    this.kind = kind;
    this.retryAfterMs = retryAfterMs;
    this.code = code;
  }
}

export class ProviderTimeoutError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ProviderTimeoutError';
  }
}

export type ProviderOutcome =
  | { kind: 'pre_dispatch'; detail: string }
  | { kind: 'rejected'; status: number; detail: string }
  | { kind: 'rate_limit'; retryAfterMs: number | null; code: string | null; detail: string }
  | { kind: 'spend_limit'; code: string | null; detail: string }
  | { kind: 'billing'; detail: string }
  | { kind: 'uncertain'; detail: string };

/** 429 error_code values that mean a spend cap, not a request rate. */
export const SPEND_LIMIT_CODES: ReadonlySet<string> = new Set(['enforced_spend_limit_reached', 'contract_spend_limit_reached']);
/** 429 error_code values that are a temporary ramp, handled like a rate limit. */
export const RAMP_CODES: ReadonlySet<string> = new Set(['ramp_limit_exceeded']);
/**
 * Statuses where the API refused the request before running it (invalid, auth, permission, not
 * found, too large, overloaded). Released.
 */
const UNBILLED_STATUS: ReadonlySet<number> = new Set([400, 401, 403, 404, 413, 529]);
/**
 * Statuses after which the request may have run. 500 is here on purpose: the docs do not say
 * whether a 500 is billed, so the hold stays until someone checks.
 */
const MAYBE_RAN_STATUS: ReadonlySet<number> = new Set([408, 499, 500, 502, 503, 504]);
/** Connection errors that happen before a single byte of the request is sent. */
const CONNECT_CODES: ReadonlySet<string> = new Set([
  'ENOTFOUND',
  'EAI_AGAIN',
  'ECONNREFUSED',
  'EHOSTUNREACH',
  'ENETUNREACH',
  'ERR_INVALID_URL',
  'CERT_HAS_EXPIRED',
  'UNABLE_TO_VERIFY_LEAF_SIGNATURE',
  'DEPTH_ZERO_SELF_SIGNED_CERT',
  'SELF_SIGNED_CERT_IN_CHAIN',
  'ERR_TLS_CERT_ALTNAME_INVALID',
]);

type Loose = Record<string, unknown> | undefined | null;
const obj = (v: unknown): Loose => (v !== null && typeof v === 'object' ? (v as Record<string, unknown>) : undefined);
const str = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null);

function headerValue(headers: unknown, name: string): string | null {
  if (!headers) return null;
  const h = headers as { get?: (n: string) => unknown };
  if (typeof h.get === 'function') return str(h.get(name));
  return str((headers as Record<string, unknown>)[name]);
}

/** retry-after in seconds or as an HTTP date; returns milliseconds or null. */
export function parseRetryAfter(headers: unknown, nowMs = Date.now()): number | null {
  const ms = headerValue(headers, 'retry-after-ms');
  if (ms !== null && /^\d+(\.\d+)?$/.test(ms)) return Math.ceil(Number(ms));
  const raw = headerValue(headers, 'retry-after');
  if (raw === null) return null;
  if (/^\d+(\.\d+)?$/.test(raw)) return Math.ceil(Number(raw) * 1000);
  const at = Date.parse(raw);
  return Number.isNaN(at) ? null : Math.max(0, at - nowMs);
}

function causeCodes(err: unknown): string[] {
  const codes: string[] = [];
  let cur: unknown = err;
  for (let depth = 0; cur && depth < 6; depth += 1) {
    const o = obj(cur);
    const code = str(o?.code) ?? str(o?.errno);
    if (code) codes.push(code);
    cur = o?.cause;
  }
  return codes;
}

/**
 * Classify an error thrown by @anthropic-ai/sdk (or by your own adapter) without importing the SDK.
 * Reads: err.status, err.error.error.type, err.error.error.details.error_code (also err.errorCode on
 * newer SDKs), err.headers, err.name, err.cause.code. Anything not recognized is 'uncertain'.
 */
export function classifyAnthropicError(err: unknown, nowMs = Date.now()): ProviderOutcome {
  if (err instanceof ProviderPreDispatchError) return { kind: 'pre_dispatch', detail: err.message };
  if (err instanceof ProviderRejectedError) return { kind: 'rejected', status: err.status, detail: err.message };
  if (err instanceof ProviderLimitError) {
    return err.kind === 'spend_limit'
      ? { kind: 'spend_limit', code: err.code, detail: err.message }
      : { kind: 'rate_limit', retryAfterMs: err.retryAfterMs, code: err.code, detail: err.message };
  }
  if (err instanceof ProviderTimeoutError) return { kind: 'uncertain', detail: err.message };
  const e = obj(err);
  const name = str(e?.name) ?? (err instanceof Error ? err.constructor.name : 'unknown');
  const message = (str(e?.message) ?? String(err)).slice(0, 300);
  const status = typeof e?.status === 'number' ? e.status : null;
  const body = obj(e?.error);
  const inner = obj(body?.error) ?? body;
  const type = str(inner?.type);
  const code = str(obj(inner?.details)?.error_code) ?? str(e?.errorCode);
  const detail = `${name}${status !== null ? ` ${status}` : ''}${type ? ` ${type}` : ''}${code ? ` ${code}` : ''}: ${message}`;

  if (name === 'APIUserAbortError' || name === 'APIConnectionTimeoutError') return { kind: 'uncertain', detail };
  if (status === 429) {
    if (code !== null && SPEND_LIMIT_CODES.has(code)) return { kind: 'spend_limit', code, detail };
    if (code !== null && RAMP_CODES.has(code)) return { kind: 'rate_limit', retryAfterMs: parseRetryAfter(e?.headers, nowMs), code, detail };
    // No code, or a code this module does not know: fall back to the type, as the error docs advise.
    // A 429 is never billed, so a wrong guess here costs availability, not money.
    if (type === 'rate_limit_error' || type === null) return { kind: 'rate_limit', retryAfterMs: parseRetryAfter(e?.headers, nowMs), code, detail };
    return { kind: 'spend_limit', code, detail };
  }
  // 402 is a billing problem (an empty prepaid balance, a failed payment), not the monthly cap. It
  // blocks like one, but has its own outcome so an operator knows to fix billing and then call
  // clearProviderSpendLimit.
  if (status === 402 || type === 'billing_error') return { kind: 'billing', detail };
  if (type === 'timeout_error') return { kind: 'uncertain', detail };
  if (status !== null && MAYBE_RAN_STATUS.has(status)) return { kind: 'uncertain', detail };
  if (status !== null && UNBILLED_STATUS.has(status)) return { kind: 'rejected', status, detail };
  if (status === null && (name === 'APIConnectionError' || causeCodes(err).length > 0)) {
    const codes = causeCodes(err);
    if (codes.some((c) => CONNECT_CODES.has(c))) return { kind: 'pre_dispatch', detail: `${detail} [${codes.join(',')}]` };
  }
  return { kind: 'uncertain', detail };
}

// ------------------------------------------------------------------ request inspection

/**
 * Anthropic-defined tools that run in YOUR process. Each turn is one normal, max_tokens-bounded
 * call that count_tokens can count, so they are priced like user-defined tools.
 */
export const CLIENT_TOOL_PREFIXES: readonly string[] = ['bash_', 'text_editor_', 'memory_'];

/**
 * Tool types the gateway cannot bound: server tools (web_search_, web_fetch_, code_execution_,
 * tool_search_, advisor_ ...), computer use, and any type it does not recognize. User-defined
 * tools (no type, or type "custom") and the client tools above are not listed.
 */
export function serverToolTypes(body: MessageRequest): string[] {
  const out: string[] = [];
  for (const t of Array.isArray(body.tools) ? body.tools : []) {
    const type = str(obj(t)?.type);
    if (type !== null && type !== 'custom' && !CLIENT_TOOL_PREFIXES.some((p) => type.startsWith(p))) out.push(type);
  }
  return out;
}

/**
 * Server-side compaction: the `compaction` parameter, or a context_management edit whose type starts
 * with "compact". The summarization call is billed as its own usage.iterations entry over the whole
 * history, which max_tokens does not bound.
 */
export function requestsCompaction(body: MessageRequest): boolean {
  if (body.compaction !== undefined && body.compaction !== null) return true;
  const edits = obj(body.context_management)?.edits;
  return Array.isArray(edits) && edits.some((e) => String(obj(e)?.type ?? '').startsWith('compact'));
}

/** Find every cache_control marker. Returns null when the request does not ask for caching. */
export function detectCacheTtl(body: MessageRequest): CacheTtl | null {
  let found = false;
  let ttl: CacheTtl = '5m';
  const visit = (node: unknown, depth: number): void => {
    if (depth > 12 || node === null || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) visit(item, depth + 1);
      return;
    }
    const o = node as Record<string, unknown>;
    const cc = obj(o.cache_control);
    if (cc) {
      found = true;
      if (cc.ttl === '1h') ttl = '1h';
      else if (cc.ttl !== undefined && cc.ttl !== '5m' && ttl !== '1h') ttl = 'unknown';
    }
    for (const [k, v] of Object.entries(o)) {
      if (k !== 'cache_control' && typeof v === 'object') visit(v, depth + 1);
    }
  };
  visit({ cache_control: body.cache_control, system: body.system, tools: body.tools, messages: body.messages }, 0);
  return found ? ttl : null;
}

/** Fallback models named in the request (array form). "default" returns null: the server chooses. */
export function fallbackModels(body: MessageRequest): string[] | null {
  if (body.fallbacks === undefined || body.fallbacks === null) return [];
  if (!Array.isArray(body.fallbacks)) return null;
  const models = body.fallbacks.map((f) => str(obj(f)?.model));
  return models.every((m) => m !== null) ? (models as string[]) : null;
}

/** Fields count_tokens accepts. Everything else (max_tokens, metadata, stop_sequences...) is dropped. */
const COUNT_FIELDS = ['model', 'messages', 'system', 'tools', 'tool_choice', 'thinking', 'output_config', 'cache_control', 'speed'] as const;

export function countTokensBody(body: MessageRequest, model = body.model): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const k of COUNT_FIELDS) if (body[k] !== undefined) out[k] = body[k];
  out.model = model;
  return out;
}

/**
 * One charge per billed attempt. With refusal fallbacks the top-level usage covers only the last
 * attempt; usage.iterations lists every attempt with its own model.
 *
 * Each charge carries price options. US-only inference is taken from the response as well as the
 * request: a request that leaves out inference_geo runs in the workspace's default_inference_geo,
 * and when that is "us" the call bills at 1.1x. An iteration's own inference_geo wins over the
 * top-level one. The response can only add a multiplier, never remove one the request asked for.
 */
export function chargesFromMessage(
  message: ProviderMessage,
  requestPrice: PriceOptions = {},
): Array<{ model: string; usage: TokenUsage; price: PriceOptions }> {
  const usage = message?.usage;
  const topGeo = str(usage?.inference_geo);
  const priceFor = (geo: string | null): PriceOptions => ({
    ...requestPrice,
    usOnlyInference: requestPrice.usOnlyInference === true || geo === 'us',
  });
  const iterations = Array.isArray(usage?.iterations) ? usage.iterations : null;
  if (iterations && iterations.length > 0) {
    return iterations.map((it) => ({ model: str(it?.model) ?? message.model, usage: it, price: priceFor(str(it?.inference_geo) ?? topGeo) }));
  }
  return [{ model: message?.model, usage: usage ?? {}, price: priceFor(topGeo) }];
}

/** True when the response says any billed attempt ran US-only. */
export function responseRanUsOnly(message: ProviderMessage): boolean {
  return chargesFromMessage(message).some((c) => c.price.usOnlyInference === true);
}

/** Concatenated text blocks of a message. */
export function messageText(message: ProviderMessage): string {
  const parts: string[] = [];
  for (const block of Array.isArray(message?.content) ? message.content : []) {
    const b = obj(block);
    if (b?.type === 'text' && typeof b.text === 'string') parts.push(b.text);
  }
  return parts.join('');
}
