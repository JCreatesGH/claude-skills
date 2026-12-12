/**
 * SpendGuard: the budget state machine.
 *
 *   reserve ─▶ reserved ─┬─▶ committed   (usage arrived; charge = actual cost)
 *                        ├─▶ released    (definitely not billed)
 *                        └─▶ uncertain ──┬─▶ committed  (late result, or committed_max)
 *                                        └─▶ released   (only on the provider's word)
 *
 * Gate: admit only if spent + reserved + worstCase <= ceiling(priority), where
 * spent = max(committed, provider-reported). Every check and every write happens inside one ledger
 * transaction, so two callers can never both spend the last dollar.
 */
import { randomUUID } from 'node:crypto';
import type { ChargeRow, Ledger, LedgerTx, MonthRow, ReconStatus, ReservationRow } from './ledger.ts';
import { fits, isCount, usdToMicro } from './money.ts';
import {
  PricingUnknownError,
  actualMicro,
  isModelPriced,
  worstCaseMicro,
  type PriceOptions,
  type PriceRegistry,
  type TokenUsage,
  type WorstCaseInput,
} from './price-registry.ts';

export interface GuardLimits {
  /** Absolute ceiling. Nothing configured below can exceed it. */
  hardMicro: number;
  /** The app's stop line (top priority may spend up to here). */
  stopMicro: number;
  /** Above this only top-priority work runs. */
  emergencyMicro: number;
  /** Above this only important work runs. */
  softMicro: number;
}

/** Smallest priority allowed to spend into each band. Defaults: normal 0, conserve 2, emergency 3. */
export interface PriorityBands {
  normal: number;
  conserve: number;
  emergency: number;
}

export type Mode =
  | 'normal'
  | 'conserve'
  | 'emergency'
  | 'exhausted'
  | 'paused'
  | 'fail_closed'
  | 'provider_spend_limit'
  | 'cooling_down'
  | 'reconciliation';

export type RefusalReason =
  | 'fail_closed'
  | 'paused'
  | 'provider_spend_limit'
  | 'rate_limited'
  | 'reconciliation'
  | 'reconciliation_stale'
  | 'budget'
  | 'pricing_unknown'
  | 'invalid';

export type FailClosedReason = 'overcharge' | 'pricing_unknown' | 'ledger_error' | 'reconciliation' | 'manual';

export interface SpendGuardOptions {
  ledger: Ledger;
  prices: PriceRegistry;
  limits: GuardLimits;
  minPriority?: Partial<PriorityBands>;
  /** Input-token padding for worst-case estimates. Default 1.15. */
  safety?: number;
  now?: () => Date;
  newId?: () => string;
  /** A reservation still 'reserved' after this long becomes 'uncertain'. Default 1 hour. */
  staleReservedMs?: number;
  /** Same, for batch reservations. Default 30 hours. */
  staleBatchMs?: number;
  /** An 'uncertain' reservation older than this is charged in full. Default 24 hours. */
  uncertainMaxMs?: number;
  /** Reservations made this close to month end are also charged to the next month. Default 25 hours. */
  straddleWindowMs?: number;
  /** If set, refuse work when the last healthy reconcile is older than this. Default: not enforced. */
  reconciliationMaxAgeMs?: number | null;
  /** Cool-down after a 429 with no usable retry-after. Default 60 s; any value is clamped to 1 s..1 h. */
  rateLimitCooldownMs?: number;
}

export interface ReserveRequest {
  jobId: string;
  priority: number;
  /** One worst case, or several summed (a request with refusal fallbacks prices every model it may run on). */
  cost: WorstCaseInput | WorstCaseInput[];
  kind?: string;
  batch?: boolean;
  note?: string;
}

export type ReserveResult =
  | { ok: true; reservation: ReservationRow; mode: Mode }
  | { ok: false; reason: 'duplicate'; reservation: ReservationRow; mode: Mode; detail: string }
  | { ok: false; reason: RefusalReason; mode: Mode; detail: string; retryAfterMs?: number };

export interface Charge {
  model: string;
  usage: TokenUsage;
  /**
   * Price modifiers for this attempt only (for example US-only inference read from the response).
   * They add to CommitOptions.price and never remove a modifier set there. batch always comes from
   * the reservation or CommitOptions.
   */
  price?: PriceOptions;
}

export interface CommitOptions {
  requestId?: string | null;
  note?: string;
  /** Price modifiers that applied to the call. batch defaults to the reservation's batch flag. */
  price?: PriceOptions;
}

export type CommitResult =
  | { ok: true; reservation: ReservationRow; chargedMicro: number; overcharge: boolean; alreadySettled: boolean; alert: string | null }
  | { ok: false; reason: 'not_found'; detail: string };

export interface ReconcileOptions {
  /** Provider figure is complete up to here (data_refreshed_at). Default: now. */
  asOf?: Date | string;
  note?: string;
}

