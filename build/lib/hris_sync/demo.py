"""End-to-end demo: a month of HR activity synced nightly into the warehouse, with faults.

Day 0   initial full sync. The API goes down partway through and the sync fails.
Day 0   re-run. It resumes from the last committed page instead of starting over.
Day 1+  one simulated day of HR changes, then an incremental sync and a warehouse build.
        Throughout, 3% of requests get 429 and 5% get 503.
Day 12  HR terminates someone and forgets their benefits. The next sync flags it.
End     a forced full re-sync must find nothing new: proof incremental state == full state.
        The planted defects are scored against ground truth.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from pathlib import Path

import psycopg

from eligibility.config import load_config
from eligibility.models import Severity

from . import warehouse
from .client import HRISClient, HRISError
from .config import load_hris_config
from .mock_hris import Faults, HRISStore, MockHRIS
from .sync import SyncResult, sync

log = logging.getLogger(__name__)


@dataclass
class DemoResult:
    syncs: list[dict] = field(default_factory=list)
    detection: dict = field(default_factory=dict)
    variances: dict = field(default_factory=dict)
    warehouse: dict = field(default_factory=dict)
    impact: dict = field(default_factory=dict)
    full_resync: dict = field(default_factory=dict)
    server_status: dict = field(default_factory=dict)
    summary_path: Path | None = None


def score(store: HRISStore, last: SyncResult) -> dict:
    """Recall on planted defects, and false positives on families nobody planted anything in."""
    found = {(i.member_id, i.rule) for i in last.transformed.issues if i.severity != Severity.FIX}
    planted = store.ground_truth["issues"]
    caught = [p for p in planted if (p["member_id"], p["rule"]) in found]
    planted_families = {p["family"] for p in planted}
    by_row = {e.row_num: e for e in last.transformed.clean + last.transformed.quarantined}
    flagged_families = {by_row[i.row_num].subscriber_id or i.member_id
                        for i in last.transformed.issues
                        if i.severity != Severity.FIX and i.row_num in by_row}
    return {"planted": len(planted), "caught": len(caught),
            "missed": [p for p in planted if p not in caught],
            "false_positive_families": sorted(flagged_families - planted_families),
            "by_rule": Counter(p["rule"] for p in planted)}


def _summary_row(day: str, r: SyncResult, build: warehouse.BuildResult | None) -> dict:
    t = r.transformed
    return {"day": day, "mode": r.mode, "status": r.status, "requests": r.requests,
            "retries": r.retries, "fetched": r.fetched, "new_or_changed": r.new + r.changed,
            "quarantined_rows": len(t.quarantined) if t else None,
            "lag_hours": None if r.max_lag_seconds is None else round(r.max_lag_seconds / 3600, 1),
            "runtime_s": round(r.runtime_seconds, 2),
            "fact_rows": build.fact_rows if build else None, "error": r.error}


def run_demo(db_url: str, out: Path, days: int = 30, employees: int = 500, seed: int = 11,
             reset: bool = False, sleep=time.sleep) -> DemoResult:
    cfg, hcfg = load_config(), load_hris_config()
    store = HRISStore(n_employees=employees, seed=seed)
    faults = Faults(rate_429=0.03, rate_503=0.05, outage_at_request=10, outage_length=8)
    res = DemoResult()
    out.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(db_url) as conn, MockHRIS(store, faults=faults) as api:
        if reset:
            conn.execute("DROP SCHEMA IF EXISTS dw, raw, recon, core, etl CASCADE")
            conn.commit()
        client = HRISClient.from_config(api.base_url, api.token, hcfg.api, sleep=sleep)

        def one(day_label: str, now: datetime, full: bool = False) -> SyncResult:
            before = (client.stats.requests, client.stats.retries)
            try:
                r = sync(conn, client, cfg, hcfg, as_of=store.today, now=now, full=full)
            except HRISError as exc:
                r = exc.sync_result
            r.requests = client.stats.requests - before[0]
            r.retries = client.stats.retries - before[1]
            b = warehouse.build(conn, store.today) if r.status == "succeeded" else None
            res.syncs.append(_summary_row(day_label, r, b))
            return r

        start_now = store.clock
        one(store.today.isoformat(), start_now)              # fails mid-way: outage
        one(store.today.isoformat() + " (retry)", store.clock)  # resumes
        for d in range(1, days + 1):
            store.simulate_day()
            if d == 12:
                store.plant_unpropagated_term()
            one(store.today.isoformat(), datetime.combine(store.today, dtime(23, 0), UTC))

        faults.rate_429 = faults.rate_503 = 0.0
        full = sync(conn, client, cfg, hcfg, as_of=store.today, full=True)
        res.full_resync = {"fetched": full.fetched, "new": full.new, "changed": full.changed,
                           **full.core_counts}
        b = warehouse.build(conn, store.today)
        res.warehouse = b.__dict__ | _warehouse_stats(conn, store)
        res.detection = score(store, full)
        res.variances = _variances(conn, store)
        res.impact = _impact(conn, store, hcfg.baseline, res)
        res.server_status = dict(sorted(api.status_counts.items()))
    (out / "ground_truth.json").write_text(json.dumps(store.ground_truth, indent=2))
    (out / "hr_events.json").write_text(json.dumps(store.events, indent=2))
    from .report import write_summary
    res.summary_path = write_summary(out, res, store)
    return res


def _warehouse_stats(conn, store) -> dict:
    q = lambda sql, *a: conn.execute(sql, a).fetchall()
    month = int(store.today.strftime("%Y%m"))
    return {
        "dim_employee_rows": q("SELECT count(*) FROM dw.dim_employee")[0][0],
        "employees_with_history": q("SELECT count(*) FROM (SELECT employee_id FROM dw.dim_employee "
                                    "GROUP BY 1 HAVING count(*) > 1) x")[0][0],
        "fact_rows": q("SELECT count(*) FROM dw.fact_enrollment_month")[0][0],
        "latest_month": month,
        "by_department": q("""SELECT department, sum(covered_lives), sum(subscribers),
                                     sum(premium), sum(employer_cost), sum(employee_cost)
                              FROM dw.v_monthly_cost_by_department WHERE month_key = %s
                              GROUP BY 1 ORDER BY 4 DESC""", month),
        "by_month": q("""SELECT month_key, sum(covered_lives), sum(premium), sum(employer_cost)
                         FROM dw.v_monthly_cost_by_department GROUP BY 1 ORDER BY 1"""),
    }


def _variances(conn, store) -> dict:
    rows = conn.execute("""SELECT member_id, plan_code, tier, department, expected_monthly,
                                  deducted_monthly, variance_monthly FROM dw.v_deduction_variance
                           ORDER BY variance_monthly""").fetchall()
    found = {r[0] for r in rows}
    planted = {v["member_id"] for v in store.ground_truth["deduction_variances"]}
    return {"rows": rows, "planted": len(planted), "caught": len(planted & found),
            "unexpected": sorted(found - planted),
            "monthly": float(sum(r[6] for r in rows))}


def _impact(conn, store, base: dict, res: DemoResult) -> dict:
    """Measured numbers come from the run; anything built on [baseline] is labeled an estimate."""
    events = len(store.events)
    elections = conn.execute("SELECT count(*) FROM core.payroll_deduction").fetchone()[0]
    ok = [s for s in res.syncs if s["status"] == "succeeded" and s["lag_hours"] is not None
          and "retry" not in s["day"] and s["mode"] == "incremental"]
    term_premium = conn.execute(
        """SELECT coalesce(sum(r.monthly_rate), 0) FROM etl.sync_issue i
           JOIN core.enrollment e ON e.member_id = i.member_id AND e.plan_code = i.plan_code
           JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
           WHERE i.rule = 'TERM_NOT_PROPAGATED'
             AND i.sync_run_id = (SELECT max(sync_run_id) FROM etl.sync_run WHERE status='succeeded')"""
    ).fetchone()[0]
    keying_h = events * base.get("manual_minutes_per_change", 4) / 60
    audit_h = elections * base.get("manual_audit_seconds_per_election", 45) / 3600
    rate = base.get("hourly_cost_usd", 38)
    return {
        "hr_events": events, "elections": elections,
        "max_lag_hours": max((s["lag_hours"] for s in ok), default=None),
        "median_runtime_s": sorted(s["runtime_s"] for s in ok)[len(ok) // 2] if ok else None,
        "batch_lag_days_assumed": base.get("batch_interval_days", 7) / 2,
        "keying_hours_per_month_est": round(keying_h, 1),
        "audit_hours_per_month_est": round(audit_h, 1),
        "hours_per_year_est": round((keying_h + audit_h) * 12, 0),
        "cost_per_year_est": round((keying_h + audit_h) * 12 * rate, 0),
        "term_premium_monthly": float(term_premium),
    }
