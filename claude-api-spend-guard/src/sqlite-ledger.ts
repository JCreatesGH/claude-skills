/**
 * SQLite ledger on node:sqlite (built into Node 22.5+, still marked experimental, so Node prints
 * an ExperimentalWarning; silence it with --disable-warning=ExperimentalWarning).
 *
 * Every transaction is BEGIN IMMEDIATE: SQLite takes the write lock up front, so two processes
 * sharing the file queue up instead of both reading the same budget and both spending it.
 * Inside one process an async mutex keeps transactions from interleaving on the connection.
 * Open ONE SqliteLedger per database file per process: a second connection in the same thread
 * would block the thread waiting for a lock its own sibling holds.
 */
import { DatabaseSync } from 'node:sqlite';
import { Mutex, type ChargeRow, type EventRow, type Ledger, type LedgerTx, type MonthRow, type ReservationRow, type ReservationStatus } from './ledger.ts';

type Kind = 'text' | 'int' | 'bool' | 'text?' | 'int?';
type Spec<T> = { [K in keyof T]-?: [column: string, kind: Kind] };

const MONTH: Spec<MonthRow> = {
  monthKey: ['month_key', 'text'],
  createdAt: ['created_at', 'text'],
  updatedAt: ['updated_at', 'text'],
  committedMicro: ['committed_micro', 'int'],
  reservedMicro: ['reserved_micro', 'int'],
  reportedMicro: ['reported_micro', 'int?'],
  reportedAsOf: ['reported_as_of', 'text?'],
  ownerLimitMicro: ['owner_limit_micro', 'int?'],
  paused: ['paused', 'bool'],
  failClosedReason: ['fail_closed_reason', 'text?'],
  failClosedAt: ['fail_closed_at', 'text?'],
  failClosedNote: ['fail_closed_note', 'text?'],
  cooldownUntil: ['cooldown_until', 'text?'],
  spendLimitAt: ['spend_limit_at', 'text?'],
  reconStatus: ['recon_status', 'text'],
  reconAt: ['recon_at', 'text?'],
  reconNote: ['recon_note', 'text?'],
};

const RESERVATION: Spec<ReservationRow> = {
  id: ['id', 'text'],
  jobId: ['job_id', 'text'],
  monthKey: ['month_key', 'text'],
  kind: ['kind', 'text'],
  model: ['model', 'text'],
  priority: ['priority', 'int'],
  batch: ['batch', 'bool'],
  maxMicro: ['max_micro', 'int'],
  status: ['status', 'text'],
  chargedMicro: ['charged_micro', 'int?'],
  note: ['note', 'text?'],
  createdAt: ['created_at', 'text'],
  updatedAt: ['updated_at', 'text'],
};

const CHARGE: Spec<ChargeRow> = {
  id: ['id', 'text'],
  reservationId: ['reservation_id', 'text'],
  monthKey: ['month_key', 'text'],
  carriedThrough: ['carried_through', 'text'],
  straddle: ['straddle', 'bool'],
  model: ['model', 'text'],
  inputTokens: ['input_tokens', 'int'],
  outputTokens: ['output_tokens', 'int'],
  cacheReadTokens: ['cache_read_tokens', 'int'],
  cacheWriteTokens: ['cache_write_tokens', 'int'],
  micro: ['micro', 'int'],
  requestId: ['request_id', 'text?'],
  source: ['source', 'text'],
  createdAt: ['created_at', 'text'],
};

const EVENT: Spec<EventRow> = {
  at: ['at', 'text'],
  kind: ['kind', 'text'],
  detail: ['detail', 'text'],
};

const SQL_TYPE: Record<Kind, string> = {
  text: 'TEXT NOT NULL',
  int: 'INTEGER NOT NULL CHECK (%c >= 0)',
  bool: 'INTEGER NOT NULL CHECK (%c IN (0, 1))',
  'text?': 'TEXT',
  'int?': 'INTEGER CHECK (%c IS NULL OR %c >= 0)',
};