export interface ReconcileResult {
  status: Exclude<ReconStatus, 'never'>;
  monthKey: string;
  providerMicro: number | null;
  lowerMicro: number;
  upperMicro: number;
  toleranceMicro: number;
  asOf: string;
}

export interface GuardSummary {
  monthKey: string;
  mode: Mode;
  limits: GuardLimits;
  committedMicro: number;
  reservedMicro: number;
  reportedMicro: number | null;
  spentMicro: number;
  remainingMicro: number;
  ownerLimitMicro: number | null;
  paused: boolean;
  failClosed: { reason: string; at: string | null; note: string | null } | null;
  cooldownUntil: string | null;
  spendLimitAt: string | null;
  reconciliation: { status: string; at: string | null; note: string | null };
  openReservations: number;
}

const HOUR = 3_600_000;
const RECON_ABS_TOLERANCE_MICRO = 50_000; // $0.05
const RECON_REL_TOLERANCE_DIVISOR = 100; // 1%
const KNOWN_RECON: ReadonlySet<string> = new Set(['never', 'healthy', 'discrepancy', 'unavailable']);

export class LedgerInvariantError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'LedgerInvariantError';
  }
}

export function monthKeyOf(date: Date): string {
  return date.toISOString().slice(0, 7);
}

export function monthEndMs(monthKey: string): number {
  const [y, m] = monthKey.split('-').map(Number);
  return Date.UTC(y!, m!, 1); // Date.UTC months are 0-based, so this is the first instant of the next month.
}

/** A timestamp that cannot be parsed counts as "far future": a garbled cool-down keeps blocking. */
function parseOrFuture(iso: string | null): number {
  if (iso === null) return -Infinity;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? Infinity : t;
}

/** Lower-only limit resolution: soft <= emergency <= stop <= hard, and garbage resolves to 0. */
export function resolveLimits(limits: GuardLimits, ownerLimitMicro: number | null = null): GuardLimits {
  const v = (x: unknown) => (isCount(x) ? x : 0);
  const hardMicro = v(limits?.hardMicro);
  let stopMicro = Math.min(v(limits?.stopMicro), hardMicro);
  if (ownerLimitMicro !== null && ownerLimitMicro !== undefined) stopMicro = Math.min(stopMicro, v(ownerLimitMicro));
  const emergencyMicro = Math.min(v(limits?.emergencyMicro), stopMicro);
  const softMicro = Math.min(v(limits?.softMicro), emergencyMicro);
  return { hardMicro, stopMicro, emergencyMicro, softMicro };
}

export function spentMicro(month: MonthRow): number {
  return Math.max(month.committedMicro, month.reportedMicro ?? 0);
}

export class SpendGuard {
  readonly ledger: Ledger;
  readonly prices: PriceRegistry;
  private readonly limits: GuardLimits;
  private readonly bands: PriorityBands;
  private readonly safety: number | undefined;
  private readonly clock: () => Date;
  private readonly newId: () => string;
  private readonly staleReservedMs: number;
  private readonly staleBatchMs: number;
  private readonly uncertainMaxMs: number;
  private readonly straddleWindowMs: number;
  private readonly reconciliationMaxAgeMs: number | null;
  private readonly rateLimitCooldownMs: number;

  constructor(options: SpendGuardOptions) {
    if (!options?.ledger || !options.prices) throw new TypeError('SpendGuard needs a ledger and a price registry');
    this.ledger = options.ledger;
    this.prices = options.prices;
    this.limits = { ...options.limits };
    const b = { normal: 0, conserve: 2, emergency: 3, ...options.minPriority };
    if (![b.normal, b.conserve, b.emergency].every(isCount) || !(b.normal <= b.conserve && b.conserve <= b.emergency)) {
      throw new RangeError('minPriority must be non-negative integers with normal <= conserve <= emergency');
    }
    this.bands = b;
    this.safety = options.safety;
    this.clock = options.now ?? (() => new Date());
    this.newId = options.newId ?? randomUUID;
    this.staleReservedMs = options.staleReservedMs ?? HOUR;
    this.staleBatchMs = options.staleBatchMs ?? 30 * HOUR;
    this.uncertainMaxMs = options.uncertainMaxMs ?? 24 * HOUR;
    this.straddleWindowMs = options.straddleWindowMs ?? 25 * HOUR;
    this.reconciliationMaxAgeMs = options.reconciliationMaxAgeMs ?? null;
    this.rateLimitCooldownMs = options.rateLimitCooldownMs ?? 60_000;
  }

  // ---------------------------------------------------------------- helpers

  private now(): Date {
    const d = this.clock();
    if (!(d instanceof Date) || Number.isNaN(d.getTime())) throw new RangeError('clock returned an invalid date');
    return d;
  }

