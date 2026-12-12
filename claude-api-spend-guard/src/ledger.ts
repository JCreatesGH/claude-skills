/**
 * Ledger storage contract. The guard runs every read-modify-write inside ONE
 * `ledger.transaction(fn)` call, and an implementation must make those transactions serializable:
 * no two may interleave, in this process or any other process that shares the store.
 *
 * - MemoryLedger (this file): one process, tests and demos.
 * - SqliteLedger (sqlite-ledger.ts): node:sqlite, BEGIN IMMEDIATE, safe across processes.
 * - Postgres: see references/postgres-ledger.md (advisory lock + SELECT ... FOR UPDATE).
 */

export type ReservationStatus = 'reserved' | 'committed' | 'released' | 'uncertain';
export type ReconStatus = 'never' | 'healthy' | 'discrepancy' | 'unavailable';

export interface MonthRow {
  /** UTC month, "YYYY-MM". */
  monthKey: string;
  createdAt: string;
  updatedAt: string;
  /** Charges booked to this month (own charges plus straddling charges carried in). */
  committedMicro: number;
  /** Holds of every open reservation, from this month and every earlier month. */
  reservedMicro: number;
  /** Month-to-date spend the provider reported at the last reconcile, if any. */
  reportedMicro: number | null;
  reportedAsOf: string | null;
  /** Owner-set limit (can only lower the stop line). */
  ownerLimitMicro: number | null;
  paused: boolean;
  failClosedReason: string | null;
  failClosedAt: string | null;
  failClosedNote: string | null;
  /** Rate-limit cool-down: no dispatch before this instant. */
  cooldownUntil: string | null;
  /** The provider said the spend limit is reached: nothing dispatches for the rest of this month. */
  spendLimitAt: string | null;
  reconStatus: ReconStatus;
  reconAt: string | null;
  reconNote: string | null;
}

export interface ReservationRow {
  id: string;
  jobId: string;
  monthKey: string;
  kind: string;
  model: string;
  priority: number;
  batch: boolean;
  maxMicro: number;
  status: ReservationStatus;
  chargedMicro: number | null;
  note: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface ChargeRow {
  id: string;
  reservationId: string;
  /** The reservation's month: the charge always belongs here. */
  monthKey: string;
  /** Latest month that existed when the charge was written. */
  carriedThrough: string;
  /** Reserved close enough to month end that the provider may bill it next month. */
  straddle: boolean;
  model: string;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  micro: number;
  requestId: string | null;
  source: 'usage' | 'committed_max';
  createdAt: string;
}

export interface EventRow {
  at: string;
  kind: string;
  detail: string;
}

export interface LedgerTx {
  getMonth(monthKey: string): Promise<MonthRow | null>;
  latestMonth(): Promise<MonthRow | null>;
  /** Months with a key strictly greater than monthKey, ascending. */
  monthsAfter(monthKey: string): Promise<MonthRow[]>;
  listMonths(): Promise<MonthRow[]>;
  putMonth(row: MonthRow): Promise<void>;
  getReservation(id: string): Promise<ReservationRow | null>;
  getReservationByJob(jobId: string): Promise<ReservationRow | null>;
  listReservations(statuses?: ReservationStatus[]): Promise<ReservationRow[]>;
  putReservation(row: ReservationRow): Promise<void>;
  insertCharge(row: ChargeRow): Promise<void>;
  listCharges(): Promise<ChargeRow[]>;
  appendEvent(row: EventRow): Promise<void>;
  listEvents(limit?: number): Promise<EventRow[]>;
}

export interface Ledger {
  /** Run fn atomically. A throw rolls back every write fn made. */
  transaction<T>(fn: (tx: LedgerTx) => Promise<T>): Promise<T>;
  close?(): void;
}

/** FIFO async mutex: one holder at a time, in arrival order. */
export class Mutex {
  private tail: Promise<void> = Promise.resolve();

