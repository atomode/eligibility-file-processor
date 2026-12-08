-- Questions ops and finance actually ask, answered from the audit tables.

-- 1. What did each run find, and how much money is on the table?
SELECT run_id, as_of, census_file, rows_in, rows_quarantined, discrepancies,
       overbilled_monthly, overbilled_monthly * 12 AS overbilled_annualized, runtime_seconds
FROM etl.pipeline_run WHERE status = 'succeeded' ORDER BY run_id DESC;

-- 2. Which validation rules fire most? (Where to coach the employer's HR team.)
SELECT rule, severity, count(*) AS hits
FROM etl.validation_issue WHERE severity <> 'FIX'
GROUP BY rule, severity ORDER BY hits DESC;

-- 3. Carrier work queue for the latest run, biggest dollars first.
SELECT kind, member_id, plan_code, census_value, carrier_value, monthly_impact, action
FROM recon.discrepancy
WHERE run_id = (SELECT max(run_id) FROM etl.pipeline_run WHERE status = 'succeeded')
ORDER BY abs(monthly_impact) DESC;

-- 4. Expected monthly premium by plan and tier from current enrollment.
SELECT e.plan_code, e.tier, count(*) AS subscribers, sum(r.monthly_rate) AS expected_premium
FROM core.enrollment e
JOIN core.member m USING (member_id)
JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
WHERE m.relationship = 'EE'
  AND (e.termination_date IS NULL OR e.termination_date >= current_date)
GROUP BY 1, 2 ORDER BY 1, 2;
