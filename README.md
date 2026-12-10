# Eligibility File Processor + HRIS Warehouse Sync

![ci](https://github.com/atomode/eligibility-file-processor/actions/workflows/ci.yml/badge.svg)

Validates messy employer census files, quarantines bad rows, loads clean enrollment into PostgreSQL or Microsoft SQL Server, reconciles it against the carrier's bill, and writes the outbound 834 plus a work queue ranked by dollar impact.

Written as an automation case study: the manual process it replaces, the requirements, the solution, and what it measurably changes. **All data in this repo is synthetic.** Generated SSNs use the 9xx area, which the SSA has never issued.

The repo has two parts that share one Postgres model:

| | Intake | Read |
|---|---|---|
| **Part 1: Eligibility file processor** (this page) | Census CSVs emailed by employers, carrier bills | Below |
| **Part 2: HRIS API to benefits warehouse** | Nightly incremental REST sync of employees, dependents and elections, into a star schema | [Summary](#part-2-hris-api-to-benefits-warehouse) and the [full case study](docs/hris-case-study.md) |

Both parts run every record through the same validation rules before anything reaches `core.*`.

## Results on the sample file

A 250-employee group: 1,407 census rows and 1,306 carrier roster lines, with 40 defects deliberately planted by the generator (`sample_data/ground_truth.json`).

| | Measured |
|---|---|
| Processing time | **0.15 s** for 1,407 rows. 27,000 rows (5,000 employees) take 2.9 s, or about 6 s including the Postgres load |
| Planted census defects caught | **25 of 25** (blank fields, bad SSNs, future and garbage DOBs, unknown plans and tiers, duplicates, shared SSNs, orphan dependents, over-age children, tier/dependent mismatches) |
| Planted carrier discrepancies caught | **15 of 15** (missing adds, terms never sent, wrong tier, wrong rate, DOB, name and effective-date mismatches) |
| False positives on clean families | **0** (asserted in `tests/test_end_to_end.py`) |
| Formatting fixes applied and logged | 4,145 (date formats, SSN dashes, Excel-stripped ZIP zeros, tier and plan spellings) |
| Carrier overbilling surfaced | **$3,760/month**, or $45,124 a year, for people who are terminated, never existed, or are on the wrong tier or rate |

| | Estimated from `config/plans.toml [baseline]` |
|---|---|
| Analyst time per run, manual | ~39 hours for a full row-by-row review and reconciliation |
| Analyst time per run, automated | Minutes. Someone still works the 35 quarantined rows and 15 carrier items |

The estimates are assumptions, not measurements. See [Measuring the baseline](#measuring-the-baseline) for how to replace them with a timed manual run.

Full sample output: [`docs/sample-run/summary.md`](docs/sample-run/summary.md), [`discrepancies.csv`](docs/sample-run/discrepancies.csv), [`issues_excerpt.csv`](docs/sample-run/issues_excerpt.csv).

## Part 2: HRIS API to benefits warehouse

`src/hris_sync/` pulls employees, dependents and benefit elections from an HRIS REST API every night. It lands only what changed, validates it with the Part 1 rules, loads `core.*`, and builds a de-identified star schema (`dw.*`) with department history (SCD type 2), a monthly enrollment and cost fact, and a payroll-deduction snapshot. The API is a mock with real-world failure modes: rate limits, 503s and an outage mid-sync.

One simulated month: 516 employees, 2,538 covered lives, 78 HR changes, 3% of calls rate-limited and 5% failing ([sample run](docs/hris-sample-run/summary.md)).

| | Measured |
|---|---|
| Planted HR data defects caught | **12 of 12**, 0 false-positive families |
| Payroll deductions that don't match the rate table | **5 of 5** found: **$15,086 a year** the employer was absorbing |
| Terminated in HR, benefits left open | **3 of 3** flagged on the next sync, before $2,416/month of premium kept billing |
| API faults | 22 retries absorbed. One sync ran out of retries during an outage. The next run resumed from its last committed page |
| Records per nightly sync | median **13**, against 2,434 for a full pull. A forced full re-sync afterwards found **0** differences |
| Analyst time | about **240 hours a year**, *estimated* from assumptions in `config/hris.toml` |

Design, trade-offs, star schema diagram and tests: **[docs/hris-case-study.md](docs/hris-case-study.md)**.

---

## 1. The current manual process

How a benefits administrator typically handles one employer group each month:

```mermaid
flowchart TD
    A[HR emails census spreadsheet] --> B[Analyst opens in Excel]
    B --> C[Fix formats by hand: dates, SSNs, ZIPs, plan names]
    C --> D[Eyeball for missing or impossible values]
    D --> E{Looks OK?}
    E -- no --> F[Email HR, wait, repeat]
    F --> B
    E -- yes --> G[Key adds, changes and terms into carrier portal or build file]
    G --> H[Carrier invoice arrives]
    H --> I[Finance VLOOKUPs invoice against census]
    I --> J[Dispute differences by email]
```

### Pain points

- **Formatting eats the morning.** Every employer exports differently. Excel strips the leading zero from New England ZIPs and SSNs, and dates come in four formats in one file.
- **Errors reach the carrier.** A spot check misses a mistyped DOB or a shared SSN. The carrier rejects the record, or accepts it and denies a claim later.
- **Terms never get sent.** A terminated employee stays on the carrier bill for months. Nobody notices until an audit, and premium credits are often capped at 60 to 90 days back.
- **No audit trail.** When a member calls about a denied claim, nobody can say what the file said, when it was sent, or who changed it.
- **Impact is invisible.** Leadership can't see how much time the process costs or how much money it leaks.

## 2. Requirements

Gathered as if from Services (eligibility ops) and Finance:

| # | Requirement | Owner |
|---|---|---|
| R1 | Accept each employer's census layout without code changes | Services |
| R2 | Normalize harmless formatting automatically, and log every change | Services |
| R3 | Stop bad records before they reach the carrier, with a plain-English reason per row | Services |
| R4 | Hold dependents when their employee's record is held, so the carrier never gets a spouse with no subscriber | Services |
| R5 | Reconcile the carrier bill against eligibility and put a dollar amount on each difference | Finance |
| R6 | Re-running the same files must not duplicate data | Engineering |
| R7 | Never store or print a full SSN outside the outbound carrier file | Compliance |
| R8 | Every run is auditable: inputs (by hash), counts, every rule hit, every discrepancy | Compliance |
| R9 | Report time saved and money found for every run | Leadership |

## 3. The solution

```mermaid
flowchart LR
    C[census.csv] --> I[ingest<br/>header aliases<br/>normalize + log fixes]
    I --> V[validate<br/>row + file rules]
    V -->|ERROR| Q[quarantine<br/>+ hold dependents]
    V -->|clean| R[reconcile]
    K[carrier_roster.csv] --> R
    R --> DB[(Postgres or SQL Server<br/>core / etl / recon)]
    Q --> DB
    V --> X[outbound.834]
    R --> S[summary.md<br/>discrepancies.csv<br/>issues.csv]
```

| Stage | Module | What it does |
|---|---|---|
| Ingest | `ingest.py`, `normalize.py` | Matches headers by alias (R1). Repairs dates, SSN dashes, ZIP zeros, name casing, tier and plan spellings, and logs each fix as an `AUTO_FIX` (R2) |
| Validate | `validate.py` | Row rules and whole-file rules. `ERROR` quarantines the row, `WARNING` loads it but flags it (R3). Dependents of a held employee are held too (R4) |
| Reconcile | `reconcile.py` | Matches census to carrier on member and plan, then prices every difference from the rate table (R5) |
| Load | `db.py`, `backends/`, `sql/` | PostgreSQL or SQL Server, chosen by the URL. One transaction per run. Upserts into `core.*`, skips files already processed by SHA-256 unless `--force` is passed (R6). Stores a salted SSN hash plus the last 4 digits only (R7). Full audit in `etl.*` (R8) |
| Report | `report.py`, `impact.py` | Summary with a dollars-first headline, work-queue CSVs, and hours saved (R9) |
| 834 | `x834.py` | Writes a simplified X12 834 5010 full file (INS, REF, NM1, DMG, HD, DTP) for the clean rows |

### Validation rules

| Rule | Severity | Catches |
|---|---|---|
| `REQUIRED_MISSING` | ERROR | Blank member ID, name, SSN, DOB, relationship, plan, tier, or effective date |
| `DATE_UNPARSEABLE` | ERROR | `TBD`, `13/45/1980`, `1985-02-30` |
| `SSN_FORMAT` / `SSN_INVALID` | ERROR | Wrong length, or a never-issued pattern (000, 666, group 00, serial 0000) |
| `SSN_SHARED` | ERROR | Two members with one SSN, usually a spouse keyed with the employee's |
| `DOB_FUTURE` / `DOB_IMPLAUSIBLE` | ERROR | Birth dates in the future, ages over 110, employees under 14 |
| `EFFECTIVE_BEFORE_BIRTH` | ERROR | Coverage that starts before the member was born |
| `PLAN_UNKNOWN` / `TIER_UNKNOWN` / `RELATIONSHIP_UNKNOWN` | ERROR | Codes not in the plan catalog |
| `TERM_BEFORE_EFFECTIVE` | ERROR | Coverage that ends before it starts |
| `DUPLICATE_ROW` | ERROR | Same member on the same plan twice |
| `ORPHAN_DEPENDENT` | ERROR | A dependent on a plan their employee isn't enrolled in |
| `SUBSCRIBER_QUARANTINED` | ERROR | A dependent held because their employee's row failed |
| `DEPENDENT_OVERAGE` | WARNING | A child at or over 26: check for a disability extension or terminate |
| `TIER_DEPENDENT_MISMATCH` | WARNING | Tier says employee-only, but a spouse is enrolled (or the reverse) |
| `GENDER_UNKNOWN` / `ZIP_INVALID` | WARNING | Values that can be sent but should be fixed |

### Reconciliation outcomes

| Kind | Meaning | Dollar sign |
|---|---|---|
| `NOT_ELIGIBLE_BILLED` | Carrier bills someone who is terminated or not on the census | + overbilling to recover |
| `TIER_MISMATCH` | Carrier has a different tier than the census | + or − |
| `RATE_MISMATCH` | Right tier, wrong premium | + or − |
| `MISSING_AT_CARRIER` | Enrolled with us, unknown to the carrier. Claims will deny. Flags retro adds that need carrier approval | − premium not yet billed |
| `DOB_` / `NAME_` / `EFFECTIVE_DATE_MISMATCH` | Demographic drift that causes claim denials | $0, still worked |
| `PENDING_CENSUS_FIX` | Carrier line for a member whose census row is quarantined, so it is not judged yet | $0 |

### Data model

`core.member`, `core.enrollment`, `core.plan` and `core.plan_rate` hold the current state. Part 2 builds `dw.dim_member`, `dw.dim_plan`, `dw.dim_employee` and `dw.fact_enrollment_month` on top of them, and loads the same tables from an HRIS API. `etl.pipeline_run`, `etl.validation_issue` and `etl.quarantined_row` hold the audit trail. `recon.discrepancy` and the view `recon.v_run_summary` feed reporting. Starter queries are in [`docs/queries.sql`](docs/queries.sql).

### Database backends

The eligibility processor writes the same tables to either database. The scheme of `--db` (or `$DATABASE_URL`) picks the backend:

| | PostgreSQL (default) | Microsoft SQL Server 2019+ |
|---|---|---|
| URL | `postgresql://user:pass@host:5432/db` | `mssql://user:pass@host:1433/db` |
| Driver | psycopg 3 | pymssql (`pip install -e ".[mssql]"`) |
| Schema | `sql/schema.sql` | `sql/schema_mssql.sql` |
| Upsert | `INSERT ... ON CONFLICT DO UPDATE` | `MERGE` from a `#temp` staging table |
| New run ID | `RETURNING run_id` | `OUTPUT INSERTED.run_id` |
| Quarantined row JSON | `JSONB` | `NVARCHAR(MAX)` with `CHECK (ISJSON(raw) = 1)` |
| Bulk insert | `executemany` | Multi-row `VALUES` batches kept under the 2,100-parameter limit |
| 27,000-row census, end to end | about 6 s | about 28 s (78,000 audit rows dominate; `bcp` or `bulk_copy` is the next speed-up) |

The SQL Server backend creates the database if it doesn't exist. The same integration tests run against both databases in CI, including a check that both store identical `core.enrollment` rows for the same input. Part 2, the HRIS sync and warehouse, is PostgreSQL only for now. It uses Postgres-specific SQL for SCD2 and month series, and its CLI refuses a SQL Server URL with a clear message.

## 4. Impact

**What is measured:** runtime, detection rate on planted defects, false positives, and dollar discrepancies. These come from the run and are checked by tests.

**What is estimated:** analyst hours. The baseline assumes 45 seconds to review each census row and 60 seconds to reconcile each carrier line, at $38 an hour, 12 runs a year per group. In practice most teams don't review every row. They spot-check, and that is exactly how the planted defects get through. The honest framing: **the automated run checks 100% of rows, in seconds, against 19 rules, every time.**

### Measuring the baseline

To turn the estimate into a measurement:

1. Take 50 rows of `sample_data/census.csv` and a stopwatch.
2. Fix and check them by hand in Excel the way an analyst would. Record minutes and the defects you found.
3. Put seconds-per-row into `[baseline]` in `config/plans.toml`, and compare the defects you caught against `ground_truth.json`.

## 5. Limits and next steps

- The 834 writer is simplified. Production feeds follow each carrier's companion guide and pass an EDI validator such as an X12 SNIP level 1 to 4 check before transmission.
- It sends full files only. Most carriers prefer change files (adds, changes and terms since the last send). `core.enrollment` already holds the prior state, so the diff is the next feature.
- Census intake is a CLI. A production version would pull from SFTP on a schedule and post the summary to Slack or email. Employers on a modern HRIS can skip the file entirely: see Part 2.
- New employer layouts need a header alias added. An LLM could propose the mapping for a person to approve, which fits "AI where it adds value".

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
make install          # pip install -e ".[dev]"
make db               # Postgres 16 in Docker
make demo             # run on sample_data, load to Postgres, write out/demo/
make db-mssql         # optional: SQL Server 2022 Developer edition in Docker
make demo-mssql       # same run, loaded to SQL Server
make test             # 83 tests; set MSSQL_URL to include the SQL Server integration tests
make hris-demo        # Part 2: a simulated month of nightly HRIS syncs; drops and rebuilds the schemas
```

Without Docker, leave off `--db` and the pipeline runs the same way without loading:

```bash
elig run --census sample_data/census.csv --carrier sample_data/carrier_roster.csv --as-of 2026-12-01 --out out/demo
elig generate --employees 5000 --out /tmp/big   # bigger synthetic files
```

## Layout

```
config/plans.toml        plan catalog, rates, carrier crosswalk, baseline assumptions
src/eligibility/
  ingest.py normalize.py validate.py reconcile.py    the pipeline stages
  db.py backends/        load + audit: postgres.py, mssql.py (picked by URL scheme)
  sql/                   schema.sql (PostgreSQL), schema_mssql.sql (SQL Server)
  x834.py                outbound X12 834
  report.py impact.py    summary, CSVs, hours and dollars
  synth.py               synthetic data with planted defects + ground truth
  pipeline.py cli.py     orchestration, `elig` command
config/hris.toml         HRIS code mappings, employer contribution strategy, API and baseline settings
src/hris_sync/
  mock_hris.py           mock HRIS REST API + simulated HR activity + planted defects
  client.py              auth, cursor pagination, retries with backoff and Retry-After
  sync.py                watermark sync, raw landing, change detection, core load, audit
  transform.py           HRIS records -> eligibility rows, HRIS-only rules, shared validation
  warehouse.py sql/      star schema: dims, SCD2, monthly fact, deduction snapshot, views
  demo.py report.py cli.py   `hris demo`, `hris sync`, `hris mock-server`
tests/                   unit, end-to-end detection scoring, Postgres + SQL Server integration
docs/                    sample run output, SQL queries, Part 2 case study
```
