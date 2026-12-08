"""Orchestrate one run: read -> validate -> quarantine -> reconcile -> load -> report."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import db
from .config import Config
from .impact import Impact, estimate
from .ingest import file_sha256, read_carrier_roster, read_census
from .models import Enrollment, Issue, Severity
from .reconcile import Discrepancy, reconcile
from .report import write_csvs, write_summary
from .validate import split_clean, validate
from .x834 import build_834

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    run_id: int | None
    clean: list[Enrollment]
    quarantined: list[Enrollment]
    issues: list[Issue]
    discrepancies: list[Discrepancy]
    impact: Impact
    summary_path: Path
    skipped: bool = False


def run(census_path: Path, cfg: Config, out_dir: Path, as_of: date,
        carrier_path: Path | None = None, db_url: str | None = None, force: bool = False,
        sponsor: str = "DEMOEMPLOYER", carrier: str = "ACMEHEALTH") -> RunResult:
    t0 = time.perf_counter()
    census_sha = file_sha256(census_path)
    carrier_sha = file_sha256(carrier_path) if carrier_path else None

    conn = run_id = None
    if db_url:
        conn = db.connect(db_url)
        db.migrate(conn, cfg)
        prior = db.already_processed(conn, census_sha, carrier_sha)
        if prior and not force:
            log.warning("these exact files were already processed in run %s; use --force to "
                        "re-run", prior)
            conn.close()
            return RunResult(prior, [], [], [], [], estimate(0, 0, 0, 0, 0, 0, {}),
                             out_dir / "summary.md", skipped=True)
        run_id = db.start_run(conn, as_of, census_path.name, census_sha,
                              carrier_path.name if carrier_path else None, carrier_sha)
        log.info("started run %s", run_id)

    try:
        rows, issues = read_census(census_path)
        issues += validate(rows, cfg, as_of)
        clean, quarantined, extra = split_clean(rows, issues)
        issues += extra
        log.info("%d clean, %d quarantined", len(clean), len(quarantined))

        carrier_rows: list[Enrollment] = []
        disc: list[Discrepancy] = []
        if carrier_path:
            carrier_rows = read_carrier_roster(carrier_path, cfg.carrier_to_plan)
            disc = reconcile(clean, carrier_rows, cfg, as_of, quarantined)
            log.info("%d carrier discrepancies", len(disc))

        overbilled = sum(d.monthly_impact for d in disc if d.monthly_impact > 0)
        underbilled = -sum(d.monthly_impact for d in disc if d.monthly_impact < 0)
        defects = sum(1 for i in issues if i.severity != Severity.FIX) + len(disc)
        runtime = time.perf_counter() - t0
        impact = estimate(len(rows), len(carrier_rows), runtime, defects, overbilled,
                          underbilled, cfg.baseline)

        out_dir.mkdir(parents=True, exist_ok=True)
        write_csvs(out_dir, clean, quarantined, issues, disc)
        (out_dir / "outbound.834").write_text(build_834(clean, cfg, sponsor, carrier,
                                                        control=run_id or 1))
        stats = {
            "rows_in": len(rows), "rows_clean": len(clean), "rows_quarantined": len(quarantined),
            "errors": sum(i.severity == Severity.ERROR for i in issues),
            "warnings": sum(i.severity == Severity.WARNING for i in issues),
            "auto_fixes": sum(i.severity == Severity.FIX for i in issues),
            "discrepancies": len(disc), "overbilled_monthly": round(overbilled, 2),
            "runtime_seconds": round(runtime, 3),
        }
        meta = {**stats, "census_file": census_path.name, "as_of": as_of, "run_id": run_id}
        summary = write_summary(out_dir, meta, issues, disc, impact)
        if conn:
            db.save_results(conn, run_id, clean, quarantined, issues, disc, stats)
        log.info("done in %.2fs; summary at %s", runtime, summary)
        return RunResult(run_id, clean, quarantined, issues, disc, impact, summary)
    except Exception as exc:
        log.exception("run failed")
        if conn and run_id:
            db.fail_run(conn, run_id, repr(exc))
        raise
    finally:
        if conn:
            conn.close()
