-- What moved (REQ-009): direct cost per department x provider x service, this
-- month against the previous month, ranked by absolute change within the
-- department. These are the only causes the commentary may cite (observed
-- drivers). Correction lines are left out, as in mart_budget_variance.
-- Grain: billing_month x billing_currency x cost_metric x department x
-- provider_name x service_name; dense over the month spine so a service that
-- started or stopped still shows its change. The first month has no prior
-- month and no rows. Shared cost is not split by service here: drivers explain
-- direct cost only.
CREATE OR REPLACE TABLE {{ ds }}.mart_variance_drivers AS
WITH lines AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    department,
    provider_name,
    service_name,
    billed_cost AS cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE charge_class IS NULL OR charge_class <> 'Correction'

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    department,
    provider_name,
    service_name,
    effective_cost AS cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE charge_class IS NULL OR charge_class <> 'Correction'
),

monthly AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    provider_name,
    service_name,
    ROUND(SUM(cost), 2) AS cost
  FROM lines
  GROUP BY billing_month, billing_currency, cost_metric, department, provider_name, service_name
),

bounds AS (
  SELECT
    MIN(billing_month) AS first_month,
    MAX(billing_month) AS last_month
  FROM {{ ds }}.mart_cost_allocated
),

spine AS (
  {{ month_spine('bounds', 'first_month', 'last_month') }}
),

keys AS (
  SELECT DISTINCT
    billing_currency,
    cost_metric,
    department,
    provider_name,
    service_name
  FROM monthly
),

grid AS (
  SELECT
    s.billing_month,
    k.billing_currency,
    k.cost_metric,
    k.department,
    k.provider_name,
    k.service_name,
    COALESCE(x.cost, 0) AS cost
  FROM spine AS s
  CROSS JOIN keys AS k
  LEFT JOIN monthly AS x
    ON x.billing_month = s.billing_month
    AND x.billing_currency = k.billing_currency
    AND x.cost_metric = k.cost_metric
    AND x.department = k.department
    AND x.provider_name = k.provider_name
    AND x.service_name = k.service_name
),

changes AS (
  SELECT
    *,
    LAG(cost) OVER (
      PARTITION BY billing_currency, cost_metric, department, provider_name, service_name
      ORDER BY billing_month
    ) AS prior_cost
  FROM grid
)

SELECT
  billing_month,
  billing_currency,
  cost_metric,
  department,
  provider_name,
  service_name,
  CAST(cost AS {{ MONEY }}) AS cost,
  CAST(prior_cost AS {{ MONEY }}) AS prior_cost,
  CAST(cost - prior_cost AS {{ MONEY }}) AS change_amount,
  CASE
    WHEN prior_cost = 0 THEN NULL
    ELSE CAST(ROUND(100 * (cost - prior_cost) / prior_cost, 1) AS {{ MONEY }})
  END AS change_pct,
  ROW_NUMBER() OVER (
    PARTITION BY billing_month, billing_currency, cost_metric, department
    ORDER BY ABS(cost - prior_cost) DESC, provider_name, service_name
  ) AS change_rank
FROM changes
WHERE prior_cost IS NOT NULL
  AND (cost <> 0 OR prior_cost <> 0)
