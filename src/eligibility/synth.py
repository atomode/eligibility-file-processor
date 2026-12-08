"""Generate a realistic, messy, 100% synthetic census and carrier roster.

Defects are planted on purpose and recorded in ground_truth.json so the test
suite can prove the pipeline catches every one of them (recall) without
flagging clean families (precision). SSNs use the 9xx area, which the SSA has
never issued, so no generated SSN can belong to a real person.
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

FIRST_M = ["James", "Robert", "Michael", "David", "Luis", "Kwame", "Wei", "Arjun", "Mateo", "Ethan",
           "Noah", "Omar", "Daniel", "Hiro", "Samuel", "Andre", "Liam", "Marcus", "Tomas", "Ivan"]
FIRST_F = ["Mary", "Patricia", "Jennifer", "Aisha", "Sofia", "Mei", "Priya", "Fatima", "Grace",
           "Olivia", "Emma", "Chloe", "Ana", "Yuki", "Nia", "Elena", "Rosa", "Hannah", "Zara", "Leah"]
LAST = ["Smith", "Johnson", "Garcia", "Nguyen", "O'Brien", "Patel", "Kim", "Okafor", "Martinez",
        "Brown", "Lee", "Hernandez", "Davis", "McDonald", "Chen", "Wilson", "Lopez", "Singh",
        "Anderson", "Thomas", "Moore", "Jackson", "Martin", "Clark", "Lewis", "Walker-Hall",
        "Young", "Allen", "Wright", "Scott", "Torres", "Hill", "Adams", "Baker", "Rivera"]
ZIPS = ["07030", "02139", "06511", "08540", "10001", "30301", "60601", "73301", "94105", "98101",
        "80202", "33101", "85001", "19103", "55401"]  # first four lose their leading zero in Excel
HEADERS = ["Member ID", "Subscriber ID", "Rel", "First Name", "Last Name", "SSN", "Birth Date",
           "Sex", "Plan", "Tier", "Coverage Start", "Coverage End", "Zip"]


@dataclass
class Line:
    member_id: str
    subscriber_id: str
    rel: str
    first: str
    last: str
    ssn: str
    dob: date
    gender: str
    plan: str
    tier: str
    eff: date
    term: date | None
    zip: str
    overrides: dict = field(default_factory=dict)  # raw cell values that replace rendered ones


def _ssn(rng: random.Random, used: set[str]) -> str:
    while True:
        s = f"9{rng.randint(0, 99):02d}{rng.randint(1, 99):02d}{rng.randint(1, 9999):04d}"
        if s not in used:
            used.add(s)
            return s


def _dob(rng, as_of, lo, hi) -> date:
    return as_of - timedelta(days=rng.randint(lo * 365 + 10, hi * 365 - 10))


def _build_population(rng: random.Random, n: int, as_of: date) -> list[Line]:
    used: set[str] = set()
    plan_year = date(as_of.year, 1, 1)
    lines: list[Line] = []
    for k in range(n):
        eid = f"E{10001 + k}"
        g = rng.choice("MF")
        last = rng.choice(LAST)
        first = rng.choice(FIRST_M if g == "M" else FIRST_F)
        zp = rng.choice(ZIPS)
        if rng.random() < 0.8:
            eff = plan_year
        else:  # mid-year hire: first of a month after hire
            eff = date(as_of.year, rng.randint(2, max(2, as_of.month)), 1)
        term = None
        if rng.random() < 0.06:  # terminated employee
            term = date(as_of.year, rng.randint(eff.month, max(eff.month, as_of.month - 1)), 28)
        people = [("EE", eid, first, last, g, _dob(rng, as_of, 22, 64))]
        if rng.random() < 0.5:
            sg = "F" if g == "M" else "M"
            people.append(("SP", f"{eid}-01", rng.choice(FIRST_F if sg == "F" else FIRST_M),
                           last, sg, _dob(rng, as_of, 22, 64)))
        for c in range(rng.choice([0, 0, 0, 1, 2, 3])):
            cg = rng.choice("MF")
            people.append(("CH", f"{eid}-{c + 2:02d}", rng.choice(FIRST_M if cg == "M" else FIRST_F),
                           last, cg, _dob(rng, as_of, 1, 25)))
        ssns = {p[1]: _ssn(rng, used) for p in people}
        plans = []
        if rng.random() < 0.9:
            plans.append(rng.choice(["MED-PPO", "MED-PPO", "MED-HDHP"]))
        if rng.random() < 0.8:
            plans.append("DEN-BASIC")
        if rng.random() < 0.6:
            plans.append("VIS-STD")
        for plan in plans:
            covered = [p for p in people if p[0] == "EE" or rng.random() < 0.9]
            rels = {p[0] for p in covered}
            tier = ("FAM" if {"SP", "CH"} <= rels else "ES" if "SP" in rels
                    else "EC" if "CH" in rels else "EE")
            for rel, mid, fn, ln, gg, dob in covered:
                lines.append(Line(mid, eid, rel, fn, ln, ssns[mid], dob, gg, plan, tier, eff, term, zp))
    return lines


# ---------- messy-but-valid rendering (should produce AUTO_FIX, never an error) ----------

def _render(rng: random.Random, ln: Line) -> list[str]:
    def date_s(d: date | None) -> str:
        if d is None:
            return ""
        return d.strftime(rng.choice(["%m/%d/%Y", "%m/%d/%Y", "%Y-%m-%d", "%-m/%-d/%Y"]))

    def name_s(s: str) -> str:
        r = rng.random()
        return s.upper() if r < 0.15 else (f" {s} " if r < 0.25 else s)

    ssn = rng.choice([f"{ln.ssn[:3]}-{ln.ssn[3:5]}-{ln.ssn[5:]}", ln.ssn, ln.ssn])
    sex = rng.choice({"M": ["M", "Male", "m"], "F": ["F", "Female", "f"]}[ln.gender])
    tier = rng.choice({"EE": ["EE", "Employee Only"], "ES": ["ES", "Employee + Spouse"],
                       "EC": ["EC", "Employee + Children"], "FAM": ["FAM", "Family"]}[ln.tier])
    rel = rng.choice({"EE": ["EE", "Employee", "Self"], "SP": ["SP", "Spouse"],
                      "CH": ["CH", "Child"]}[ln.rel])
    plan = rng.choice([ln.plan, ln.plan.lower().replace("-", " "), ln.plan.replace("-", "_")])
    zp = ln.zip.lstrip("0") if rng.random() < 0.7 else ln.zip
    row = [ln.member_id, ln.subscriber_id, rel, name_s(ln.first), name_s(ln.last), ssn,
           date_s(ln.dob), sex, plan, tier, date_s(ln.eff), date_s(ln.term), zp]
    for col, val in ln.overrides.items():
        row[HEADERS.index(col)] = val
    return row


# ---------- defect planting ----------

def _plant_census(rng: random.Random, lines: list[Line], as_of: date) -> list[dict]:
    truth: list[dict] = []
    touched: set[str] = set()

    def pick(pred) -> Line:
        cands = [ln for ln in lines if ln.subscriber_id not in touched and pred(ln)]
        ln = rng.choice(cands)
        touched.add(ln.subscriber_id)
        return ln

    def log(ln: Line, rule: str, sev: str, note: str):
        truth.append({"member_id": ln.member_id, "plan_code": ln.plan, "rule": rule,
                      "severity": sev, "note": note, "family": ln.subscriber_id})

    solo = lambda ln: ln.rel == "EE" and ln.tier == "EE"
    for _ in range(2):
        ln = pick(solo); ln.overrides["Last Name"] = ""
        log(ln, "REQUIRED_MISSING", "ERROR", "blank last name")
        ln = pick(solo); ln.overrides["SSN"] = ln.ssn[:7]
        log(ln, "SSN_FORMAT", "ERROR", "SSN truncated to 7 digits")
        ln = pick(solo); ln.overrides["SSN"] = "000" + ln.ssn[3:]
        log(ln, "SSN_INVALID", "ERROR", "SSN area 000")
        ln = pick(solo); ln.overrides["Birth Date"] = f"{as_of.month}/{as_of.day}/{as_of.year + 1}"
        log(ln, "DOB_FUTURE", "ERROR", "birth year keyed as next year")
        ln = pick(solo); ln.overrides["Birth Date"] = rng.choice(["13/45/1980", "TBD", "1985-02-30"])
        log(ln, "DATE_UNPARSEABLE", "ERROR", "garbage birth date")
        ln = pick(solo); ln.overrides["Plan"] = rng.choice(["MED-GOLD", "Dental Plus"])
        log(ln, "PLAN_UNKNOWN", "ERROR", "plan not in catalog")
        ln = pick(solo); ln.overrides["Tier"] = rng.choice(["EE+2", "Emp & Kids"])
        log(ln, "TIER_UNKNOWN", "ERROR", "tier not recognized")
        ln = pick(lambda x: solo(x) and x.term is None)
        ln.overrides["Coverage End"] = (ln.eff - timedelta(days=15)).strftime("%m/%d/%Y")
        log(ln, "TERM_BEFORE_EFFECTIVE", "ERROR", "term date before effective date")
        ln = pick(solo); lines.append(replace(ln, overrides=dict(ln.overrides)))
        log(ln, "DUPLICATE_ROW", "ERROR", "row pasted twice")
        ln = pick(lambda x: x.rel == "SP")
        sub = next(x for x in lines if x.member_id == ln.subscriber_id)
        ln.overrides["SSN"] = sub.ssn
        log(ln, "SSN_SHARED", "ERROR", "spouse keyed with employee's SSN")
        ln = pick(lambda x: x.rel == "CH" and x.tier == "EC")
        ln.dob = as_of - timedelta(days=365 * 27 + 40)
        log(ln, "DEPENDENT_OVERAGE", "WARNING", "child is 27")
        ln = pick(lambda x: x.rel == "EE" and x.tier == "ES")
        ln.overrides["Tier"] = "EE"
        log(ln, "TIER_DEPENDENT_MISMATCH", "WARNING", "employee-only tier but spouse enrolled")

    # orphan: a dependent whose employee is not on that plan
    ln = pick(lambda x: x.rel == "EE" and x.tier == "EE" and x.plan == "DEN-BASIC")
    lines.append(Line(f"{ln.member_id}-09", ln.member_id, "CH", "Riley", ln.last,
                      _ssn(rng, {x.ssn for x in lines}), as_of - timedelta(days=3000), "F",
                      "VIS-STD", "EC", ln.eff, None, ln.zip))
    truth.append({"member_id": f"{ln.member_id}-09", "plan_code": "VIS-STD",
                  "rule": "ORPHAN_DEPENDENT", "severity": "ERROR",
                  "note": "child on vision, employee not on vision", "family": ln.member_id})
    return truth


def _carrier_rows(rng: random.Random, lines: list[Line], census_truth: list[dict],
                  as_of: date) -> tuple[list[dict], list[dict]]:
    from .config import load_config
    cfg = load_config()
    touched = {t["family"] for t in census_truth}
    active = [ln for ln in lines if (ln.term is None or ln.term >= as_of)]
    termed = [ln for ln in lines if ln.term is not None and ln.term < as_of and ln.rel == "EE"
              and ln.subscriber_id not in touched]
    clean_ee = [ln for ln in active if ln.rel == "EE" and ln.subscriber_id not in touched]
    rng.shuffle(clean_ee)
    truth: list[dict] = []
    seen: set[tuple[str, str]] = set()
    rows: list[dict] = []

    def t(ln, kind, note):
        truth.append({"member_id": ln.member_id, "plan_code": ln.plan, "kind": kind, "note": note,
                      "family": ln.subscriber_id})
        touched.add(ln.subscriber_id)

    take = iter(clean_ee)
    drop: set[tuple[str, str]] = set()
    for _ in range(4):
        ln = next(take); drop.add((ln.member_id, ln.plan)); t(ln, "MISSING_AT_CARRIER", "add never sent")
    tier_x, rate_x, dob_x, name_x, eff_x = (next(take) for _ in range(5))
    t(tier_x, "TIER_MISMATCH", "carrier still has old tier")
    t(rate_x, "RATE_MISMATCH", "carrier billing wrong rate")
    t(dob_x, "DOB_MISMATCH", "carrier DOB off by a day")
    t(name_x, "NAME_MISMATCH", "name change not sent")
    t(eff_x, "EFFECTIVE_DATE_MISMATCH", "carrier effective a month late")

    def row(ln: Line, **kw) -> dict:
        tier = kw.get("tier", ln.tier)
        prem = (cfg.rate(ln.plan, tier) or 0.0) if ln.rel == "EE" else 0.0
        return {
            "MEMBER_ID": ln.member_id, "SUB_ID": ln.subscriber_id,
            "REL_CD": {"EE": "18", "SP": "01", "CH": "19"}[ln.rel],
            "LNAME": kw.get("last", ln.last).upper(), "FNAME": ln.first.upper(),
            "DOB": kw.get("dob", ln.dob).strftime("%Y%m%d"), "GENDER": ln.gender,
            "PLAN_ID": cfg.plans[ln.plan].carrier_plan_id, "COV_LEVEL": tier,
            "EFF_DT": kw.get("eff", ln.eff).strftime("%Y%m%d"), "TERM_DT": "",
            "PREMIUM": f"{kw.get('premium', prem):.2f}",
        }

    for ln in active:
        key = (ln.member_id, ln.plan)
        if key in drop or key in seen:
            continue
        seen.add(key)
        kw = {}
        if ln is tier_x:
            kw["tier"] = {"EE": "ES", "ES": "FAM", "EC": "FAM", "FAM": "ES"}[ln.tier]
        if ln is rate_x:
            kw["premium"] = round((cfg.rate(ln.plan, ln.tier) or 0) * 1.08, 2)
        if ln is dob_x:
            kw["dob"] = ln.dob + timedelta(days=1)
        if ln is name_x:
            kw["last"] = "Okonkwo" if ln.last != "Okonkwo" else "Reyes"
        if ln is eff_x:
            kw["eff"] = date(ln.eff.year, min(ln.eff.month + 1, 12), 1)
        rows.append(row(ln, **kw))

    # termed employees the carrier is still billing
    for ln in rng.sample(termed, min(3, len(termed))):
        rows.append(row(ln))
        t(ln, "NOT_ELIGIBLE_BILLED", "term never sent to carrier")
    # a ghost member the census has never heard of
    ghost = Line("E88001", "E88001", "EE", "Pat", "Doe", "900000000", date(1980, 5, 5), "U",
                 "MED-PPO", "FAM", date(as_of.year, 1, 1), None, "10001")
    rows.append(row(ghost))
    t(ghost, "NOT_ELIGIBLE_BILLED", "member not on census at all")
    for c in census_truth:  # a census tier error also shows up as a carrier tier mismatch
        if c["rule"] == "TIER_DEPENDENT_MISMATCH":
            truth.append({"member_id": c["member_id"], "plan_code": c["plan_code"],
                          "kind": "TIER_MISMATCH", "note": "knock-on of census tier error",
                          "family": c["family"]})
    rng.shuffle(rows)
    return rows, truth


def generate(out: Path, employees: int = 250, seed: int = 7,
             as_of: date = date(2026, 12, 1)) -> dict:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    lines = _build_population(rng, employees, as_of)
    census_truth = _plant_census(rng, lines, as_of)
    carrier, carrier_truth = _carrier_rows(rng, lines, census_truth, as_of)

    rng.shuffle(lines)
    with open(out / "census.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        for ln in lines:
            w.writerow(_render(rng, ln))
        f.write(",,,,,,,,,,,,\n,,,,,,,,,,,,\n")  # Excel's trailing blank rows
    with open(out / "carrier_roster.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(carrier[0].keys()))
        w.writeheader()
        w.writerows(carrier)
    truth = {"seed": seed, "as_of": as_of.isoformat(), "employees": employees,
             "census_rows": len(lines), "carrier_rows": len(carrier),
             "census_defects": census_truth, "carrier_defects": carrier_truth}
    (out / "ground_truth.json").write_text(json.dumps(truth, indent=2))
    return truth
