-- Which shared pool and service each department's shared cost came from
-- (REQ-008, G-10; several pools and sharing modes: REQ-007, G-09).
-- Grain: billing_month x billing_currency x cost_metric x receiving department
-- x pool x pool provider x pool service. BilledCost and EffectiveCost are
-- separate rows.
--
-- Every spread pool of mart_shared_pools is spread one pool service at a time,
-- with the pool's method:
--
--   shared_amount = pool service cost x allocation_weight / allocation_base
--
-- where allocation_weight is the department's direct cost
-- (proportional_to_direct) or 1 (even), and allocation_base comes from
-- mart_shared_pools. Receivers are the departments with positive direct cost
-- (not {{ unallocated }}, not an unspread pool). Summed over pools and services,
-- a department's rows equal its shared_allocated up to the 9-decimal rounding
-- of each share (check shared_breakdown_reconciles); summed per pool, they equal
-- the pool's cost (check shared_pools_distributed). A pool nobody can receive
-- has no rows here: it stays as its own row in mart_department_monthly.
CREATE OR REPLACE TABLE {{ ds }}.mart_shared_breakdown AS
WITH pool_services AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    department AS pool,
    provider_name,
    service_name,
    COUNT(*) AS pool_line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS pool_service_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department IN ({{ pool_list }})
  GROUP BY billing_month, billing_currency, department, provider_name, service_name

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    department AS pool,
    provider_name,
    service_name,
    COUNT(*) AS pool_line_count,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS pool_service_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department IN ({{ pool_list }})
  GROUP BY billing_month, billing_currency, department, provider_name, service_name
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
    AND direct_cost > 0
),

weighted AS (
  SELECT
    r.billing_month,
    r.billing_currency,
    r.cost_metric,
    r.department,
    sp.pool,
    sp.pool_method,
    r.direct_cost,
    CAST(CASE WHEN sp.pool_method = 'even' THEN 1 ELSE r.direct_cost END AS {{ MONEY }}) AS allocation_weight,
    sp.allocation_base
  FROM receivers AS r
  INNER JOIN {{ ds }}.mart_shared_pools AS sp
    ON sp.billing_month = r.billing_month
    AND sp.billing_currency = r.billing_currency
    AND sp.cost_metric = r.cost_metric
  WHERE sp.is_spread
)

SELECT
  w.billing_month,
  w.billing_currency,
  w.cost_metric,
  w.department,
  w.pool,
  w.pool_method,
  p.provider_name AS pool_provider_name,
  p.service_name AS pool_service_name,
  p.pool_line_count,
  p.pool_service_cost,
  w.direct_cost AS department_direct_cost,
  w.allocation_weight,
  w.allocation_base,
  CAST(p.pool_service_cost * w.allocation_weight / w.allocation_base AS {{ MONEY }}) AS shared_amount,
  {{ lit(rules_version) }} AS rules_version
FROM weighted AS w
INNER JOIN pool_services AS p
  ON p.billing_month = w.billing_month
  AND p.billing_currency = w.billing_currency
  AND p.cost_metric = w.cost_metric
  AND p.pool = w.pool
