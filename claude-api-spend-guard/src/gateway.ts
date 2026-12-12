/**
 * SpendGateway: the only path from your app to the Messages API.
 *
 *   validate -> price check -> admission preview -> concurrency slot -> count_tokens
 *   -> reserve worst case -> dispatch (deadline) -> settle by outcome
 *
 * It never throws. Every result says whether money may have moved and what happened to the hold.
 */
import type { Mode, RefusalReason, SpendGuard } from './guard.ts';
import { isCount } from './money.ts';
import { PricingUnknownError, type CacheTtl, type PriceOptions, type WorstCaseInput } from './price-registry.ts';
import {
  chargesFromMessage,
  classifyAnthropicError,
  countTokensBody,
  detectCacheTtl,
  fallbackModels,
  messageText,
  requestsCompaction,
  responseRanUsOnly,
  serverToolTypes,
  type MessageRequest,
  type ProviderClient,
  type ProviderMessage,
  type ProviderOutcome,
} from './provider.ts';

export interface GatewayOptions {
  guard: SpendGuard;
  /** null = no provider client: every call returns reason 'offline'. */
  client: ProviderClient | null;
  /** Calls in flight at once. Default 4. Waiting calls are served highest priority first, then oldest. */
  maxConcurrent?: number;
  /** Per-call timeout handed to the client. Default 30 s. Raise it for long outputs. */
  timeoutMs?: number;
  /** Extra time before the gateway stops waiting on a client that ignores its timeout. Default 1 s. */
  graceMs?: number;
  /** Timeout for count_tokens. Default 10 s. */
  countTimeoutMs?: number;
  /** Largest max_tokens accepted. Default 128000. */
  maxOutputTokens?: number;
  /** Models that `fallbacks: "default"` may route to. Without this list such requests are refused. */
  defaultFallbackModels?: string[];
  /** Error classifier. Default: classifyAnthropicError (duck-typed @anthropic-ai/sdk errors). */
  classifyError?: (err: unknown) => ProviderOutcome;
  /** Called for anything an operator should see (overcharge, pending ledger writes, uncertain calls). */
  onAlert?: (message: string) => void;
  /**
   * Default (unset): every refusal is charged, which over-counts refusals the API does not bill.
   * Set it to the categories the refusal docs list as "billed before any output" (on 2026-12-12:
   * ["bio", "frontier_llm", "reasoning_extraction"]) to release a refusal that produced no output
   * in any other category. Mid-stream refusals (some content) are always charged.
   */
  billedRefusalCategories?: string[] | null;
  /**
   * The workspace's default_inference_geo. A request that leaves out inference_geo runs there, and
   * "us" bills at 1.1x. Set 'us' if the workspace default is US-only (organizations that used the
   * legacy opt-out were switched to it) so the hold is priced at 1.1x too. Default 'global'.
   * The commit always reads usage.inference_geo from the response, whatever this says.
   */
  workspaceDefaultInferenceGeo?: 'us' | 'global';
  /**
   * Called after this many provider_rejected results in a row (default 5), and again at every
   * further multiple. A spend limit you set yourself (organization or workspace) answers with HTTP
   * 400 and no error_code, which looks like any other rejected request, so a run of them is the
   * signal. The count is per gateway instance and resets on any other provider outcome.
   */
  rejectedStreakThreshold?: number;
  onRejectedStreak?: (count: number, lastDetail: string) => void;
}

export interface GatewayCall {
  /** Your idempotency key. One reservation per job id, ever: a retry needs a new id. */
  jobId: string;
  body: MessageRequest;
  /** 0 (lowest) and up. See SpendGuard minPriority. Default 0. */
  priority?: number;
  kind?: string;
  timeoutMs?: number;
}

export type GatewayFailure =
  | RefusalReason
  | 'offline'
  | 'invalid_request'
  | 'unsupported_request'
  | 'ledger_error'
  | 'count_failed'
  | 'duplicate'
  | 'refusal'
  | 'provider_pre_dispatch'
  | 'provider_rejected'
  | 'provider_billing'
  | 'uncertain';

