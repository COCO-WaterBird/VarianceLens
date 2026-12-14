-- Daily usage cost per department against a calendar-day baseline (REQ-010).
-- Grain: charge_date x billing_currency x cost_metric x department, one row for
-- EVERY calendar day from the department's first day of daily usage to the last
-- day in the data: a day without usage is 0.00, not missing, so the baseline is
-- always the {{ baseline_days }} calendar days before the day (VAR-05), never
-- {{ baseline_days }} rows that could reach back months.
--
-- Daily lines only: usage-based charges (ChargeFrequency 'Usage-Based', or no
-- ChargeFrequency and ChargeCategory 'Usage') whose charge period is at most one
-- day. Purchases, recurring fees, tax, credits and lines covering a whole month
-- cannot be placed on a day; ChargeClass 'Correction' lines belong to an earlier
-- period. BilledCost and EffectiveCost are separate rows. The thresholds in
-- config/variance_thresholds.yaml are applied by variancelens.variance.
CREATE OR REPLACE TABLE {{ ds }}.mart_daily_anomalies AS
WITH daily_lines AS (
  SELECT
    CAST(charge_period_start AS DATE) AS charge_date,
    billing_currency,
    department,
    billed_cost,
    effective_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE (charge_class IS NULL OR charge_class <> 'Correction')
    AND (charge_frequency = 'Usage-Based' OR (charge_frequency IS NULL AND charge_category = 'Usage'))
    AND {{ seconds_between('charge_period_start', 'charge_period_end') }} <= 86400
),

daily AS (
  SELECT
    charge_date,
    billing_currency,
    'BilledCost' AS cost_metric,
    department,
    COUNT(*) AS line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS cost
  FROM daily_lines
  GROUP BY charge_date, billing_currency, department

  UNION ALL

  SELECT
    charge_date,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    department,
    COUNT(*) AS line_count,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS cost
  FROM daily_lines
  GROUP BY charge_date, billing_currency, department
),

bounds AS (
  SELECT
    MIN(charge_date) AS first_date,
    MAX(charge_date) AS last_date
  FROM daily_lines
),

days AS (
  {{ day_spine('bounds', 'first_date', 'last_date') }}
),

series AS (
  SELECT
    billing_currency,
    cost_metric,
    department,
    MIN(charge_date) AS first_date
  FROM daily
  GROUP BY billing_currency, cost_metric, department
),

filled AS (
  SELECT
    d.charge_date,
    s.billing_currency,
    s.cost_metric,
    s.department,
    COALESCE(c.line_count, 0) AS line_count,
    COALESCE(c.cost, CAST(0 AS {{ MONEY }})) AS cost
  FROM series AS s
  INNER JOIN days AS d
    ON d.charge_date >= s.first_date
  LEFT JOIN daily AS c
    ON c.charge_date = d.charge_date
    AND c.billing_currency = s.billing_currency
    AND c.cost_metric = s.cost_metric
    AND c.department = s.department
),

baseline AS (
  SELECT
    *,
    COUNT(*) OVER w AS baseline_days,
    CAST(AVG(cost) OVER w AS {{ MONEY }}) AS trailing_mean,
    CAST(STDDEV_SAMP(cost) OVER w AS {{ MONEY }}) AS trailing_stddev
  FROM filled
  WINDOW w AS (
    PARTITION BY billing_currency, cost_metric, department
    ORDER BY charge_date
    ROWS BETWEEN {{ baseline_days }} PRECEDING AND 1 PRECEDING
  )
)

SELECT
  charge_date,
  {{ month_str('CAST(charge_date AS ' ~ TIMESTAMP ~ ')') }} AS charge_month,
  billing_currency,
  cost_metric,
  department,
  line_count,
  cost,
  baseline_days,
  trailing_mean,
  trailing_stddev,
  CAST(cost - trailing_mean AS {{ MONEY }}) AS excess_cost,
  CASE
    WHEN trailing_stddev IS NULL OR trailing_stddev = 0 THEN NULL
    ELSE CAST(ROUND((cost - trailing_mean) / trailing_stddev, 2) AS {{ MONEY }})
  END AS z_score
FROM baseline
