# HRIS sync demo: 32 syncs over 30 simulated days

All data is synthetic. Numbers below are measured from this run unless marked **estimate**.

## Headline

- **12 of 12** planted data defects caught, **0** false-positive families.
- **5 of 5** planted payroll deduction errors caught: $1,257.20/month under-collected from employees, $15,086.40/year absorbed by the employer until fixed.
- **$2,416.04/month** of premium on employees terminated in HR whose benefits were never ended. Each was flagged on the first sync after it happened.
- **128** API requests, **22** retried after 429/503 or an outage, **1** failed sync. The next run resumed from the last committed page; only the 5-minute lookback overlap was read twice, and it landed as a no-op.
- Incremental syncs fetched a median of **13** records versus 2,434 for a full pull. Max change-to-warehouse lag **14.0 h**.
- Forced full re-sync at the end found **0 new and 0 changed** records and changed **0** enrollments: the incremental state matched a full pull exactly.

## Sync log

| day | mode | status | requests | retries | fetched | new/changed | quarantined rows | lag h | runtime s | fact rows |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-11-01 | full | failed: API outage, retries exhausted | 15 | 6 | 1418 | 1418 |  |  | 10.04 |  |
| 2026-11-01 (retry) | incremental | succeeded | 9 | 2 | 953 | 950 | 22 | backfill | 0.77 | 25584 |
| 2026-11-02 | incremental | succeeded | 4 | 1 | 13 | 10 | 22 | 14.0 | 1.19 | 25584 |
| 2026-11-03 | incremental | succeeded | 3 | 0 | 13 | 3 | 22 | 14.0 | 0.2 | 25584 |
| 2026-11-04 | incremental | succeeded | 3 | 0 | 13 | 5 | 22 | 14.0 | 0.17 | 25584 |
| 2026-11-05 | incremental | succeeded | 4 | 1 | 20 | 14 | 22 | 14.0 | 1.2 | 25584 |
| 2026-11-06 | incremental | succeeded | 3 | 0 | 26 | 12 | 22 | 14.0 | 0.21 | 25585 |
| 2026-11-07 | incremental | succeeded | 3 | 0 | 13 | 1 | 22 | 14.0 | 0.21 | 25574 |
| 2026-11-08 | incremental | succeeded | 3 | 0 | 7 | 0 | 22 |  | 0.21 | 25574 |
| 2026-11-09 | incremental | succeeded | 3 | 0 | 14 | 7 | 22 | 14.0 | 0.22 | 25574 |
| 2026-11-10 | incremental | succeeded | 3 | 0 | 13 | 4 | 22 | 14.0 | 0.19 | 25574 |
| 2026-11-11 | incremental | succeeded | 5 | 2 | 15 | 8 | 22 | 14.0 | 1.33 | 25574 |
| 2026-11-12 | incremental | succeeded | 3 | 0 | 14 | 3 | 22 | 14.0 | 0.23 | 25574 |
| 2026-11-13 | incremental | succeeded | 3 | 0 | 16 | 7 | 22 | 14.0 | 0.26 | 25574 |
| 2026-11-14 | incremental | succeeded | 5 | 2 | 13 | 4 | 22 | 14.0 | 1.51 | 25576 |
| 2026-11-15 | incremental | succeeded | 4 | 1 | 5 | 1 | 22 | 14.0 | 1.28 | 25576 |
| 2026-11-16 | incremental | succeeded | 5 | 2 | 12 | 8 | 22 | 14.0 | 1.94 | 25578 |
| 2026-11-17 | incremental | succeeded | 3 | 0 | 12 | 4 | 22 | 14.0 | 0.23 | 25578 |
| 2026-11-18 | incremental | succeeded | 3 | 0 | 10 | 5 | 22 | 14.0 | 0.25 | 25578 |
| 2026-11-19 | incremental | succeeded | 3 | 0 | 21 | 15 | 22 | 14.0 | 0.25 | 25580 |
| 2026-11-20 | incremental | succeeded | 3 | 0 | 16 | 1 | 22 | 14.0 | 0.27 | 25580 |
| 2026-11-21 | incremental | succeeded | 4 | 1 | 11 | 0 | 22 |  | 0.35 | 25580 |
| 2026-11-22 | incremental | succeeded | 3 | 0 | 16 | 5 | 22 | 14.0 | 0.28 | 25582 |
| 2026-11-23 | incremental | succeeded | 3 | 0 | 11 | 6 | 22 | 14.0 | 0.23 | 25582 |
| 2026-11-24 | incremental | succeeded | 4 | 1 | 14 | 7 | 22 | 14.0 | 0.55 | 25582 |
| 2026-11-25 | incremental | succeeded | 3 | 0 | 9 | 1 | 22 | 14.0 | 0.2 | 25582 |
| 2026-11-26 | incremental | succeeded | 4 | 1 | 17 | 12 | 22 | 14.0 | 0.55 | 25582 |
| 2026-11-27 | incremental | succeeded | 3 | 0 | 16 | 4 | 22 | 14.0 | 0.25 | 25582 |
| 2026-11-28 | incremental | succeeded | 4 | 1 | 5 | 0 | 22 |  | 0.73 | 25582 |
| 2026-11-29 | incremental | succeeded | 4 | 1 | 10 | 5 | 22 | 14.0 | 0.61 | 25585 |
| 2026-11-30 | incremental | succeeded | 3 | 0 | 12 | 7 | 22 | 14.0 | 0.2 | 25585 |
| 2026-12-01 | incremental | succeeded | 3 | 0 | 11 | 3 | 22 | 14.0 | 0.25 | 28123 |

