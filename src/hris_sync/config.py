"""HRIS mapping, contribution strategy and API settings from config/hris.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HRIS_CONFIG = Path(__file__).resolve().parents[2] / "config" / "hris.toml"


@dataclass(frozen=True)
class HrisConfig:
    api: dict
    plan_map: dict[str, str]
    tier_map: dict[str, str]
    relationship_map: dict[str, str]
    pay_periods: dict[str, int]
    employer_share: dict[str, dict[str, float]]
    baseline: dict[str, float]

    def share(self, line: str, tier: str) -> float:
        return self.employer_share.get(line, {}).get(tier, 0.0)


def load_hris_config(path: Path | str | None = None) -> HrisConfig:
    d = tomllib.loads(Path(path or DEFAULT_HRIS_CONFIG).read_text())
    return HrisConfig(
        api=dict(d.get("api", {})),
        plan_map=dict(d["plan_map"]),
        tier_map=dict(d["tier_map"]),
        relationship_map=dict(d["relationship_map"]),
        pay_periods=dict(d["pay_periods_per_year"]),
        employer_share={k: dict(v) for k, v in d["employer_share"].items()},
        baseline=dict(d.get("baseline", {})),
    )
