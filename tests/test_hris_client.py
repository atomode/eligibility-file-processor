"""HTTP client behaviour: retries, backoff, Retry-After, pagination. No network, no database."""

import httpx
import pytest

from hris_sync.client import HRISClient, HRISError


def client_for(responses, **kw):
    """Serve the given (status, json, headers) tuples in order; record each request."""
    seen = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body, headers = (item + ({},))[:3]
        return httpx.Response(status, json=body, headers=headers)

    sleeps = []
    c = HRISClient("http://hris.test", "t0k", transport=httpx.MockTransport(handler),
                   sleep=sleeps.append, **kw)
    return c, seen, sleeps


PAGE = {"data": [{"id": "E1", "updated_at": "2026-11-01T00:00:00.000000Z"}], "next_cursor": None}


def test_retries_5xx_then_succeeds():
    c, seen, sleeps = client_for([(503, {}), (502, {}), (200, PAGE)])
    assert c.get("/v1/employees", {}) == PAGE
    assert len(seen) == 3 and c.stats.retries == 2
    assert all(0 <= s <= c.backoff_cap for s in sleeps)


def test_honours_retry_after_on_429():
    c, _, sleeps = client_for([(429, {}, {"Retry-After": "3"}), (200, PAGE)])
    c.get("/v1/employees", {})
    assert sleeps == [3.0]


def test_backoff_grows_and_is_capped():
    c, _, _ = client_for([], backoff_base=1, backoff_cap=4)
    c.rng.uniform = lambda lo, hi: hi  # take the top of the jitter range
    assert [c._backoff(n) for n in (1, 2, 3, 4, 5)] == [1, 2, 4, 4, 4]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_client_errors_fail_fast(status):
    c, seen, sleeps = client_for([(status, {"error": "no"})])
    with pytest.raises(HRISError, match="not retryable"):
        c.get("/v1/employees", {})
    assert len(seen) == 1 and sleeps == []


def test_gives_up_after_max_attempts():
    c, seen, sleeps = client_for([(503, {})] * 4, max_attempts=4)
    with pytest.raises(HRISError, match="gave up after 4 attempts"):
        c.get("/v1/employees", {})
    assert len(seen) == 4 and len(sleeps) == 3  # no pointless sleep after the last try


def test_network_errors_are_retried():
    c, _, _ = client_for([httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), (200, PAGE)])
    assert c.get("/v1/employees", {}) == PAGE
    assert c.stats.status["network"] == 2


def test_pagination_follows_cursor_and_sends_auth():
    p1 = {"data": [{"id": "E1"}], "next_cursor": "abc"}
    p2 = {"data": [{"id": "E2"}], "next_cursor": None}
    c, seen, _ = client_for([(200, p1), (200, p2)], page_size=1)
    ids = [r["id"] for page in c.pages("employees", "2026-11-01T00:00:00.000000Z")
           for r in page.records]
    assert ids == ["E1", "E2"]
    assert seen[1].url.params["cursor"] == "abc"
    assert seen[0].url.params["updated_since"].startswith("2026-11-01")
    assert all(r.headers["Authorization"] == "Bearer t0k" for r in seen)