function columnsDdl<T>(spec: Spec<T>): string {
  return Object.values<[string, Kind]>(spec as Record<string, [string, Kind]>)
    .map(([col, kind]) => `${col} ${SQL_TYPE[kind].replaceAll('%c', col)}`)
    .join(',\n  ');
}

export const SQLITE_SCHEMA = `
CREATE TABLE IF NOT EXISTS spend_months (
  ${columnsDdl(MONTH)},
  PRIMARY KEY (month_key)
);
CREATE TABLE IF NOT EXISTS spend_reservations (
  ${columnsDdl(RESERVATION)},
  PRIMARY KEY (id),
  UNIQUE (job_id),
  CHECK (status IN ('reserved', 'committed', 'released', 'uncertain'))
);
CREATE INDEX IF NOT EXISTS spend_reservations_open ON spend_reservations (status, created_at);
CREATE TABLE IF NOT EXISTS spend_charges (
  ${columnsDdl(CHARGE)},
  PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS spend_charges_month ON spend_charges (month_key);
CREATE TABLE IF NOT EXISTS spend_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ${columnsDdl(EVENT)}
);
`;

function toDb(value: unknown, kind: Kind): string | number | null {
  if (value === null || value === undefined) {
    if (kind === 'text?' || kind === 'int?') return null;
    throw new TypeError('missing required ledger value');
  }
  if (kind === 'bool') return value ? 1 : 0;
  if (kind === 'int' || kind === 'int?') {
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) throw new RangeError(`ledger integer out of range: ${String(value)}`);
    return value;
  }
  return String(value);
}

function fromDb<T>(spec: Spec<T>, row: Record<string, unknown> | undefined): T | null {
  if (!row) return null;
  const out: Record<string, unknown> = {};
  for (const [field, [col, kind]] of Object.entries<[string, Kind]>(spec as Record<string, [string, Kind]>)) {
    const v = row[col];
    if (kind === 'bool') out[field] = v === 1 || v === 1n;
    else if (v === null || v === undefined) out[field] = null;
    else if (kind === 'int' || kind === 'int?') out[field] = Number(v);
    else out[field] = String(v);
  }
  return out as T;
}

function upsertSql<T>(table: string, spec: Spec<T>, key: string): string {
  const cols = Object.values<[string, Kind]>(spec as Record<string, [string, Kind]>).map(([c]) => c);
  const updates = cols.filter((c) => c !== key).map((c) => `${c} = excluded.${c}`).join(', ');
  return `INSERT INTO ${table} (${cols.join(', ')}) VALUES (${cols.map(() => '?').join(', ')}) ON CONFLICT(${key}) DO UPDATE SET ${updates}`;
}

function insertSql<T>(table: string, spec: Spec<T>): string {
  const cols = Object.values<[string, Kind]>(spec as Record<string, [string, Kind]>).map(([c]) => c);
  return `INSERT INTO ${table} (${cols.join(', ')}) VALUES (${cols.map(() => '?').join(', ')})`;
}

function values<T>(spec: Spec<T>, row: T): Array<string | number | null> {
  return Object.entries<[string, Kind]>(spec as Record<string, [string, Kind]>).map(([field, [, kind]]) => toDb((row as Record<string, unknown>)[field], kind));
}

export interface SqliteLedgerOptions {
  /** Milliseconds to wait for another process's write lock before failing. Default 5000. */
  busyTimeoutMs?: number;
}

export class SqliteLedger implements Ledger {
  readonly db: DatabaseSync;
  private readonly mutex = new Mutex();
  private readonly tx: LedgerTx;

