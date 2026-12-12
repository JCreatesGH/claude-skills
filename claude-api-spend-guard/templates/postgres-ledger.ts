/**
 * TEMPLATE: a Postgres Ledger for multi-instance deployments. Takes any pool with
 * `connect() -> { query(text, values), release() }` (node-postgres `Pool` has this shape), so the
 * skill itself has no database dependency. Create the tables with templates/postgres-schema.sql.
 *
 * What is tested here: the statement sequence (BEGIN, advisory lock, FOR UPDATE, COMMIT/ROLLBACK)
 * against a recording fake (test/postgres-template.test.ts). What is NOT tested here: a real
 * Postgres server. Run test/guard.test.ts and test/property.test.ts against it before relying on it.
 */
import type { ChargeRow, EventRow, Ledger, LedgerTx, MonthRow, ReservationRow, ReservationStatus } from '../src/ledger.ts';

export interface PgClient {
  query(text: string, values?: unknown[]): Promise<{ rows: Array<Record<string, unknown>> }>;
  release?(): void;
}

export interface PgPool {
  connect(): Promise<PgClient>;
}

type Kind = 'text' | 'int' | 'bool' | 'time' | 'text?' | 'int?' | 'time?';
type Spec = Record<string, [column: string, kind: Kind]>;

const MONTH: Spec = {
  monthKey: ['month_key', 'text'],
  createdAt: ['created_at', 'time'],
  updatedAt: ['updated_at', 'time'],
  committedMicro: ['committed_micro', 'int'],
  reservedMicro: ['reserved_micro', 'int'],
  reportedMicro: ['reported_micro', 'int?'],
  reportedAsOf: ['reported_as_of', 'time?'],
  ownerLimitMicro: ['owner_limit_micro', 'int?'],
  paused: ['paused', 'bool'],
  failClosedReason: ['fail_closed_reason', 'text?'],
  failClosedAt: ['fail_closed_at', 'time?'],
  failClosedNote: ['fail_closed_note', 'text?'],
  cooldownUntil: ['cooldown_until', 'time?'],
  spendLimitAt: ['spend_limit_at', 'time?'],
  reconStatus: ['recon_status', 'text'],
  reconAt: ['recon_at', 'time?'],
  reconNote: ['recon_note', 'text?'],
};

const RESERVATION: Spec = {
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
  createdAt: ['created_at', 'time'],
  updatedAt: ['updated_at', 'time'],
};

const CHARGE: Spec = {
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
  createdAt: ['created_at', 'time'],
};

const EVENT: Spec = { at: ['at', 'time'], kind: ['kind', 'text'], detail: ['detail', 'text'] };

function fromRow<T>(spec: Spec, row: Record<string, unknown> | undefined): T | null {
  if (!row) return null;
  const out: Record<string, unknown> = {};
  for (const [field, [col, kind]] of Object.entries(spec)) {
    const v = row[col];
    if (v === null || v === undefined) out[field] = kind === 'bool' ? false : null;
    else if (kind === 'int' || kind === 'int?') {
      // node-postgres returns BIGINT as a string; refuse anything that is not an exact safe integer.
      const n = Number(v);
      if (!Number.isSafeInteger(n)) throw new RangeError(`${col} is not a safe integer: ${String(v)}`);
      out[field] = n;
    } else if (kind === 'time' || kind === 'time?') out[field] = v instanceof Date ? v.toISOString() : new Date(String(v)).toISOString();
    else if (kind === 'bool') out[field] = v === true || v === 't' || v === 1;
    else out[field] = String(v);
  }
  return out as T;
}

function insertSql(table: string, spec: Spec, conflictKey: string | null): string {
  const cols = Object.values(spec).map(([c]) => c);
  const values = cols.map((_, i) => `$${i + 1}`).join(', ');
  const base = `INSERT INTO ${table} (${cols.join(', ')}) VALUES (${values})`;
  if (!conflictKey) return base;
  const updates = cols.filter((c) => c !== conflictKey).map((c) => `${c} = EXCLUDED.${c}`).join(', ');
  return `${base} ON CONFLICT (${conflictKey}) DO UPDATE SET ${updates}`;
}