  /** Run a write transaction; a broken invariant rolls back, then trips fail-closed in a fresh transaction. */
  private async write<T>(fn: (tx: LedgerTx, now: Date) => Promise<T>): Promise<T> {
    try {
      // The clock is read inside the transaction, so a call that waited for the lock uses the time it runs.
      return await this.ledger.transaction((tx) => fn(tx, this.now()));
    } catch (err) {
      if (err instanceof LedgerInvariantError) {
        await this.tripFailClosed('ledger_error', err.message).catch(() => undefined);
      }
      throw err;
    }
  }

  /** R1: the first operation in a new UTC month opens its bucket; a clock that steps back never reopens an old one. */
  private async ensureMonth(tx: LedgerTx, now: Date): Promise<MonthRow> {
    const key = monthKeyOf(now);
    const latest = await tx.latestMonth();
    if (latest && key <= latest.monthKey) return latest;
    const open = await tx.listReservations(['reserved', 'uncertain']);
    const iso = now.toISOString();
    const nowMs = now.getTime();
    const row: MonthRow = {
      monthKey: key,
      createdAt: iso,
      updatedAt: iso,
      committedMicro: 0,
      // R3: open holds carry into the new month.
      reservedMicro: open.reduce((sum, r) => sum + r.maxMicro, 0),
      reportedMicro: null,
      reportedAsOf: null,
      // R5: owner limit, pause, fail-closed and reconciliation carry; a provider spend limit does not;
      // a cool-down carries only while it has not expired.
      ownerLimitMicro: latest?.ownerLimitMicro ?? null,
      paused: latest?.paused ?? false,
      failClosedReason: latest?.failClosedReason ?? null,
      failClosedAt: latest?.failClosedAt ?? null,
      failClosedNote: latest?.failClosedNote ?? null,
      cooldownUntil: latest?.cooldownUntil && parseOrFuture(latest.cooldownUntil) > nowMs ? latest.cooldownUntil : null,
      spendLimitAt: null,
      reconStatus: latest?.reconStatus ?? 'never',
      reconAt: latest?.reconAt ?? null,
      reconNote: latest?.reconNote ?? null,
    };
    await tx.putMonth(row);
    await tx.appendEvent({ at: iso, kind: 'month_opened', detail: `${key} opened with ${open.length} open reservation(s) carried` });
    return row;
  }

  private ceilingFor(priority: number, limits: GuardLimits): number {
    if (priority >= this.bands.emergency) return limits.stopMicro;
    if (priority >= this.bands.conserve) return limits.emergencyMicro;
    if (priority >= this.bands.normal) return limits.softMicro;
    return 0;
  }

  private blocker(month: MonthRow, nowMs: number): { reason: RefusalReason; mode: Mode; detail: string; retryAfterMs?: number } | null {
    if (month.failClosedReason !== null) {
      return { reason: 'fail_closed', mode: 'fail_closed', detail: `fail-closed (${month.failClosedReason}) since ${month.failClosedAt ?? 'unknown'}${month.failClosedNote ? `: ${month.failClosedNote}` : ''}` };
    }
    if (month.paused) return { reason: 'paused', mode: 'paused', detail: 'spending is paused by the owner' };
    if (month.spendLimitAt !== null) {
      return { reason: 'provider_spend_limit', mode: 'provider_spend_limit', detail: `provider spend limit or billing error at ${month.spendLimitAt}; blocked until next month or clearProviderSpendLimit` };
    }
    const until = parseOrFuture(month.cooldownUntil);
    if (until > nowMs) {
      const retryAfterMs = Number.isFinite(until) ? until - nowMs : this.rateLimitCooldownMs;
      return { reason: 'rate_limited', mode: 'cooling_down', detail: `rate-limit cool-down until ${month.cooldownUntil}`, retryAfterMs };
    }
    if (!KNOWN_RECON.has(month.reconStatus) || month.reconStatus === 'discrepancy' || month.reconStatus === 'unavailable') {
      return { reason: 'reconciliation', mode: 'reconciliation', detail: `last reconciliation was ${month.reconStatus}${month.reconNote ? `: ${month.reconNote}` : ''}` };
    }
    if (this.reconciliationMaxAgeMs !== null) {
      const at = month.reconAt === null ? -Infinity : Date.parse(month.reconAt);
      if (month.reconStatus !== 'healthy' || !(nowMs - at <= this.reconciliationMaxAgeMs)) {
        return { reason: 'reconciliation_stale', mode: 'reconciliation', detail: 'no healthy reconciliation recent enough' };
      }
    }
    return null;
  }

  private budgetMode(month: MonthRow, limits: GuardLimits): Mode {
    const used = spentMicro(month) + month.reservedMicro;
    if (used >= limits.stopMicro) return 'exhausted';
    if (used >= limits.emergencyMicro) return 'emergency';
    if (used >= limits.softMicro) return 'conserve';
    return 'normal';
  }

