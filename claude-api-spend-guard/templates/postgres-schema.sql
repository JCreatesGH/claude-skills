-- Postgres schema for the spend guard ledger (template; see references/postgres-ledger.md).
-- Amounts are integer micro-USD in BIGINT. Timestamps are timestamptz.
-- Tested here: no. The SQLite ledger with the same shape is tested; run the guard and property
-- tests against your own Postgres before trusting this.

CREATE TABLE IF NOT EXISTS spend_months (
  month_key          TEXT PRIMARY KEY CHECK (month_key ~ '^[0-9]{4}-[0-9]{2}$'),
  created_at         TIMESTAMPTZ NOT NULL,
  updated_at         TIMESTAMPTZ NOT NULL,
  committed_micro    BIGINT NOT NULL CHECK (committed_micro >= 0),
  reserved_micro     BIGINT NOT NULL CHECK (reserved_micro >= 0),
  reported_micro     BIGINT CHECK (reported_micro IS NULL OR reported_micro >= 0),
  reported_as_of     TIMESTAMPTZ,
  owner_limit_micro  BIGINT CHECK (owner_limit_micro IS NULL OR owner_limit_micro >= 0),
  paused             BOOLEAN NOT NULL,
  fail_closed_reason TEXT,
  fail_closed_at     TIMESTAMPTZ,
  fail_closed_note   TEXT,
  cooldown_until     TIMESTAMPTZ,
  spend_limit_at     TIMESTAMPTZ,
  recon_status       TEXT NOT NULL,
  recon_at           TIMESTAMPTZ,
  recon_note         TEXT
);

CREATE TABLE IF NOT EXISTS spend_reservations (
  id            TEXT PRIMARY KEY,
  job_id        TEXT NOT NULL UNIQUE,
  month_key     TEXT NOT NULL REFERENCES spend_months (month_key),
  kind          TEXT NOT NULL,
  model         TEXT NOT NULL,
  priority      INTEGER NOT NULL CHECK (priority >= 0),
  batch         BOOLEAN NOT NULL,
  max_micro     BIGINT NOT NULL CHECK (max_micro >= 0),
  status        TEXT NOT NULL CHECK (status IN ('reserved', 'committed', 'released', 'uncertain')),
  charged_micro BIGINT CHECK (charged_micro IS NULL OR charged_micro >= 0),
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL,
  updated_at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS spend_reservations_open ON spend_reservations (status, created_at);

CREATE TABLE IF NOT EXISTS spend_charges (
  id                 TEXT PRIMARY KEY,
  reservation_id     TEXT NOT NULL REFERENCES spend_reservations (id),
  month_key          TEXT NOT NULL REFERENCES spend_months (month_key),
  carried_through    TEXT NOT NULL,
  straddle           BOOLEAN NOT NULL,
  model              TEXT NOT NULL,
  input_tokens       BIGINT NOT NULL CHECK (input_tokens >= 0),
  output_tokens      BIGINT NOT NULL CHECK (output_tokens >= 0),
  cache_read_tokens  BIGINT NOT NULL CHECK (cache_read_tokens >= 0),
  cache_write_tokens BIGINT NOT NULL CHECK (cache_write_tokens >= 0),
  micro              BIGINT NOT NULL CHECK (micro >= 0),
  request_id         TEXT,
  source             TEXT NOT NULL CHECK (source IN ('usage', 'committed_max')),
  created_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS spend_charges_month ON spend_charges (month_key);

CREATE TABLE IF NOT EXISTS spend_events (
  seq    BIGSERIAL PRIMARY KEY,
  at     TIMESTAMPTZ NOT NULL,
  kind   TEXT NOT NULL,
  detail TEXT NOT NULL
);

-- Every guard transaction runs this prologue (PostgresLedger does it for you):
--   BEGIN;
--   SELECT pg_advisory_xact_lock(<your lock key>);                       -- one guard writer at a time
--   SELECT month_key FROM spend_months ORDER BY month_key DESC LIMIT 1 FOR UPDATE;  -- and lock the live month row
--   ... reads and writes ...
--   COMMIT;
-- The advisory lock serializes every guard transaction across all app instances. FOR UPDATE also
-- blocks any other writer (an admin script, a migration) that touches the month row without
-- taking the advisory lock. Both locks end with the transaction, so a crash cannot leave them held.
