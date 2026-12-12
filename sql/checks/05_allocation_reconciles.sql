-- Allocation neither loses nor invents money: for every month the allocated
-- lines and the department totals (after shared redistribution) both equal the
-- staged total to within one cent.
WITH stg AS (
  SELECT billing_month, SUM(effective_cost) AS cost, COUNT(*) AS lines
  FROM {{ mart }}.stg_billing GROUP BY billing_month
),
alloc AS (
  SELECT billing_month, SUM(effective_cost) AS cost, SUM(line_count) AS lines
  FROM {{ mart }}.mart_cost_allocated GROUP BY billing_month
),
dept AS (
  SELECT billing_month, SUM(total_cost) AS cost
  FROM {{ mart }}.mart_department_monthly GROUP BY billing_month
),
diffs AS (
  SELECT
    s.billing_month,
    ABS(s.cost - COALESCE(a.cost, 0)) AS alloc_diff,
    ABS(s.cost - COALESCE(d.cost, 0)) AS dept_diff,
    s.lines - COALESCE(a.lines, 0)    AS line_diff
  FROM stg AS s
  LEFT JOIN alloc AS a ON a.billing_month = s.billing_month
  LEFT JOIN dept  AS d ON d.billing_month = s.billing_month
)
SELECT
  'allocation_reconciles_to_source' AS check_name,
  'error' AS severity,
  MAX(alloc_diff) < 0.01 AND MAX(dept_diff) < 0.01 AND MAX(ABS(line_diff)) = 0 AS passed,
  CONCAT('max |alloc-stg|=', CAST(ROUND(MAX(alloc_diff), 4) AS {{ STRING }}),
         ' max |dept-stg|=', CAST(ROUND(MAX(dept_diff), 4) AS {{ STRING }}),
         ' max line diff=', CAST(MAX(ABS(line_diff)) AS {{ STRING }})) AS observed,
  '< $0.01 and 0 lines, every month' AS expected,
  'Each line is allocated exactly once and shared cost is fully redistributed.' AS detail
FROM diffs