  private modeOf(month: MonthRow, nowMs: number): Mode {
    return this.blocker(month, nowMs)?.mode ?? this.budgetMode(month, resolveLimits(this.limits, month.ownerLimitMicro));
  }

  private isStraddle(res: ReservationRow): boolean {
    return Date.parse(res.createdAt) >= monthEndMs(res.monthKey) - this.straddleWindowMs;
  }

  /** R2 + R4: the hold leaves every month that carried it; the charge lands in its own month, and in later months if it straddles. */
  private async settle(
    tx: LedgerTx,
    res: ReservationRow,
    status: 'committed' | 'released',
    charges: Array<Omit<ChargeRow, 'id' | 'reservationId' | 'monthKey' | 'carriedThrough' | 'straddle' | 'createdAt'>>,
    now: Date,
    note: string | null,
  ): Promise<ReservationRow> {
    const hold = res.status === 'reserved' || res.status === 'uncertain' ? res.maxMicro : 0;
    const total = charges.reduce((s, c) => s + c.micro, 0);
    if (!isCount(total)) throw new LedgerInvariantError(`charge total out of range for ${res.id}`);
    const straddle = this.isStraddle(res);
    const own = await tx.getMonth(res.monthKey);
    if (!own) throw new LedgerInvariantError(`month ${res.monthKey} missing for reservation ${res.id}`);
    const later = await tx.monthsAfter(res.monthKey);
    const iso = now.toISOString();
    for (const m of [own, ...later]) {
      const carriesCharge = m === own || straddle;
      m.reservedMicro -= hold;
      if (carriesCharge) m.committedMicro += total;
      if (m.reservedMicro < 0 || !isCount(m.committedMicro)) {
        throw new LedgerInvariantError(`month ${m.monthKey} would go out of range settling ${res.id}`);
      }
      m.updatedAt = iso;
      await tx.putMonth(m);
    }
    const carriedThrough = later.length ? later[later.length - 1]!.monthKey : res.monthKey;
    for (const c of charges) {
      await tx.insertCharge({ ...c, id: this.newId(), reservationId: res.id, monthKey: res.monthKey, carriedThrough, straddle, createdAt: iso });
    }
    const updated: ReservationRow = {
      ...res,
      status,
      chargedMicro: status === 'committed' ? (res.chargedMicro ?? 0) + total : res.chargedMicro,
      note: note ?? res.note,
      updatedAt: iso,
    };
    await tx.putReservation(updated);
    return updated;
  }

  private async trip(tx: LedgerTx, month: MonthRow, reason: FailClosedReason, note: string, now: Date): Promise<void> {
    const iso = now.toISOString();
    if (month.failClosedReason === null) {
      // The first cause is kept: it is the one an operator needs to see.
      month.failClosedReason = reason;
      month.failClosedAt = iso;
      month.failClosedNote = note.slice(0, 500);
      month.updatedAt = iso;
      await tx.putMonth(month);
    }
    await tx.appendEvent({ at: iso, kind: 'fail_closed', detail: `${reason}: ${note}`.slice(0, 1000) });
  }

  // ---------------------------------------------------------------- public API

  /** Worst-case cost of one or more calls (summed), in micro-USD. Throws PricingUnknownError. */
  estimate(cost: WorstCaseInput | WorstCaseInput[]): number {
    const list = Array.isArray(cost) ? cost : [cost];
    if (list.length === 0) throw new RangeError('estimate needs at least one cost entry');
    return list.reduce((sum, c) => sum + worstCaseMicro(this.prices, { ...c, safety: c.safety ?? this.safety }), 0);
  }

  isModelPriced(model: string): boolean {
    return isModelPriced(this.prices, model);
  }