Server responses: {200: 118, 429: 7, 503: 16}

## Defect detection (scored against `ground_truth.json`)

| rule | planted |
| --- | --- |
| `DEPENDENT_OVERAGE` | 1 |
| `DOB_FUTURE` | 1 |
| `PLAN_UNKNOWN` | 1 |
| `REQUIRED_MISSING` | 2 |
| `SSN_SHARED` | 2 |
| `TERM_BEFORE_EFFECTIVE` | 1 |
| `TERM_NOT_PROPAGATED` | 3 |
| `TIER_DEPENDENT_MISMATCH` | 1 |

Missed: none. False-positive families: none.

## Payroll deduction variances (`dw.v_deduction_variance`)

| member | plan | tier | department | expected / month | deducted / month | variance / month |
| --- | --- | --- | --- | --- | --- | --- |
| E10082 | MED-PPO | FAM | Sales | $710.38 | $122.48 | $-587.90 |
| E10168 | MED-PPO | FAM | Finance | $710.38 | $122.48 | $-587.90 |
| E10487 | MED-PPO | ES | Sales | $450.11 | $418.62 | $-31.49 |
| E10257 | MED-PPO | EC | Operations | $385.81 | $358.82 | $-26.99 |
| E10217 | DEN-BASIC | FAM | Operations | $61.12 | $38.20 | $-22.92 |

## Warehouse

- `dw.fact_enrollment_month`: 28,123 rows (member x plan x month of coverage)
- `dw.dim_employee`: 571 versions; 55 employees have history from transfers, moves or terminations (SCD type 2)

### Cost by department, 202612

| department | covered lives | subscribers | premium | employer | employee |
| --- | --- | --- | --- | --- | --- |
| Member Support | 408 | 183 | $73,931.32 | $47,485.68 | $26,445.64 |
| Sales | 356 | 153 | $71,877.02 | $45,738.14 | $26,138.88 |
| Engineering | 319 | 130 | $57,157.73 | $36,325.82 | $20,831.91 |
| Finance | 303 | 139 | $56,763.73 | $37,092.02 | $19,671.71 |
| Compliance | 303 | 124 | $53,889.99 | $34,730.83 | $19,159.16 |
| Operations | 279 | 115 | $51,488.23 | $33,030.97 | $18,457.26 |
| Implementation | 276 | 112 | $50,095.43 | $32,462.01 | $17,633.42 |
| Client Services | 294 | 142 | $49,244.83 | $32,113.87 | $17,130.96 |

### Premium by month

| month | covered lives | premium | employer cost |
| --- | --- | --- | --- |
| 202601 | 2107 | $383,579.00 | $245,285.90 |
| 202602 | 2196 | $396,795.51 | $253,693.64 |
| 202603 | 2175 | $397,298.30 | $254,228.25 |
| 202604 | 2211 | $403,926.98 | $258,494.11 |
| 202605 | 2292 | $421,262.46 | $269,620.72 |
| 202606 | 2311 | $424,586.83 | $271,929.25 |
| 202607 | 2354 | $431,423.61 | $276,586.76 |
| 202608 | 2427 | $444,725.79 | $284,968.89 |
| 202609 | 2452 | $449,036.09 | $288,268.10 |
| 202610 | 2505 | $456,583.62 | $293,062.91 |
| 202611 | 2555 | $465,927.36 | $299,403.14 |
| 202612 | 2538 | $464,448.28 | $298,979.34 |

## Impact

| | Value | Basis |
|---|---|---|
| HR changes synced | 78 over 30 days | measured (simulated HR activity) |
| Change-to-warehouse lag | at most 14.0 h with a nightly sync | measured on the simulated clock |
| Same lag with a weekly emailed change report | about 3.5 days on average | **estimate** (`batch_interval_days`) |
| Median nightly sync runtime | 0.25 s, including retry waits | measured |
| Manual keying those changes | 5.2 h/month | **estimate** (`manual_minutes_per_change`) |
| Manual monthly deduction audit of 1181 elections | 14.8 h/month | **estimate** (`manual_audit_seconds_per_election`) |
| Analyst time avoided | 240 h/year, $9,103.00 | **estimate** (`hourly_cost_usd`) |
| Deduction errors found | $15,086.40/year | planted in synthetic data, all found |

Estimates come from `[baseline]` in `config/hris.toml`. Replace them with timings from the team that does this work today.
