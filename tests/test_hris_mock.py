"""The mock API itself: auth, keyset pagination, updated_since, determinism."""

import httpx
import pytest

from hris_sync.client import HRISClient, HRISError
from hris_sync.mock_hris import HRISStore, MockHRIS


@pytest.fixture(scope="module")
def store():
    return HRISStore(n_employees=150, seed=3)


def test_same_seed_same_data():
    a, b = HRISStore(n_employees=40, seed=9), HRISStore(n_employees=40, seed=9)
    assert a.employees == b.employees and a.enrollments == b.enrollments
    assert a.ground_truth == b.ground_truth


def test_rejects_missing_token(store):
    with MockHRIS(store) as api:
        assert httpx.get(f"{api.base_url}/v1/employees").status_code == 401
        with pytest.raises(HRISError, match="401"):
            HRISClient(api.base_url, "wrong").get("/v1/employees", {})


def test_pagination_returns_every_record_once(store):
    # Many records share an updated_at second; keyset on (updated_at, id) must not skip or repeat.
    with MockHRIS(store) as api:
        c = HRISClient(api.base_url, api.token, page_size=7)
        ids = [r["id"] for p in c.pages("dependents") for r in p.records]
    assert len(ids) == len(set(ids)) == len(store.dependents)


def test_updated_since_returns_only_changes():
    s = HRISStore(n_employees=60, seed=4)
    mark = s.clock
    s.simulate_day()
    s.simulate_day()
    with MockHRIS(s) as api:
        c = HRISClient(api.base_url, api.token)
        since = mark.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        got = [r for p in c.pages("employees", since) for r in p.records]
    assert got and all(r["updated_at"] > since for r in got)
    assert len(got) < len(s.employees)


def test_every_planted_family_is_frozen_from_simulation():
    s = HRISStore(n_employees=150, seed=3)
    planted = {p["family"] for p in s.ground_truth["issues"]}
    for _ in range(20):
        s.simulate_day()
    touched = {e["employee_id"] for e in s.events}
    assert not planted & touched