  async reserve(req: ReserveRequest): Promise<ReserveResult> {
    if (!req || typeof req.jobId !== 'string' || req.jobId === '' || req.jobId.length > 200) {
      return { ok: false, reason: 'invalid', mode: 'normal', detail: 'jobId must be a non-empty string (max 200 chars)' };
    }
    if (!isCount(req.priority)) return { ok: false, reason: 'invalid', mode: 'normal', detail: 'priority must be a non-negative integer' };
    let maxMicro: number;
    let model: string;
    try {
      const list = (Array.isArray(req.cost) ? req.cost : [req.cost]).map((c) => ({ ...c, batch: c.batch ?? req.batch === true }));
      maxMicro = this.estimate(list);
      model = list[0]!.model;
    } catch (err) {
      if (err instanceof PricingUnknownError) return { ok: false, reason: 'pricing_unknown', mode: 'normal', detail: err.message };
      return { ok: false, reason: 'invalid', mode: 'normal', detail: err instanceof Error ? err.message : String(err) };
    }
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const nowMs = now.getTime();
      const existing = await tx.getReservationByJob(req.jobId);
      if (existing) {
        return { ok: false, reason: 'duplicate', reservation: existing, mode: this.modeOf(month, nowMs), detail: `job ${req.jobId} already has reservation ${existing.id} (${existing.status})` };
      }
      const blocked = this.blocker(month, nowMs);
      if (blocked) return { ok: false, ...blocked };
      const limits = resolveLimits(this.limits, month.ownerLimitMicro);
      const ceiling = this.ceilingFor(req.priority, limits);
      if (!fits(spentMicro(month), month.reservedMicro, maxMicro, ceiling)) {
        return {
          ok: false,
          reason: 'budget',
          mode: this.budgetMode(month, limits),
          detail: `worst case ${maxMicro} micro-USD does not fit: spent ${spentMicro(month)} + reserved ${month.reservedMicro} vs ceiling ${ceiling} for priority ${req.priority}`,
        };
      }
      const iso = now.toISOString();
      const reservation: ReservationRow = {
        id: this.newId(),
        jobId: req.jobId,
        monthKey: month.monthKey,
        kind: req.kind ?? 'messages',
        model,
        priority: req.priority,
        batch: req.batch === true,
        maxMicro,
        status: 'reserved',
        chargedMicro: null,
        note: req.note ?? null,
        createdAt: iso,
        updatedAt: iso,
      };
      await tx.putReservation(reservation);
      month.reservedMicro += maxMicro;
      month.updatedAt = iso;
      await tx.putMonth(month);
      return { ok: true, reservation, mode: this.budgetMode(month, limits) };
    });
  }

  /**
   * Book the actual cost. Pass every billed attempt: for a response with usage.iterations (refusal
   * fallbacks), one Charge per iteration. Exactly once: a second commit changes nothing.
   */
  async commit(reservationId: string, charges: Charge[], opts: CommitOptions = {}): Promise<CommitResult> {
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const res = await tx.getReservation(reservationId);
      if (!res) return { ok: false, reason: 'not_found', detail: `no reservation ${reservationId}` };
      if (res.status === 'committed') {
        return { ok: true, reservation: res, chargedMicro: res.chargedMicro ?? 0, overcharge: false, alreadySettled: true, alert: null };
      }
      const alerts: string[] = [];
      const priceOpts: PriceOptions = { batch: res.batch, ...opts.price };
      const rows: Array<Omit<ChargeRow, 'id' | 'reservationId' | 'monthKey' | 'carriedThrough' | 'straddle' | 'createdAt'>> = [];
      const list = Array.isArray(charges) && charges.length > 0 ? charges : [];
      if (list.length === 0) alerts.push('no usage reported; charged the full hold');
      for (const c of list) {
        let micro: number;
        const own = c?.price;
        const chargeOpts: PriceOptions = {
          batch: priceOpts.batch,
          usOnlyInference: priceOpts.usOnlyInference === true || own?.usOnlyInference === true,
          fastMode: priceOpts.fastMode === true || own?.fastMode === true,
        };
        try {
          micro = actualMicro(this.prices, c.model, c.usage, chargeOpts);
        } catch (err) {
          // Unpriceable or malformed usage: book at least the whole hold and stop spending.
          micro = res.maxMicro;
          alerts.push(`pricing_unknown: ${err instanceof Error ? err.message : String(err)}`);
        }
        const u = c.usage ?? {};
        const n = (x: unknown) => (isCount(x) ? x : 0);
        rows.push({
          model: typeof c.model === 'string' ? c.model.slice(0, 100) : 'unknown',
          inputTokens: n(u.input_tokens),
          outputTokens: n(u.output_tokens),
          cacheReadTokens: n(u.cache_read_input_tokens),
          cacheWriteTokens: n(u.cache_creation_input_tokens),
          micro,
          requestId: opts.requestId ?? null,
          source: 'usage',
        });
      }
      if (rows.length === 0) {
        rows.push({ model: res.model, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0, micro: res.maxMicro, requestId: opts.requestId ?? null, source: 'committed_max' });
      }
      const wasReleased = res.status === 'released';
      const updated = await this.settle(tx, res, 'committed', rows, now, opts.note ?? null);
      const charged = rows.reduce((s, r) => s + r.micro, 0);
      const overcharge = charged > res.maxMicro;
      // settle() rewrote the month rows; re-read before tripping so the trip does not undo it.
      const fresh = (await tx.getMonth(month.monthKey))!;
      if (wasReleased) {
        alerts.push('a charge arrived for a reservation that had been released');
        await this.trip(tx, fresh, 'ledger_error', `charge ${charged} micro-USD for released reservation ${res.id}`, now);
      } else if (alerts.some((a) => a.startsWith('pricing_unknown'))) {
        await this.trip(tx, fresh, 'pricing_unknown', `${alerts.join('; ')} (reservation ${res.id})`, now);
      } else if (overcharge) {
        await this.trip(tx, fresh, 'overcharge', `reservation ${res.id} held ${res.maxMicro} but cost ${charged} micro-USD`, now);
      }
      if (overcharge) alerts.push(`overcharge: held ${res.maxMicro}, cost ${charged}`);
      return { ok: true, reservation: updated, chargedMicro: charged, overcharge, alreadySettled: false, alert: alerts.length ? alerts.join('; ') : null };
    });
  }

  /** The call was dispatched and the outcome is unknown. The hold stays. */
  async markUncertain(reservationId: string, note?: string): Promise<boolean> {
    return this.write(async (tx, now) => {
      await this.ensureMonth(tx, now);
      const res = await tx.getReservation(reservationId);
      if (!res || res.status !== 'reserved') return false;
      await tx.putReservation({ ...res, status: 'uncertain', note: note ?? res.note, updatedAt: now.toISOString() });
      return true;
    });
  }

  /** The call was definitely not billed (failed before dispatch, or a documented unbilled error). */
  async release(reservationId: string, note?: string): Promise<boolean> {
    return this.write(async (tx, now) => {
      await this.ensureMonth(tx, now);
      const res = await tx.getReservation(reservationId);
      if (!res || res.status !== 'reserved') return false;
      await this.settle(tx, res, 'released', [], now, note ?? null);
      return true;
    });
  }

  /**
   * Close an uncertain reservation. 'committed_max' charges the whole hold (the default when nobody
   * knows). 'released_by_provider' frees it and is only for when the provider confirmed no charge.
   */
  async finalizeUncertain(reservationId: string, outcome: 'committed_max' | 'released_by_provider', note?: string): Promise<boolean> {
    return this.write(async (tx, now) => {
      await this.ensureMonth(tx, now);
      const res = await tx.getReservation(reservationId);
      if (!res || res.status !== 'uncertain') return false;
      if (outcome === 'released_by_provider') {
        await this.settle(tx, res, 'released', [], now, note ?? 'released on the provider\'s word');
      } else if (outcome === 'committed_max') {
        await this.settle(tx, res, 'committed', [{ model: res.model, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0, micro: res.maxMicro, requestId: null, source: 'committed_max' }], now, note ?? 'committed at the full hold');
      } else {
        throw new RangeError(`unknown outcome ${String(outcome)}`);
      }
      await tx.appendEvent({ at: now.toISOString(), kind: 'finalize_uncertain', detail: `${res.id} -> ${outcome}` });
      return true;
    });
  }

  /** R6: stale 'reserved' becomes 'uncertain'; long-uncertain is charged in full. Never frees money. */
  async sweepStale(): Promise<{ markedUncertain: number; committedMax: number }> {
    return this.write(async (tx, now) => {
      await this.ensureMonth(tx, now);
      const nowMs = now.getTime();
      const iso = now.toISOString();
      let markedUncertain = 0;
      let committedMax = 0;
      for (const res of await tx.listReservations(['reserved', 'uncertain'])) {
        if (res.status === 'reserved') {
          const limit = res.batch ? this.staleBatchMs : this.staleReservedMs;
          if (nowMs - Date.parse(res.createdAt) > limit) {
            await tx.putReservation({ ...res, status: 'uncertain', note: 'stale: no outcome recorded', updatedAt: iso });
            markedUncertain += 1;
          }
        } else if (nowMs - Date.parse(res.updatedAt) > this.uncertainMaxMs) {
          await this.settle(tx, res, 'committed', [{ model: res.model, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0, micro: res.maxMicro, requestId: null, source: 'committed_max' }], now, 'uncertain too long: committed at the full hold');
          committedMax += 1;
        }
      }
      if (markedUncertain || committedMax) {
        await tx.appendEvent({ at: iso, kind: 'sweep', detail: `${markedUncertain} marked uncertain, ${committedMax} committed at max` });
      }
      return { markedUncertain, committedMax };
    });
  }

  async tripFailClosed(reason: FailClosedReason, note: string): Promise<void> {
    await this.ledger.transaction(async (tx) => {
      const now = this.now();
      const month = await this.ensureMonth(tx, now);
      await this.trip(tx, month, reason, note, now);
    });
  }

  /** Clears fail-closed only after a healthy reconciliation that happened after the trip. */
  async clearFailClosed(note: string): Promise<{ ok: boolean; detail: string }> {
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      if (month.failClosedReason === null) return { ok: true, detail: 'not fail-closed' };
      const trippedAt = parseOrFuture(month.failClosedAt);
      const reconAt = month.reconAt === null ? -Infinity : Date.parse(month.reconAt);
      if (month.reconStatus !== 'healthy' || !(reconAt > trippedAt)) {
        return { ok: false, detail: 'run a reconciliation first: clearing needs a healthy reconciliation made after the trip' };
      }
      const iso = now.toISOString();
      await tx.appendEvent({ at: iso, kind: 'fail_closed_cleared', detail: `${month.failClosedReason} cleared: ${note}`.slice(0, 1000) });
      await tx.putMonth({ ...month, failClosedReason: null, failClosedAt: null, failClosedNote: null, updatedAt: iso });
      return { ok: true, detail: 'cleared' };
    });
  }

  async setPaused(paused: boolean, note = ''): Promise<void> {
    await this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const iso = now.toISOString();
      await tx.putMonth({ ...month, paused: paused === true, updatedAt: iso });
      await tx.appendEvent({ at: iso, kind: paused ? 'paused' : 'resumed', detail: note.slice(0, 500) });
    });
  }

  /** Owner limit in USD ("25.00"). Rounded down, never above the configured stop line. null removes it. */
  async setOwnerLimit(usd: string | number | null, note = ''): Promise<number | null> {
    const micro = usd === null ? null : Math.min(usdToMicro(usd, 'down'), resolveLimits(this.limits).stopMicro);
    await this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const iso = now.toISOString();
      await tx.putMonth({ ...month, ownerLimitMicro: micro, updatedAt: iso });
      await tx.appendEvent({ at: iso, kind: 'owner_limit', detail: `${micro === null ? 'removed' : `${micro} micro-USD`} ${note}`.slice(0, 500) });
    });
    return micro;
  }

  /**
   * A 429 rate limit starts a cool-down (only ever extended, never shortened). A spend-limit or
   * billing error blocks everything until the next UTC month or clearProviderSpendLimit().
   */
  async recordProviderLimit(kind: 'rate_limit' | 'spend_limit' | 'billing', retryAfterMs: number | null = null, note = ''): Promise<void> {
    await this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const iso = now.toISOString();
      if (kind === 'spend_limit' || kind === 'billing') {
        await tx.putMonth({ ...month, spendLimitAt: month.spendLimitAt ?? iso, updatedAt: iso });
      } else {
        const wanted = typeof retryAfterMs === 'number' && Number.isFinite(retryAfterMs) ? retryAfterMs : this.rateLimitCooldownMs;
        const ms = Math.min(Math.max(wanted, 1000), HOUR);
        const until = now.getTime() + ms;
        const current = parseOrFuture(month.cooldownUntil);
        const cooldownUntil = current >= until ? month.cooldownUntil : new Date(until).toISOString();
        await tx.putMonth({ ...month, cooldownUntil, updatedAt: iso });
      }
      await tx.appendEvent({ at: iso, kind: `provider_${kind}`, detail: note.slice(0, 500) });
    });
  }

  /**
   * Lift a provider spend-limit or billing block before the month ends, after you topped up credits,
   * fixed billing, or raised the tier or contract limit. A note saying what changed is required. If
   * the provider still refuses, the next call records the block again.
   */
  async clearProviderSpendLimit(note: string): Promise<{ ok: boolean; detail: string }> {
    if (typeof note !== 'string' || note.trim() === '') {
      return { ok: false, detail: 'a note saying what changed (credits topped up, limit raised) is required' };
    }
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      if (month.spendLimitAt === null) return { ok: true, detail: 'no provider spend limit recorded' };
      const iso = now.toISOString();
      await tx.appendEvent({ at: iso, kind: 'provider_spend_limit_cleared', detail: `recorded at ${month.spendLimitAt}; ${note}`.slice(0, 1000) });
      await tx.putMonth({ ...month, spendLimitAt: null, updatedAt: iso });
      return { ok: true, detail: 'cleared' };
    });
  }

  /**
   * Compare the provider's month-to-date figure with the ledger.
   *   lower = this month's charges written up to asOf
   *   upper = all this month's charges + straddling charges carried in + open holds
   * Healthy when lower - tol <= provider <= upper + tol, tol = max($0.05, 1%). A discrepancy trips
   * fail-closed; a missing figure (null) blocks until a healthy reconcile.
   */
  async reconcile(providerMicro: number | null, opts: ReconcileOptions = {}): Promise<ReconcileResult> {
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const nowMs = now.getTime();
      let asOfMs = opts.asOf === undefined ? nowMs : new Date(opts.asOf).getTime();
      if (Number.isNaN(asOfMs)) asOfMs = -Infinity;
      asOfMs = Math.min(asOfMs, nowMs);
      const charges = await tx.listCharges();
      let lower = 0;
      let own = 0;
      let carried = 0;
      for (const c of charges) {
        if (c.monthKey === month.monthKey) {
          own += c.micro;
          if (Date.parse(c.createdAt) <= asOfMs) lower += c.micro;
        } else if (c.straddle && c.monthKey < month.monthKey && c.carriedThrough >= month.monthKey) {
          carried += c.micro;
        }
      }
      const upper = own + carried + month.reservedMicro;
      const valid = providerMicro !== null && isCount(providerMicro);
      const tolerance = Math.max(RECON_ABS_TOLERANCE_MICRO, Math.ceil(Math.max(valid ? providerMicro : 0, upper) / RECON_REL_TOLERANCE_DIVISOR));
      let status: ReconcileResult['status'];
      if (!valid) status = 'unavailable';
      else status = providerMicro >= lower - tolerance && providerMicro <= upper + tolerance ? 'healthy' : 'discrepancy';
      const iso = now.toISOString();
      const asOfIso = Number.isFinite(asOfMs) ? new Date(asOfMs).toISOString() : iso;
      const detail = valid
        ? `provider ${providerMicro} vs ledger [${lower}, ${upper}] +/- ${tolerance} as of ${asOfIso}`
        : `provider figure unavailable${providerMicro !== null ? ` (malformed: ${String(providerMicro).slice(0, 40)})` : ''}`;
      const note = `${detail}${opts.note ? `; ${opts.note}` : ''}`.slice(0, 500);
      const updated: MonthRow = {
        ...month,
        reportedMicro: valid ? providerMicro : month.reportedMicro,
        reportedAsOf: valid ? asOfIso : month.reportedAsOf,
        reconStatus: status,
        reconAt: iso,
        reconNote: note,
        updatedAt: iso,
      };
      await tx.putMonth(updated);
      await tx.appendEvent({ at: iso, kind: `reconcile_${status}`, detail: note });
      if (status === 'discrepancy') await this.trip(tx, updated, 'reconciliation', note, now);
      return { status, monthKey: month.monthKey, providerMicro: valid ? providerMicro : null, lowerMicro: lower, upperMicro: upper, toleranceMicro: tolerance, asOf: asOfIso };
    });
  }

  /** Would a call of this priority and worst case be admitted right now? A preview; reserve() decides. */
  async admission(priority: number, worstMicro = 0): Promise<{ admit: boolean; mode: Mode; reason: RefusalReason | null; detail: string; retryAfterMs?: number }> {
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const blocked = this.blocker(month, now.getTime());
      if (blocked) return { admit: false, mode: blocked.mode, reason: blocked.reason, detail: blocked.detail, retryAfterMs: blocked.retryAfterMs };
      const limits = resolveLimits(this.limits, month.ownerLimitMicro);
      const mode = this.budgetMode(month, limits);
      if (!isCount(priority)) return { admit: false, mode, reason: 'invalid', detail: 'priority must be a non-negative integer' };
      const ceiling = this.ceilingFor(priority, limits);
      const ok = fits(spentMicro(month), month.reservedMicro, worstMicro, ceiling);
      const detail = ok
        ? 'fits'
        : `worst case ${worstMicro} micro-USD does not fit: spent ${spentMicro(month)} + reserved ${month.reservedMicro} vs ceiling ${ceiling} for priority ${priority} (${mode} mode)`;
      return { admit: ok, mode, reason: ok ? null : 'budget', detail };
    });
  }

  async summary(): Promise<GuardSummary> {
    return this.write(async (tx, now) => {
      const month = await this.ensureMonth(tx, now);
      const limits = resolveLimits(this.limits, month.ownerLimitMicro);
      const spent = spentMicro(month);
      const open = await tx.listReservations(['reserved', 'uncertain']);
      return {
        monthKey: month.monthKey,
        mode: this.modeOf(month, now.getTime()),
        limits,
        committedMicro: month.committedMicro,
        reservedMicro: month.reservedMicro,
        reportedMicro: month.reportedMicro,
        spentMicro: spent,
        remainingMicro: Math.max(0, limits.stopMicro - spent - month.reservedMicro),
        ownerLimitMicro: month.ownerLimitMicro,
        paused: month.paused,
        failClosed: month.failClosedReason === null ? null : { reason: month.failClosedReason, at: month.failClosedAt, note: month.failClosedNote },
        cooldownUntil: month.cooldownUntil,
        spendLimitAt: month.spendLimitAt,
        reconciliation: { status: month.reconStatus, at: month.reconAt, note: month.reconNote },
        openReservations: open.length,
      };
    });
  }

  async getReservation(id: string): Promise<ReservationRow | null> {
    return this.ledger.transaction((tx) => tx.getReservation(id));
  }

  async getReservationByJob(jobId: string): Promise<ReservationRow | null> {
    return this.ledger.transaction((tx) => tx.getReservationByJob(jobId));
  }

  async listOpenReservations(): Promise<ReservationRow[]> {
    return this.ledger.transaction((tx) => tx.listReservations(['reserved', 'uncertain']));
  }
}
