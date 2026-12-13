-- Budget and month-over-month variance per department (REQ-009).
-- Grain: billing_month x billing_currency x cost_metric x department, for every
-- month from the first to the last month with cost (a month spine), so a
-- department with no cost in a month has a row with 0.00 and the next month's
-- prior-month cost is that 0.00, not an older month. The first month has no
-- prior month: its prior_month columns are NULL (reported as unavailable).
--
-- actual_cost is the current-period cost: total_cost (after the shared pool)
-- minus correction_cost (ChargeClass 'Correction' lines, charges for an earlier
-- period billed now), which is reported on its own and never counted as a
-- variance of this month. Every metric is computed on its own.
--
-- Budgets (raw_budget.budget_usd) are in USD and apply only to USD rows; a
-- department without a budget row has NULL budget and variance.
-- Money is rounded to cents and percentages to 0.1 here, so the values handed
-- on are exactly the values stored.
CREATE OR REPLACE TABLE {{ ds }}.mart_budget_variance AS
WITH dept AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    SUM(total_cost) AS total_cost,
    SUM(correction_cost) AS correction_cost
  FROM {{ ds }}.mart_department_monthly
  GROUP BY billing_month, billing_currency, cost_metric, department
),

bounds AS (
  SELECT
    MIN(billing_month) AS first_month,
    MAX(billing_month) AS last_month
  FROM dept
),

spine AS (
  {{ month_spine('bounds', 'first_month', 'last_month') }}
),

metrics AS (
  SELECT DISTINCT
    billing_currency,
    cost_metric
  FROM dept
),

keys AS (
  SELECT DISTINCT
    billing_currency,
    cost_metric,
    department
  FROM (
    SELECT
      billing_currency,
      cost_metric,
      department
    FROM dept

    UNION ALL

    -- departments with a budget but no cost still get rows
    SELECT
      m.billing_currency,
      m.cost_metric,
      b.department
    FROM {{ ds }}.raw_budget AS b
    CROSS JOIN metrics AS m
    WHERE m.billing_currency = 'USD'
  ) AS all_keys
),

grid AS (
  SELECT
    s.billing_month,
    k.billing_currency,
    k.cost_metric,
    k.department,
    -- rounded first, so every derived figure is exact arithmetic on the reported values
    ROUND(COALESCE(d.total_cost, 0), 2) AS total_cost,
    ROUND(COALESCE(d.correction_cost, 0), 2) AS correction_cost,
    ROUND(COALESCE(d.total_cost, 0), 2) - ROUND(COALESCE(d.correction_cost, 0), 2) AS actual_cost,
    CASE WHEN k.billing_currency = 'USD' THEN ROUND(b.budget_usd, 2) END AS budget
  FROM spine AS s
  CROSS JOIN keys AS k
  LEFT JOIN dept AS d
    ON d.billing_month = s.billing_month
    AND d.billing_currency = k.billing_currency
    AND d.cost_metric = k.cost_metric
    AND d.department = k.department
  LEFT JOIN {{ ds }}.raw_budget AS b
    ON b.month = s.billing_month
    AND b.department = k.department
),

with_prior AS (
  SELECT
    *,
    LAG(billing_month) OVER w AS prior_month,
    LAG(actual_cost) OVER w AS prior_month_cost
  FROM grid
  WINDOW w AS (PARTITION BY billing_currency, cost_metric, department ORDER BY billing_month)
)

SELECT
  billing_month,
  billing_currency,
  cost_metric,
  department,
  department = {{ lit(unallocated) }} AS is_unallocated,
  CAST(ROUND(actual_cost, 2) AS {{ MONEY }}) AS actual_cost,
  CAST(ROUND(correction_cost, 2) AS {{ MONEY }}) AS correction_cost,
  CAST(ROUND(total_cost, 2) AS {{ MONEY }}) AS total_cost,
  CAST(ROUND(budget, 2) AS {{ MONEY }}) AS budget,
  CAST(ROUND(actual_cost - budget, 2) AS {{ MONEY }}) AS variance_amount,
  CASE
    WHEN budget IS NULL OR budget = 0 THEN NULL
    ELSE CAST(ROUND(100 * (actual_cost - budget) / budget, 1) AS {{ MONEY }})
  END AS variance_pct,
  prior_month,
  CAST(ROUND(prior_month_cost, 2) AS {{ MONEY }}) AS prior_month_cost,
  CAST(ROUND(actual_cost - prior_month_cost, 2) AS {{ MONEY }}) AS mom_change_amount,
  CASE
    WHEN prior_month_cost IS NULL OR prior_month_cost = 0 THEN NULL
    ELSE CAST(ROUND(100 * (actual_cost - prior_month_cost) / prior_month_cost, 1) AS {{ MONEY }})
  END AS mom_change_pct
FROM with_prior