export type GatewayResult =
  | {
      ok: true;
      message: ProviderMessage;
      text: string;
      microUsd: number;
      model: string;
      requestId: string | null;
      reservationId: string;
      overcharge: boolean;
      alert: string | null;
    }
  | {
      ok: false;
      reason: GatewayFailure;
      detail: string;
      mode?: Mode;
      reservationId?: string;
      /** Set when a billed outcome (a refusal) was charged. */
      microUsd?: number;
      retryAfterMs?: number;
    };

/** Concurrency limiter that hands free slots to the highest priority waiter, then the oldest. */
class Slots {
  private active = 0;
  private seq = 0;
  private readonly waiting: Array<{ priority: number; seq: number; grant: () => void }> = [];
  private readonly max: number;

  constructor(max: number) {
    this.max = max;
  }

  async acquire(priority: number): Promise<() => void> {
    if (this.active >= this.max) {
      await new Promise<void>((grant) => {
        this.waiting.push({ priority, seq: this.seq++, grant });
        this.waiting.sort((a, b) => b.priority - a.priority || a.seq - b.seq);
      });
    } else {
      this.active += 1;
    }
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const next = this.waiting.shift();
      if (next) next.grant();
      else this.active -= 1;
    };
  }

  get inFlight(): number {
    return this.active;
  }

  get queued(): number {
    return this.waiting.length;
  }
}

const errText = (err: unknown) => (err instanceof Error ? err.message : String(err)).slice(0, 300);

export class SpendGateway {
  private readonly guard: SpendGuard;
  private readonly client: ProviderClient | null;
  private readonly slots: Slots;
  private readonly timeoutMs: number;
  private readonly graceMs: number;
  private readonly countTimeoutMs: number;
  private readonly maxOutputTokens: number;
  private readonly defaultFallbackModels: string[] | null;
  private readonly classify: (err: unknown) => ProviderOutcome;
  private readonly onAlert: (message: string) => void;
  private readonly billedRefusalCategories: ReadonlySet<string> | null;
  private readonly workspaceUsOnly: boolean;
  private readonly rejectedStreakThreshold: number;
  private readonly onRejectedStreak: ((count: number, lastDetail: string) => void) | null;
  private rejectedStreak = 0;
  /** Settlements whose ledger write failed. While any remain, no new call is admitted. */
  private readonly pending: Array<{ label: string; run: () => Promise<unknown> }> = [];

  constructor(options: GatewayOptions) {
    this.guard = options.guard;
    this.client = options.client ?? null;
    const max = options.maxConcurrent ?? 4;
    if (!Number.isSafeInteger(max) || max < 1) throw new RangeError('maxConcurrent must be a positive integer');
    this.slots = new Slots(max);
    this.timeoutMs = options.timeoutMs ?? 30_000;
    this.graceMs = options.graceMs ?? 1_000;
    this.countTimeoutMs = options.countTimeoutMs ?? 10_000;
    this.maxOutputTokens = options.maxOutputTokens ?? 128_000;
    this.defaultFallbackModels = options.defaultFallbackModels ?? null;
    this.classify = options.classifyError ?? ((err) => classifyAnthropicError(err));
    this.onAlert = options.onAlert ?? (() => undefined);
    this.billedRefusalCategories = options.billedRefusalCategories ? new Set(options.billedRefusalCategories) : null;
    const geo = options.workspaceDefaultInferenceGeo ?? 'global';
    if (geo !== 'us' && geo !== 'global') throw new RangeError("workspaceDefaultInferenceGeo must be 'us' or 'global'");
    this.workspaceUsOnly = geo === 'us';
    const streak = options.rejectedStreakThreshold ?? 5;
    if (!Number.isSafeInteger(streak) || streak < 1) throw new RangeError('rejectedStreakThreshold must be a positive integer');
    this.rejectedStreakThreshold = streak;
    this.onRejectedStreak = options.onRejectedStreak ?? null;
  }

