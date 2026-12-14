-- Which shared services each department's shared cost came from (REQ-008, G-10).
-- Grain: billing_month x billing_currency x cost_metric x receiving department
-- x pool provider x pool service. BilledCost and EffectiveCost are separate rows.
--
-- The pool ({{ lit(pool) }}) is spread exactly as in mart_department_monthly,
-- one pool service at a time:
--
--   shared_amount = pool service cost x department direct cost / allocation base
--
-- where the allocation base is the direct cost of every receiving department
-- (not the pool, not {{ unallocated }}). Summed over the services, a
-- department's rows equal its shared_allocated up to the 9-decimal rounding of
-- each share; the shared_breakdown_reconciles check holds them to it. A month
-- whose pool nobody can receive (allocation base 0) has no rows here: the pool
-- stays as its own row in mart_department_monthly.
CREATE OR REPLACE TABLE {{ ds }}.mart_shared_breakdown AS
WITH pool_services AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    provider_name,
    service_name,
    COUNT(*) AS pool_line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS pool_service_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department = {{ lit(pool) }}
  GROUP BY billing_month, billing_currency, provider_name, service_name

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    provider_name,
    service_name,
    COUNT(*) AS pool_line_count,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS pool_service_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department = {{ lit(pool) }}
  GROUP BY billing_month, billing_currency, provider_name, service_name
),

receivers AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    direct_cost
  FROM {{ ds }}.mart_department_monthly
  WHERE NOT is_unallocated
    AND NOT is_unspread_pool
),

bases AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    SUM(direct_cost) AS allocation_base
  FROM receivers
  GROUP BY billing_month, billing_currency, cost_metric
)

SELECT
  r.billing_month,
  r.billing_currency,
  r.cost_metric,
  r.department,
  p.provider_name AS pool_provider_name,
  p.service_name AS pool_service_name,
  p.pool_line_count,
  p.pool_service_cost,
  r.direct_cost AS department_direct_cost,
  b.allocation_base,
  CAST(p.pool_service_cost * r.direct_cost / b.allocation_base AS {{ MONEY }}) AS shared_amount,
  {{ lit(rules_version) }} AS rules_version
FROM receivers AS r
INNER JOIN bases AS b
  ON b.billing_month = r.billing_month
  AND b.billing_currency = r.billing_currency
  AND b.cost_metric = r.cost_metric
INNER JOIN pool_services AS p
  ON p.billing_month = r.billing_month
  AND p.billing_currency = r.billing_currency
  AND p.cost_metric = r.cost_metric
WHERE b.allocation_base <> 0
