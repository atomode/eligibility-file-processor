-- Eligibility processor schema for Microsoft SQL Server 2019+. Safe to run repeatedly.
-- Same tables and columns as schema.sql (PostgreSQL); batches are separated by GO.
-- Type mapping: TEXT -> NVARCHAR, TIMESTAMPTZ -> DATETIMEOFFSET, BIGSERIAL -> IDENTITY,
-- JSONB -> NVARCHAR(MAX) with an ISJSON check.

IF SCHEMA_ID('etl') IS NULL EXEC('CREATE SCHEMA etl');
IF SCHEMA_ID('core') IS NULL EXEC('CREATE SCHEMA core');
IF SCHEMA_ID('recon') IS NULL EXEC('CREATE SCHEMA recon');
GO

IF OBJECT_ID('etl.pipeline_run', 'U') IS NULL
CREATE TABLE etl.pipeline_run (
    run_id              BIGINT IDENTITY(1,1) PRIMARY KEY,
    started_at          DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    finished_at         DATETIMEOFFSET NULL,
    status              NVARCHAR(20) NOT NULL DEFAULT 'running',
    as_of               DATE NOT NULL,
    census_file         NVARCHAR(400) NOT NULL,
    census_sha256       CHAR(64) NOT NULL,
    carrier_file        NVARCHAR(400) NULL,
    carrier_sha256      CHAR(64) NULL,
    rows_in             INT NULL,
    rows_clean          INT NULL,
    rows_quarantined    INT NULL,
    errors              INT NULL,
    warnings            INT NULL,
    auto_fixes          INT NULL,
    discrepancies       INT NULL,
    overbilled_monthly  DECIMAL(12,2) NULL,
    runtime_seconds     DECIMAL(10,3) NULL,
    error_message       NVARCHAR(2000) NULL
);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_run_files')
    CREATE INDEX ix_run_files ON etl.pipeline_run (census_sha256, carrier_sha256, status);

IF OBJECT_ID('etl.validation_issue', 'U') IS NULL
CREATE TABLE etl.validation_issue (
    run_id     BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    row_num    INT NOT NULL,
    member_id  NVARCHAR(50) NULL,
    [rule]     NVARCHAR(50) NOT NULL,
    severity   NVARCHAR(10) NOT NULL CHECK (severity IN ('ERROR','WARNING','FIX')),
    field      NVARCHAR(50) NULL,
    message    NVARCHAR(1000) NOT NULL,
    raw_value  NVARCHAR(400) NULL               -- SSNs are masked before insert
);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_issue_run_rule')
    CREATE INDEX ix_issue_run_rule ON etl.validation_issue (run_id, [rule]);

IF OBJECT_ID('etl.quarantined_row', 'U') IS NULL
CREATE TABLE etl.quarantined_row (
    run_id    BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    row_num   INT NOT NULL,
    member_id NVARCHAR(50) NULL,
    raw       NVARCHAR(MAX) NOT NULL CHECK (ISJSON(raw) = 1),  -- SSNs masked
    PRIMARY KEY (run_id, row_num)
);

IF OBJECT_ID('core.[plan]', 'U') IS NULL
CREATE TABLE core.[plan] (
    plan_code        NVARCHAR(30) PRIMARY KEY,
    carrier_plan_id  NVARCHAR(50) NOT NULL,
    line             NVARCHAR(20) NOT NULL
);

IF OBJECT_ID('core.plan_rate', 'U') IS NULL
CREATE TABLE core.plan_rate (
    plan_code     NVARCHAR(30) NOT NULL REFERENCES core.[plan](plan_code),
    tier          NVARCHAR(4) NOT NULL CHECK (tier IN ('EE','ES','EC','FAM')),
    monthly_rate  DECIMAL(10,2) NOT NULL,
    PRIMARY KEY (plan_code, tier)
);

IF OBJECT_ID('core.member', 'U') IS NULL
CREATE TABLE core.member (
    member_id       NVARCHAR(50) PRIMARY KEY,
    subscriber_id   NVARCHAR(50) NOT NULL,
    relationship    NVARCHAR(2) NOT NULL CHECK (relationship IN ('EE','SP','CH')),
    first_name      NVARCHAR(100) NOT NULL,
    last_name       NVARCHAR(100) NOT NULL,
    ssn_sha256      CHAR(64) NOT NULL,        -- salted hash; full SSN is never stored
    ssn_last4       CHAR(4) NOT NULL,
    dob             DATE NOT NULL,
    gender          CHAR(1) NULL,
    zip_code        CHAR(5) NULL,
    updated_run_id  BIGINT NULL REFERENCES etl.pipeline_run(run_id),
    updated_at      DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET()
);

IF OBJECT_ID('core.enrollment', 'U') IS NULL
CREATE TABLE core.enrollment (
    member_id         NVARCHAR(50) NOT NULL REFERENCES core.member(member_id),
    plan_code         NVARCHAR(30) NOT NULL REFERENCES core.[plan](plan_code),
    tier              NVARCHAR(4) NOT NULL,
    effective_date    DATE NOT NULL,
    termination_date  DATE NULL,
    updated_run_id    BIGINT NULL REFERENCES etl.pipeline_run(run_id),
    updated_at        DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(),
    PRIMARY KEY (member_id, plan_code),
    CHECK (termination_date IS NULL OR termination_date >= effective_date)
);

IF OBJECT_ID('recon.discrepancy', 'U') IS NULL
CREATE TABLE recon.discrepancy (
    run_id          BIGINT NOT NULL REFERENCES etl.pipeline_run(run_id) ON DELETE CASCADE,
    kind            NVARCHAR(40) NOT NULL,
    member_id       NVARCHAR(50) NULL,
    plan_code       NVARCHAR(30) NULL,
    census_value    NVARCHAR(200) NULL,
    carrier_value   NVARCHAR(200) NULL,
    monthly_impact  DECIMAL(10,2) NOT NULL,
    action          NVARCHAR(400) NOT NULL
);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_disc_run_kind')
    CREATE INDEX ix_disc_run_kind ON recon.discrepancy (run_id, kind);
GO

CREATE OR ALTER VIEW recon.v_run_summary AS
SELECT r.run_id, r.as_of, r.census_file, r.rows_in, r.rows_clean, r.rows_quarantined,
       r.errors, r.warnings, r.discrepancies, r.overbilled_monthly, r.runtime_seconds,
       d.kind, COUNT(d.kind) AS n, COALESCE(SUM(d.monthly_impact), 0) AS monthly_impact
FROM etl.pipeline_run r
LEFT JOIN recon.discrepancy d ON d.run_id = r.run_id
WHERE r.status = 'succeeded'
GROUP BY r.run_id, r.as_of, r.census_file, r.rows_in, r.rows_clean, r.rows_quarantined,
         r.errors, r.warnings, r.discrepancies, r.overbilled_monthly, r.runtime_seconds, d.kind;
