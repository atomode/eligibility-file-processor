from datetime import date

from conftest import AS_OF

from eligibility.models import Severity
from eligibility.validate import split_clean, validate


def rules(rows, cfg):
    return {(i.member_id, i.rule) for i in validate(rows, cfg, AS_OF)}


def test_clean_row_has_no_issues(make, cfg):
    assert validate([make()], cfg, AS_OF) == []


def test_required_missing(make, cfg):
    assert ("E1", "REQUIRED_MISSING") in rules([make(last_name=None)], cfg)


def test_ssn_rules(make, cfg):
    assert ("E1", "SSN_FORMAT") in rules([make(ssn="1234")], cfg)
    assert ("E1", "SSN_INVALID") in rules([make(ssn="000123456")], cfg)
    assert ("E1", "SSN_INVALID") in rules([make(ssn="666123456")], cfg)


def test_dob_rules(make, cfg):
    assert ("E1", "DOB_FUTURE") in rules([make(dob=date(2027, 1, 1))], cfg)
    assert ("E1", "DOB_IMPLAUSIBLE") in rules([make(dob=date(1900, 1, 1))], cfg)
    assert ("E1", "DOB_IMPLAUSIBLE") in rules([make(dob=date(2020, 1, 1))], cfg)  # 6yo employee


def test_overage_child_is_warning_not_error(make, cfg):
    rows = [make(tier="EC"), make(member_id="E1-02", relationship="CH", dob=date(1998, 1, 1))]
    issues = [i for i in validate(rows, cfg, AS_OF) if i.rule == "DEPENDENT_OVERAGE"]
    assert len(issues) == 1 and issues[0].severity == Severity.WARNING


def test_unknown_codes(make, cfg):
    r = rules([make(plan_code="MED-GOLD", tier="EE+2")], cfg)
    assert {("E1", "PLAN_UNKNOWN"), ("E1", "TIER_UNKNOWN")} <= r


def test_term_before_effective(make, cfg):
    assert ("E1", "TERM_BEFORE_EFFECTIVE") in rules(
        [make(termination_date=date(2025, 12, 31))], cfg)


def test_duplicates_and_shared_ssn(make, cfg):
    r = rules([make(), make()], cfg)
    assert ("E1", "DUPLICATE_ROW") in r
    r = rules([make(tier="ES"), make(member_id="E1-01", relationship="SP")], cfg)
    assert ("E1", "SSN_SHARED") in r


def test_orphan_dependent(make, cfg):
    r = rules([make(member_id="E9-02", subscriber_id="E9", relationship="CH", ssn="912340001")], cfg)
    assert ("E9-02", "ORPHAN_DEPENDENT") in r


def test_tier_must_match_enrolled_dependents(make, cfg):
    rows = [make(tier="EE"), make(member_id="E1-01", relationship="SP", ssn="912340002")]
    assert ("E1", "TIER_DEPENDENT_MISMATCH") in rules(rows, cfg)
    rows[0].tier = "ES"
    assert ("E1", "TIER_DEPENDENT_MISMATCH") not in rules(rows, cfg)


def test_dependents_of_quarantined_employee_are_held(make, cfg):
    ee = make(tier="ES", ssn="1")  # bad SSN -> error
    sp = make(member_id="E1-01", relationship="SP", ssn="912340003")
    issues = validate([ee, sp], cfg, AS_OF)
    clean, held, extra = split_clean([ee, sp], issues)
    assert clean == [] and len(held) == 2
    assert extra[0].rule == "SUBSCRIBER_QUARANTINED"
