-- The shared-cost breakdown explains all of each department's shared cost
-- (REQ-008): for every month, currency, metric and receiving department, the
-- sum of its mart_shared_breakdown rows is less than {{ TOLERANCE }} away from
-- shared_allocated in mart_department_monthly. A department that received
-- shared cost but has no breakdown rows (or the reverse) counts as 0 there, so
-- it fails too. An error: a showback whose breakdown does not add up would
-- tell a budget owner the wrong reason for their shared cost.
WITH departments AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    shared_allocated
  FROM {{ ds }}.mart_department_monthly
  WHERE NOT is_unallocated
    AND NOT is_unspread_pool
),

breakdown AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    SUM(shared_amount) AS shared_amount
  FROM {{ ds }}.mart_shared_breakdown
  GROUP BY billing_month, billing_currency, cost_metric, department
),

compared AS (
  SELECT
    COALESCE(d.billing_month, b.billing_month) AS billing_month,
    COALESCE(d.cost_metric, b.cost_metric) AS cost_metric,
    COALESCE(d.department, b.department) AS department,
    COALESCE(b.shared_amount, 0) - COALESCE(d.shared_allocated, 0) AS difference
  FROM departments AS d
  FULL OUTER JOIN breakdown AS b
    ON b.billing_month = d.billing_month
    AND b.billing_currency = d.billing_currency
    AND b.cost_metric = d.cost_metric
    AND b.department = d.department
),

failed AS (
  SELECT *
  FROM compared
  WHERE ABS(difference) >= {{ TOLERANCE }}
)

SELECT
  'shared_breakdown_reconciles' AS check_name,
  'error' AS severity,
  (SELECT COUNT(*) FROM failed) = 0 AS passed,
  CONCAT(
    CAST((SELECT COUNT(*) FROM failed) AS {{ STRING }}), ' of ',
    CAST((SELECT COUNT(*) FROM compared) AS {{ STRING }}), ' department shares differ from their breakdown',
    COALESCE(
      (
        SELECT
          CONCAT('; largest: ', department, ' ', billing_month, ' ', cost_metric, ' difference ', {{ money_str('difference') }})
        FROM failed
        ORDER BY ROUND(ABS(difference), 2) DESC, billing_month, cost_metric, department
        LIMIT 1
      ),
      ''
    )
  ) AS observed,
  'breakdown = shared_allocated, difference < {{ TOLERANCE }} per department and metric' AS expected,
  'The shared-cost breakdown no longer matches the spread pool. Rebuild (make rebuild); if it persists, compare mart_shared_breakdown with mart_department_monthly for the month shown.' AS detail
