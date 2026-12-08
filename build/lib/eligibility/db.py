"""Postgres persistence: audit trail, idempotent upserts, discrepancy history."""

from __future__ import annotations

import hashlib
import logging
import os
from importlib.resources import files

import psycopg
from psycopg.types.json import Jsonb

from .config import Config
from .models import Enrollment, Issue, mask_ssn
from .reconcile import Discrepancy

log = logging.getLogger(__name__)


def ssn_hash(ssn: str) -> str:
    salt = os.environ.get("ELIG_SSN_SALT", "dev-only-salt-change-me")
    return hashlib.sha256((salt + ssn).encode()).hexdigest()


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url)


def migrate(conn: psycopg.Connection, cfg: Config) -> None:
    conn.execute(files("eligibility").joinpath("sql/schema.sql").read_text())
    with conn.cursor() as cur:
        for p in cfg.plans.values():
            cur.execute(
                "INSERT INTO core.plan VALUES (%s,%s,%s) ON CONFLICT (plan_code) DO UPDATE "
                "SET carrier_plan_id = EXCLUDED.carrier_plan_id, line = EXCLUDED.line",
                (p.code, p.carrier_plan_id, p.line),
            )
            for tier, rate in p.rates.items():
                cur.execute(
                    "INSERT INTO core.plan_rate VALUES (%s,%s,%s) ON CONFLICT (plan_code, tier) "
                    "DO UPDATE SET monthly_rate = EXCLUDED.monthly_rate",
                    (p.code, tier, rate),
                )
    conn.commit()


def already_processed(conn, census_sha: str, carrier_sha: str | None) -> int | None:
    row = conn.execute(
        "SELECT run_id FROM etl.pipeline_run WHERE census_sha256 = %s "
        "AND carrier_sha256 IS NOT DISTINCT FROM %s AND status = 'succeeded' "
        "ORDER BY run_id DESC LIMIT 1",
        (census_sha, carrier_sha),
    ).fetchone()
    return row[0] if row else None


def start_run(conn, as_of, census_file, census_sha, carrier_file, carrier_sha) -> int:
    run_id = conn.execute(
        "INSERT INTO etl.pipeline_run (as_of, census_file, census_sha256, carrier_file, "
        "carrier_sha256) VALUES (%s,%s,%s,%s,%s) RETURNING run_id",
        (as_of, census_file, census_sha, carrier_file, carrier_sha),
    ).fetchone()[0]
    conn.commit()
    return run_id


def fail_run(conn, run_id: int, message: str) -> None:
    conn.rollback()
    conn.execute(
        "UPDATE etl.pipeline_run SET status='failed', finished_at=now(), error_message=%s "
        "WHERE run_id=%s", (message[:2000], run_id))
    conn.commit()


def save_results(conn, run_id: int, clean: list[Enrollment], quarantined: list[Enrollment],
                 issues: list[Issue], discrepancies: list[Discrepancy], stats: dict) -> None:
    """Write everything for one run in a single transaction: all or nothing."""
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO etl.validation_issue VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            [(run_id, i.row_num, i.member_id, i.rule, i.severity.value, i.field, i.message,
              mask_ssn(i.raw_value) if i.field == "ssn" else i.raw_value) for i in issues],
        )
        cur.executemany(
            "INSERT INTO etl.quarantined_row VALUES (%s,%s,%s,%s)",
            [(run_id, e.row_num, e.member_id, Jsonb(_masked_raw(e.raw))) for e in quarantined],
        )
        # members: one row per person even if they are on several plans
        people = {e.member_id: e for e in clean}
        cur.executemany(
            """INSERT INTO core.member (member_id, subscriber_id, relationship, first_name,
                   last_name, ssn_sha256, ssn_last4, dob, gender, zip_code, updated_run_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (member_id) DO UPDATE SET
                   subscriber_id=EXCLUDED.subscriber_id, relationship=EXCLUDED.relationship,
                   first_name=EXCLUDED.first_name, last_name=EXCLUDED.last_name,
                   ssn_sha256=EXCLUDED.ssn_sha256, ssn_last4=EXCLUDED.ssn_last4,
                   dob=EXCLUDED.dob, gender=EXCLUDED.gender, zip_code=EXCLUDED.zip_code,
                   updated_run_id=EXCLUDED.updated_run_id, updated_at=now()""",
            [(e.member_id, e.subscriber_id, e.relationship, e.first_name, e.last_name,
              ssn_hash(e.ssn), e.ssn[-4:], e.dob, e.gender, e.zip_code, run_id)
             for e in people.values()],
        )
        cur.executemany(
            """INSERT INTO core.enrollment (member_id, plan_code, tier, effective_date,
                   termination_date, updated_run_id) VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (member_id, plan_code) DO UPDATE SET
                   tier=EXCLUDED.tier, effective_date=EXCLUDED.effective_date,
                   termination_date=EXCLUDED.termination_date,
                   updated_run_id=EXCLUDED.updated_run_id, updated_at=now()""",
            [(e.member_id, e.plan_code, e.tier, e.effective_date, e.termination_date, run_id)
             for e in clean],
        )
        cur.executemany(
            "INSERT INTO recon.discrepancy VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            [(run_id, d.kind, d.member_id, d.plan_code, d.census_value, d.carrier_value,
              d.monthly_impact, d.action) for d in discrepancies],
        )
        cur.execute(
            """UPDATE etl.pipeline_run SET status='succeeded', finished_at=now(),
                   rows_in=%(rows_in)s, rows_clean=%(rows_clean)s,
                   rows_quarantined=%(rows_quarantined)s, errors=%(errors)s,
                   warnings=%(warnings)s, auto_fixes=%(auto_fixes)s,
                   discrepancies=%(discrepancies)s, overbilled_monthly=%(overbilled_monthly)s,
                   runtime_seconds=%(runtime_seconds)s
               WHERE run_id=%(run_id)s""",
            {**stats, "run_id": run_id},
        )
    log.info("run %s saved: %d members, %d enrollments, %d issues, %d discrepancies",
             run_id, len(people), len(clean), len(issues), len(discrepancies))


def _masked_raw(raw: dict[str, str]) -> dict[str, str]:
    return {k: (mask_ssn(v) if "ssn" in k.lower() or "social" in k.lower() else v)
            for k, v in raw.items()}


__all__ = ["already_processed", "connect", "fail_run", "migrate", "save_results", "start_run"]
