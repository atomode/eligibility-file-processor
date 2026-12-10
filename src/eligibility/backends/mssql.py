"""Microsoft SQL Server backend (2019+), using pymssql.

Same tables and behavior as the PostgreSQL backend. The T-SQL differences:
upserts use MERGE from a #temp staging table instead of ON CONFLICT, new run
IDs come from OUTPUT INSERTED instead of RETURNING, and JSON is NVARCHAR(MAX)
checked with ISJSON. Inserts are sent as multi-row VALUES batches that stay
under SQL Server's 2,100-parameter limit, so a 27,000-row census loads in a
few round trips instead of one per row.
"""

from __future__ import annotations

import json
import logging
import re
from importlib.resources import files
from urllib.parse import unquote, urlparse

import pymssql

from ..config import Config
from ..models import Enrollment, Issue, mask_ssn
from ..reconcile import Discrepancy
from . import masked_raw, ssn_hash

log = logging.getLogger(__name__)

MAX_PARAMS = 2000  # SQL Server allows 2,100 per statement
MAX_ROWS = 1000    # and 1,000 rows per VALUES list


def _parts(url: str) -> dict:
    u = urlparse(url)
    return {
        "server": u.hostname or "localhost",
        "port": str(u.port or 1433),
        "user": unquote(u.username or ""),
        "password": unquote(u.password or ""),
        "database": (u.path or "/").lstrip("/") or "master",
    }


def connect(url: str) -> pymssql.Connection:
    """Connect, creating the database first if it does not exist (handy for demos)."""
    p = _parts(url)
    db = p["database"]
    if not re.fullmatch(r"\w+", db):
        raise ValueError(f"unsafe database name {db!r}")
    if db != "master":
        with pymssql.connect(**{**p, "database": "master"}, autocommit=True) as boot:
            boot.cursor().execute(f"IF DB_ID('{db}') IS NULL CREATE DATABASE [{db}]")
    return pymssql.connect(**p, autocommit=False)


