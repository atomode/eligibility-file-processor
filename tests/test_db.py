"""Database integration tests, run against every configured backend.

PostgreSQL runs when DATABASE_URL is set; SQL Server runs when MSSQL_URL is set
(e.g. mssql://sa:Elig_Pass123!@localhost:1433/eligibility_test). Each backend is
skipped when its URL is missing.
"""

import os
import re

import pytest
from conftest import AS_OF

from eligibility import db
from eligibility.config import load_config
from eligibility.pipeline import run
from eligibility.synth import generate

BACKENDS = [
    pytest.param(os.environ.get("DATABASE_URL"), id="postgres",
                 marks=pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                          reason="DATABASE_URL not set")),
    pytest.param(os.environ.get("MSSQL_URL"), id="sqlserver",
                 marks=pytest.mark.skipif(not os.environ.get("MSSQL_URL"),
                                          reason="MSSQL_URL not set")),
]

MSSQL_DROP = """
IF OBJECT_ID('recon.v_run_summary', 'V') IS NOT NULL DROP VIEW recon.v_run_summary;
DROP TABLE IF EXISTS recon.discrepancy, core.enrollment, core.member, core.plan_rate,
    core.[plan], etl.quarantined_row, etl.validation_issue, etl.pipeline_run;
"""


def query(url: str, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect(url)
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        return [tuple(r) for r in cur.fetchall()]
    finally:
        conn.close()


def reset(url: str) -> None:
    conn = db.connect(url)
    try:
        sql = (MSSQL_DROP if db.dialect_of(url) == db.MSSQL
               else "DROP SCHEMA IF EXISTS recon, core, etl CASCADE")
        conn.cursor().execute(sql)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("db")
    generate(d, employees=120, seed=3, as_of=AS_OF)
    return d


@pytest.fixture(params=BACKENDS)
def url(request):
    reset(request.param)
    return request.param


def test_load_is_idempotent_and_audited(url, data, tmp_path):
    cfg = load_config()
    args = (data / "census.csv", cfg, tmp_path, AS_OF, data / "carrier_roster.csv", url)
    first = run(*args)
    again = run(*args)
    assert again.skipped and again.run_id == first.run_id
    forced = run(*args, force=True)
    assert forced.run_id != first.run_id

    n_enr = query(url, "SELECT count(*) FROM core.enrollment")[0][0]
    assert n_enr == len(first.clean)  # upsert, not duplicated by the forced re-run
    status = query(url, "SELECT status, rows_in, rows_quarantined FROM etl.pipeline_run "
                        "WHERE run_id=%s", (first.run_id,))[0]
    assert status == ("succeeded", len(first.clean) + len(first.quarantined),
                      len(first.quarantined))
    n_disc = query(url, "SELECT count(*) FROM recon.discrepancy WHERE run_id=%s",
                   (first.run_id,))[0][0]
    assert n_disc == len(first.discrepancies)
    by_kind = dict(query(url, "SELECT kind, n FROM recon.v_run_summary WHERE run_id=%s",
                         (first.run_id,)))
    assert sum(by_kind.values()) == len(first.discrepancies)


def test_both_backends_store_the_same_rows(url, data, tmp_path):
    """Same input, same table contents, whichever database it lands in."""
    res = run(data / "census.csv", load_config(), tmp_path, AS_OF,
              data / "carrier_roster.csv", url)
    rows = query(url, "SELECT member_id, plan_code, tier, effective_date, termination_date "
                      "FROM core.enrollment ORDER BY member_id, plan_code")
    expected = sorted((e.member_id, e.plan_code, e.tier, e.effective_date, e.termination_date)
                      for e in res.clean)
    assert rows == expected


def test_failed_run_is_recorded_and_rolled_back(url, data, tmp_path, monkeypatch):
    from eligibility import pipeline
    monkeypatch.setattr(pipeline, "write_summary",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        run(data / "census.csv", load_config(), tmp_path, AS_OF, None, url)
    status, msg = query(url, "SELECT status, error_message FROM etl.pipeline_run")[0]
    assert status == "failed" and "disk full" in msg
    assert query(url, "SELECT count(*) FROM core.enrollment")[0][0] == 0


def test_no_full_ssn_is_stored_anywhere(url, data, tmp_path):
    run(data / "census.csv", load_config(), tmp_path, AS_OF, data / "carrier_roster.csv", url)
    rows = (query(url, "SELECT raw_value FROM etl.validation_issue")
            + query(url, "SELECT raw FROM etl.quarantined_row")
            + query(url, "SELECT * FROM core.member"))
    dump = "|".join(str(v) for r in rows for v in r)
    assert not re.search(r"\b\d{3}-?\d{2}-?\d{4}\b", dump)
