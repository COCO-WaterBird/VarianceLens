-- Every department with cost in a budgeted month has a budget row for it.
-- Without one its budget variance cannot be computed, so the report would show
-- it as n/a. A warning, not an error: the cost figures themselves are right.
-- Unallocated cost and an unspread shared pool have no budget by design.
SELECT
  'budget_coverage' AS check_name,
  'warn' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(
    CAST(COUNT(*) AS {{ STRING }}), ' department-months with cost and no budget',
    -- CASE, not COALESCE(CONCAT(...)): DuckDB's CONCAT skips NULL where BigQuery's returns NULL.
    CASE
      WHEN COUNT(*) = 0 THEN ''
      ELSE CONCAT(': ', STRING_AGG(CONCAT(department, ' ', billing_month), ', ' ORDER BY billing_month, department))
    END
  ) AS observed,
  '0 department-months' AS expected,
  'Add the missing rows to the budget file (data/sample/budget.csv via scripts/make_sample.py) and run make rebuild.' AS detail
FROM (
  SELECT DISTINCT
    d.billing_month,
    d.department
  FROM {{ ds }}.mart_department_monthly AS d
  INNER JOIN (SELECT DISTINCT month FROM {{ ds }}.raw_budget) AS budgeted
    ON budgeted.month = d.billing_month
  LEFT JOIN {{ ds }}.raw_budget AS b
    ON b.department = d.department
    AND b.month = d.billing_month
  WHERE NOT d.is_unallocated
    AND NOT d.is_unspread_pool
    AND b.department IS NULL
) AS missing