  async run<T>(fn: () => Promise<T>): Promise<T> {
    let release!: () => void;
    const next = new Promise<void>((resolve) => { release = resolve; });
    const previous = this.tail;
    this.tail = previous.then(() => next);
    await previous;
    try {
      return await fn();
    } finally {
      release();
    }
  }
}

interface MemoryState {
  months: Map<string, MonthRow>;
  reservations: Map<string, ReservationRow>;
  jobs: Map<string, string>;
  charges: ChargeRow[];
  events: EventRow[];
}

function emptyState(): MemoryState {
  return { months: new Map(), reservations: new Map(), jobs: new Map(), charges: [], events: [] };
}

const copy = <T extends object>(row: T): T => ({ ...row });

export interface MemoryLedgerOptions {
  /** Called after every committed transaction with a read-only view. Used by tests to watch invariants. */
  afterCommit?: (tx: LedgerTx) => void | Promise<void>;
  /**
   * Awaited before every storage call, to imitate a networked database (tests pass a random
   * setImmediate delay so transactions really overlap in time unless the lock holds them apart).
   */
  latency?: () => Promise<void>;
}

function withLatency(tx: LedgerTx, latency: (() => Promise<void>) | undefined): LedgerTx {
  if (!latency) return tx;
  const slowed: Record<string, unknown> = {};
  for (const [name, fn] of Object.entries(tx) as Array<[string, (...args: unknown[]) => Promise<unknown>]>) {
    slowed[name] = async (...args: unknown[]) => {
      await latency();
      return fn(...args);
    };
  }
  return slowed as unknown as LedgerTx;
}

/**
 * Reference implementation. Each transaction works on a copy of the state and swaps it in only
 * when fn resolves, so a throw leaves nothing behind. Single process only.
 */
export class MemoryLedger implements Ledger {
  private state: MemoryState = emptyState();
  private readonly mutex = new Mutex();
  private readonly afterCommit?: MemoryLedgerOptions['afterCommit'];
  private readonly latency?: MemoryLedgerOptions['latency'];

  constructor(options: MemoryLedgerOptions = {}) {
    this.afterCommit = options.afterCommit;
    this.latency = options.latency;
  }

  transaction<T>(fn: (tx: LedgerTx) => Promise<T>): Promise<T> {
    return this.mutex.run(async () => {
      const working: MemoryState = {
        months: new Map([...this.state.months].map(([k, v]) => [k, copy(v)])),
        reservations: new Map([...this.state.reservations].map(([k, v]) => [k, copy(v)])),
        jobs: new Map(this.state.jobs),
        charges: this.state.charges.slice(),
        events: this.state.events.slice(),
      };
      const result = await fn(withLatency(memoryTx(working), this.latency));
      this.state = working;
      if (this.afterCommit) await this.afterCommit(memoryTx(working, true));
      return result;
    });
  }
}

function memoryTx(s: MemoryState, readOnly = false): LedgerTx {
  const guard = () => {
    if (readOnly) throw new Error('read-only ledger view');
  };
  const sortedMonths = () => [...s.months.values()].sort((a, b) => (a.monthKey < b.monthKey ? -1 : 1));
  return {
    async getMonth(key) {
      const row = s.months.get(key);
      return row ? copy(row) : null;
    },
    async latestMonth() {
      const all = sortedMonths();
      return all.length ? copy(all[all.length - 1]!) : null;
    },
    async monthsAfter(key) {
      return sortedMonths().filter((m) => m.monthKey > key).map(copy);
    },
    async listMonths() {
      return sortedMonths().map(copy);
    },
    async putMonth(row) {
      guard();
      s.months.set(row.monthKey, copy(row));
    },
    async getReservation(id) {
      const row = s.reservations.get(id);
      return row ? copy(row) : null;
    },
    async getReservationByJob(jobId) {
      const id = s.jobs.get(jobId);
      const row = id === undefined ? undefined : s.reservations.get(id);
      return row ? copy(row) : null;
    },
    async listReservations(statuses) {
      const all = [...s.reservations.values()];
      return (statuses ? all.filter((r) => statuses.includes(r.status)) : all)
        .sort((a, b) => (a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : a.id < b.id ? -1 : 1))
        .map(copy);
    },
    async putReservation(row) {
      guard();
      const owner = s.jobs.get(row.jobId);
      if (owner !== undefined && owner !== row.id) throw new Error(`job ${row.jobId} already has a reservation`);
      s.reservations.set(row.id, copy(row));
      s.jobs.set(row.jobId, row.id);
    },
    async insertCharge(row) {
      guard();
      s.charges.push(copy(row));
    },
    async listCharges() {
      return s.charges.map(copy);
    },
    async appendEvent(row) {
      guard();
      s.events.push(copy(row));
    },
    async listEvents(limit = 100) {
      return s.events.slice(-limit).map(copy);
    },
  };
}