  /** Count provider_rejected results in a row; anything else the provider answered resets the count. */
  private noteProviderOutcome(rejected: boolean, detail: string): void {
    if (!rejected) {
      this.rejectedStreak = 0;
      return;
    }
    this.rejectedStreak += 1;
    if (this.rejectedStreak % this.rejectedStreakThreshold !== 0) return;
    this.onAlert(
      `${this.rejectedStreak} provider_rejected results in a row (last: ${detail}). If the message says you reached your specified API usage limits, ` +
        'your own organization or workspace spend limit is hit: pause with guard.setPaused(true, note) until it resets or you raise it.',
    );
    try {
      this.onRejectedStreak?.(this.rejectedStreak, detail);
    } catch {
      // An operator hook must not break settlement.
    }
  }

  /** A refusal with no output, in a category the API does not bill (only when billedRefusalCategories is set). */
  private isUnbilledRefusal(message: ProviderMessage): boolean {
    if (!this.billedRefusalCategories || message?.stop_reason !== 'refusal') return false;
    if (Array.isArray(message.content) && message.content.length > 0) return false;
    if (Array.isArray(message.usage?.iterations) && message.usage.iterations.length > 1) return false;
    const category = message.stop_details?.category ?? null;
    return category === null || !this.billedRefusalCategories.has(category);
  }

  get pendingSettlements(): number {
    return this.pending.length;
  }

  get inFlight(): number {
    return this.slots.inFlight;
  }

  /** Retry queued ledger writes in order. Returns true when none remain. */
  async flush(): Promise<boolean> {
    while (this.pending.length > 0) {
      const job = this.pending[0]!;
      try {
        await job.run();
        this.pending.shift();
      } catch {
        return false;
      }
    }
    return true;
  }

  /** Run a ledger write; on failure queue it, so the money is booked as soon as the ledger is back. */
  private async settleWrite<T>(label: string, run: () => Promise<T>): Promise<{ ok: true; value: T } | { ok: false }> {
    if (this.pending.length > 0) {
      this.pending.push({ label, run });
      return { ok: false };
    }
    try {
      return { ok: true, value: await run() };
    } catch (err) {
      this.pending.push({ label, run });
      this.onAlert(`ledger write failed (${label}); queued for retry, new calls refused until it lands: ${errText(err)}`);
      return { ok: false };
    }
  }

  private validate(call: GatewayCall): string | null {
    const b = call?.body;
    if (!call || typeof call.jobId !== 'string' || call.jobId === '') return 'jobId must be a non-empty string';
    if (call.priority !== undefined && !isCount(call.priority)) return 'priority must be a non-negative integer';
    if (!b || typeof b !== 'object') return 'body must be a Messages API request object';
    if (typeof b.model !== 'string' || b.model === '') return 'body.model must be a model id';
    if (!isCount(b.max_tokens) || b.max_tokens < 1 || b.max_tokens > this.maxOutputTokens) {
      return `body.max_tokens must be an integer from 1 to ${this.maxOutputTokens}`;
    }
    if (!Array.isArray(b.messages) || b.messages.length === 0) return 'body.messages must be a non-empty array';
    try {
      JSON.stringify(b);
    } catch (err) {
      return `body cannot be serialized: ${errText(err)}`;
    }
    return null;
  }

  private unsupported(b: MessageRequest): string | null {
    if (b.stream === true) return 'stream: true is not accepted here; let the client adapter stream internally and resolve the final message';
    const server = serverToolTypes(b);
    if (server.length > 0) {
      return `server tools or unknown tool types (${server.join(', ')}) can call the model more than once and add per-use fees, so max_tokens does not bound the cost; extend the estimator before allowing them`;
    }
    if (b.mcp_servers !== undefined) return 'mcp_servers are not priced by this gateway';
    if (b.thread !== undefined) {
      return 'thread requests send only new messages, so count_tokens cannot see the billed history; send the full conversation without thread';
    }
    if (requestsCompaction(b)) return 'compaction bills a summarization call over the whole history that max_tokens does not bound';
    return null;
  }

