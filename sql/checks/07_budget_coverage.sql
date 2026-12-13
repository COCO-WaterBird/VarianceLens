-- Every department with spend in the report month has a budget (warning only:
-- the report still goes out, with "no budget" shown for that department).
SELECT
  'budget_coverage' AS check_name,
  'warn' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' departments without budget') AS observed,
  '0 departments' AS expected,
  'Budget comparison is shown as n/a for these departments. Add budget rows (data/budget.csv for the demo, FINOPS_BUDGET_PATH otherwise).' AS detail
FROM {{ mart }}.mart_budget_variance
WHERE billing_month = {{ lit(month) }} AND budget IS NULL AND actual_cost > 0