const params = (spec: Spec, row: object) => Object.keys(spec).map((field) => (row as Record<string, unknown>)[field] ?? null);

export interface PostgresLedgerOptions {
  /** Key for pg_advisory_xact_lock. Pick one number per budget and keep it stable. */
  lockKey?: bigint;
}

export class PostgresLedger implements Ledger {
  private readonly pool: PgPool;
  private readonly lockKey: bigint;

  constructor(pool: PgPool, options: PostgresLedgerOptions = {}) {
    this.pool = pool;
    this.lockKey = options.lockKey ?? 7_314_002_026n;
  }

  async transaction<T>(fn: (tx: LedgerTx) => Promise<T>): Promise<T> {
    const client = await this.pool.connect();
    try {
      await client.query('BEGIN');
      await client.query('SELECT pg_advisory_xact_lock($1::bigint)', [this.lockKey.toString()]);
      await client.query('SELECT month_key FROM spend_months ORDER BY month_key DESC LIMIT 1 FOR UPDATE');
      const result = await fn(txFor(client));
      await client.query('COMMIT');
      return result;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => undefined);
      throw err;
    } finally {
      client.release?.();
    }
  }
}

function txFor(c: PgClient): LedgerTx {
  const one = async <T>(spec: Spec, sql: string, values: unknown[] = []) => fromRow<T>(spec, (await c.query(sql, values)).rows[0]);
  const many = async <T>(spec: Spec, sql: string, values: unknown[] = []) => (await c.query(sql, values)).rows.map((r) => fromRow<T>(spec, r)!);
  return {
    getMonth: (key) => one<MonthRow>(MONTH, 'SELECT * FROM spend_months WHERE month_key = $1', [key]),
    latestMonth: () => one<MonthRow>(MONTH, 'SELECT * FROM spend_months ORDER BY month_key DESC LIMIT 1'),
    monthsAfter: (key) => many<MonthRow>(MONTH, 'SELECT * FROM spend_months WHERE month_key > $1 ORDER BY month_key ASC FOR UPDATE', [key]),
    listMonths: () => many<MonthRow>(MONTH, 'SELECT * FROM spend_months ORDER BY month_key ASC'),
    putMonth: async (row) => { await c.query(insertSql('spend_months', MONTH, 'month_key'), params(MONTH, row)); },
    getReservation: (id) => one<ReservationRow>(RESERVATION, 'SELECT * FROM spend_reservations WHERE id = $1 FOR UPDATE', [id]),
    getReservationByJob: (jobId) => one<ReservationRow>(RESERVATION, 'SELECT * FROM spend_reservations WHERE job_id = $1', [jobId]),
    listReservations: (statuses?: ReservationStatus[]) =>
      statuses
        ? many<ReservationRow>(RESERVATION, 'SELECT * FROM spend_reservations WHERE status = ANY($1::text[]) ORDER BY created_at, id', [statuses])
        : many<ReservationRow>(RESERVATION, 'SELECT * FROM spend_reservations ORDER BY created_at, id'),
    putReservation: async (row) => { await c.query(insertSql('spend_reservations', RESERVATION, 'id'), params(RESERVATION, row)); },
    insertCharge: async (row: ChargeRow) => { await c.query(insertSql('spend_charges', CHARGE, null), params(CHARGE, row)); },
    listCharges: () => many<ChargeRow>(CHARGE, 'SELECT * FROM spend_charges ORDER BY created_at, id'),
    appendEvent: async (row: EventRow) => { await c.query(insertSql('spend_events', EVENT, null), params(EVENT, row)); },
    listEvents: (limit = 100) => many<EventRow>(EVENT, 'SELECT * FROM (SELECT * FROM spend_events ORDER BY seq DESC LIMIT $1) e ORDER BY seq ASC', [limit]),
  };
}
