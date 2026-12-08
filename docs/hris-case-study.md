# Case study: HRIS API to benefits warehouse

Part 2 of this repo. Part 1 ([README](../README.md)) cleans census files that employers email in. This part removes the email: it pulls employees, dependents and benefit elections straight from an HRIS REST API every night, runs them through the same validation rules, loads the same `core.*` tables, and builds a star-schema warehouse that Finance and HR can query.

**All data is synthetic.** The HRIS is a mock API in `src/hris_sync/mock_hris.py`. It behaves the way vendor APIs do: bearer tokens, `updated_since` filters, cursor pagination, rate limits and outages. SSNs use the never-issued 9xx area.

## Results from one simulated month

From [`docs/hris-sample-run/summary.md`](hris-sample-run/summary.md), produced by `make hris-demo`: 516 employees, 2,538 covered lives, 78 HR changes over 30 days, with 3% of API calls rate-limited, 5% returning 503, and an outage that kills the first sync partway through.

| | Measured |
|---|---|
| Planted HR data defects caught | **12 of 12**, with **0** false-positive families |
| Planted payroll deduction errors caught | **5 of 5**: $1,257/month that employees should pay and the employer is absorbing, or **$15,086 a year** |
| Terminated in HR, benefits never ended | **3 of 3** flagged on the first sync after it happened. $2,416/month of premium the carrier would keep billing |
| API faults absorbed | **22 retries** across 128 requests. The one sync that ran out of retries resumed from its last committed page the next run |
| Incremental vs full pull | median **13 records** per nightly sync, against 2,434 for a full pull |
| Incremental correctness | a forced full re-sync at the end found **0 new, 0 changed** records and changed **0** enrollments |
| Nightly sync runtime | median **0.25 s**, including retry waits |
| Change-to-warehouse lag | at most **14 h** on a nightly schedule (simulated clock: changes at 9 AM, sync at 11 PM) |

| | Estimated from `config/hris.toml [baseline]` |
|---|---|
| Keying 78 HR changes by hand | 5.2 h/month at 4 minutes each |
| Monthly audit of 1,181 payroll deductions against the rate table | 14.8 h/month at 45 seconds each |
| Total analyst time avoided | **about 240 h/year, about $9,100** at $38/h |
| Lag with a weekly emailed change report | about 3.5 days on average, against 14 hours |

The hours are assumptions, labeled as such in the config and the report. The dollar findings are planted in synthetic data, so they show the pipeline finds this class of error, not what a real client would recover. The honest headline: **the sync checks every record, every night, and puts a dollar figure on what it finds.** The hours saved are the smaller benefit.

---

## 1. The current manual process

How a benefits administrator typically gets HR changes from an employer client:

```mermaid
flowchart TD
    A[HR updates the HRIS] --> B[HR runs a change report, weekly]
    B --> C[Emails spreadsheet to benefits admin]
    C --> D[Analyst keys adds, changes, terms into admin system]
    D --> E[Carrier file goes out]
    P[Payroll sets deductions separately] --> F
    E --> F[Finance compares deductions to rates in Excel, monthly if at all]
    F --> G[Leadership cost report built by hand]
```

### Pain points

- **A week of lag.** A new hire's coverage waits for the next change report. A termination keeps billing until someone keys it.
- **Terms that never propagate.** HR terminates an employee but nobody ends the benefit elections. The HRIS says "terminated", the carrier says "covered", and premium keeps going out.
- **Deductions drift from rates.** Open enrollment changes the rates, or an employee moves from single to family coverage, and payroll keeps deducting the old amount. The employer quietly absorbs the difference.
- **History is lost.** Cost reports use each employee's department today, so a transfer moves months of past cost to the new department.
- **Same errors as census files.** Missing dependent SSNs, a spouse keyed with the employee's SSN, birth-year typos, plan IDs that don't exist in the catalog.

## 2. Requirements

| # | Requirement | Owner |
|---|---|---|
| H1 | Pull changes from the HRIS automatically, at least nightly | Services |
| H2 | Pull only what changed. A full extract every night doesn't scale and hits rate limits | Engineering |
| H3 | Survive rate limits, timeouts and outages without manual reruns or duplicate data | Engineering |
| H4 | Apply the same validation rules as the census pipeline before anything reaches `core.*` | Services |
| H5 | Flag terminated employees whose benefits are still open, and end coverage per policy | Services |
| H6 | Compare payroll deductions with the rate table and contribution strategy, in dollars | Finance |
| H7 | Report cost by department as the department was that month, not as it is today | Finance, HR |
| H8 | No SSN stored in clear text anywhere. The warehouse holds no names or full birth dates | Compliance |
| H9 | Every sync auditable: requests, retries, records changed, lag, failures | Engineering |

