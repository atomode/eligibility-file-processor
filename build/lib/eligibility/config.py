"""Load plan catalog, crosswalk and baseline assumptions from TOML."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "plans.toml"


@dataclass(frozen=True)
class Plan:
    code: str
    carrier_plan_id: str
    line: str
    rates: dict[str, float]


@dataclass(frozen=True)
class Config:
    plans: dict[str, Plan]
    retro_window_days: int
    dependent_age_limit: int
    max_age: int
    baseline: dict[str, float]

    @property
    def carrier_to_plan(self) -> dict[str, str]:
        return {p.carrier_plan_id: p.code for p in self.plans.values()}

    def rate(self, plan_code: str | None, tier: str | None) -> float | None:
        plan = self.plans.get(plan_code or "")
        return plan.rates.get(tier or "") if plan else None


def load_config(path: Path | str | None = None) -> Config:
    data = tomllib.loads(Path(path or DEFAULT_CONFIG).read_text())
    plans = {
        code: Plan(code, p["carrier_plan_id"], p["line"], dict(p["rates"]))
        for code, p in data["plans"].items()
    }
    run = data.get("run", {})
    return Config(
        plans=plans,
        retro_window_days=run.get("retro_window_days", 60),
        dependent_age_limit=run.get("dependent_age_limit", 26),
        max_age=run.get("max_age", 110),
        baseline=dict(data.get("baseline", {})),
    )
