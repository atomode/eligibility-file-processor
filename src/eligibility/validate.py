"""Business rules for eligibility rows.

Rules are plain functions registered in RULES so each one can be unit tested,
documented in the README table, and switched off per employer if needed.
ERROR quarantines the row. WARNING loads it but puts it in front of a person.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date

from .config import Config
from .models import RELATIONSHIPS, TIERS, Enrollment, Issue, Severity

RowRule = Callable[[Enrollment, Config, date], Iterable[Issue]]
FileRule = Callable[[list[Enrollment], Config, date], Iterable[Issue]]

REQUIRED = ("member_id", "first_name", "last_name", "ssn", "dob", "relationship",
            "plan_code", "tier", "effective_date")


def _age(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def _issue(e: Enrollment, rule: str, sev: Severity, fld: str | None, msg: str, raw=None) -> Issue:
    return Issue(e.row_num, e.member_id, rule, sev, fld, msg, None if raw is None else str(raw))


# ---------- row rules ----------

def required_fields(e, cfg, as_of):
    for f in REQUIRED:
        if getattr(e, f) in (None, ""):
            if f in e.bad_fields:
                continue  # already reported by the reader as DATE_UNPARSEABLE
            yield _issue(e, "REQUIRED_MISSING", Severity.ERROR, f, f"{f} is blank")


def ssn_valid(e, cfg, as_of):
    s = e.ssn
    if not s:
        return
    if not re.fullmatch(r"\d{9}", s):
        yield _issue(e, "SSN_FORMAT", Severity.ERROR, "ssn", "SSN must be 9 digits", s)
    elif s[:3] in ("000", "666") or s[3:5] == "00" or s[5:] == "0000":
        yield _issue(e, "SSN_INVALID", Severity.ERROR, "ssn", "SSN uses a never-issued pattern", s)


def dob_plausible(e, cfg, as_of):
    if not e.dob:
        return
    if e.dob > as_of:
        yield _issue(e, "DOB_FUTURE", Severity.ERROR, "dob", "birth date is in the future", e.dob)
    elif _age(e.dob, as_of) > cfg.max_age:
        yield _issue(e, "DOB_IMPLAUSIBLE", Severity.ERROR, "dob",
                     f"member would be over {cfg.max_age}", e.dob)
    elif e.relationship == "CH" and _age(e.dob, as_of) >= cfg.dependent_age_limit:
        yield _issue(e, "DEPENDENT_OVERAGE", Severity.WARNING, "dob",
                     f"child dependent is {_age(e.dob, as_of)}; check disability "
                     f"extension or terminate at {cfg.dependent_age_limit}", e.dob)
    elif e.relationship == "EE" and _age(e.dob, as_of) < 14:
        yield _issue(e, "DOB_IMPLAUSIBLE", Severity.ERROR, "dob",
                     "employee is younger than 14; DOB likely keyed wrong", e.dob)


def coded_values(e, cfg, as_of):
    if e.plan_code and e.plan_code not in cfg.plans:
        yield _issue(e, "PLAN_UNKNOWN", Severity.ERROR, "plan_code",
                     "plan code not in plan catalog", e.plan_code)
    if e.tier and e.tier not in TIERS:
        yield _issue(e, "TIER_UNKNOWN", Severity.ERROR, "tier", "coverage tier not recognized", e.tier)
    if e.relationship and e.relationship not in RELATIONSHIPS:
        yield _issue(e, "RELATIONSHIP_UNKNOWN", Severity.ERROR, "relationship",
                     "relationship code not recognized", e.relationship)
    if e.gender and e.gender not in ("M", "F", "U"):
        yield _issue(e, "GENDER_UNKNOWN", Severity.WARNING, "gender",
                     "gender not recognized; sent as U", e.gender)
    if e.zip_code and not re.fullmatch(r"\d{5}", e.zip_code):
        yield _issue(e, "ZIP_INVALID", Severity.WARNING, "zip_code", "ZIP is not 5 digits", e.zip_code)


def dates_consistent(e, cfg, as_of):
    if e.effective_date and e.termination_date and e.termination_date < e.effective_date:
        yield _issue(e, "TERM_BEFORE_EFFECTIVE", Severity.ERROR, "termination_date",
                     f"terminates {e.termination_date} before it starts {e.effective_date}")
    if e.effective_date and e.dob and e.effective_date < e.dob:
        yield _issue(e, "EFFECTIVE_BEFORE_BIRTH", Severity.ERROR, "effective_date",
                     "coverage starts before the member was born")


ROW_RULES: list[RowRule] = [required_fields, ssn_valid, dob_plausible, coded_values, dates_consistent]


# ---------- file rules (need the whole file to evaluate) ----------

def duplicates(rows, cfg, as_of):
    seen = Counter((e.member_id, e.plan_code) for e in rows if e.member_id)
    for e in rows:
        if e.member_id and seen[(e.member_id, e.plan_code)] > 1:
            yield _issue(e, "DUPLICATE_ROW", Severity.ERROR, "member_id",
                         f"{e.member_id} appears {seen[e.key]} times on {e.plan_code}")


def ssn_shared(rows, cfg, as_of):
    by_ssn: dict[str, set[str]] = defaultdict(set)
    for e in rows:
        if e.ssn and e.member_id:
            by_ssn[e.ssn].add(e.member_id)
    for e in rows:
        if e.ssn and len(by_ssn[e.ssn]) > 1:
            yield _issue(e, "SSN_SHARED", Severity.ERROR, "ssn",
                         f"same SSN used by members {sorted(by_ssn[e.ssn])}")


def orphans_and_tiers(rows, cfg, as_of):
    subscribers = {(e.member_id, e.plan_code) for e in rows if e.relationship == "EE"}
    deps: dict[tuple, set[str]] = defaultdict(set)
    for e in rows:
        if e.relationship in ("SP", "CH"):
            deps[(e.subscriber_id, e.plan_code)].add(e.relationship)
            if (e.subscriber_id, e.plan_code) not in subscribers:
                yield _issue(e, "ORPHAN_DEPENDENT", Severity.ERROR, "subscriber_id",
                             f"no employee {e.subscriber_id} enrolled in {e.plan_code}")
    expected = {frozenset(): "EE", frozenset({"SP"}): "ES",
                frozenset({"CH"}): "EC", frozenset({"SP", "CH"}): "FAM"}
    for e in rows:
        if e.relationship == "EE" and e.tier in TIERS:
            want = expected[frozenset(deps.get((e.member_id, e.plan_code), set()))]
            if want != e.tier:
                yield _issue(e, "TIER_DEPENDENT_MISMATCH", Severity.WARNING, "tier",
                             f"tier {e.tier} but enrolled dependents imply {want}", e.tier)


FILE_RULES: list[FileRule] = [duplicates, ssn_shared, orphans_and_tiers]


def validate(rows: list[Enrollment], cfg: Config, as_of: date) -> list[Issue]:
    issues: list[Issue] = []
    for e in rows:
        for rule in ROW_RULES:
            issues.extend(rule(e, cfg, as_of))
    for rule in FILE_RULES:
        issues.extend(rule(rows, cfg, as_of))
    return issues


def split_clean(
    rows: list[Enrollment], issues: list[Issue]
) -> tuple[list[Enrollment], list[Enrollment], list[Issue]]:
    """Return (clean, quarantined, extra_issues).

    A row with any ERROR is quarantined. Dependents of a quarantined employee
    are held too, otherwise the carrier receives a spouse with no subscriber.
    """
    bad = {i.row_num for i in issues if i.severity == Severity.ERROR}
    held_subs = {(e.member_id, e.plan_code) for e in rows
                 if e.row_num in bad and e.relationship == "EE"}
    extra: list[Issue] = []
    for e in rows:
        if (e.row_num not in bad and e.relationship in ("SP", "CH")
                and (e.subscriber_id, e.plan_code) in held_subs):
            bad.add(e.row_num)
            extra.append(_issue(e, "SUBSCRIBER_QUARANTINED", Severity.ERROR, "subscriber_id",
                                f"held because employee {e.subscriber_id} has errors"))
    return [e for e in rows if e.row_num not in bad], [e for e in rows if e.row_num in bad], extra
