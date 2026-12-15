-- Looker Studio: daily usage cost per department with its baseline and the
-- spike flag (REQ-018, dashboard page Daily spikes). Grain: charge_date x
-- billing_currency x cost_metric x department (mart_daily_anomalies).
-- is_spike uses the same condition as the report's daily_spike findings,
-- rendered from variancelens.variance.analysis.spike_condition with the
-- thresholds in config/variance_thresholds.yaml (daily_anomaly), so the
-- dashboard and the report flag the same days.
CREATE OR REPLACE VIEW {{ ds }}.rpt_daily_cost AS
SELECT
  charge_date,
  CAST(CONCAT(charge_month, '-01') AS DATE) AS month_start,
  charge_month,
  billing_currency,
  cost_metric,
  department,
  line_count,
  cost,
  baseline_days,
  trailing_mean,
  excess_cost,
  z_score,
  COALESCE({{ spike_condition }}, FALSE) AS is_spike
FROM {{ ds }}.mart_daily_anomalies
