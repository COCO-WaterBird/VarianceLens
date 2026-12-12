-- Daily direct cost per department with a trailing 28-day baseline.
-- variance.py applies the z-score / dollar thresholds from config/thresholds.yaml.
CREATE OR REPLACE TABLE {{ mart }}.mart_daily_anomalies AS
WITH daily AS (
  SELECT charge_date, billing_month, department, SUM(effective_cost) AS cost
  FROM {{ mart }}.mart_cost_allocated
  GROUP BY charge_date, billing_month, department
),
baseline AS (
  SELECT
    *,
    AVG(cost)         OVER w AS trailing_mean,
    STDDEV_SAMP(cost) OVER w AS trailing_stddev,
    COUNT(*)          OVER w AS trailing_days
  FROM daily
  WINDOW w AS (PARTITION BY department ORDER BY charge_date
               ROWS BETWEEN 28 PRECEDING AND 1 PRECEDING)
)
SELECT
  charge_date,
  billing_month,
  department,
  ROUND(cost, 2)                                                AS cost,
  ROUND(trailing_mean, 2)                                       AS trailing_mean,
  ROUND(trailing_stddev, 2)                                     AS trailing_stddev,
  trailing_days,
  ROUND(cost - trailing_mean, 2)                                AS excess_cost,
  ROUND((cost - trailing_mean) / NULLIF(trailing_stddev, 0), 2) AS z_score
FROM baseline
