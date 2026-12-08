-- Eligibility processor schema. Safe to run repeatedly.
-- core.*  : current state of who is covered (what a warehouse builds dims/facts from)
-- etl.*   : audit trail of every run, every rule hit, every quarantined row
-- recon.* : carrier discrepancies with dollar impact

CREATE SCHEMA IF NOT EXISTS etl;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS recon;

CREATE TABLE IF NOT EXISTS etl.pipeline_run (
    run_id              BIGSERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at         TIMESTAMPTZ,
    status              TEXT NOT NULL DEFAULT 'running',  -- running | succeeded | failed
    as_of               DATE NOT NULL,
    census_file         TEXT NOT NULL,
    census_sha256       TEXT NOT NULL,
    carrier_file        TEXT,
    carrier_sha256      TEXT,
    rows_in             INT,
    rows_clean          INT,
    rows_quarantined    INT,
    errors              INT,
    warnings            INT,
    auto_fixes          INT,
    discrepancies       INT,
    overbilled_monthly  NUMERIC(12,2),
    runtime_seconds     NUMERIC(10,3),
    error_message       TEXT
);
CREATE INDEX IF NOT EXISTS ix_run_files ON etl.pipeline_run (census_sha256, carrier_sha256, status);

CREATE TABLE IF NOT EXISTS etl.validation_issue (
    run_id     BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    row_num    INT NOT NULL,
    member_id  TEXT,
    rule       TEXT NOT NULL,
    severity   TEXT NOT NULL CHECK (severity IN ('ERROR','WARNING','FIX')),
    field      TEXT,
    message    TEXT NOT NULL,
    raw_value  TEXT                      -- SSNs are masked before insert
);
CREATE INDEX IF NOT EXISTS ix_issue_run_rule ON etl.validation_issue (run_id, rule);

CREATE TABLE IF NOT EXISTS etl.quarantined_row (
    run_id    BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    row_num   INT NOT NULL,
    member_id TEXT,
    raw       JSONB NOT NULL,            -- SSNs are masked before insert
    PRIMARY KEY (run_id, row_num)
);

CREATE TABLE IF NOT EXISTS core.plan (
    plan_code        TEXT PRIMARY KEY,
    carrier_plan_id  TEXT NOT NULL,
    line             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS core.plan_rate (
    plan_code     TEXT NOT NULL REFERENCES core.plan(plan_code),
    tier          TEXT NOT NULL CHECK (tier IN ('EE','ES','EC','FAM')),
    monthly_rate  NUMERIC(10,2) NOT NULL,
    PRIMARY KEY (plan_code, tier)
);

CREATE TABLE IF NOT EXISTS core.member (
    member_id       TEXT PRIMARY KEY,
    subscriber_id   TEXT NOT NULL,
    relationship    TEXT NOT NULL CHECK (relationship IN ('EE','SP','CH')),
    first_name      TEXT NOT NULL,
    last_name       TEXT NOT NULL,
    ssn_sha256      TEXT NOT NULL,       -- salted hash for matching; full SSN is never stored
    ssn_last4       CHAR(4) NOT NULL,
    dob             DATE NOT NULL,
    gender          CHAR(1),
    zip_code        CHAR(5),
    updated_run_id  BIGINT REFERENCES etl.pipeline_run(run_id),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS core.enrollment (
    member_id         TEXT NOT NULL REFERENCES core.member(member_id),
    plan_code         TEXT NOT NULL REFERENCES core.plan(plan_code),
    tier              TEXT NOT NULL,
    effective_date    DATE NOT NULL,
    termination_date  DATE,
    updated_run_id    BIGINT REFERENCES etl.pipeline_run(run_id),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (member_id, plan_code),
    CHECK (termination_date IS NULL OR termination_date >= effective_date)
);

CREATE TABLE IF NOT EXISTS recon.discrepancy (
    run_id          BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    member_id       TEXT,
    plan_code       TEXT,
    census_value    TEXT,
    carrier_value   TEXT,
    monthly_impact  NUMERIC(10,2) NOT NULL,
    action          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_disc_run_kind ON recon.discrepancy (run_id, kind);

CREATE OR REPLACE VIEW recon.v_run_summary AS
SELECT r.run_id, r.as_of, r.census_file, r.rows_in, r.rows_clean, r.rows_quarantined,
       r.errors, r.warnings, r.discrepancies, r.overbilled_monthly, r.runtime_seconds,
       d.kind, count(d.*) AS n, coalesce(sum(d.monthly_impact), 0) AS monthly_impact
FROM etl.pipeline_run r
LEFT JOIN recon.discrepancy d USING (run_id)
WHERE r.status = 'succeeded'
GROUP BY r.run_id, d.kind;
