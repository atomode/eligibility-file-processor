"""Build the dw.* star schema from core.* in one transaction.

Dimensions are upserted (members, plans) or versioned (employees, SCD type 2).
fact_enrollment_month is rebuilt in full on every build. That is a choice, not a
shortcut: retro terminations and retro adds rewrite past months, and at tens of
thousands of rows the whole build takes under a second and can't drift.
Past roughly ten million fact rows, switch to rebuilding only the months touched
since the last build (min effective/termination date among changed core rows).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from importlib.resources import files

import psycopg

log = logging.getLogger(__name__)

EMP_HASH = ("md5(concat_ws('|', s.department, s.work_state, s.employment_status, s.pay_frequency, "
            "s.hire_date, s.termination_date))")


@dataclass
class BuildResult:
    months: int
    members: int
    employee_versions_closed: int
    employee_versions_opened: int
    fact_rows: int
    snapshot_rows: int
    variance_rows: int
    variance_monthly: float


def migrate(conn: psycopg.Connection) -> None:
    conn.execute(files("hris_sync").joinpath("sql/warehouse.sql").read_text())


def build(conn: psycopg.Connection, as_of: date) -> BuildResult:
    migrate(conn)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """INSERT INTO dw.dim_month
               SELECT to_char(m, 'YYYYMM')::int, m::date,
                      (m + interval '1 month' - interval '1 day')::date,
                      extract(year FROM m)::int, extract(quarter FROM m)::int, to_char(m, 'Mon YYYY')
               FROM generate_series(
                   date_trunc('month', coalesce((SELECT min(effective_date) FROM core.enrollment),
                                                %(as_of)s::date)),
                   date_trunc('month', %(as_of)s::date), interval '1 month') m
               ON CONFLICT (month_key) DO NOTHING""", {"as_of": as_of})
        cur.execute("""INSERT INTO dw.dim_plan (plan_code, carrier_plan_id, line)
                       SELECT plan_code, carrier_plan_id, line FROM core.plan
                       ON CONFLICT (plan_code) DO UPDATE SET carrier_plan_id=EXCLUDED.carrier_plan_id,
                           line=EXCLUDED.line""")
        cur.execute(
            """INSERT INTO dw.dim_member (member_id, subscriber_id, relationship, gender, birth_year,
                   zip3, source)
               SELECT member_id, subscriber_id, relationship, gender, extract(year FROM dob)::int,
                      left(zip_code, 3), source FROM core.member
               ON CONFLICT (member_id) DO UPDATE SET subscriber_id=EXCLUDED.subscriber_id,
                   relationship=EXCLUDED.relationship, gender=EXCLUDED.gender,
                   birth_year=EXCLUDED.birth_year, zip3=EXCLUDED.zip3, source=EXCLUDED.source""")
        members = cur.rowcount

        # SCD2: close the current version when attributes changed, then open a new one.
        cur.execute(
            f"""UPDATE dw.dim_employee d SET valid_to = s.source_updated_at, is_current = false
                FROM core.employee s
                WHERE d.is_current AND d.employee_id = s.employee_id AND d.row_hash <> {EMP_HASH}""")
        closed = cur.rowcount
        cur.execute(
            f"""INSERT INTO dw.dim_employee (employee_id, department, work_state, employment_status,
                    pay_frequency, hire_date, termination_date, row_hash, valid_from)
                SELECT s.employee_id, s.department, s.work_state, s.employment_status,
                       s.pay_frequency, s.hire_date, s.termination_date, {EMP_HASH},
                       CASE WHEN EXISTS (SELECT 1 FROM dw.dim_employee p
                                         WHERE p.employee_id = s.employee_id)
                            THEN s.source_updated_at ELSE '1900-01-01'::timestamptz END
                FROM core.employee s
                WHERE NOT EXISTS (SELECT 1 FROM dw.dim_employee d
                                  WHERE d.employee_id = s.employee_id AND d.is_current)""")
        opened = cur.rowcount

        cur.execute("DELETE FROM dw.fact_enrollment_month")
        cur.execute(
            """INSERT INTO dw.fact_enrollment_month
               SELECT mo.month_key, dm.member_sk, dp.plan_sk, de.employee_sk, e.tier,
                      m.relationship = 'EE', 1, x.premium,
                      round(x.premium * coalesce(c.employer_share, 0), 2),
                      x.premium - round(x.premium * coalesce(c.employer_share, 0), 2)
               FROM core.enrollment e
               JOIN core.member m USING (member_id)
               JOIN dw.dim_month mo ON e.effective_date <= mo.month_end
                    AND (e.termination_date IS NULL OR e.termination_date >= mo.month_start)
                    AND mo.month_start <= %(as_of)s::date
               JOIN dw.dim_member dm ON dm.member_id = e.member_id
               JOIN dw.dim_plan dp ON dp.plan_code = e.plan_code
               JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
               LEFT JOIN core.plan_contribution c ON c.plan_code = e.plan_code AND c.tier = e.tier
               LEFT JOIN dw.dim_employee de ON de.employee_id = m.subscriber_id
                    AND de.valid_from <= (mo.month_end + 1)::timestamptz
                    AND de.valid_to > (mo.month_end + 1)::timestamptz
               CROSS JOIN LATERAL (SELECT CASE WHEN m.relationship = 'EE'
                                               THEN r.monthly_rate ELSE 0 END AS premium) x""",
            {"as_of": as_of})
        fact_rows = cur.rowcount

        cur.execute("DELETE FROM dw.fact_deduction_snapshot WHERE snapshot_date = %s", (as_of,))
        cur.execute(
            """INSERT INTO dw.fact_deduction_snapshot
               SELECT %(as_of)s, dm.member_sk, dp.plan_sk, de.employee_sk, e.tier, x.expected,
                      pd.monthly_amount, pd.monthly_amount - x.expected
               FROM core.payroll_deduction pd
               JOIN core.enrollment e ON e.member_id = pd.member_id AND e.plan_code = pd.plan_code
               JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
               LEFT JOIN core.plan_contribution c ON c.plan_code = e.plan_code AND c.tier = e.tier
               JOIN dw.dim_member dm ON dm.member_id = pd.member_id
               JOIN dw.dim_plan dp ON dp.plan_code = pd.plan_code
               LEFT JOIN dw.dim_employee de ON de.employee_id = pd.member_id AND de.is_current
               CROSS JOIN LATERAL (SELECT r.monthly_rate
                   - round(r.monthly_rate * coalesce(c.employer_share, 0), 2) AS expected) x
               WHERE e.termination_date IS NULL OR e.termination_date >= %(as_of)s""",
            {"as_of": as_of})
        snap = cur.rowcount
        n_var, var = cur.execute(
            "SELECT count(*), coalesce(sum(variance_monthly), 0) FROM dw.v_deduction_variance"
        ).fetchone()
        months = cur.execute("SELECT count(*) FROM dw.dim_month").fetchone()[0]
    res = BuildResult(months, members, closed, opened, fact_rows, snap, n_var, float(var))
    log.info("warehouse built: %d fact rows, %d employee versions opened (%d closed), "
             "%d deduction variances (%.2f/month)", fact_rows, opened, closed, n_var, var)
    return res
