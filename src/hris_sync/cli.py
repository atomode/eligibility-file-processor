"""Command line: `hris mock-server`, `hris sync`, `hris build`, `hris demo`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import date
from pathlib import Path

from eligibility.logging_setup import setup


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="hris", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    db_help = "Postgres URL (default $DATABASE_URL)"

    m = sub.add_parser("mock-server", help="run the mock HRIS API in the foreground")
    m.add_argument("--port", type=int, default=8834)
    m.add_argument("--employees", type=int, default=500)
    m.add_argument("--token", default=os.environ.get("HRIS_API_TOKEN", "demo-token"))
    m.add_argument("--rate-429", type=float, default=0.0)
    m.add_argument("--rate-503", type=float, default=0.0)

    s = sub.add_parser("sync", help="pull changes from an HRIS API into core.* and build dw.*")
    s.add_argument("--base-url", default=os.environ.get("HRIS_BASE_URL", "http://127.0.0.1:8834"))
    s.add_argument("--token", default=os.environ.get("HRIS_API_TOKEN", "demo-token"))
    s.add_argument("--db", default=os.environ.get("DATABASE_URL"), help=db_help)
    s.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    s.add_argument("--full", action="store_true", help="ignore watermarks and pull everything")
    s.add_argument("--no-build", action="store_true", help="skip the warehouse build")
    s.add_argument("-v", "--verbose", action="store_true")

    d = sub.add_parser("demo", help="simulate a month of HR activity with faults, nightly syncs")
    d.add_argument("--db", default=os.environ.get("DATABASE_URL"), help=db_help)
    d.add_argument("--out", type=Path, default=Path("out/hris-demo"))
    d.add_argument("--days", type=int, default=30)
    d.add_argument("--employees", type=int, default=500)
    d.add_argument("--reset", action="store_true",
                   help="DROP the dw, raw, recon, core and etl schemas first (demo databases only)")
    d.add_argument("-v", "--verbose", action="store_true")

    a = p.parse_args(argv)
    if a.cmd == "mock-server":
        from .mock_hris import Faults, HRISStore, MockHRIS
        api = MockHRIS(HRISStore(n_employees=a.employees), token=a.token, port=a.port,
                       faults=Faults(rate_429=a.rate_429, rate_503=a.rate_503))
        print(f"mock HRIS on {api.base_url}  (Authorization: Bearer {a.token}); Ctrl-C to stop")
        try:
            api.httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0

    if not a.db:
        p.error("--db or DATABASE_URL is required")
    if not a.db.lower().startswith(("postgresql://", "postgres://")):
        p.error("the HRIS sync and warehouse run on PostgreSQL only for now; "
                "SQL Server is supported by `elig run`")
    if a.cmd == "sync":
        import psycopg

        from eligibility.config import load_config

        from . import warehouse
        from .client import HRISClient
        from .config import load_hris_config
        from .sync import sync
        setup(Path("out/hris-sync.log"), a.verbose)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        hcfg = load_hris_config()
        client = HRISClient.from_config(a.base_url, a.token, hcfg.api)
        with psycopg.connect(a.db) as conn:
            r = sync(conn, client, load_config(), hcfg, as_of=a.as_of, full=a.full)
            print(f"sync {r.sync_run_id} {r.mode}: fetched {r.fetched}, new {r.new}, "
                  f"changed {r.changed}, quarantined {len(r.transformed.quarantined)}, "
                  f"{r.runtime_seconds:.2f}s")
            if not a.no_build:
                b = warehouse.build(conn, a.as_of)
                print(f"warehouse: {b.fact_rows} fact rows, {b.variance_rows} deduction "
                      f"variances ({b.variance_monthly:,.2f}/month)")
        return 0

    from .demo import run_demo
    setup(a.out / "demo.log", a.verbose)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    t0 = time.perf_counter()
    res = run_demo(a.db, a.out, a.days, a.employees, reset=a.reset)
    print(res.summary_path.read_text())
    print(f"demo finished in {time.perf_counter() - t0:.1f}s; outputs in {a.out}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
