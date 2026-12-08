"""Command line entry point: `elig run`, `elig generate`."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from .config import load_config
from .logging_setup import setup


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="elig", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="validate a census, reconcile vs carrier, load, report")
    r.add_argument("--census", type=Path, required=True)
    r.add_argument("--carrier", type=Path, help="carrier roster / bill CSV")
    r.add_argument("--out", type=Path, default=Path("out"))
    r.add_argument("--config", type=Path)
    r.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    r.add_argument("--db", default=os.environ.get("DATABASE_URL"),
                   help="Postgres URL (default $DATABASE_URL). Omit to skip loading.")
    r.add_argument("--force", action="store_true", help="re-run files already processed")
    r.add_argument("-v", "--verbose", action="store_true")

    g = sub.add_parser("generate", help="write synthetic census + carrier files")
    g.add_argument("--out", type=Path, default=Path("sample_data"))
    g.add_argument("--employees", type=int, default=250)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 1))

    a = p.parse_args(argv)
    if a.cmd == "generate":
        from .synth import generate
        gt = generate(a.out, a.employees, a.seed, a.as_of)
        print(f"wrote {a.out}/census.csv, carrier_roster.csv, ground_truth.json "
              f"({len(gt['census_defects'])} census defects, "
              f"{len(gt['carrier_defects'])} carrier defects planted)")
        return 0

    from .pipeline import run
    setup(a.out / "run.log", a.verbose)
    res = run(a.census, load_config(a.config), a.out, a.as_of, a.carrier, a.db, a.force)
    if res.skipped:
        return 0
    print(res.summary_path.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
