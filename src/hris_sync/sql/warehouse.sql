-- Star schema for benefits reporting. Built from core.* by hris_sync.warehouse.build().
-- De-identified on purpose: no names, SSNs, full birth dates or full ZIPs live in dw.*.
-- Analysts get what they need for cost and headcount reporting and nothing more.

CREATE SCHEMA IF NOT EXISTS dw;

CREATE TABLE IF NOT EXISTS dw.dim_month (
    month_key    INT PRIMARY KEY,          -- 202611
    month_start  DATE NOT NULL,
    month_end    DATE NOT NULL,
    year         INT NOT NULL,
    quarter      INT NOT NULL,
    month_name   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dw.dim_plan (
    plan_sk          SERIAL PRIMARY KEY,
    plan_code        TEXT NOT NULL UNIQUE,
    carrier_plan_id  TEXT NOT NULL,
    line             TEXT NOT NULL
);

-- Type 1: corrections overwrite.
CREATE TABLE IF NOT EXISTS dw.dim_member (
    member_sk      SERIAL PRIMARY KEY,
    member_id      TEXT NOT NULL UNIQUE,
    subscriber_id  TEXT NOT NULL,
    relationship   TEXT NOT NULL,
    gender         CHAR(1),
    birth_year     INT,
    zip3           CHAR(3),
    source         TEXT NOT NULL
);

-- Type 2: a department transfer or a termination opens a new version, so October's
-- costs stay with the department the employee was in during October.
CREATE TABLE IF NOT EXISTS dw.dim_employee (
    employee_sk        SERIAL PRIMARY KEY,
    employee_id        TEXT NOT NULL,
    department         TEXT,
    work_state         CHAR(2),
    employment_status  TEXT NOT NULL,
    pay_frequency      TEXT,
    hire_date          DATE,
    termination_date   DATE,
    row_hash           TEXT NOT NULL,
    valid_from         TIMESTAMPTZ NOT NULL,
    valid_to           TIMESTAMPTZ NOT NULL DEFAULT '9999-12-31',
    is_current         BOOLEAN NOT NULL DEFAULT true
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_dim_employee_current ON dw.dim_employee (employee_id)
    WHERE is_current;
CREATE INDEX IF NOT EXISTS ix_dim_employee_range ON dw.dim_employee (employee_id, valid_from, valid_to);

-- Grain: one member, on one plan, in one month of coverage.
-- Premium sits on the subscriber's row only, so SUM(premium) never double counts a family.
CREATE TABLE IF NOT EXISTS dw.fact_enrollment_month (
    month_key       INT NOT NULL REFERENCES dw.dim_month(month_key),
    member_sk       INT NOT NULL REFERENCES dw.dim_member(member_sk),
    plan_sk         INT NOT NULL REFERENCES dw.dim_plan(plan_sk),
    employee_sk     INT REFERENCES dw.dim_employee(employee_sk),  -- NULL for census-fed groups
    tier            TEXT NOT NULL,
    is_subscriber   BOOLEAN NOT NULL,
    covered_lives   SMALLINT NOT NULL DEFAULT 1,
    premium         NUMERIC(10,2) NOT NULL,
    employer_cost   NUMERIC(10,2) NOT NULL,
    employee_cost   NUMERIC(10,2) NOT NULL,
    PRIMARY KEY (month_key, member_sk, plan_sk)
);

-- Periodic snapshot: what payroll deducts vs what the rate table says it should, as of each build.
-- The HRIS API only exposes the current deduction, so history comes from keeping snapshots.
CREATE TABLE IF NOT EXISTS dw.fact_deduction_snapshot (
    snapshot_date        DATE NOT NULL,
    member_sk            INT NOT NULL REFERENCES dw.dim_member(member_sk),
    plan_sk              INT NOT NULL REFERENCES dw.dim_plan(plan_sk),
    employee_sk          INT REFERENCES dw.dim_employee(employee_sk),
    tier                 TEXT NOT NULL,
    expected_monthly     NUMERIC(10,2) NOT NULL,
    deducted_monthly     NUMERIC(10,2) NOT NULL,
    variance_monthly     NUMERIC(10,2) NOT NULL,   -- negative: employer is absorbing it
    PRIMARY KEY (snapshot_date, member_sk, plan_sk)
);

CREATE OR REPLACE VIEW dw.v_monthly_cost_by_department AS
SELECT f.month_key, coalesce(e.department, '(census feed)') AS department, p.line,
       sum(f.covered_lives) AS covered_lives,
       sum(f.is_subscriber::int) AS subscribers,
       sum(f.premium) AS premium, sum(f.employer_cost) AS employer_cost,
       sum(f.employee_cost) AS employee_cost
FROM dw.fact_enrollment_month f
JOIN dw.dim_plan p USING (plan_sk)
LEFT JOIN dw.dim_employee e USING (employee_sk)
GROUP BY 1, 2, 3;

CREATE OR REPLACE VIEW dw.v_deduction_variance AS
SELECT s.snapshot_date, m.member_id, p.plan_code, s.tier, e.department, e.pay_frequency,
       s.expected_monthly, s.deducted_monthly, s.variance_monthly,
       s.variance_monthly * 12 AS variance_annualized
FROM dw.fact_deduction_snapshot s
JOIN dw.dim_member m USING (member_sk)
JOIN dw.dim_plan p USING (plan_sk)
LEFT JOIN dw.dim_employee e USING (employee_sk)
WHERE s.snapshot_date = (SELECT max(snapshot_date) FROM dw.fact_deduction_snapshot)
  AND abs(s.variance_monthly) >= 0.05;

CREATE OR REPLACE VIEW dw.v_sync_health AS
SELECT sync_run_id, as_of, mode, status, api_requests, api_retries, records_fetched,
       records_new + records_changed AS records_changed, rows_quarantined,
       round(max_lag_seconds / 3600.0, 1) AS max_lag_hours, runtime_seconds, error_message
FROM etl.sync_run ORDER BY sync_run_id;
