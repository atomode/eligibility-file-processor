"""Incremental, idempotent, resumable sync: HRIS API -> raw landing -> validated core tables.

How each guarantee is met:
  incremental : per-resource watermark (max updated_at committed). The next run asks for
                updated_since = watermark - lookback, so only changed records come back.
  idempotent  : records land with an upsert keyed on (resource, record_id) and a content hash;
                an unchanged record is a no-op. Core upserts skip rows whose values didn't change.
                Re-running the same sync, or overlapping windows, can't duplicate anything.
  resumable   : every page commits together with its watermark. If the API dies on page 9,
                pages 1-8 are kept and the next run starts after them.
  auditable   : etl.sync_run records counts, retries and lag. etl.sync_issue keeps every rule hit.
  safe        : SSNs are hashed (same salt as the file processor) before they touch the database.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from importlib.resources import files

import psycopg
from psycopg.types.json import Jsonb

from eligibility import db as edb
from eligibility.config import Config
from eligibility.models import Severity, mask_ssn

from .client import HRISClient
from .config import HrisConfig
from .mock_hris import RESOURCES, parse_ts
from .transform import Transformed, transform

log = logging.getLogger(__name__)
LOCK_KEY = 834_2026  # pg advisory lock: one sync at a time per database


@dataclass
class SyncResult:
    sync_run_id: int
    mode: str
    status: str = "running"
    fetched: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    per_resource: dict = field(default_factory=dict)
    transformed: Transformed | None = None
    core_counts: dict = field(default_factory=dict)
    max_lag_seconds: float | None = None
    runtime_seconds: float = 0.0
    error: str | None = None
    requests: int = 0
    retries: int = 0


def migrate(conn: psycopg.Connection, cfg: Config, hcfg: HrisConfig) -> None:
    edb.migrate(conn, cfg)
    conn.execute(files("hris_sync").joinpath("sql/hris_schema.sql").read_text())
    with conn.cursor() as cur:
        for p in cfg.plans.values():
            for tier in p.rates:
                cur.execute(
                    "INSERT INTO core.plan_contribution VALUES (%s,%s,%s) ON CONFLICT (plan_code, tier) "
                    "DO UPDATE SET employer_share = EXCLUDED.employer_share",
                    (p.code, tier, hcfg.share(p.line, tier)))
    conn.commit()


def scrub(rec: dict) -> dict:
    """Replace a raw SSN with a salted hash, last 4, and the result of a format check."""
    out = dict(rec)
    if "ssn" in out:
        ssn = re.sub(r"\D", "", out.pop("ssn") or "")
        out["ssn_sha256"] = edb.ssn_hash(ssn) if ssn else None
        out["ssn_last4"] = ssn[-4:] if ssn else None
        check = None
        if ssn and len(ssn) != 9:
            check = "SSN_FORMAT"
        elif ssn and (ssn[:3] in ("000", "666") or ssn[3:5] == "00" or ssn[5:] == "0000"):
            check = "SSN_INVALID"
        out["ssn_check"] = check
    return out


def content_hash(payload: dict) -> str:
    body = {k: v for k, v in payload.items() if k != "updated_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def land_page(conn, run_id: int, resource: str,
              records: list[dict]) -> tuple[int, int, int, datetime | None]:
    """Upsert one page. Returns (new, changed, unchanged, oldest updated_at among new/changed)."""
    new = changed = 0
    oldest: datetime | None = None
    with conn.cursor() as cur:
        for r in records:
            payload = scrub(r)
            cur.execute(
                """INSERT INTO raw.hris_record (resource, record_id, payload, payload_sha256,
                       source_updated_at, first_run_id, last_changed_run_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (resource, record_id) DO UPDATE SET
                       payload = EXCLUDED.payload, payload_sha256 = EXCLUDED.payload_sha256,
                       source_updated_at = EXCLUDED.source_updated_at,
                       last_changed_run_id = EXCLUDED.last_changed_run_id, landed_at = now()
                   WHERE raw.hris_record.payload_sha256 <> EXCLUDED.payload_sha256
                   RETURNING (xmax = 0)""",
                (resource, r["id"], Jsonb(payload), content_hash(payload),
                 parse_ts(r["updated_at"]), run_id, run_id))
            row = cur.fetchone()
            if row is not None:
                new, changed = (new + 1, changed) if row[0] else (new, changed + 1)
                ts = parse_ts(r["updated_at"])
                oldest = ts if oldest is None else min(oldest, ts)
    return new, changed, len(records) - new - changed, oldest


def _load_raw(conn) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {r: {} for r in RESOURCES}
    for resource, rid, payload in conn.execute(
            "SELECT resource, record_id, payload FROM raw.hris_record"):
        out[resource][rid] = payload
    return out


def load_core(conn, run_id: int, t: Transformed) -> dict:
    """Write validated rows to core.* in the caller's transaction. Returns rows actually changed."""
    counts = {}
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO core.employee VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (employee_id) DO UPDATE SET department=EXCLUDED.department,
                   work_state=EXCLUDED.work_state, employment_status=EXCLUDED.employment_status,
                   hire_date=EXCLUDED.hire_date, termination_date=EXCLUDED.termination_date,
                   pay_frequency=EXCLUDED.pay_frequency,
                   source_updated_at=EXCLUDED.source_updated_at, sync_run_id=EXCLUDED.sync_run_id
               WHERE (core.employee.department, core.employee.work_state,
                      core.employee.employment_status, core.employee.hire_date,
                      core.employee.termination_date, core.employee.pay_frequency)
                 IS DISTINCT FROM (EXCLUDED.department, EXCLUDED.work_state,
                      EXCLUDED.employment_status, EXCLUDED.hire_date,
                      EXCLUDED.termination_date, EXCLUDED.pay_frequency)""",
            [(e["id"], e.get("department"), e.get("work_state"), e.get("employment_status"),
              e.get("hire_date"), e.get("termination_date"), e.get("pay_frequency"),
              parse_ts(e["updated_at"]), run_id) for e in t.employees])
        counts["employees_changed"] = cur.rowcount

        people = {e.member_id: e for e in t.clean}
        cur.executemany(
            """INSERT INTO core.member (member_id, subscriber_id, relationship, first_name,
                   last_name, ssn_sha256, ssn_last4, dob, gender, zip_code, source, sync_run_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'hris',%s)
               ON CONFLICT (member_id) DO UPDATE SET
                   subscriber_id=EXCLUDED.subscriber_id, relationship=EXCLUDED.relationship,
                   first_name=EXCLUDED.first_name, last_name=EXCLUDED.last_name,
                   ssn_sha256=EXCLUDED.ssn_sha256, ssn_last4=EXCLUDED.ssn_last4, dob=EXCLUDED.dob,
                   gender=EXCLUDED.gender, zip_code=EXCLUDED.zip_code, source='hris',
                   sync_run_id=EXCLUDED.sync_run_id, updated_at=now()
               WHERE (core.member.subscriber_id, core.member.relationship, core.member.first_name,
                      core.member.last_name, core.member.ssn_sha256, core.member.dob,
                      core.member.gender, core.member.zip_code, core.member.source)
                 IS DISTINCT FROM (EXCLUDED.subscriber_id, EXCLUDED.relationship,
                      EXCLUDED.first_name, EXCLUDED.last_name, EXCLUDED.ssn_sha256,
                      EXCLUDED.dob, EXCLUDED.gender, EXCLUDED.zip_code, 'hris')""",
            [(e.member_id, e.subscriber_id, e.relationship, e.first_name, e.last_name, e.ssn,
              e.raw.get("ssn_last4"), e.dob, e.gender if e.gender in ("M", "F", "U") else "U",
              e.zip_code, run_id) for e in people.values()])
        counts["members_changed"] = cur.rowcount

        cur.executemany(
            """INSERT INTO core.enrollment (member_id, plan_code, tier, effective_date,
                   termination_date, source, sync_run_id) VALUES (%s,%s,%s,%s,%s,'hris',%s)
               ON CONFLICT (member_id, plan_code) DO UPDATE SET tier=EXCLUDED.tier,
                   effective_date=EXCLUDED.effective_date,
                   termination_date=EXCLUDED.termination_date, source='hris',
                   sync_run_id=EXCLUDED.sync_run_id, updated_at=now()
               WHERE (core.enrollment.tier, core.enrollment.effective_date,
                      core.enrollment.termination_date, core.enrollment.source)
                 IS DISTINCT FROM (EXCLUDED.tier, EXCLUDED.effective_date,
                      EXCLUDED.termination_date, 'hris')""",
            [(e.member_id, e.plan_code, e.tier, e.effective_date, e.termination_date, run_id)
             for e in t.clean])
        counts["enrollments_changed"] = cur.rowcount

        # Rows the HRIS no longer sends (voided elections, dependents dropped from coverage).
        # Quarantined rows are kept at their last good state, not deleted.
        keep = [f"{m}|{p}" for m, p in {e.key for e in t.clean} | {e.key for e in t.quarantined}]
        cur.execute("""DELETE FROM core.enrollment WHERE source = 'hris'
                       AND member_id || '|' || plan_code <> ALL(%s)""", (keep,))
        counts["enrollments_removed"] = cur.rowcount

        cur.executemany(
            """INSERT INTO core.payroll_deduction VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (member_id, plan_code) DO UPDATE SET
                   enrollment_ref=EXCLUDED.enrollment_ref, pay_frequency=EXCLUDED.pay_frequency,
                   per_period_amount=EXCLUDED.per_period_amount,
                   monthly_amount=EXCLUDED.monthly_amount, sync_run_id=EXCLUDED.sync_run_id
               WHERE (core.payroll_deduction.per_period_amount, core.payroll_deduction.pay_frequency,
                      core.payroll_deduction.enrollment_ref)
                 IS DISTINCT FROM (EXCLUDED.per_period_amount, EXCLUDED.pay_frequency,
                      EXCLUDED.enrollment_ref)""",
            [(d.member_id, d.plan_code, d.enrollment_ref, d.pay_frequency, d.per_period,
              d.monthly, run_id) for d in t.deductions])
        live = [f"{d.member_id}|{d.plan_code}" for d in t.deductions]
        live += [f"{m}|{p}" for m, p in {e.key for e in t.quarantined}]
        cur.execute("""DELETE FROM core.payroll_deduction
                       WHERE member_id || '|' || plan_code <> ALL(%s)""", (live,))

        by_row = {e.row_num: e for e in t.clean + t.quarantined}
        cur.executemany(
            "INSERT INTO etl.sync_issue VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [(run_id, by_row[i.row_num].raw.get("record_id") if i.row_num in by_row else None,
              i.member_id, by_row[i.row_num].plan_code if i.row_num in by_row else None,
              i.rule, i.severity.value, i.field, i.message,
              mask_ssn(i.raw_value) if i.field == "ssn" else i.raw_value) for i in t.issues])
    return counts


def sync(conn: psycopg.Connection, client: HRISClient, cfg: Config, hcfg: HrisConfig, *,
         as_of: date, now: datetime | None = None, full: bool = False) -> SyncResult:
    """Run one sync. Raises on failure after recording it in etl.sync_run."""
    t0 = time.perf_counter()
    now = now or datetime.now(UTC)
    conn.commit()
    conn.autocommit = True  # each page commits on its own; conn.transaction() scopes the rest
    migrate(conn, cfg, hcfg)
    if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
        raise RuntimeError("another HRIS sync is running against this database")
    conn.commit()
    has_wm = conn.execute("SELECT count(*) FROM etl.sync_state WHERE watermark IS NOT NULL").fetchone()[0]
    mode = "full" if full or not has_wm else "incremental"
    run_id = conn.execute("INSERT INTO etl.sync_run (mode, as_of) VALUES (%s,%s) RETURNING sync_run_id",
                          (mode, as_of)).fetchone()[0]
    conn.commit()
    res = SyncResult(run_id, mode)
    stats0 = (client.stats.requests, client.stats.retries, client.stats.pages)
    lookback = timedelta(minutes=hcfg.api.get("lookback_minutes", 5))
    oldest_change: datetime | None = None
    try:
        for resource in RESOURCES:
            row = conn.execute("SELECT watermark FROM etl.sync_state WHERE resource=%s",
                               (resource,)).fetchone()
            wm = row[0] if row else None
            since = None if (full or wm is None) else wm - lookback
            since_s = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if since else None
            per = {"since": since_s, "fetched": 0, "new": 0, "changed": 0, "unchanged": 0}
            res.per_resource[resource] = per
            log.info("%s: %s sync since %s", resource, mode, since_s or "the beginning")
            for page in client.pages(resource, since_s):
                if not page.records:
                    continue
                with conn.transaction():
                    n, c, u, first = land_page(conn, run_id, resource, page.records)
                    page_max = max(parse_ts(r["updated_at"]) for r in page.records)
                    conn.execute(
                        """INSERT INTO etl.sync_state (resource, watermark, last_run_id)
                           VALUES (%s,%s,%s) ON CONFLICT (resource) DO UPDATE SET
                           watermark = GREATEST(etl.sync_state.watermark, EXCLUDED.watermark),
                           last_run_id = EXCLUDED.last_run_id, updated_at = now()""",
                        (resource, page_max, run_id))
                for k, v in (("fetched", len(page.records)), ("new", n), ("changed", c),
                             ("unchanged", u)):
                    per[k] += v
                if first is not None:
                    oldest_change = first if oldest_change is None else min(oldest_change, first)
            log.info("%s: fetched %d (new %d, changed %d, unchanged %d)", resource,
                     per["fetched"], per["new"], per["changed"], per["unchanged"])

        raw = _load_raw(conn)
        t = transform(raw["employees"], raw["dependents"], raw["benefit-enrollments"], cfg, hcfg,
                      as_of)
        res.transformed = t
        with conn.transaction():
            res.core_counts = load_core(conn, run_id, t)
        for k in ("fetched", "new", "changed", "unchanged"):
            setattr(res, k, sum(p[k] for p in res.per_resource.values()))
        res.max_lag_seconds = (now - oldest_change).total_seconds() if oldest_change else None
        res.runtime_seconds = time.perf_counter() - t0
        sev = {s: sum(1 for i in t.issues if i.severity == s) for s in Severity}
        conn.execute(
            """UPDATE etl.sync_run SET status='succeeded', finished_at=now(), api_requests=%s,
                   api_retries=%s, pages=%s, records_fetched=%s, records_new=%s,
                   records_changed=%s, records_unchanged=%s, members_loaded=%s,
                   enrollments_upserted=%s, enrollments_removed=%s, rows_quarantined=%s,
                   errors=%s, warnings=%s, max_lag_seconds=%s, runtime_seconds=%s
               WHERE sync_run_id=%s""",
            (client.stats.requests - stats0[0], client.stats.retries - stats0[1],
             client.stats.pages - stats0[2], res.fetched, res.new, res.changed, res.unchanged,
             len({e.member_id for e in t.clean}), res.core_counts["enrollments_changed"],
             res.core_counts["enrollments_removed"], len(t.quarantined),
             sev[Severity.ERROR], sev[Severity.WARNING], res.max_lag_seconds,
             round(res.runtime_seconds, 3), run_id))
        res.status = "succeeded"
        log.info("sync %s succeeded: %d fetched, %d new, %d changed, %d quarantined, %.2fs",
                 run_id, res.fetched, res.new, res.changed, len(t.quarantined), res.runtime_seconds)
        return res
    except Exception as exc:
        conn.rollback()
        res.status, res.error = "failed", f"{type(exc).__name__}: {exc}"
        for k in ("fetched", "new", "changed", "unchanged"):
            setattr(res, k, sum(p[k] for p in res.per_resource.values()))
        exc.sync_result = res  # callers can report what landed before the failure
        res.runtime_seconds = time.perf_counter() - t0
        conn.execute(
            """UPDATE etl.sync_run SET status='failed', finished_at=now(), error_message=%s,
                   api_requests=%s, api_retries=%s, records_fetched=%s, records_new=%s,
                   records_changed=%s, runtime_seconds=%s WHERE sync_run_id=%s""",
            (res.error[:2000], client.stats.requests - stats0[0], client.stats.retries - stats0[1],
             res.fetched, res.new, res.changed, round(res.runtime_seconds, 3), run_id))
        conn.commit()
        log.error("sync %s failed: %s (landed pages are kept; next run resumes)", run_id, res.error)
        raise
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        conn.commit()
