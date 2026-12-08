"""HTTP client for the HRIS API: auth, cursor pagination, retries with backoff.

Retries cover what is worth retrying and nothing else:
  * 429: wait for Retry-After when the server sends it, else back off
  * 500, 502, 503, 504, timeouts and dropped connections: exponential backoff, full jitter
  * any other 4xx (401 bad token, 404 bad path, 400 bad cursor): fail at once, retrying won't help
Every attempt is counted so a sync run can report what it absorbed.
"""

from __future__ import annotations

import logging
import random
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class HRISError(RuntimeError):
    """A request failed for good: a non-retryable status, or retries ran out."""


@dataclass
class ClientStats:
    requests: int = 0
    retries: int = 0
    pages: int = 0
    records: int = 0
    seconds_waiting: float = 0.0
    status: Counter = field(default_factory=Counter)


@dataclass
class Page:
    records: list[dict]
    next_cursor: str | None


class HRISClient:
    def __init__(self, base_url: str, token: str, *, page_size: int = 200, max_attempts: int = 6,
                 backoff_base: float = 0.5, backoff_cap: float = 30.0, timeout: float = 10.0,
                 sleep: Callable[[float], None] = time.sleep, transport: httpx.BaseTransport | None = None,
                 rng: random.Random | None = None):
        self.page_size = page_size
        self.max_attempts = max_attempts
        self.backoff_base, self.backoff_cap = backoff_base, backoff_cap
        self.sleep = sleep
        self.rng = rng or random.Random()
        self.stats = ClientStats()
        self.http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Accept": "application/json",
                                          "User-Agent": "hris-sync/0.1"})

    @classmethod
    def from_config(cls, base_url: str, token: str, api: dict, **kw) -> HRISClient:
        return cls(base_url, token, page_size=api.get("page_size", 200),
                   max_attempts=api.get("max_attempts", 6),
                   backoff_base=api.get("backoff_base_seconds", 0.5),
                   backoff_cap=api.get("backoff_cap_seconds", 30),
                   timeout=api.get("timeout_seconds", 10), **kw)

    def close(self) -> None:
        self.http.close()

    def _backoff(self, attempt: int) -> float:
        # "Full jitter": spreads retries out so many clients don't hammer the API in lockstep.
        return self.rng.uniform(0, min(self.backoff_cap, self.backoff_base * 2 ** (attempt - 1)))

    def get(self, path: str, params: dict) -> dict:
        last = ""
        for attempt in range(1, self.max_attempts + 1):
            self.stats.requests += 1
            try:
                r = self.http.get(path, params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                self.stats.status["network"] += 1
                last = f"{type(exc).__name__}: {exc}"
                wait = self._backoff(attempt)
            else:
                self.stats.status[r.status_code] += 1
                if r.status_code == 200:
                    return r.json()
                last = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code not in RETRY_STATUS:
                    raise HRISError(f"GET {path} failed, not retryable. {last}")
                wait = self._backoff(attempt)
                if r.status_code == 429 and r.headers.get("Retry-After", "").isdigit():
                    wait = min(float(r.headers["Retry-After"]), self.backoff_cap)
            if attempt == self.max_attempts:
                break
            self.stats.retries += 1
            self.stats.seconds_waiting += wait
            log.warning("GET %s attempt %d/%d failed (%s); retrying in %.2fs",
                        path, attempt, self.max_attempts, last, wait)
            self.sleep(wait)
        raise HRISError(f"GET {path} gave up after {self.max_attempts} attempts. Last: {last}")

    def pages(self, resource: str, updated_since: str | None = None) -> Iterator[Page]:
        """Yield pages in (updated_at, id) order until the cursor runs out."""
        cursor = None
        while True:
            params = {"limit": self.page_size}
            if updated_since:
                params["updated_since"] = updated_since
            if cursor:
                params["cursor"] = cursor
            body = self.get(f"/v1/{resource}", params)
            page = Page(body["data"], body.get("next_cursor"))
            self.stats.pages += 1
            self.stats.records += len(page.records)
            yield page
            if not page.next_cursor:
                return
            cursor = page.next_cursor