def _batches(sql: str) -> list[str]:
    return [b.strip() for b in re.split(r"^\s*GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE) if b.strip()]


def _insert_many(cur, table: str, cols: list[str], rows: list[tuple]) -> None:
    if not rows:
        return
    per = max(1, min(MAX_ROWS, MAX_PARAMS // len(cols)))
    placeholder = "(" + ",".join(["%s"] * len(cols)) + ")"
    for i in range(0, len(rows), per):
        chunk = rows[i:i + per]
        sql = (f"INSERT INTO {table} ({','.join(cols)}) VALUES "
               + ",".join([placeholder] * len(chunk)))
        cur.execute(sql, tuple(v for r in chunk for v in r))


def migrate(conn, cfg: Config) -> None:
    cur = conn.cursor()
    for batch in _batches(files("eligibility").joinpath("sql/schema_mssql.sql").read_text()):
        cur.execute(batch)
    for p in cfg.plans.values():
        cur.execute(
            """MERGE core.[plan] AS t
               USING (SELECT %s AS plan_code, %s AS carrier_plan_id, %s AS line) AS s
               ON t.plan_code = s.plan_code
               WHEN MATCHED THEN UPDATE SET carrier_plan_id = s.carrier_plan_id, line = s.line
               WHEN NOT MATCHED THEN INSERT VALUES (s.plan_code, s.carrier_plan_id, s.line);""",
            (p.code, p.carrier_plan_id, p.line),
        )
        for tier, rate in p.rates.items():
            cur.execute(
                """MERGE core.plan_rate AS t
                   USING (SELECT %s AS plan_code, %s AS tier, %s AS monthly_rate) AS s
                   ON t.plan_code = s.plan_code AND t.tier = s.tier
                   WHEN MATCHED THEN UPDATE SET monthly_rate = s.monthly_rate
                   WHEN NOT MATCHED THEN INSERT VALUES (s.plan_code, s.tier, s.monthly_rate);""",
                (p.code, tier, rate),
            )
    conn.commit()


def already_processed(conn, census_sha: str, carrier_sha: str | None) -> int | None:
    cur = conn.cursor()
    cur.execute(
        "SELECT TOP 1 run_id FROM etl.pipeline_run WHERE census_sha256 = %s "
        "AND (carrier_sha256 = %s OR (carrier_sha256 IS NULL AND %s IS NULL)) "
        "AND status = 'succeeded' ORDER BY run_id DESC",
        (census_sha, carrier_sha, carrier_sha),
    )
    row = cur.fetchone()
    return int(row[0]) if row else None


def start_run(conn, as_of, census_file, census_sha, carrier_file, carrier_sha) -> int:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO etl.pipeline_run (as_of, census_file, census_sha256, carrier_file, "
        "carrier_sha256) OUTPUT INSERTED.run_id VALUES (%s,%s,%s,%s,%s)",
        (as_of, census_file, census_sha, carrier_file, carrier_sha),
    )
    run_id = int(cur.fetchone()[0])
    conn.commit()
    return run_id


def fail_run(conn, run_id: int, message: str) -> None:
    conn.rollback()
    conn.cursor().execute(
        "UPDATE etl.pipeline_run SET status='failed', finished_at=SYSDATETIMEOFFSET(), "
        "error_message=%s WHERE run_id=%s", (message[:2000], run_id))
    conn.commit()


MEMBER_COLS = ["member_id", "subscriber_id", "relationship", "first_name", "last_name",
               "ssn_sha256", "ssn_last4", "dob", "gender", "zip_code", "updated_run_id"]
ENROLL_COLS = ["member_id", "plan_code", "tier", "effective_date", "termination_date",
               "updated_run_id"]


def _merge_sql(target: str, stage: str, cols: list[str], keys: list[str]) -> str:
    on = " AND ".join(f"t.{k} = s.{k}" for k in keys)
    sets = ", ".join(f"{c} = s.{c}" for c in cols if c not in keys)
    return (f"MERGE {target} AS t USING {stage} AS s ON {on} "
            f"WHEN MATCHED THEN UPDATE SET {sets}, updated_at = SYSDATETIMEOFFSET() "
            f"WHEN NOT MATCHED THEN INSERT ({','.join(cols)}) "
            f"VALUES ({','.join('s.' + c for c in cols)});")


def save_results(conn, run_id: int, clean: list[Enrollment], quarantined: list[Enrollment],
                 issues: list[Issue], discrepancies: list[Discrepancy], stats: dict) -> None:
    """Write everything for one run in a single transaction: all or nothing."""
    cur = conn.cursor()
    try:
        _insert_many(
            cur, "etl.validation_issue",
            ["run_id", "row_num", "member_id", "[rule]", "severity", "field", "message",
             "raw_value"],
            [(run_id, i.row_num, i.member_id, i.rule, i.severity.value, i.field, i.message,
              mask_ssn(i.raw_value) if i.field == "ssn" else i.raw_value) for i in issues],
        )
        _insert_many(
            cur, "etl.quarantined_row", ["run_id", "row_num", "member_id", "raw"],
            [(run_id, e.row_num, e.member_id, json.dumps(masked_raw(e.raw))) for e in quarantined],
        )

        people = {e.member_id: e for e in clean}
        cur.execute("""CREATE TABLE #member (
            member_id NVARCHAR(50) PRIMARY KEY, subscriber_id NVARCHAR(50),
            relationship NVARCHAR(2), first_name NVARCHAR(100), last_name NVARCHAR(100),
            ssn_sha256 CHAR(64), ssn_last4 CHAR(4), dob DATE, gender CHAR(1),
            zip_code CHAR(5), updated_run_id BIGINT)""")
        _insert_many(cur, "#member", MEMBER_COLS, [
            (e.member_id, e.subscriber_id, e.relationship, e.first_name, e.last_name,
             ssn_hash(e.ssn), e.ssn[-4:], e.dob, e.gender, e.zip_code, run_id)
            for e in people.values()])
        cur.execute(_merge_sql("core.member", "#member", MEMBER_COLS, ["member_id"]))

        cur.execute("""CREATE TABLE #enrollment (
            member_id NVARCHAR(50), plan_code NVARCHAR(30), tier NVARCHAR(4),
            effective_date DATE, termination_date DATE, updated_run_id BIGINT,
            PRIMARY KEY (member_id, plan_code))""")
        _insert_many(cur, "#enrollment", ENROLL_COLS, [
            (e.member_id, e.plan_code, e.tier, e.effective_date, e.termination_date, run_id)
            for e in clean])
        cur.execute(_merge_sql("core.enrollment", "#enrollment", ENROLL_COLS,
                               ["member_id", "plan_code"]))
        cur.execute("DROP TABLE #member; DROP TABLE #enrollment;")

        _insert_many(
            cur, "recon.discrepancy",
            ["run_id", "kind", "member_id", "plan_code", "census_value", "carrier_value",
             "monthly_impact", "action"],
            [(run_id, d.kind, d.member_id, d.plan_code, d.census_value, d.carrier_value,
              d.monthly_impact, d.action) for d in discrepancies],
        )
        cur.execute(
            """UPDATE etl.pipeline_run SET status='succeeded', finished_at=SYSDATETIMEOFFSET(),
                   rows_in=%(rows_in)s, rows_clean=%(rows_clean)s,
                   rows_quarantined=%(rows_quarantined)s, errors=%(errors)s,
                   warnings=%(warnings)s, auto_fixes=%(auto_fixes)s,
                   discrepancies=%(discrepancies)s, overbilled_monthly=%(overbilled_monthly)s,
                   runtime_seconds=%(runtime_seconds)s
               WHERE run_id=%(run_id)s""",
            {**stats, "run_id": run_id},
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    log.info("run %s saved to SQL Server: %d members, %d enrollments, %d issues, "
             "%d discrepancies", run_id, len(people), len(clean), len(issues), len(discrepancies))