## 3. The solution

```mermaid
flowchart LR
    API[HRIS REST API<br/>employees, dependents,<br/>benefit-enrollments] -->|bearer auth, cursor pages,<br/>retry + backoff| C[client.py]
    C -->|SSN hashed,<br/>content hash| RAW[(raw.hris_record)]
    RAW --> T[transform.py<br/>map HRIS vocab<br/>+ HRIS rules]
    T --> V[eligibility.validate<br/>same 19 rules as census]
    V -->|ERROR| Q[etl.sync_issue<br/>quarantine]
    V -->|clean| CORE[(core.member<br/>core.enrollment<br/>core.employee<br/>core.payroll_deduction)]
    CENSUS[census.csv<br/>Part 1] --> CORE
    CORE --> DW[(dw star schema)]
    DW --> R[cost by department<br/>deduction variances<br/>sync health]
```

| Stage | Module | What it does |
|---|---|---|
| Client | `client.py` | Bearer auth, cursor pagination. Retries 429, 5xx, timeouts and dropped connections with exponential backoff and full jitter, and honors `Retry-After`. Fails fast on other 4xx, where a retry can't help (H3) |
| Land | `sync.py` | Each page lands in `raw.hris_record` with an upsert keyed on `(resource, record_id)` and a SHA-256 of the content. Unchanged records are no-ops. The page and its watermark commit together (H2, H3). SSNs are hashed before the insert (H8) |
| Transform | `transform.py` | Maps HRIS plan IDs, coverage levels and relationships onto the plan catalog. Explodes each election into one row per covered member. Adds HRIS-only rules: `TERM_NOT_PROPAGATED` (H5), newborns covered from birth, missing employee or dependent records |
| Validate | `eligibility/validate.py` | The same row and file rules as the census pipeline, so both intake paths enforce one standard (H4) |
| Load | `sync.py` | Upserts into `core.*` only where a value actually changed. Removes rows the HRIS voided. Records the run in `etl.sync_run` and every rule hit in `etl.sync_issue` (H9) |
| Warehouse | `warehouse.py`, `sql/warehouse.sql` | Builds `dw.*` in one transaction: dimensions, the monthly fact, a deduction snapshot, reporting views (H6, H7) |
| Demo | `demo.py`, `report.py` | Simulates a month of HR activity with faults, scores detection against ground truth, writes the summary |

### Star schema

```mermaid
erDiagram
    dim_month ||--o{ fact_enrollment_month : month_key
    dim_member ||--o{ fact_enrollment_month : member_sk
    dim_plan ||--o{ fact_enrollment_month : plan_sk
    dim_employee ||--o{ fact_enrollment_month : "employee_sk (version that month)"
    dim_member ||--o{ fact_deduction_snapshot : member_sk
    dim_plan ||--o{ fact_deduction_snapshot : plan_sk
    dim_employee ||--o{ fact_deduction_snapshot : employee_sk
    fact_enrollment_month {
        int month_key
        int member_sk
        int plan_sk
        int employee_sk
        text tier
        bool is_subscriber
        int covered_lives
        numeric premium
        numeric employer_cost
        numeric employee_cost
    }
    fact_deduction_snapshot {
        date snapshot_date
        numeric expected_monthly
        numeric deducted_monthly
        numeric variance_monthly
    }
    dim_employee {
        text employee_id
        text department
        text work_state
        text employment_status
        timestamptz valid_from
        timestamptz valid_to
        bool is_current
    }
    dim_member {
        text member_id
        text relationship
        char gender
        int birth_year
        char zip3
    }
```

