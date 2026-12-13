-- Period-over-period change per department (REQ-009, AC-REQ-009-4): the
-- current-period cost (corrections excluded, as in mart_budget_variance) summed
-- over two windows of whole months, current [current_first, current_last] and
-- prior [prior_first, prior_last], for one cost metric and one currency. A
-- query, not a table: the windows are parameters. The last row, department
-- '(all departments)', is the total of the rows above it.
WITH windows AS (
  SELECT
    department,
    SUM(
      CASE WHEN billing_month BETWEEN {{ lit(current_first) }} AND {{ lit(current_last) }} THEN actual_cost ELSE 0 END
    ) AS current_cost,
    SUM(
      CASE WHEN billing_month BETWEEN {{ lit(prior_first) }} AND {{ lit(prior_last) }} THEN actual_cost ELSE 0 END
    ) AS prior_cost
  FROM {{ ds }}.mart_budget_variance
  WHERE cost_metric = {{ lit(cost_metric) }}
    AND billing_currency = {{ lit(currency) }}
  GROUP BY department
),

with_total AS (
  SELECT
    0 AS sort_group,
    department,
    current_cost,
    prior_cost
  FROM windows

  UNION ALL

  SELECT
    1 AS sort_group,
    '(all departments)' AS department,
    SUM(current_cost) AS current_cost,
    SUM(prior_cost) AS prior_cost
  FROM windows
)

SELECT
  department,
  CAST(current_cost AS {{ MONEY }}) AS current_cost,
  CAST(prior_cost AS {{ MONEY }}) AS prior_cost,
  CAST(current_cost - prior_cost AS {{ MONEY }}) AS change_amount,
  CASE
    WHEN prior_cost = 0 THEN NULL
    ELSE CAST(ROUND(100 * (current_cost - prior_cost) / prior_cost, 1) AS {{ MONEY }})
  END AS change_pct
FROM with_total
WHERE current_cost <> 0 OR prior_cost <> 0
ORDER BY sort_group, ABS(current_cost - prior_cost) DESC, department