  private models(b: MessageRequest): string[] | string {
    const named = fallbackModels(b);
    if (named !== null) return [b.model, ...named];
    if (b.fallbacks === 'default' && this.defaultFallbackModels && this.defaultFallbackModels.length > 0) {
      return [b.model, ...this.defaultFallbackModels];
    }
    return 'fallbacks: "default" lets the server pick the fallback model; pass defaultFallbackModels so the worst case can include it';
  }

  async call(call: GatewayCall): Promise<GatewayResult> {
    if (!this.client) return { ok: false, reason: 'offline', detail: 'no provider client configured' };
    const invalid = this.validate(call);
    if (invalid) return { ok: false, reason: 'invalid_request', detail: invalid };
    const body = call.body;
    const unsupported = this.unsupported(body);
    if (unsupported) return { ok: false, reason: 'unsupported_request', detail: unsupported };
    const models = this.models(body);
    if (typeof models === 'string') return { ok: false, reason: 'unsupported_request', detail: models };
    const priority = call.priority ?? 0;
    // An explicit inference_geo decides. Left out, the workspace default applies (see workspaceDefaultInferenceGeo).
    const geo = body.inference_geo;
    const priceOpts: PriceOptions = {
      fastMode: body.speed === 'fast',
      usOnlyInference: typeof geo === 'string' ? geo !== 'global' : this.workspaceUsOnly,
    };
    const ttl: CacheTtl | null = detectCacheTtl(body);
    const costFor = (inputTokens: number): WorstCaseInput[] =>
      models.map((model) => ({
        model,
        inputTokens,
        maxOutputTokens: body.max_tokens,
        cache: ttl ? 'write' : 'none',
        cacheTtl: ttl ?? undefined,
        ...priceOpts,
      }));

    // Price check before anything else costs time: an unpriced model or option is refused outright.
    let floorMicro: number;
    try {
      floorMicro = this.guard.estimate(costFor(0));
    } catch (err) {
      if (err instanceof PricingUnknownError) return { ok: false, reason: 'pricing_unknown', detail: err.message };
      return { ok: false, reason: 'invalid_request', detail: errText(err) };
    }

    if (this.pending.length > 0 && !(await this.flush())) {
      return { ok: false, reason: 'ledger_error', detail: `${this.pending.length} settlement(s) not yet written to the ledger` };
    }

    try {
      // Cheap preview: if even the output side cannot fit, skip the slot and count_tokens.
      const preview = await this.guard.admission(priority, floorMicro);
      if (!preview.admit) {
        return { ok: false, reason: preview.reason ?? 'budget', mode: preview.mode, detail: preview.detail, retryAfterMs: preview.retryAfterMs };
      }
    } catch (err) {
      return { ok: false, reason: 'ledger_error', detail: `admission check failed: ${errText(err)}` };
    }

    const release = await this.slots.acquire(priority);
    try {
      return await this.dispatch(call, body, priority, costFor, priceOpts);
    } finally {
      release();
    }
  }

