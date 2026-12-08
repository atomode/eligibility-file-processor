"""Write the run's outputs: a human summary plus CSVs an ops team can work from."""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .impact import Impact
from .models import Enrollment, Issue, Severity, mask_ssn
from .reconcile import Discrepancy

CLEAN_COLS = ["member_id", "subscriber_id", "relationship", "first_name", "last_name", "ssn",
              "dob", "gender", "plan_code", "tier", "effective_date", "termination_date",
              "zip_code"]


def _money(x: float) -> str:
    return f"${x:,.2f}"


def write_csvs(out: Path, clean: list[Enrollment], quarantined: list[Enrollment],
               issues: list[Issue], disc: list[Discrepancy]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "issues.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["row", "member_id", "severity", "rule", "field", "message", "value"])
        for i in sorted(issues, key=lambda i: (i.severity != Severity.ERROR, i.row_num)):
            v = mask_ssn(i.raw_value) if i.field == "ssn" else i.raw_value
            w.writerow([i.row_num, i.member_id, i.severity.value, i.rule, i.field, i.message, v])
    with open(out / "discrepancies.csv", "w", newline="") as f:
        w = csv.writer(f)
        cols = ["kind", "member_id", "plan_code", "census_value", "carrier_value",
                "monthly_impact", "action"]
        w.writerow(cols)
        for d in sorted(disc, key=lambda d: -abs(d.monthly_impact)):
            w.writerow([asdict(d)[c] for c in cols])
    with open(out / "clean_census.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(CLEAN_COLS)
        for e in clean:
            w.writerow(["" if getattr(e, c) is None else getattr(e, c) for c in CLEAN_COLS])
    with open(out / "quarantined_rows.csv", "w", newline="") as f:
        if quarantined:
            cols = ["source_row", *quarantined[0].raw.keys()]
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for e in quarantined:
                raw = {k: (mask_ssn(v) if "ssn" in k.lower() else v) for k, v in e.raw.items()}
                w.writerow({"source_row": e.row_num, **raw})


def write_summary(out: Path, meta: dict, issues: list[Issue], disc: list[Discrepancy],
                  impact: Impact) -> Path:
    sev = Counter(i.severity for i in issues)
    rules = Counter((i.severity.value, i.rule) for i in issues if i.severity != Severity.FIX)
    kinds: dict[str, list[Discrepancy]] = {}
    for d in disc:
        kinds.setdefault(d.kind, []).append(d)

    lines = [
        f"# Eligibility run summary: {meta['census_file']}",
        "",
        (f"As of **{meta['as_of']}** · run id `{meta.get('run_id') or 'n/a (no database)'}` · "
        f"processed in {impact.automated_seconds_per_run}s"),
        "",
        "## Headline",
        "",
        (f"- **{meta['rows_clean']} of {meta['rows_in']} census rows** passed and are ready for "
        f"the carrier; **{meta['rows_quarantined']} quarantined** for correction."),
        (f"- **{_money(impact.overbilling_monthly)}/month** billed by the carrier for people who "
        f"are not eligible or are on the wrong tier ({_money(impact.overbilling_annualized)} "
        "annualized)."),
        (f"- **{len(kinds.get('MISSING_AT_CARRIER', []))} members** are enrolled with us but "
        "missing at the carrier. They risk denied claims."),
        (f"- Estimated **{impact.hours_saved_per_run} analyst hours saved** this run "
        f"({impact.manual_minutes_per_run} min manual vs {impact.automated_seconds_per_run}s "
        "automated). *Manual time is an estimate from config `[baseline]`.*"),
        "",
        "## Validation",
        "",
        (f"{sev[Severity.ERROR]} errors · {sev[Severity.WARNING]} warnings · "
        f"{sev[Severity.FIX]} automatic fixes logged"),
        "",
        "| Severity | Rule | Count |",
        "|---|---|---:|",
        *[f"| {s} | `{r}` | {c} |" for (s, r), c in sorted(rules.items(), key=lambda x: -x[1])],
        "",
        "## Carrier reconciliation",
        "",
        "| Discrepancy | Members | Monthly impact | Next action |",
        "|---|---:|---:|---|",
    ]
    for kind, ds in sorted(kinds.items(), key=lambda kv: -sum(abs(d.monthly_impact) for d in kv[1])):
        lines.append(f"| `{kind}` | {len(ds)} | {_money(sum(d.monthly_impact for d in ds))} | "
                     f"{ds[0].action.split(' (')[0]} |")
    lines += [
        "",
        ("Positive impact = carrier is overbilling. Negative = premium the carrier is not yet "
        "billing (coverage gap)."),
        "",
        "## Files",
        "",
        "- `issues.csv`: every rule hit, errors first",
        "- `quarantined_rows.csv`: original rows to send back to the employer (SSNs masked)",
        "- `discrepancies.csv`: carrier work queue, biggest dollar impact first",
        "- `clean_census.csv` and `outbound.834`: what goes to the carrier",
        "",
    ]
    path = out / "summary.md"
    path.write_text("\n".join(lines))
    return path
