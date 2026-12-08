"""Postgres integration tests. Skipped unless DATABASE_URL is set."""

import os
import re

import psycopg
import pytest
from conftest import AS_OF

from eligibility.config import load_config
from eligibility.pipeline import run
from eligibility.synth import generate

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL not set")


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS recon, core, etl CASCADE")
    d = tmp_path_factory.mktemp("db")
    generate(d, employees=120, seed=3, as_of=AS_OF)
    return d


def test_load_is_idempotent_and_audited(data, tmp_path):
    cfg = load_config()
    args = (data / "census.csv", cfg, tmp_path, AS_OF, data / "carrier_roster.csv", URL)
    first = run(*args)
    again = run(*args)
    assert again.skipped and again.run_id == first.run_id
    forced = run(*args, force=True)
    assert forced.run_id != first.run_id

    with psycopg.connect(URL) as c:
        n_enr = c.execute("SELECT count(*) FROM core.enrollment").fetchone()[0]
        assert n_enr == len(first.clean)  # upsert, not duplicated by the forced re-run
        status = c.execute("SELECT status, rows_in, rows_quarantined FROM etl.pipeline_run "
                           "WHERE run_id=%s", (first.run_id,)).fetchone()
        assert status == ("succeeded", len(first.clean) + len(first.quarantined),
                          len(first.quarantined))
        n_disc = c.execute("SELECT count(*) FROM recon.discrepancy WHERE run_id=%s",
                           (first.run_id,)).fetchone()[0]
        assert n_disc == len(first.discrepancies)


def test_no_full_ssn_is_stored_anywhere(data):
    with psycopg.connect(URL) as c:
        dump = c.execute(
            "SELECT string_agg(t::text, '|') FROM ("
            " SELECT raw_value::text t FROM etl.validation_issue UNION ALL"
            " SELECT raw::text FROM etl.quarantined_row UNION ALL"
            " SELECT row(m.*)::text FROM core.member m) x").fetchone()[0]
    assert not re.search(r"\b\d{3}-?\d{2}-?\d{4}\b", dump)
