-- Every shared pool is fully distributed (REQ-007, G-09): per month, currency,
-- metric and pool, the pool's cost in mart_shared_pools equals what
-- mart_shared_breakdown spread from it plus what stayed unspread in
-- mart_department_monthly, within {{ TOLERANCE }}. A pool that lost or gained
-- cost on the way (a wrong base, a receiver counted twice, a pool row dropped)
-- fails here with its name, before the department totals are reported. An
-- error: department totals would be wrong by the difference.
WITH spread AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    pool,
    SUM(shared_amount) AS spread_amount
  FROM {{ ds }}.mart_shared_breakdown
  GROUP BY billing_month, billing_currency, cost_metric, pool
),

unspread AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department AS pool,
    direct_cost AS unspread_amount
  FROM {{ ds }}.mart_department_monthly
  WHERE is_unspread_pool
),

compared AS (
  SELECT
    p.billing_month,
    p.cost_metric,
    p.pool,
    COALESCE(s.spread_amount, 0) + COALESCE(u.unspread_amount, 0) - p.pool_cost AS difference
  FROM {{ ds }}.mart_shared_pools AS p
  LEFT JOIN spread AS s
    ON s.billing_month = p.billing_month
    AND s.billing_currency = p.billing_currency
    AND s.cost_metric = p.cost_metric
    AND s.pool = p.pool
  LEFT JOIN unspread AS u
    ON u.billing_month = p.billing_month
    AND u.billing_currency = p.billing_currency
    AND u.cost_metric = p.cost_metric
    AND u.pool = p.pool
),

failed AS (
  SELECT *
  FROM compared
  WHERE ABS(difference) >= {{ TOLERANCE }}
)

SELECT
  'shared_pools_distributed' AS check_name,
  'error' AS severity,
  (SELECT COUNT(*) FROM failed) = 0 AS passed,
  CONCAT(
    CAST((SELECT COUNT(*) FROM failed) AS {{ STRING }}), ' of ',
    CAST((SELECT COUNT(*) FROM compared) AS {{ STRING }}), ' pool-months not fully distributed',
    COALESCE(
      (
        SELECT
          CONCAT('; largest: ', pool, ' ', billing_month, ' ', cost_metric, ' difference ', {{ money_str('difference') }})
        FROM failed
        ORDER BY ROUND(ABS(difference), 2) DESC, billing_month, cost_metric, pool
        LIMIT 1
      ),
      ''
    )
  ) AS observed,
  'spread + unspread = pool cost, difference < {{ TOLERANCE }} per pool, month and metric' AS expected,
  'A shared pool was not spread completely. Rebuild (make rebuild); if it persists, compare mart_shared_pools with mart_shared_breakdown and the unspread pool rows of mart_department_monthly for the month shown.' AS detail
