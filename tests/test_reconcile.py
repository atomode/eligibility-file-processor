from datetime import date

from conftest import AS_OF

from eligibility.reconcile import reconcile


def kinds(census, carrier, cfg, held=None):
    return {(d.kind, d.member_id): d for d in reconcile(census, carrier, cfg, AS_OF, held)}


def test_match_is_silent(make, cfg):
    assert kinds([make()], [make(premium=612.40)], cfg) == {}


def test_missing_and_ghost(make, cfg):
    k = kinds([make()], [make(member_id="E2", premium=612.40)], cfg)
    assert k[("MISSING_AT_CARRIER", "E1")].monthly_impact == -612.40
    assert k[("NOT_ELIGIBLE_BILLED", "E2")].monthly_impact == 612.40


def test_termed_member_still_billed(make, cfg):
    k = kinds([make(termination_date=date(2026, 9, 30))], [make(premium=612.40)], cfg)
    assert ("NOT_ELIGIBLE_BILLED", "E1") in k


def test_tier_and_rate(make, cfg):
    k = kinds([make()], [make(tier="FAM", premium=1775.96)], cfg)
    assert round(k[("TIER_MISMATCH", "E1")].monthly_impact, 2) == round(1775.96 - 612.40, 2)
    k = kinds([make()], [make(premium=700.00)], cfg)
    assert ("RATE_MISMATCH", "E1") in k


def test_demographics(make, cfg):
    k = kinds([make()], [make(premium=612.40, dob=date(1990, 1, 2), last_name="Kim")], cfg)
    assert {("DOB_MISMATCH", "E1"), ("NAME_MISMATCH", "E1")} <= set(k)


def test_quarantined_member_is_pending_not_overbilled(make, cfg):
    bad = make(plan_code="MED-GOLD")
    k = kinds([], [make(premium=612.40)], cfg, held=[bad])
    assert set(k) == {("PENDING_CENSUS_FIX", "E1")}
