"""Compare the validated census (source of truth) to what the carrier is billing.

Each discrepancy carries a monthly dollar impact so the report can lead with
money: overbilling to recover, members at risk of denied claims, and carrier
rate errors.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .config import Config
from .models import Enrollment


@dataclass
class Discrepancy:
    kind: str
    member_id: str | None
    plan_code: str | None
    census_value: str | None
    carrier_value: str | None
    monthly_impact: float  # + = carrier overbills us, - = carrier underbills us
    action: str


ACTIONS = {
    "MISSING_AT_CARRIER": "Send add to carrier; member may be denied at point of care",
    "NOT_ELIGIBLE_BILLED": "Send term to carrier and request premium credit",
    "TIER_MISMATCH": "Send tier change to carrier; true-up premium",
    "RATE_MISMATCH": "Dispute invoice line with carrier account manager",
    "EFFECTIVE_DATE_MISMATCH": "Correct effective date with carrier",
    "DOB_MISMATCH": "Send demographic correction; DOB mismatches cause claim denials",
    "NAME_MISMATCH": "Send demographic correction",
    "PENDING_CENSUS_FIX": "Fix the quarantined census row first, then re-run",
}


def reconcile(
    census: list[Enrollment],
    carrier: list[Enrollment],
    cfg: Config,
    as_of: date,
    quarantined: list[Enrollment] | None = None,
) -> list[Discrepancy]:
    out: list[Discrepancy] = []
    # any member with a quarantined row is held: a bad plan code means we can't even
    # tell which carrier line the row was meant to match
    held = {e.member_id for e in (quarantined or [])}
    ours = {e.key: e for e in census if e.is_active(as_of)}
    theirs = {e.key: e for e in carrier if e.is_active(as_of)}

    def add(kind, key, cv, rv, impact=0.0, action=None):
        out.append(Discrepancy(kind, key[0], key[1], _s(cv), _s(rv), round(impact, 2),
                               action or ACTIONS[kind]))

    for key, c in ours.items():
        r = theirs.get(key)
        # carriers bill the tier premium on the subscriber's line; dependents ride at $0
        expected = (cfg.rate(c.plan_code, c.tier) or 0.0) if c.relationship == "EE" else 0.0
        if r is None:
            action = ACTIONS["MISSING_AT_CARRIER"]
            if c.effective_date and c.effective_date < as_of - timedelta(days=cfg.retro_window_days):
                action += f" (retro add over {cfg.retro_window_days} days: needs carrier approval)"
            add("MISSING_AT_CARRIER", key, c.tier, None, -expected, action)
            continue
        if c.tier != r.tier:
            add("TIER_MISMATCH", key, c.tier, r.tier, (r.premium or 0.0) - expected)
        elif r.premium is not None and abs(r.premium - expected) > 0.01:
            add("RATE_MISMATCH", key, f"{expected:.2f}", f"{r.premium:.2f}", r.premium - expected)
        if c.effective_date != r.effective_date:
            add("EFFECTIVE_DATE_MISMATCH", key, c.effective_date, r.effective_date)
        if c.dob != r.dob:
            add("DOB_MISMATCH", key, c.dob, r.dob)
        if (c.last_name or "").lower() != (r.last_name or "").lower() or \
           (c.first_name or "").lower() != (r.first_name or "").lower():
            add("NAME_MISMATCH", key, f"{c.first_name} {c.last_name}", f"{r.first_name} {r.last_name}")

    for key, r in theirs.items():
        if key in ours:
            continue
        if key[0] in held:
            add("PENDING_CENSUS_FIX", key, "quarantined", r.tier)
        else:
            add("NOT_ELIGIBLE_BILLED", key, None, r.tier, r.premium or 0.0)
    return out


def _s(v) -> str | None:
    return None if v is None else str(v)
