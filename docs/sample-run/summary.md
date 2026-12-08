# Eligibility run summary: census.csv

As of **2026-12-01** · run id `n/a (no database)` · processed in 0.15s

## Headline

- **1372 of 1407 census rows** passed and are ready for the carrier; **35 quarantined** for correction.
- **$3,760.34/month** billed by the carrier for people who are not eligible or are on the wrong tier ($45,124.08 annualized).
- **4 members** are enrolled with us but missing at the carrier. They risk denied claims.
- Estimated **39.4 analyst hours saved** this run (2361.2 min manual vs 0.15s automated). *Manual time is an estimate from config `[baseline]`.*

## Validation

37 errors · 4 warnings · 4145 automatic fixes logged

| Severity | Rule | Count |
|---|---|---:|
| ERROR | `SSN_SHARED` | 8 |
| ERROR | `SUBSCRIBER_QUARANTINED` | 6 |
| ERROR | `DUPLICATE_ROW` | 4 |
| ERROR | `DATE_UNPARSEABLE` | 2 |
| ERROR | `PLAN_UNKNOWN` | 2 |
| ERROR | `SSN_FORMAT` | 2 |
| ERROR | `DOB_FUTURE` | 2 |
| ERROR | `EFFECTIVE_BEFORE_BIRTH` | 2 |
| ERROR | `SSN_INVALID` | 2 |
| WARNING | `DEPENDENT_OVERAGE` | 2 |
| ERROR | `TERM_BEFORE_EFFECTIVE` | 2 |
| ERROR | `TIER_UNKNOWN` | 2 |
| ERROR | `REQUIRED_MISSING` | 2 |
| WARNING | `TIER_DEPENDENT_MISMATCH` | 2 |
| ERROR | `ORPHAN_DEPENDENT` | 1 |

## Carrier reconciliation

| Discrepancy | Members | Monthly impact | Next action |
|---|---:|---:|---|
| `NOT_ELIGIBLE_BILLED` | 4 | $3,674.16 | Send term to carrier and request premium credit |
| `MISSING_AT_CARRIER` | 4 | $-800.18 | Send add to carrier; member may be denied at point of care |
| `TIER_MISMATCH` | 3 | $30.56 | Send tier change to carrier; true-up premium |
| `RATE_MISMATCH` | 1 | $9.78 | Dispute invoice line with carrier account manager |
| `EFFECTIVE_DATE_MISMATCH` | 1 | $0.00 | Correct effective date with carrier |
| `NAME_MISMATCH` | 1 | $0.00 | Send demographic correction |
| `DOB_MISMATCH` | 1 | $0.00 | Send demographic correction; DOB mismatches cause claim denials |
| `PENDING_CENSUS_FIX` | 33 | $0.00 | Fix the quarantined census row first, then re-run |

Positive impact = carrier is overbilling. Negative = premium the carrier is not yet billing (coverage gap).

## Files

- `issues.csv`: every rule hit, errors first
- `quarantined_rows.csv`: original rows to send back to the employer (SSNs masked)
- `discrepancies.csv`: carrier work queue, biggest dollar impact first
- `clean_census.csv` and `outbound.834`: what goes to the carrier
