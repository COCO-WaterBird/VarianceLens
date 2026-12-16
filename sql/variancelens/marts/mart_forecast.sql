-- Month-end cost forecast per department (REQ-017): a baseline, not a model.
-- Grain: billing_month x billing_currency x cost_metric x department, the rows
-- of mart_budget_variance (same month spine, same departments).
--
-- Only a month whose charges do not yet cover its billing period gets a
-- forecast (forecast_status 'forecast'). A complete month's actuals are final
-- ('complete'); a month without any daily usage line has no run rate
-- ('no_daily_usage'). Both have a NULL forecast_cost.
--
-- Run-rate forecast, per department and metric:
--
--   forecast_cost = cost_to_date + projected_direct_cost + projected_shared_cost
--
-- * cost_to_date: mart_budget_variance.actual_cost (current-period cost, after
--   the shared pools, corrections for earlier periods left out).
-- * projected_direct_cost: the department's daily usage (mart_daily_anomalies,
--   so the same daily-line rule as REQ-010) over the last run_rate_days days up
--   to as_of_date (at most {{ run_rate_days }}, fewer early in the month), per
--   day, times the days left in the billing period. Monthly fees, purchases,
--   credits and corrections are not daily usage and are never extrapolated.
-- * projected_shared_cost: each spread pool's own projected usage, split with
--   the weights the pool is spread by this month (mart_shared_breakdown:
--   allocation_weight / allocation_base). A pool nobody could receive keeps its
--   projection on its own row, as it keeps its cost.
--
-- as_of_date is the last day with daily usage in the month, for every
-- department of the month, currency and metric. Daily usage belongs to the
-- billing month its charge date falls in. Money is rounded to cents and
-- forecast_cost is the sum of the three stored amounts.
-- trailing_mean_cost: mean actual_cost of up to {{ trailing_months }} previous
-- months (trailing_months says how many; NULL in the first month).
-- Every metric is computed on its own; budgets apply to USD rows only.
CREATE OR REPLACE TABLE {{ ds }}.mart_forecast AS
WITH periods AS (
  SELECT
    billing_month,
    MIN(billing_period_start) AS period_start,
    CAST(ROUND({{ seconds_between('MIN(billing_period_start)', 'MAX(billing_period_end)') }} / 86400) AS {{ INT }})
      AS days_in_month,
    -- the same rule as the report's coverage: charges span the billing period
    COALESCE(
      MIN(CASE WHEN charge_class IS NULL OR charge_class <> 'Correction' THEN charge_period_start END)
        <= MIN(billing_period_start)
      AND MAX(CASE WHEN charge_class IS NULL OR charge_class <> 'Correction' THEN charge_period_end END)
        >= MAX(billing_period_end),
      FALSE
    ) AS month_complete
  FROM {{ ds }}.stg_billing
  GROUP BY billing_month
),

as_of AS (
  SELECT
    charge_month AS billing_month,
    billing_currency,
    cost_metric,
    MAX(charge_date) AS as_of_date
  FROM {{ ds }}.mart_daily_anomalies
  WHERE line_count > 0
  GROUP BY charge_month, billing_currency, cost_metric
),

calendar AS (
  SELECT
    o.billing_month,
    o.billing_currency,
    o.cost_metric,
    o.as_of_date,
    p.period_start,
    p.days_in_month,
    CAST(ROUND(
      {{ seconds_between('p.period_start', 'CAST(o.as_of_date AS ' ~ TIMESTAMP ~ ')') }} / 86400
    ) AS {{ INT }}) + 1 AS days_elapsed
  FROM as_of AS o
  INNER JOIN periods AS p
    ON p.billing_month = o.billing_month
),

window_days AS (
  SELECT
    *,
    LEAST({{ run_rate_days }}, days_elapsed) AS run_rate_days,
    GREATEST(days_in_month - days_elapsed, 0) AS remaining_days
  FROM calendar
),

-- every allocated department (pools included): usage in the run-rate window
usage_window AS (
  SELECT
    w.billing_month,
    w.billing_currency,
    w.cost_metric,
    a.department,
    SUM(a.cost) AS window_cost
  FROM window_days AS w
  INNER JOIN {{ ds }}.mart_daily_anomalies AS a
    ON a.charge_month = w.billing_month
    AND a.billing_currency = w.billing_currency
    AND a.cost_metric = w.cost_metric
    AND a.charge_date <= w.as_of_date
    AND CAST(ROUND(
      {{ seconds_between('w.period_start', 'CAST(a.charge_date AS ' ~ TIMESTAMP ~ ')') }} / 86400
    ) AS {{ INT }}) + 1 > w.days_elapsed - w.run_rate_days
  GROUP BY w.billing_month, w.billing_currency, w.cost_metric, a.department
),

projected AS (
  SELECT
    u.billing_month,
    u.billing_currency,
    u.cost_metric,
    u.department,
    u.window_cost / w.run_rate_days AS daily_run_rate,
    u.window_cost * w.remaining_days / w.run_rate_days AS projected_cost
  FROM usage_window AS u
  INNER JOIN window_days AS w
    ON w.billing_month = u.billing_month
    AND w.billing_currency = u.billing_currency
    AND w.cost_metric = u.cost_metric
),

