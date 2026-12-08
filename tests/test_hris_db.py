"""HRIS sync + warehouse against Postgres. Skipped unless DATABASE_URL is set."""

import os
import re
from datetime import UTC, datetime
from datetime import time as dtime

import psycopg
import pytest

from eligibility.config import load_config
from hris_sync import warehouse
from hris_sync.client import HRISClient, HRISError
from hris_sync.config import load_hris_config
from hris_sync.mock_hris import Faults, HRISStore, MockHRIS
from hris_sync.sync import sync

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL not set")
CFG, HCFG = load_config(), load_hris_config()


def reset():
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS dw, raw, recon, core, etl CASCADE")


def client(api, **kw):
    return HRISClient(api.base_url, api.token, sleep=lambda s: None, page_size=50, **kw)


def nightly(s: HRISStore) -> datetime:
    return datetime.combine(s.today, dtime(23, 0), UTC)


def core_state(conn):
    return set(conn.execute("SELECT member_id, plan_code, tier, effective_date, termination_date "
                            "FROM core.enrollment").fetchall())


@pytest.fixture
def conn():
    reset()
    with psycopg.connect(URL) as c:
        yield c


def test_rerun_is_a_no_op(conn):
    s = HRISStore(n_employees=120, seed=8)
    with MockHRIS(s) as api:
        c = client(api)
        first = sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        state = core_state(conn)
        again = sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        full = sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock, full=True)
    assert first.mode == "full" and first.new == first.fetched > 0
    assert again.new == again.changed == 0
    assert full.new == full.changed == 0 and full.fetched == first.fetched
    assert set(full.core_counts.values()) == {0}
    assert core_state(conn) == state
    assert conn.execute("SELECT count(*) FROM raw.hris_record").fetchone()[0] == first.fetched


def test_outage_mid_sync_keeps_landed_pages_and_resumes(conn):
    s = HRISStore(n_employees=120, seed=8)
    faults = Faults(outage_at_request=6, outage_length=10)
    with MockHRIS(s, faults=faults) as api:
        c = client(api, max_attempts=3)
        with pytest.raises(HRISError) as exc:
            sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        failed = exc.value.sync_result
        status = conn.execute("SELECT status, records_fetched FROM etl.sync_run "
                              "WHERE sync_run_id=%s", (failed.sync_run_id,)).fetchone()
        assert status == ("failed", failed.fetched) and failed.fetched > 0
        landed = conn.execute("SELECT count(*) FROM raw.hris_record").fetchone()[0]
        assert landed == failed.new > 0
        assert conn.execute("SELECT count(*) FROM core.enrollment").fetchone()[0] == 0

        faults.outage_requests = 0
        resumed = sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        total = len(s.employees) + len(s.dependents) + len(s.enrollments)
        assert resumed.new == total - landed  # nothing landed twice
        resumed_state = core_state(conn)

    reset()  # same data, no outage: must end in the identical state
    with psycopg.connect(URL) as c2, MockHRIS(s) as api:
        sync(c2, client(api), CFG, HCFG, as_of=s.today, now=s.clock)
        assert core_state(c2) == resumed_state


def test_incremental_sync_pulls_only_changes_and_matches_full(conn):
    s = HRISStore(n_employees=120, seed=8)
    with MockHRIS(s, faults=Faults(rate_429=0.1, rate_503=0.1)) as api:
        c = client(api)
        initial = sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        for _ in range(5):
            s.simulate_day()
            inc = sync(conn, c, CFG, HCFG, as_of=s.today, now=nightly(s))
            assert inc.mode == "incremental" and inc.fetched < initial.fetched / 4
        assert c.stats.retries > 0
        state = core_state(conn)
        full = sync(conn, c, CFG, HCFG, as_of=s.today, now=nightly(s), full=True)
    assert full.new == full.changed == 0
    assert core_state(conn) == state
    terms = [e["employee_id"] for e in s.events if e["event"] == "termination"]
    for eid in terms:
        ends = conn.execute("SELECT termination_date FROM core.enrollment WHERE member_id=%s",
                            (eid,)).fetchall()
        assert ends and all(t is not None for (t,) in ends)


def test_warehouse_scd2_facts_and_deduction_variances(conn):
    s = HRISStore(n_employees=120, seed=8)
    with MockHRIS(s) as api:
        c = client(api)
        sync(conn, c, CFG, HCFG, as_of=s.today, now=s.clock)
        warehouse.build(conn, s.today)
        eid = next(e["id"] for e in s._clean_active() if s.elections(e["id"]))
        old_dept = s.employees[eid]["department"]
        s.today = s.today.replace(month=12, day=2)
        s.clock = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
        s.employees[eid]["department"] = "Legal"
        s.touch(s.employees[eid])
        sync(conn, c, CFG, HCFG, as_of=s.today, now=nightly(s))
        b1 = warehouse.build(conn, s.today)
        b2 = warehouse.build(conn, s.today)

    assert b1.employee_versions_closed == 1 and b2.employee_versions_closed == 0  # idempotent
    versions = conn.execute("SELECT department, valid_from, valid_to, is_current "
                            "FROM dw.dim_employee WHERE employee_id=%s ORDER BY valid_from",
                            (eid,)).fetchall()
    assert [v[0] for v in versions] == [old_dept, "Legal"]
    assert versions[0][2] == versions[1][1] and [v[3] for v in versions] == [False, True]
    by_month = dict(conn.execute(
        """SELECT f.month_key, e.department FROM dw.fact_enrollment_month f
           JOIN dw.dim_member m USING (member_sk) JOIN dw.dim_employee e USING (employee_sk)
           WHERE m.member_id = %s""", (eid,)).fetchall())
    assert by_month[202611] == old_dept and by_month[202612] == "Legal"

    # Premium sits on subscribers only and equals the rate table for the month.
    expected = conn.execute(
        """SELECT sum(r.monthly_rate) FROM core.enrollment e JOIN core.member m USING (member_id)
           JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
           WHERE m.relationship = 'EE' AND e.effective_date <= '2026-11-30'
             AND (e.termination_date IS NULL OR e.termination_date >= '2026-11-01')""").fetchone()[0]
    got = conn.execute("SELECT sum(premium) FROM dw.fact_enrollment_month "
                       "WHERE month_key = 202611").fetchone()[0]
    assert got == expected

    found = dict(conn.execute("SELECT member_id, variance_monthly FROM dw.v_deduction_variance")
                 .fetchall())
    planted = {v["member_id"]: v["monthly_variance"] for v in s.ground_truth["deduction_variances"]}
    assert set(found) == set(planted)
    for mid, v in planted.items():
        assert abs(float(found[mid]) - v) < 0.10


def test_no_full_ssn_anywhere(conn):
    s = HRISStore(n_employees=60, seed=8)
    with MockHRIS(s) as api:
        sync(conn, client(api), CFG, HCFG, as_of=s.today, now=s.clock)
        warehouse.build(conn, s.today)
    dump = conn.execute(
        "SELECT string_agg(t, '|') FROM ("
        " SELECT payload::text t FROM raw.hris_record UNION ALL"
        " SELECT row(i.*)::text FROM etl.sync_issue i UNION ALL"
        " SELECT row(m.*)::text FROM core.member m UNION ALL"
        " SELECT row(d.*)::text FROM dw.dim_member d) x").fetchone()[0]
    ssns = {e["ssn"] for e in s.employees.values()} | {d["ssn"] for d in s.dependents.values()}
    assert not any(x and x in dump for x in ssns)
    assert not re.search(r"\b9\d{8}\b", dump)
