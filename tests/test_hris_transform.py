"""HRIS records -> eligibility rows, validated with the file processor's rules. No database."""

from datetime import date

import pytest

from eligibility.config import load_config
from eligibility.models import Severity
from hris_sync.config import load_hris_config
from hris_sync.mock_hris import HRISStore, month_end
from hris_sync.sync import scrub
from hris_sync.transform import transform


def run(store: HRISStore, as_of: date | None = None):
    sc = lambda t: {k: scrub(v) for k, v in t.items()}
    return transform(sc(store.employees), sc(store.dependents), sc(store.enrollments),
                     load_config(), load_hris_config(), as_of or store.today)


@pytest.fixture(scope="module")
def store():
    s = HRISStore(n_employees=300, seed=21)
    for _ in range(10):
        s.simulate_day()
    return s


def test_every_planted_defect_is_caught(store):
    t = run(store)
    found = {(i.member_id, i.rule) for i in t.issues if i.severity != Severity.FIX}
    missed = [p for p in store.ground_truth["issues"] if (p["member_id"], p["rule"]) not in found]
    assert missed == []


def test_no_false_positives_on_clean_families(store):
    t = run(store)
    rows = {e.row_num: e for e in t.clean + t.quarantined}
    flagged = {rows[i.row_num].subscriber_id for i in t.issues if i.severity != Severity.FIX}
    planted = {p["family"] for p in store.ground_truth["issues"]}
    assert flagged - planted == set()


def test_unpropagated_termination_ends_coverage_at_month_end():
    s = HRISStore(n_employees=80, seed=2)
    s.today = date(2026, 11, 20)
    eid = s.plant_unpropagated_term()
    t = run(s)
    term = date.fromisoformat(s.employees[eid]["termination_date"])
    rows = [e for e in t.clean if e.subscriber_id == eid]
    assert rows and all(e.termination_date == month_end(term) for e in rows)
    assert any(i.rule == "TERM_NOT_PROPAGATED" and i.member_id == eid for i in t.issues)


def test_newborn_is_covered_from_birth_not_from_plan_start():
    s = HRISStore(n_employees=80, seed=2)
    for _ in range(40):
        if any(e["event"] == "birth" for e in s.simulate_day()):
            break
    baby = max(s.dependents.values(), key=lambda d: d["updated_at"])
    t = run(s)
    rows = [e for e in t.clean if e.member_id == baby["id"]]
    assert rows and all(e.effective_date == date.fromisoformat(baby["birth_date"]) for e in rows)


def test_void_elections_are_dropped():
    s = HRISStore(n_employees=80, seed=2)
    b = next(iter(s.enrollments.values()))
    b["status"] = "void"
    t = run(s)
    assert t.voided == 1
    assert not any(e.raw.get("record_id") == b["id"] for e in t.clean + t.quarantined)


def test_scrub_never_keeps_a_raw_ssn():
    out = scrub({"id": "E1", "ssn": "912-34-5678"})
    assert "ssn" not in out and out["ssn_last4"] == "5678" and len(out["ssn_sha256"]) == 64
    assert scrub({"id": "E1", "ssn": "000123456"})["ssn_check"] == "SSN_INVALID"
    assert scrub({"id": "E1", "ssn": "12345"})["ssn_check"] == "SSN_FORMAT"
