"""A mock HRIS REST API backed by a synthetic, seeded, mutable employee store.

The API is shaped like the people and benefits endpoints most HRIS vendors
expose: bearer-token auth, `updated_since` filtering, keyset cursor pagination
sorted by (updated_at, id), and the occasional 429 or 503. Nothing here talks
to a real system, and every SSN uses the never-issued 9xx area.

`HRISStore.simulate_day()` advances a simulated clock and applies a day of HR
activity (hires, terminations, births, moves, transfers, voided elections) so
incremental syncs have something real to pick up. Defects are planted on
purpose and recorded in `ground_truth` so tests can score the sync.
"""

from __future__ import annotations

import base64
import json
import random
import threading
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, urlparse

from eligibility.config import load_config
from eligibility.synth import FIRST_F, FIRST_M, LAST, ZIPS, _dob, _ssn

from .config import load_hris_config

PLAN_IDS = {"MED-PPO": "hris-med-ppo500", "MED-HDHP": "hris-med-hsa3000",
            "DEN-BASIC": "hris-den-dppo", "VIS-STD": "hris-vis-std"}
LEVEL = {"EE": "Employee Only", "ES": "Employee + Spouse", "EC": "Employee + Child(ren)",
         "FAM": "Family"}
DEPTS = ["Client Services", "Finance", "Sales", "Engineering", "Operations", "Compliance",
         "Member Support", "Implementation"]
STATE_FOR_ZIP = dict(zip(ZIPS, ["NJ", "MA", "CT", "NJ", "NY", "GA", "IL", "TX", "CA", "WA", "CO",
                                "FL", "AZ", "PA", "MN"], strict=True))
RESOURCES = ("employees", "dependents", "benefit-enrollments")


