-- Looker Studio: cost per provider and service per month, before allocation
-- (REQ-018, dashboard page Services). Grain: billing_month x billing_currency
-- x cost_metric x provider_name x service_category x service_name x
-- charge_category x charge_class (corrections of earlier periods stay
-- identifiable, as in the report). Built from mart_cost_monthly with the
-- sub-account and source columns summed away (the dashboard shows no account
-- ids). The two metrics become
-- rows, as in the other rpt_ views, so one cost_metric control filters every
-- page; filter one metric per chart, never add the two. Per month and metric
-- the costs sum to the staged total (mart_reconciliation, layer staged).
CREATE OR REPLACE VIEW {{ ds }}.rpt_service_month AS
WITH by_metric AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    provider_name,
    service_category,
    service_name,
    charge_category,
    charge_class,
    line_count,
    billed_cost AS cost
  FROM {{ ds }}.mart_cost_monthly

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    provider_name,
    service_category,
    service_name,
    charge_category,
    charge_class,
    line_count,
    effective_cost AS cost
  FROM {{ ds }}.mart_cost_monthly
)
SELECT
  CAST(CONCAT(billing_month, '-01') AS DATE) AS month_start,
  billing_month,
  billing_currency,
  cost_metric,
  provider_name,
  service_category,
  service_name,
  charge_category,
  charge_class,
  SUM(line_count) AS line_count,
  CAST(SUM(cost) AS {{ MONEY }}) AS cost
FROM by_metric
GROUP BY
  billing_month,
  billing_currency,
  cost_metric,
  provider_name,
  service_category,
  service_name,
  charge_category,
  charge_class
