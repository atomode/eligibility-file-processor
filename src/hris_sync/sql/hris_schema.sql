-- HRIS sync schema. Runs after the eligibility schema. Safe to run repeatedly.
-- raw.* : every API record exactly as received, one row per record, change-detected by hash
-- etl.* : sync runs, per-resource watermarks, validation issues
-- core.*: adds HR attributes and payroll deductions next to the eligibility tables

CREATE SCHEMA IF NOT EXISTS raw;

CREATE TABLE IF NOT EXISTS etl.sync_run (
    sync_run_id        BIGSERIAL PRIMARY KEY,
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at        TIMESTAMPTZ,
    status             TEXT NOT NULL DEFAULT 'running',  -- running | succeeded | failed
    mode               TEXT NOT NULL,                    -- full | incremental
    as_of              DATE NOT NULL,
    api_requests       INT,
    api_retries        INT,
    pages              INT,
    records_fetched    INT,
    records_new        INT,
    records_changed    INT,
    records_unchanged  INT,
    members_loaded     INT,
    enrollments_upserted INT,
    enrollments_removed  INT,
    rows_quarantined   INT,
    errors             INT,
    warnings           INT,
    max_lag_seconds    NUMERIC(12,1),   -- oldest change picked up: HRIS updated_at -> landed
    runtime_seconds    NUMERIC(10,3),
    error_message      TEXT
);

CREATE TABLE IF NOT EXISTS etl.sync_state (
    resource        TEXT PRIMARY KEY,
    watermark       TIMESTAMPTZ,       -- max updated_at landed and committed
    last_run_id     BIGINT REFERENCES etl.sync_run(sync_run_id),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS etl.sync_issue (
    sync_run_id  BIGINT NOT NULL REFERENCES etl.sync_run(sync_run_id) ON DELETE CASCADE,
    record_id    TEXT,                 -- HRIS enrollment id the row came from
    member_id    TEXT,
    plan_code    TEXT,
    rule         TEXT NOT NULL,
    severity     TEXT NOT NULL CHECK (severity IN ('ERROR','WARNING','FIX')),
    field        TEXT,
    message      TEXT NOT NULL,
    raw_value    TEXT                  -- SSNs are masked before insert
);
CREATE INDEX IF NOT EXISTS ix_sync_issue_run ON etl.sync_issue (sync_run_id, rule);

CREATE TABLE IF NOT EXISTS raw.hris_record (
    resource           TEXT NOT NULL,
    record_id          TEXT NOT NULL,
    payload            JSONB NOT NULL,   -- SSN replaced by ssn_sha256 + ssn_last4 before landing
    payload_sha256     TEXT NOT NULL,
    source_updated_at  TIMESTAMPTZ NOT NULL,
    first_run_id       BIGINT NOT NULL REFERENCES etl.sync_run(sync_run_id),
    last_changed_run_id BIGINT NOT NULL REFERENCES etl.sync_run(sync_run_id),
    landed_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (resource, record_id)
);

-- Which intake path last wrote a core row: 'census' (file processor) or 'hris' (this sync).
ALTER TABLE core.member     ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'census';
ALTER TABLE core.member     ADD COLUMN IF NOT EXISTS sync_run_id BIGINT;
ALTER TABLE core.enrollment ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'census';
ALTER TABLE core.enrollment ADD COLUMN IF NOT EXISTS sync_run_id BIGINT;

CREATE TABLE IF NOT EXISTS core.employee (
    employee_id        TEXT PRIMARY KEY,
    department         TEXT,
    work_state         CHAR(2),
    employment_status  TEXT NOT NULL,
    hire_date          DATE,
    termination_date   DATE,
    pay_frequency      TEXT,
    source_updated_at  TIMESTAMPTZ NOT NULL,
    sync_run_id        BIGINT REFERENCES etl.sync_run(sync_run_id)
);

CREATE TABLE IF NOT EXISTS core.plan_contribution (
    plan_code     TEXT NOT NULL REFERENCES core.plan(plan_code),
    tier          TEXT NOT NULL,
    employer_share NUMERIC(5,4) NOT NULL CHECK (employer_share BETWEEN 0 AND 1),
    PRIMARY KEY (plan_code, tier)
);

CREATE TABLE IF NOT EXISTS core.payroll_deduction (
    member_id          TEXT NOT NULL,     -- the subscriber (employee)
    plan_code          TEXT NOT NULL REFERENCES core.plan(plan_code),
    enrollment_ref     TEXT NOT NULL,     -- HRIS election id
    pay_frequency      TEXT NOT NULL,
    per_period_amount  NUMERIC(10,2) NOT NULL,
    monthly_amount     NUMERIC(10,2) NOT NULL,
    sync_run_id        BIGINT REFERENCES etl.sync_run(sync_run_id),
    PRIMARY KEY (member_id, plan_code)
);