  private async dispatch(
    call: GatewayCall,
    body: MessageRequest,
    priority: number,
    costFor: (inputTokens: number) => WorstCaseInput[],
    priceOpts: PriceOptions,
  ): Promise<GatewayResult> {
    const client = this.client!;
    // 1. Count input tokens (free, rate limited separately). No count, no call.
    let inputTokens: number;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.countTimeoutMs);
      try {
        inputTokens = await client.countTokens(countTokensBody(body), { timeoutMs: this.countTimeoutMs, signal: controller.signal });
      } finally {
        clearTimeout(timer);
      }
      if (!isCount(inputTokens)) throw new TypeError(`count_tokens returned ${String(inputTokens)}`);
    } catch (err) {
      return { ok: false, reason: 'count_failed', detail: `count_tokens failed, nothing reserved: ${errText(err)}` };
    }

    // 2. Reserve the worst case.
    let reserved;
    try {
      reserved = await this.guard.reserve({ jobId: call.jobId, priority, cost: costFor(inputTokens), kind: call.kind });
    } catch (err) {
      return { ok: false, reason: 'ledger_error', detail: `reserve failed: ${errText(err)}` };
    }
    if (!reserved.ok) {
      if (reserved.reason === 'duplicate') {
        return { ok: false, reason: 'duplicate', mode: reserved.mode, detail: reserved.detail, reservationId: reserved.reservation.id };
      }
      return { ok: false, reason: reserved.reason, mode: reserved.mode, detail: reserved.detail, retryAfterMs: 'retryAfterMs' in reserved ? reserved.retryAfterMs : undefined };
    }
    const reservationId = reserved.reservation.id;

    // 3. Dispatch with a hard deadline.
    const timeoutMs = call.timeoutMs ?? this.timeoutMs;
    const controller = new AbortController();
    const dispatched: Promise<ProviderMessage> = Promise.resolve().then(() => client.createMessage(body, { timeoutMs, signal: controller.signal }));
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = new Promise<{ deadline: true }>((resolve) => {
      timer = setTimeout(() => resolve({ deadline: true }), timeoutMs + this.graceMs);
    });
    const outcome = await Promise.race([
      dispatched.then(
        (message) => ({ message }),
        (error: unknown) => ({ error }),
      ),
      deadline,
    ]);
    clearTimeout(timer);

    if ('deadline' in outcome) {
      controller.abort();
      // If the client resolves later anyway, book the real usage instead of the full hold.
      dispatched.then(
        (message) => {
          this.warnUnpricedGeo(call, message, priceOpts);
          return this.settleWrite('late result', () =>
            this.guard.commit(reservationId, chargesFromMessage(message, priceOpts), { requestId: message?._request_id ?? null, price: priceOpts, note: 'late result' }),
          );
        },
        () => undefined,
      );
      await this.settleWrite('mark uncertain', () => this.guard.markUncertain(reservationId, 'deadline passed after dispatch'));
      this.onAlert(`call ${call.jobId} passed its deadline after dispatch; reservation ${reservationId} kept as uncertain`);
      return { ok: false, reason: 'uncertain', detail: 'no response before the deadline; the hold is kept until a late result, finalizeUncertain or sweepStale', reservationId };
    }

    if ('message' in outcome) return this.settleMessage(call, outcome.message, reservationId, priceOpts);
    return this.settleError(call, outcome.error, reservationId);
  }

  /** The response ran US-only but the hold was priced without the multiplier: say how to fix the config. */
  private warnUnpricedGeo(call: GatewayCall, message: ProviderMessage, priceOpts: PriceOptions): void {
    if (priceOpts.usOnlyInference || !responseRanUsOnly(message)) return;
    this.onAlert(
      `call ${call.jobId}: the response reports inference_geo "us" but the hold was priced without the US-only multiplier; ` +
        "the charge uses it. Set workspaceDefaultInferenceGeo: 'us' (or send inference_geo) so holds match.",
    );
  }

  private async settleMessage(call: GatewayCall, message: ProviderMessage, reservationId: string, priceOpts: PriceOptions): Promise<GatewayResult> {
    this.noteProviderOutcome(false, '');
    this.warnUnpricedGeo(call, message, priceOpts);
    const requestId = typeof message?._request_id === 'string' ? message._request_id : null;
    if (this.isUnbilledRefusal(message)) {
      await this.settleWrite('release', () => this.guard.release(reservationId, `unbilled refusal (${message.stop_details?.category ?? 'no category'})`));
      return { ok: false, reason: 'refusal', detail: `the model declined before any output (category ${message.stop_details?.category ?? 'null'}); not billed per the configured categories`, reservationId, microUsd: 0 };
    }
    const written = await this.settleWrite('commit', () =>
      this.guard.commit(reservationId, chargesFromMessage(message, priceOpts), { requestId, price: priceOpts }),
    );
    let microUsd = 0;
    let overcharge = false;
    let alert: string | null = null;
    if (written.ok && written.value.ok) {
      microUsd = written.value.chargedMicro;
      overcharge = written.value.overcharge;
      alert = written.value.alert;
      if (alert) this.onAlert(`call ${call.jobId}: ${alert}`);
    } else if (written.ok) {
      alert = `commit failed: ${written.value.detail}`;
      this.onAlert(`call ${call.jobId}: ${alert}`);
    } else {
      alert = 'ledger write pending: the charge is queued and new calls are refused until it is written';
    }
    if (message?.stop_reason === 'refusal') {
      // A refusal is billed. The tokens were spent even though there is no answer.
      return { ok: false, reason: 'refusal', detail: 'the model declined (stop_reason "refusal"); the attempt was billed and charged', reservationId, microUsd };
    }
    return {
      ok: true,
      message,
      text: messageText(message),
      microUsd,
      model: message?.model,
      requestId,
      reservationId,
      overcharge,
      alert,
    };
  }

  private async settleError(call: GatewayCall, error: unknown, reservationId: string): Promise<GatewayResult> {
    let outcome: ProviderOutcome;
    try {
      outcome = this.classify(error);
    } catch {
      outcome = { kind: 'uncertain', detail: errText(error) };
    }
    this.noteProviderOutcome(outcome.kind === 'rejected', outcome.detail);
    switch (outcome.kind) {
      case 'pre_dispatch':
        await this.settleWrite('release', () => this.guard.release(reservationId, `pre-dispatch failure: ${outcome.detail}`));
        return { ok: false, reason: 'provider_pre_dispatch', detail: outcome.detail, reservationId };
      case 'rejected':
        await this.settleWrite('release', () => this.guard.release(reservationId, `rejected ${outcome.status}: ${outcome.detail}`));
        return { ok: false, reason: 'provider_rejected', detail: outcome.detail, reservationId };
      case 'rate_limit':
        await this.settleWrite('release', () => this.guard.release(reservationId, `rate limited: ${outcome.detail}`));
        await this.settleWrite('cool-down', () => this.guard.recordProviderLimit('rate_limit', outcome.retryAfterMs, outcome.detail));
        return { ok: false, reason: 'rate_limited', detail: outcome.detail, reservationId, retryAfterMs: outcome.retryAfterMs ?? undefined };
      case 'spend_limit':
        await this.settleWrite('release', () => this.guard.release(reservationId, `provider spend limit: ${outcome.detail}`));
        await this.settleWrite('spend limit', () => this.guard.recordProviderLimit('spend_limit', null, outcome.detail));
        this.onAlert(`provider spend limit reached (${outcome.code ?? 'no code'}); calls are blocked until next month or guard.clearProviderSpendLimit(note)`);
        return { ok: false, reason: 'provider_spend_limit', detail: outcome.detail, reservationId };
      case 'billing':
        await this.settleWrite('release', () => this.guard.release(reservationId, `provider billing error: ${outcome.detail}`));
        await this.settleWrite('billing', () => this.guard.recordProviderLimit('billing', null, outcome.detail));
        this.onAlert('provider billing error (402): fix billing or top up credits, then call guard.clearProviderSpendLimit(note); calls are blocked until then');
        return { ok: false, reason: 'provider_billing', detail: outcome.detail, reservationId };
      default:
        await this.settleWrite('mark uncertain', () => this.guard.markUncertain(reservationId, outcome.detail));
        this.onAlert(`call ${call.jobId} ended uncertain (${outcome.detail}); reservation ${reservationId} kept`);
        return { ok: false, reason: 'uncertain', detail: outcome.detail, reservationId };
    }
  }
}
