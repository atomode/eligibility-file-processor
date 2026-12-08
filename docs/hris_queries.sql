-- Questions HR, Finance and Ops ask, answered from the warehouse and sync audit tables.

-- 1. Is the sync healthy? Retries absorbed, records changed, lag, failures.
SELECT * FROM dw.v_sync_health ORDER BY sync_run_id DESC LIMIT 10;

-- 2. Employer benefits cost by department this month (department as of that month: SCD2).
SELECT department, sum(covered_lives) AS lives, sum(premium) AS premium,
       sum(employer_cost) AS employer_cost
FROM dw.v_monthly_cost_by_department
WHERE month_key = to_char(current_date, 'YYYYMM')::int
GROUP BY department ORDER BY employer_cost DESC;

-- 3. Payroll deductions that don't match the rate table, biggest first. Finance's work queue.
SELECT member_id, plan_code, tier, department, expected_monthly, deducted_monthly,
       variance_monthly, variance_annualized
FROM dw.v_deduction_variance ORDER BY abs(variance_monthly) DESC;

-- 4. Covered lives and premium trend by benefit line.
SELECT f.month_key, p.line, sum(f.covered_lives) AS lives, sum(f.premium) AS premium
FROM dw.fact_enrollment_month f JOIN dw.dim_plan p USING (plan_sk)
GROUP BY 1, 2 ORDER BY 1, 2;

-- 5. Who moved departments, and when? (Type 2 history.)
SELECT employee_id, department, valid_from, valid_to, is_current
FROM dw.dim_employee
WHERE employee_id IN (SELECT employee_id FROM dw.dim_employee GROUP BY 1 HAVING count(*) > 1)
ORDER BY employee_id, valid_from;

-- 6. HR data problems from the latest sync: the list to send back to HR.
SELECT rule, severity, member_id, plan_code, record_id, message
FROM etl.sync_issue
WHERE sync_run_id = (SELECT max(sync_run_id) FROM etl.sync_run WHERE status = 'succeeded')
  AND severity <> 'FIX'
ORDER BY severity, rule, member_id;

-- 7. Terminated in HR but benefits left open: premium the carrier will keep billing.
SELECT i.member_id, i.plan_code, e.tier, r.monthly_rate, i.message
FROM etl.sync_issue i
JOIN core.enrollment e ON e.member_id = i.member_id AND e.plan_code = i.plan_code
JOIN core.plan_rate r ON r.plan_code = e.plan_code AND r.tier = e.tier
WHERE i.rule = 'TERM_NOT_PROPAGATED'
  AND i.sync_run_id = (SELECT max(sync_run_id) FROM etl.sync_run WHERE status = 'succeeded');
