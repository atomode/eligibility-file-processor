"""Turn landed HRIS records into eligibility rows, then validate them with the file processor's rules.

The HRIS speaks in employees, dependents and benefit elections. The eligibility
core speaks in one row per member per plan (the grain of an 834 HD loop). This
module maps one onto the other, adds the rules that only make sense for an HRIS
feed, and reuses every row and file rule from `eligibility.validate`, so both
intake paths enforce the same standard before anything reaches `core.*`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from eligibility.config import Config
from eligibility.models import Enrollment, Issue, Severity
from eligibility.validate import FILE_RULES, ROW_RULES, _issue, split_clean, ssn_valid

from .config import HrisConfig
from .mock_hris import month_end


@dataclass
class Deduction:
    member_id: str
    plan_code: str
    enrollment_ref: str
    pay_frequency: str
    per_period: float
    monthly: float


@dataclass
class Transformed:
    clean: list[Enrollment]
    quarantined: list[Enrollment]
    issues: list[Issue]
    deductions: list[Deduction]
    employees: list[dict]
    voided: int


def _date(rec: dict, key: str, e: Enrollment, fld: str, issues: list[Issue]) -> date | None:
    v = rec.get(key)
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        e.bad_fields.add(fld)
        issues.append(_issue(e, "DATE_UNPARSEABLE", Severity.ERROR, fld, f"{key} is not a date", v))
        return None


def _member(row_num: int, person: dict, rel: str, sub: dict, b: dict, plan_code: str, tier: str,
            end: date | None, issues: list[Issue], as_of: date) -> Enrollment:
    e = Enrollment(row_num=row_num, member_id=person["id"], subscriber_id=sub["id"],
                   relationship=rel, first_name=person.get("first_name"),
                   last_name=person.get("last_name"), ssn=person.get("ssn_sha256"),
                   gender=person.get("gender"), plan_code=plan_code, tier=tier,
                   termination_date=end, zip_code=sub.get("home_zip"),
                   raw={"record_id": b["id"], "ssn_last4": person.get("ssn_last4") or "",
                        "ssn_check": person.get("ssn_check") or ""})
    e.dob = _date(person, "birth_date", e, "dob", issues)
    e.effective_date = _date(b, "effective_date", e, "effective_date", issues)
    if rel != "EE" and e.dob and e.effective_date and e.effective_date < e.dob <= as_of:
        # A newborn added mid-year is covered from birth, not from the election's start.
        issues.append(_issue(e, "DEPENDENT_COVERED_FROM_BIRTH", Severity.FIX, "effective_date",
                             f"dependent born {e.dob}; coverage starts then, not "
                             f"{e.effective_date}", b["effective_date"]))
        e.effective_date = e.dob
    if person.get("ssn_check"):  # format was checked at landing, before the SSN was hashed
        issues.append(_issue(e, person["ssn_check"], Severity.ERROR, "ssn",
                             "SSN failed format check at landing",
                             f"***-**-{person.get('ssn_last4')}"))
    return e


def transform(employees: dict[str, dict], dependents: dict[str, dict],
              elections: dict[str, dict], cfg: Config, hcfg: HrisConfig,
              as_of: date) -> Transformed:
    rows: list[Enrollment] = []
    issues: list[Issue] = []
    deductions: list[Deduction] = []
    voided = 0
    n = 0
    for b in sorted(elections.values(), key=lambda b: b["id"]):
        if b.get("status") == "void":
            voided += 1
            continue
        sub = employees.get(b["employee_id"])
        if sub is None:
            stub = Enrollment(row_num=n + 1, member_id=b["employee_id"], raw={"record_id": b["id"]})
            n += 1
            rows.append(stub)
            issues.append(_issue(stub, "EMPLOYEE_NOT_FOUND", Severity.ERROR, "employee_id",
                                 "election references an employee the API did not return"))
            continue
        plan_code = hcfg.plan_map.get(b["benefit_plan_id"], b["benefit_plan_id"])
        tier = hcfg.tier_map.get(b["coverage_level"], b["coverage_level"])
        end = date.fromisoformat(b["end_date"]) if b.get("end_date") else None

        term_issue = None
        if sub.get("employment_status") == "terminated" and sub.get("termination_date") and end is None:
            end = month_end(date.fromisoformat(sub["termination_date"]))
            term_issue = ("TERM_NOT_PROPAGATED",
                          (f"employee terminated {sub['termination_date']} but election {b['id']} "
                          f"is still open; coverage ended {end} per end-of-month policy. "
                          f"Close it in the HRIS and confirm payroll stopped the deduction"))

        n += 1
        ee = _member(n, sub, "EE", sub, b, plan_code, tier, end, issues, as_of)
        rows.append(ee)
        if term_issue:
            issues.append(_issue(ee, term_issue[0], Severity.WARNING, "termination_date",
                                 term_issue[1], sub["termination_date"]))
        for dep_id in b.get("covered_dependent_ids", []):
            n += 1
            dep = dependents.get(dep_id)
            if dep is None:
                stub = Enrollment(row_num=n, member_id=dep_id, subscriber_id=sub["id"],
                                  plan_code=plan_code, raw={"record_id": b["id"]})
                rows.append(stub)
                issues.append(_issue(stub, "DEPENDENT_NOT_FOUND", Severity.ERROR, "member_id",
                                     f"election {b['id']} covers a dependent the API did not return"))
                continue
            rel = hcfg.relationship_map.get(dep.get("relationship"), dep.get("relationship"))
            rows.append(_member(n, dep, rel, sub, b, plan_code, tier, end, issues, as_of))

        periods = hcfg.pay_periods.get(b.get("pay_frequency") or sub.get("pay_frequency"), 26)
        per = float(b.get("employee_deduction_per_period") or 0)
        deductions.append(Deduction(sub["id"], plan_code, b["id"],
                                    b.get("pay_frequency") or sub.get("pay_frequency"), per,
                                    round(per * periods / 12, 2)))

    row_rules = [r for r in ROW_RULES if r is not ssn_valid]  # SSNs arrive hashed; checked at landing
    for e in rows:
        if e.relationship is None and e.first_name is None:
            continue  # stub rows already carry their error
        for rule in row_rules:
            issues.extend(rule(e, cfg, as_of))
    real = [e for e in rows if e.first_name is not None or e.relationship is not None]
    for rule in FILE_RULES:
        issues.extend(rule(real, cfg, as_of))
    clean, quarantined, extra = split_clean(rows, issues)
    issues += extra
    held = {e.key for e in quarantined}
    deductions = [d for d in deductions if (d.member_id, d.plan_code) not in held]
    return Transformed(clean, quarantined, issues, deductions,
                       sorted(employees.values(), key=lambda e: e["id"]), voided)