  /** path: a file path, or ":memory:" for a private in-memory database. */
  constructor(path: string, options: SqliteLedgerOptions = {}) {
    this.db = new DatabaseSync(path);
    const busy = options.busyTimeoutMs ?? 5000;
    if (!Number.isSafeInteger(busy) || busy < 0) throw new RangeError('busyTimeoutMs must be a non-negative integer');
    this.db.exec(`PRAGMA busy_timeout = ${busy}`);
    if (path !== ':memory:') this.db.exec('PRAGMA journal_mode = WAL');
    this.db.exec('PRAGMA synchronous = FULL');
    this.db.exec(SQLITE_SCHEMA);
    this.tx = this.buildTx();
  }

  private buildTx(): LedgerTx {
    const db = this.db;
    const q = {
      getMonth: db.prepare('SELECT * FROM spend_months WHERE month_key = ?'),
      latestMonth: db.prepare('SELECT * FROM spend_months ORDER BY month_key DESC LIMIT 1'),
      monthsAfter: db.prepare('SELECT * FROM spend_months WHERE month_key > ? ORDER BY month_key ASC'),
      listMonths: db.prepare('SELECT * FROM spend_months ORDER BY month_key ASC'),
      putMonth: db.prepare(upsertSql('spend_months', MONTH, 'month_key')),
      getReservation: db.prepare('SELECT * FROM spend_reservations WHERE id = ?'),
      getReservationByJob: db.prepare('SELECT * FROM spend_reservations WHERE job_id = ?'),
      listReservations: db.prepare('SELECT * FROM spend_reservations ORDER BY created_at ASC, id ASC'),
      putReservation: db.prepare(upsertSql('spend_reservations', RESERVATION, 'id')),
      insertCharge: db.prepare(insertSql('spend_charges', CHARGE)),
      listCharges: db.prepare('SELECT * FROM spend_charges ORDER BY created_at ASC, id ASC'),
      appendEvent: db.prepare(insertSql('spend_events', EVENT)),
      listEvents: db.prepare('SELECT * FROM (SELECT * FROM spend_events ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC'),
    };
    type Row = Record<string, unknown>;
    return {
      async getMonth(key) { return fromDb(MONTH, q.getMonth.get(key) as Row | undefined); },
      async latestMonth() { return fromDb(MONTH, q.latestMonth.get() as Row | undefined); },
      async monthsAfter(key) { return (q.monthsAfter.all(key) as Row[]).map((r) => fromDb(MONTH, r)!); },
      async listMonths() { return (q.listMonths.all() as Row[]).map((r) => fromDb(MONTH, r)!); },
      async putMonth(row) { q.putMonth.run(...values(MONTH, row)); },
      async getReservation(id) { return fromDb(RESERVATION, q.getReservation.get(id) as Row | undefined); },
      async getReservationByJob(jobId) { return fromDb(RESERVATION, q.getReservationByJob.get(jobId) as Row | undefined); },
      async listReservations(statuses?: ReservationStatus[]) {
        const rows = (q.listReservations.all() as Row[]).map((r) => fromDb(RESERVATION, r)!);
        return statuses ? rows.filter((r) => statuses.includes(r.status)) : rows;
      },
      async putReservation(row) { q.putReservation.run(...values(RESERVATION, row)); },
      async insertCharge(row) { q.insertCharge.run(...values(CHARGE, row)); },
      async listCharges() { return (q.listCharges.all() as Row[]).map((r) => fromDb(CHARGE, r)!); },
      async appendEvent(row) { q.appendEvent.run(...values(EVENT, row)); },
      async listEvents(limit = 100) { return (q.listEvents.all(limit) as Row[]).map((r) => fromDb(EVENT, r)!); },
    };
  }

  transaction<T>(fn: (tx: LedgerTx) => Promise<T>): Promise<T> {
    return this.mutex.run(async () => {
      this.db.exec('BEGIN IMMEDIATE');
      try {
        const result = await fn(this.tx);
        this.db.exec('COMMIT');
        return result;
      } catch (err) {
        try {
          this.db.exec('ROLLBACK');
        } catch {
          // The transaction may already be gone (for example after SQLITE_FULL); nothing to undo.
        }
        throw err;
      }
    });
  }

  close(): void {
    this.db.close();
  }
}