### Design decisions and their trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| Watermark on `updated_at`, re-read a 5-minute lookback | The cheapest way to ask "what changed". The lookback absorbs clock skew and records committed late on the HRIS side | Records in the overlap are read twice. The content hash makes them no-ops, so it costs bandwidth, not correctness |
| Commit each page with its watermark | An outage on page 9 keeps pages 1 to 8. The next run starts after them | `raw` can briefly hold a partial picture. Nothing reads `raw` until every resource finishes, so `core` never sees it |
| Content hash, ignoring `updated_at` | HRIS vendors touch `updated_at` for reasons that change nothing. Counting real changes keeps the metrics honest | One SHA-256 per record. Negligible |
| Hash SSNs at landing, with the same salt as Part 1 | No clear-text SSN is ever stored, and members from both intake paths still match | SSN format checks have to run before hashing, so they run at landing and ride along as a flag |
| Reuse Part 1's rules instead of writing new ones | One standard for "clean", one place to change it | HRIS feeds need a few rules files don't, kept in `transform.py` |
| Type 2 history for `dim_employee` only | Department and status drive cost reporting and change over time. Member corrections (a fixed birth date) should overwrite | Member history lives in `raw` and the audit tables, not in `dw` |
| Premium on the subscriber's row only | `SUM(premium)` never double counts a family | Dependent rows carry `covered_lives` but $0 |
| Rebuild `fact_enrollment_month` in full each night | Retro terminations rewrite past months. A full rebuild can't drift, and the whole warehouse build (28,000 fact rows plus dimensions) takes under a second | Past about 10 million rows, rebuild only the months touched since the last build |
| Snapshot fact for deductions | The HRIS only exposes the current deduction. A daily snapshot builds the history the source lacks | One row per election per build |
| Warehouse is de-identified | Analysts need cost and headcount, not names. "Minimum necessary" is the HIPAA standard | Joining back to a person goes through `core`, which has tighter access |
| Postgres advisory lock | Two overlapping syncs can't interleave watermarks | A second sync waits for the next schedule instead of running |

### Rules the HRIS feed adds

| Rule | Severity | Catches |
|---|---|---|
| `TERM_NOT_PROPAGATED` | WARNING | Employee terminated in HR, elections still open. Coverage is ended at month end, and the row goes on the HR work queue |
| `DEPENDENT_COVERED_FROM_BIRTH` | FIX | Newborn added to an election that started in January. Coverage starts at birth, not before |
| `EMPLOYEE_NOT_FOUND` / `DEPENDENT_NOT_FOUND` | ERROR | An election points at a person the API didn't return |
| `SSN_FORMAT` / `SSN_INVALID` | ERROR | Checked at landing, before the SSN is hashed |

Plus every census rule: `REQUIRED_MISSING`, `SSN_SHARED`, `DOB_FUTURE`, `PLAN_UNKNOWN`, `TERM_BEFORE_EFFECTIVE`, `DEPENDENT_OVERAGE`, `TIER_DEPENDENT_MISMATCH` and the rest.

## 4. How it's tested

26 tests on top of Part 1's 51, run in CI against Postgres 16:

- **Client** (`test_hris_client.py`): retries on 5xx and network errors, `Retry-After` honored, backoff capped, 4xx fails fast, gives up after N attempts, pagination follows cursors.
- **Mock API** (`test_hris_mock.py`): auth, keyset pagination returns every record exactly once even when many share a timestamp, `updated_since` filtering, determinism by seed.
- **Transform** (`test_hris_transform.py`): every planted defect caught, no false positives on clean families, term propagation, newborn coverage, void elections, SSN scrubbing.
- **Database** (`test_hris_db.py`):
  - a re-run and a forced full sync change nothing
  - an outage mid-sync keeps the landed pages, and the resumed run ends in exactly the state a clean run produces
  - incremental syncs under 10% 429s and 10% 503s match a full pull
  - SCD2 versions don't overlap, and November's cost stays with November's department
  - fact premium equals the rate table
  - deduction variances match ground truth to the cent
  - no SSN appears anywhere in `raw`, `etl`, `core` or `dw`

CI also runs a 5-day demo as a smoke test.

## 5. Limits and next steps

- **Real vendors differ.** Workday, BambooHR, ADP and others each have their own auth (often OAuth2 client credentials), field names and pagination. The client and the `[plan_map]`/`[tier_map]` config are the parts that change per vendor. The landing, validation and warehouse layers don't.
- **Hard deletes are invisible** to `updated_since`. Voids are handled because the mock marks them. For a vendor that deletes outright, add a weekly ID-only reconciliation pass.
- **Scheduling.** `hris sync` is one command. In production it runs from cron, a GitHub Actions schedule or an orchestrator, and posts `v_sync_health` and the HR work queue to Slack or email.
- **Deduction history** comes from snapshots, so it starts on day one of the sync. The payroll provider's API is the better source.
- **dbt** would be the natural home for `warehouse.sql` once there's more than one mart.
- **AI where it fits:** an LLM could draft the weekly note to each client's HR team from `etl.sync_issue`, in plain language, for a person to review before sending. The rules stay deterministic.

## Run it

```bash
make install && make db
make hris-demo                 # simulated month, writes out/hris-demo/summary.md
```

Against a running API:

```bash
make hris-mock                 # terminal 1: mock HRIS on :8834 with 3% 429s and 5% 503s
curl -H "Authorization: Bearer demo-token" "localhost:8834/v1/employees?limit=2"
make hris-sync                 # terminal 2: sync + warehouse build; run it twice, second is a no-op
psql postgresql://elig:elig@localhost:5432/eligibility -f docs/hris_queries.sql
```