spread_pools AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    pool
  FROM {{ ds }}.mart_shared_pools
  WHERE is_spread
),

weights AS (
  SELECT DISTINCT
    billing_month,
    billing_currency,
    cost_metric,
    pool,
    department,
    allocation_weight,
    allocation_base
  FROM {{ ds }}.mart_shared_breakdown
),

shared_projected AS (
  SELECT
    w.billing_month,
    w.billing_currency,
    w.cost_metric,
    w.department,
    SUM(p.projected_cost * w.allocation_weight / w.allocation_base) AS projected_cost
  FROM weights AS w
  INNER JOIN projected AS p
    ON p.billing_month = w.billing_month
    AND p.billing_currency = w.billing_currency
    AND p.cost_metric = w.cost_metric
    AND p.department = w.pool
  GROUP BY w.billing_month, w.billing_currency, w.cost_metric, w.department
),

history AS (
  SELECT
    *,
    AVG(actual_cost) OVER w AS trailing_mean,
    COUNT(*) OVER w AS trailing_months
  FROM {{ ds }}.mart_budget_variance
  WINDOW w AS (
    PARTITION BY billing_currency, cost_metric, department
    ORDER BY billing_month
    ROWS BETWEEN {{ trailing_months }} PRECEDING AND 1 PRECEDING
  )
),

joined AS (
  SELECT
    b.billing_month,
    b.billing_currency,
    b.cost_metric,
    b.department,
    b.is_unallocated,
    CASE
      WHEN COALESCE(per.month_complete, FALSE) THEN 'complete'
      WHEN w.as_of_date IS NULL THEN 'no_daily_usage'
      ELSE 'forecast'
    END AS forecast_status,
    w.as_of_date,
    per.days_in_month,
    w.days_elapsed,
    w.run_rate_days,
    w.remaining_days,
    b.actual_cost AS cost_to_date,
    b.budget,
    -- a spread pool's projection belongs to the departments it is spread over
    CASE WHEN s.pool IS NULL THEN COALESCE(p.daily_run_rate, 0) ELSE 0 END AS daily_run_rate,
    ROUND(CASE WHEN s.pool IS NULL THEN COALESCE(p.projected_cost, 0) ELSE 0 END, 2) AS projected_direct_cost,
    ROUND(COALESCE(sp.projected_cost, 0), 2) AS projected_shared_cost,
    b.trailing_mean,
    b.trailing_months
  FROM history AS b
  LEFT JOIN periods AS per
    ON per.billing_month = b.billing_month
  LEFT JOIN window_days AS w
    ON w.billing_month = b.billing_month
    AND w.billing_currency = b.billing_currency
    AND w.cost_metric = b.cost_metric
  LEFT JOIN projected AS p
    ON p.billing_month = b.billing_month
    AND p.billing_currency = b.billing_currency
    AND p.cost_metric = b.cost_metric
    AND p.department = b.department
  LEFT JOIN spread_pools AS s
    ON s.billing_month = b.billing_month
    AND s.billing_currency = b.billing_currency
    AND s.cost_metric = b.cost_metric
    AND s.pool = b.department
  LEFT JOIN shared_projected AS sp
    ON sp.billing_month = b.billing_month
    AND sp.billing_currency = b.billing_currency
    AND sp.cost_metric = b.cost_metric
    AND sp.department = b.department
),

forecast AS (
  SELECT
    *,
    CASE
      WHEN forecast_status = 'forecast' THEN cost_to_date + projected_direct_cost + projected_shared_cost
    END AS forecast_cost
  FROM joined
)

SELECT
  billing_month,
  billing_currency,
  cost_metric,
  department,
  is_unallocated,
  forecast_status,
  as_of_date,
  days_in_month,
  days_elapsed,
  run_rate_days,
  remaining_days,
  CAST(cost_to_date AS {{ MONEY }}) AS cost_to_date,
  CAST(ROUND(daily_run_rate, 2) AS {{ MONEY }}) AS daily_run_rate,
  CAST(CASE WHEN forecast_status = 'forecast' THEN projected_direct_cost END AS {{ MONEY }}) AS projected_direct_cost,
  CAST(CASE WHEN forecast_status = 'forecast' THEN projected_shared_cost END AS {{ MONEY }}) AS projected_shared_cost,
  CAST(forecast_cost AS {{ MONEY }}) AS forecast_cost,
  CAST(budget AS {{ MONEY }}) AS budget,
  CAST(ROUND(forecast_cost - budget, 2) AS {{ MONEY }}) AS forecast_variance_amount,
  CASE
    WHEN budget IS NULL OR budget = 0 OR forecast_cost IS NULL THEN NULL
    ELSE CAST(ROUND(100 * (forecast_cost - budget) / budget, 1) AS {{ MONEY }})
  END AS forecast_variance_pct,
  CAST(ROUND(trailing_mean, 2) AS {{ MONEY }}) AS trailing_mean_cost,
  trailing_months
FROM forecast