def iso_ts(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def month_end(d: date) -> date:
    return d.replace(day=monthrange(d.year, d.month)[1])


def first_of_next_month(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


@dataclass
class HRISStore:
    """In-memory system of record. Records are plain dicts, as the API returns them."""

    n_employees: int = 500
    seed: int = 11
    start: date = date(2026, 11, 1)
    employees: dict[str, dict] = field(default_factory=dict)
    dependents: dict[str, dict] = field(default_factory=dict)
    enrollments: dict[str, dict] = field(default_factory=dict)
    ground_truth: dict = field(default_factory=lambda: {"issues": [], "deduction_variances": []})
    events: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.lock = threading.RLock()
        self.today = self.start
        # The initial population is written as if it accumulated over the past few months,
        # one record every ~40 minutes; after that the clock runs in real seconds.
        self.clock = datetime.combine(self.start - timedelta(days=120), time(6, 0), UTC)
        self._step = timedelta(minutes=40)
        self._ssns: set[str] = set()
        self._frozen: set[str] = set()  # families with planted defects: simulation leaves them be
        self._ben_seq = 0
        self.cfg = load_config()
        self.hcfg = load_hris_config()
        self._build()
        self._plant()
        self._step = timedelta(seconds=1)
        self.clock = max(self.clock, datetime.combine(self.start, time(6, 0), UTC))

    # ---------- helpers ----------

    def _tick(self) -> str:
        self.clock += self._step
        return iso_ts(self.clock)

    def touch(self, rec: dict) -> None:
        rec["updated_at"] = self._tick()

    def deduction(self, plan_code: str, tier: str, pay_frequency: str) -> float:
        plan = self.cfg.plans[plan_code]
        share = self.hcfg.share(plan.line, tier)
        periods = self.hcfg.pay_periods[pay_frequency]
        return round(plan.rates[tier] * (1 - share) * 12 / periods, 2)

    def family(self, eid: str) -> list[dict]:
        return [d for d in self.dependents.values() if d["employee_id"] == eid]

    def elections(self, eid: str, active_only: bool = True) -> list[dict]:
        return [b for b in self.enrollments.values() if b["employee_id"] == eid
                and (not active_only or b["status"] == "active")]

    def _new_employee(self, eid: str, hire: date) -> dict:
        g = self.rng.choice("MF")
        zp = self.rng.choice(ZIPS)
        e = {"id": eid, "first_name": self.rng.choice(FIRST_M if g == "M" else FIRST_F),
             "last_name": self.rng.choice(LAST), "ssn": _ssn(self.rng, self._ssns),
             "birth_date": _dob(self.rng, self.today, 22, 64).isoformat(), "gender": g,
             "hire_date": hire.isoformat(), "termination_date": None,
             "employment_status": "active", "department": self.rng.choice(DEPTS),
             "work_state": STATE_FOR_ZIP[zp], "home_zip": zp,
             "pay_frequency": self.rng.choice(["biweekly", "biweekly", "semimonthly"])}
        self.touch(e)
        self.employees[eid] = e
        return e

    def _new_dependent(self, e: dict, rel: str, n: int, lo: int, hi: int) -> dict:
        g = self.rng.choice("MF")
        d = {"id": f"{e['id']}-{n:02d}", "employee_id": e["id"], "relationship": rel,
             "first_name": self.rng.choice(FIRST_M if g == "M" else FIRST_F),
             "last_name": e["last_name"], "ssn": _ssn(self.rng, self._ssns),
             "birth_date": _dob(self.rng, self.today, lo, hi).isoformat()
             if hi > 0 else self.today.isoformat(), "gender": g}
        self.touch(d)
        self.dependents[d["id"]] = d
        return d

    def _elect(self, e: dict, plan_code: str, deps: list[dict], eff: date) -> dict:
        rels = {"SP" if d["relationship"] in ("Spouse", "Domestic Partner") else "CH"
                for d in deps}
        tier = ("FAM" if {"SP", "CH"} <= rels else "ES" if "SP" in rels
                else "EC" if "CH" in rels else "EE")
        self._ben_seq += 1
        b = {"id": f"BEN-{self._ben_seq:06d}", "employee_id": e["id"],
             "benefit_plan_id": PLAN_IDS[plan_code], "coverage_level": LEVEL[tier],
             "covered_dependent_ids": [d["id"] for d in deps],
             "effective_date": eff.isoformat(), "end_date": None, "status": "active",
             "employee_deduction_per_period": self.deduction(plan_code, tier, e["pay_frequency"]),
             "pay_frequency": e["pay_frequency"]}
        self.touch(b)
        self.enrollments[b["id"]] = b
        return b

    def _enroll_family(self, e: dict, eff: date) -> None:
        deps = self.family(e["id"])
        plans = []
        if self.rng.random() < 0.9:
            plans.append(self.rng.choice(["MED-PPO", "MED-PPO", "MED-HDHP"]))
        if self.rng.random() < 0.8:
            plans.append("DEN-BASIC")
        if self.rng.random() < 0.6:
            plans.append("VIS-STD")
        for p in plans:
            self._elect(e, p, [d for d in deps if self.rng.random() < 0.9], eff)

    # ---------- initial population ----------

    def _build(self) -> None:
        plan_year = date(self.today.year, 1, 1)
        for k in range(self.n_employees):
            r = self.rng.random()
            hire = (plan_year - timedelta(days=self.rng.randint(30, 3650)) if r < 0.8
                    else plan_year + timedelta(days=self.rng.randint(0, (self.today - plan_year).days - 1)))
            e = self._new_employee(f"E{10001 + k}", hire)
            n = 1
            if self.rng.random() < 0.5:
                self._new_dependent(e, self.rng.choice(["Spouse"] * 9 + ["Domestic Partner"]),
                                    n, 22, 64)
                n += 1
            for _ in range(self.rng.choice([0, 0, 0, 1, 2, 3])):
                self._new_dependent(e, self.rng.choice(["Child"] * 9 + ["Stepchild"]), n, 1, 25)
                n += 1
            eff = max(plan_year, first_of_next_month(hire) if hire.day > 1 else hire)
            self._enroll_family(e, eff)
            if self.rng.random() < 0.05 and eff < self.today.replace(day=1):
                term = date(self.today.year, self.rng.randint(eff.month, self.today.month - 1), 15)
                self._terminate(e, max(term, eff), propagate=True)

    def _terminate(self, e: dict, term: date, propagate: bool) -> None:
        e.update(termination_date=term.isoformat(), employment_status="terminated")
        self.touch(e)
        if propagate:
            for b in self.elections(e["id"]):
                b.update(end_date=month_end(term).isoformat(), status="terminated")
                self.touch(b)

    # ---------- planted defects ----------

    def _pick_family(self, pred) -> dict:
        cands = sorted((e for e in self.employees.values()
                        if e["id"] not in self._frozen and e["employment_status"] == "active"
                        and pred(e)), key=lambda e: e["id"])
        e = self.rng.choice(cands)
        self._frozen.add(e["id"])
        return e

    def _truth(self, member_id: str, rule: str, severity: str, note: str, family: str) -> None:
        self.ground_truth["issues"].append({"member_id": member_id, "rule": rule,
                                            "severity": severity, "note": note,
                                            "family": family, "as_of": self.today.isoformat()})

    def _covered(self, rel: str):
        def pred(e):
            return any(d["relationship"] == rel and d["id"] in b["covered_dependent_ids"]
                       for b in self.elections(e["id"]) for d in self.family(e["id"]))
        return pred

    def _plant(self) -> None:
        has_ben = lambda e: bool(self.elections(e["id"]))
        for _ in range(2):  # HR never collected the dependent's SSN
            e = self._pick_family(self._covered("Child"))
            d = next(d for d in self.family(e["id"]) if d["relationship"] == "Child"
                     and any(d["id"] in b["covered_dependent_ids"] for b in self.elections(e["id"])))
            d["ssn"] = None
            self.touch(d)
            self._truth(d["id"], "REQUIRED_MISSING", "ERROR", "dependent SSN never collected",
                        e["id"])
        e = self._pick_family(self._covered("Spouse"))  # spouse keyed with employee's SSN
        sp = next(d for d in self.family(e["id"]) if d["relationship"] == "Spouse")
        sp["ssn"] = e["ssn"]
        self.touch(sp)
        for mid in (e["id"], sp["id"]):
            self._truth(mid, "SSN_SHARED", "ERROR", "spouse keyed with employee SSN", e["id"])
        e = self._pick_family(has_ben)  # birth year typo
        e["birth_date"] = date(self.today.year + 1, 3, 4).isoformat()
        self.touch(e)
        self._truth(e["id"], "DOB_FUTURE", "ERROR", "birth year keyed as next year", e["id"])
        e = self._pick_family(self._covered("Child"))  # child aged out, still covered
        d = next(d for d in self.family(e["id"]) if d["relationship"] == "Child"
                 and any(d["id"] in b["covered_dependent_ids"] for b in self.elections(e["id"])))
        d["birth_date"] = (self.today - timedelta(days=365 * 27 + 40)).isoformat()
        self.touch(d)
        self._truth(d["id"], "DEPENDENT_OVERAGE", "WARNING", "child is 27", e["id"])
        e = self._pick_family(has_ben)  # end date keyed before start
        b = self.elections(e["id"])[0]
        b["end_date"] = (date.fromisoformat(b["effective_date"]) - timedelta(days=1)).isoformat()
        self.touch(b)
        self._truth(e["id"], "TERM_BEFORE_EFFECTIVE", "ERROR", "end date before start", e["id"])
        e = self._pick_family(lambda e: any(b["coverage_level"] == LEVEL["ES"]
                                            for b in self.elections(e["id"])))
        b = next(b for b in self.elections(e["id"]) if b["coverage_level"] == LEVEL["ES"])
        b["coverage_level"] = LEVEL["FAM"]  # level says family, only a spouse is covered
        self.touch(b)
        plan_code = self.hcfg.plan_map[b["benefit_plan_id"]]
        self._record_variance(b, self.deduction(plan_code, "FAM", b["pay_frequency"]),
                              "Family level keyed, payroll still deducts Employee + Spouse")
        self._truth(e["id"], "TIER_DEPENDENT_MISMATCH", "WARNING", "Family level, spouse only",
                    e["id"])
        e = self._pick_family(lambda e: any(b["benefit_plan_id"] == PLAN_IDS["MED-PPO"]
                                            and not b["covered_dependent_ids"]
                                            for b in self.elections(e["id"])))
        b = next(b for b in self.elections(e["id"]) if b["benefit_plan_id"] == PLAN_IDS["MED-PPO"])
        b["benefit_plan_id"] = "hris-med-gold"  # new plan set up in HRIS, never added to catalog
        self.touch(b)
        self._truth(e["id"], "PLAN_UNKNOWN", "ERROR", "plan not in crosswalk", e["id"])
        for _ in range(2):
            self.plant_unpropagated_term()
        for _ in range(2):  # open-enrollment rate change never reached payroll
            e = self._pick_family(lambda e: any(b["benefit_plan_id"] in
                                                (PLAN_IDS["MED-PPO"], PLAN_IDS["MED-HDHP"])
                                                for b in self.elections(e["id"])))
            b = next(b for b in self.elections(e["id"])
                     if b["benefit_plan_id"] in (PLAN_IDS["MED-PPO"], PLAN_IDS["MED-HDHP"]))
            self._misdeduct(b, round(b["employee_deduction_per_period"] * 0.93, 2),
                            "stale prior-year rate")
        for _ in range(2):  # coverage moved up a tier, payroll still deducts employee-only
            e = self._pick_family(lambda e: any(b["coverage_level"] == LEVEL["FAM"]
                                                and b["benefit_plan_id"] == PLAN_IDS["MED-PPO"]
                                                for b in self.elections(e["id"])))
            b = next(b for b in self.elections(e["id"]) if b["coverage_level"] == LEVEL["FAM"]
                     and b["benefit_plan_id"] == PLAN_IDS["MED-PPO"])
            self._misdeduct(b, self.deduction("MED-PPO", "EE", b["pay_frequency"]),
                            "tier changed, deduction not updated")

    def _misdeduct(self, b: dict, wrong: float, note: str) -> None:
        right = b["employee_deduction_per_period"]
        b["employee_deduction_per_period"] = wrong
        self.touch(b)
        self._record_variance(b, right, note)

    def _record_variance(self, b: dict, right: float, note: str) -> None:
        wrong = b["employee_deduction_per_period"]
        periods = self.hcfg.pay_periods[b["pay_frequency"]]
        self.ground_truth["deduction_variances"].append({
            "enrollment_id": b["id"], "member_id": b["employee_id"], "note": note,
            "monthly_variance": round((wrong - right) * periods / 12, 2)})

    def plant_unpropagated_term(self) -> str:
        """Employee terminated in HR, but nobody ended the benefit elections."""
        e = self._pick_family(lambda e: bool(self.elections(e["id"])))
        self._terminate(e, self.today - timedelta(days=self.rng.randint(1, 10)), propagate=False)
        self._truth(e["id"], "TERM_NOT_PROPAGATED", "WARNING", "terminated, elections open",
                    e["id"])
        return e["id"]

    # ---------- simulated HR activity ----------

    def _clean_active(self) -> list[dict]:
        return sorted((e for e in self.employees.values() if e["id"] not in self._frozen
                       and e["employment_status"] == "active"), key=lambda e: e["id"])

    def simulate_day(self) -> list[dict]:
        """Advance one day and apply a realistic handful of HR changes."""
        with self.lock:
            self.today += timedelta(days=1)
            self.clock = max(self.clock, datetime.combine(self.today, time(9, 0), UTC))
            rng, done = self.rng, []
            weekday = self.today.weekday() < 5
            for _ in range(rng.choice([0, 1, 1, 2]) if weekday else 0):
                eid = f"E{10001 + len(self.employees)}"
                e = self._new_employee(eid, self.today)
                if rng.random() < 0.4:
                    self._new_dependent(e, "Spouse", 1, 22, 60)
                self._enroll_family(e, first_of_next_month(self.today))
                done.append({"event": "hire", "employee_id": eid})
            if weekday and rng.random() < 0.5:
                e = rng.choice(self._clean_active())
                self._terminate(e, self.today, propagate=True)
                done.append({"event": "termination", "employee_id": e["id"]})
            if rng.random() < 0.25:
                e = rng.choice([e for e in self._clean_active() if self.elections(e["id"])])
                n = len(self.family(e["id"])) + 1
                baby = self._new_dependent(e, "Child", n, 0, 0)
                for b in self.elections(e["id"]):
                    plan_code = self.hcfg.plan_map[b["benefit_plan_id"]]
                    deps = [self.dependents[i] for i in b["covered_dependent_ids"]] + [baby]
                    rels = {"SP" if d["relationship"] in ("Spouse", "Domestic Partner") else "CH"
                            for d in deps}
                    tier = "FAM" if "SP" in rels else "EC"
                    b.update(covered_dependent_ids=[d["id"] for d in deps],
                             coverage_level=LEVEL[tier],
                             employee_deduction_per_period=self.deduction(plan_code, tier,
                                                                          b["pay_frequency"]))
                    self.touch(b)
                done.append({"event": "birth", "employee_id": e["id"]})
            for _ in range(rng.choice([0, 1, 2])):
                e = rng.choice(self._clean_active())
                zp = rng.choice(ZIPS)
                e.update(home_zip=zp, work_state=STATE_FOR_ZIP[zp])
                self.touch(e)
                done.append({"event": "address_change", "employee_id": e["id"]})
            if weekday and rng.random() < 0.4:
                e = rng.choice(self._clean_active())
                e["department"] = rng.choice([d for d in DEPTS if d != e["department"]])
                self.touch(e)
                done.append({"event": "transfer", "employee_id": e["id"]})
            if rng.random() < 0.1:
                cands = [b for e in self._clean_active() for b in self.elections(e["id"])
                         if b["benefit_plan_id"] == PLAN_IDS["VIS-STD"]]
                b = rng.choice(cands)
                b["status"] = "void"
                self.touch(b)
                done.append({"event": "void_election", "employee_id": b["employee_id"]})
            for d in done:
                d["date"] = self.today.isoformat()
            self.events.extend(done)
            return done

    # ---------- API reads ----------

    def table(self, resource: str) -> dict[str, dict]:
        return {"employees": self.employees, "dependents": self.dependents,
                "benefit-enrollments": self.enrollments}[resource]

    def page(self, resource: str, updated_since: str | None, cursor: str | None,
             limit: int) -> dict:
        with self.lock:
            rows = sorted(self.table(resource).values(), key=lambda r: (r["updated_at"], r["id"]))
            if updated_since:
                rows = [r for r in rows if r["updated_at"] >= updated_since]
            if cursor:
                after = tuple(json.loads(base64.urlsafe_b64decode(cursor)))
                rows = [r for r in rows if (r["updated_at"], r["id"]) > after]
            chunk = [dict(r) for r in rows[:limit]]
            nxt = None
            if len(rows) > limit:
                last = chunk[-1]
                nxt = base64.urlsafe_b64encode(
                    json.dumps([last["updated_at"], last["id"]]).encode()).decode()
            return {"data": chunk, "next_cursor": nxt}


# ---------- HTTP server ----------

@dataclass
class Faults:
    """Failure injection. Probabilities are per request; outage fails the next N requests."""

    rate_429: float = 0.0
    rate_503: float = 0.0
    outage_requests: int = 0
    outage_at_request: int | None = None  # start an outage when this request number arrives
    outage_length: int = 0
    seed: int = 5

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)


class MockHRIS:
    """Run the mock API on a background thread: `with MockHRIS(store) as api: api.base_url`."""

    def __init__(self, store: HRISStore, token: str = "demo-token", faults: Faults | None = None,
                 host: str = "127.0.0.1", port: int = 0):
        self.store, self.token, self.faults = store, token, faults or Faults()
        self.requests = 0
        self.status_counts: dict[int, int] = {}
        self._lock = threading.Lock()
        self.httpd = ThreadingHTTPServer((host, port), self._handler())
        self.thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def _count(self, status: int) -> None:
        with self._lock:
            self.status_counts[status] = self.status_counts.get(status, 0) + 1

    def _fault(self) -> int | None:
        with self._lock:
            self.requests += 1
            f = self.faults
            if f.outage_at_request is not None and self.requests >= f.outage_at_request:
                f.outage_requests, f.outage_at_request = f.outage_length, None
            if f.outage_requests > 0:
                f.outage_requests -= 1
                return 503
            r = f.rng.random()
            if r < f.rate_429:
                return 429
            if r < f.rate_429 + f.rate_503:
                return 503
            return None

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test and demo output clean
                pass

            def _send(self, status: int, body: dict, headers: dict | None = None):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)
                api._count(status)

            def do_GET(self):
                url = urlparse(self.path)
                if url.path == "/health":
                    return self._send(200, {"status": "ok"})
                if self.headers.get("Authorization") != f"Bearer {api.token}":
                    return self._send(401, {"error": "invalid or missing bearer token"})
                fault = api._fault()
                if fault == 429:
                    return self._send(429, {"error": "rate limited"}, {"Retry-After": "1"})
                if fault == 503:
                    return self._send(503, {"error": "service unavailable"})
                parts = url.path.strip("/").split("/")
                if len(parts) != 2 or parts[0] != "v1" or parts[1] not in RESOURCES:
                    return self._send(404, {"error": f"unknown path {url.path}"})
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                try:
                    limit = min(int(q.get("limit", 100)), 500)
                    body = api.store.page(parts[1], q.get("updated_since"), q.get("cursor"), limit)
                except (ValueError, json.JSONDecodeError) as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, body)

        return Handler

    def start(self) -> MockHRIS:
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
