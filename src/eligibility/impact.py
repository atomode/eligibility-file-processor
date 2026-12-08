"""Turn one run's counts into the numbers a stakeholder asks for.

The manual-effort side is driven by the [baseline] assumptions in the config,
and the report labels it as an estimate. Runtime, defect counts and dollar
discrepancies come straight from the run.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class Impact:
    manual_minutes_per_run: float
    automated_seconds_per_run: float
    hours_saved_per_run: float
    hours_saved_per_year: float
    labor_cost_avoided_per_year: float
    defects_flagged: int
    defects_a_human_would_likely_miss: float
    overbilling_monthly: float
    overbilling_annualized: float
    underbilling_monthly: float

    def as_dict(self) -> dict:
        return asdict(self)


def estimate(rows_in: int, carrier_rows: int, runtime_s: float, defects: int,
             overbilled: float, underbilled: float, baseline: dict) -> Impact:
    manual_s = (rows_in * baseline.get("manual_review_seconds_per_row", 45)
                + carrier_rows * baseline.get("manual_recon_seconds_per_member", 60))
    saved_h = max(manual_s - runtime_s, 0) / 3600
    runs = baseline.get("runs_per_year", 12)
    return Impact(
        manual_minutes_per_run=round(manual_s / 60, 1),
        automated_seconds_per_run=round(runtime_s, 2),
        hours_saved_per_run=round(saved_h, 1),
        hours_saved_per_year=round(saved_h * runs, 1),
        labor_cost_avoided_per_year=round(saved_h * runs * baseline.get("hourly_cost_usd", 38), 0),
        defects_flagged=defects,
        defects_a_human_would_likely_miss=round(defects * baseline.get("manual_error_rate", 0.04), 1),
        overbilling_monthly=round(overbilled, 2),
        overbilling_annualized=round(overbilled * 12, 2),
        underbilling_monthly=round(underbilled, 2),
    )
