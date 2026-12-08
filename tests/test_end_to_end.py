"""Run the whole pipeline on generated data and score it against the planted defects."""

import json

import pytest
from conftest import AS_OF

from eligibility.models import Severity
from eligibility.pipeline import run
from eligibility.synth import generate


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    from eligibility.config import load_config
    d = tmp_path_factory.mktemp("e2e")
    truth = generate(d / "data", employees=300, seed=11, as_of=AS_OF)
    res = run(d / "data" / "census.csv", load_config(), d / "out", AS_OF,
              d / "data" / "carrier_roster.csv")
    return truth, res, d / "out"


def test_every_planted_census_defect_is_caught(result):
    truth, res, _ = result
    found = {(i.member_id, i.rule) for i in res.issues}
    missed = [t for t in truth["census_defects"] if (t["member_id"], t["rule"]) not in found]
    assert missed == []


def test_every_planted_carrier_defect_is_caught(result):
    truth, res, _ = result
    found = {(d.member_id, d.plan_code, d.kind) for d in res.discrepancies}
    missed = [t for t in truth["carrier_defects"]
              if (t["member_id"], t["plan_code"], t["kind"]) not in found]
    assert missed == []


def test_no_false_positives_on_clean_families(result):
    truth, res, _ = result
    touched = {t["family"] for t in truth["census_defects"] + truth["carrier_defects"]}
    fam = lambda mid: (mid or "").split("-")[0]
    bad_issues = [i for i in res.issues
                  if i.severity != Severity.FIX and fam(i.member_id) not in touched]
    bad_disc = [d for d in res.discrepancies if fam(d.member_id) not in touched]
    assert bad_issues == [] and bad_disc == []


def test_outputs_written_and_ssns_masked(result):
    _truth, _res, out = result
    for f in ("summary.md", "issues.csv", "discrepancies.csv", "clean_census.csv",
              "quarantined_rows.csv", "outbound.834"):
        assert (out / f).stat().st_size > 0
    import re
    for f in ("issues.csv", "quarantined_rows.csv", "summary.md"):
        assert not re.search(r"\b9\d{2}-?\d{2}-?\d{4}\b", (out / f).read_text()), f


def test_impact_numbers_are_populated(result):
    _, res, _ = result
    assert res.impact.hours_saved_per_run > 0
    assert res.impact.overbilling_monthly > 0
    json.dumps(res.impact.as_dict())
