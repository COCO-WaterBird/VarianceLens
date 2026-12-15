-- Each shared pool per month and how it was spread (REQ-007, G-09).
-- Grain: billing_month x billing_currency x cost_metric x pool. BilledCost and
-- EffectiveCost are separate rows.
--
-- pool_cost is the pool's allocated cost ({{ pool_list }}, from
-- mart_cost_allocated). The receivers are the departments of
-- mart_department_monthly with positive direct cost (not {{ unallocated }},
-- not an unspread pool), and allocation_base is what each pool is divided by:
-- their direct cost summed (proportional_to_direct) or their number (even).
-- A pool with no receiver has is_spread false and stays as its own row in
-- mart_department_monthly. The base is worked out here independently of
-- mart_department_monthly's own spread, so mart_shared_breakdown (built from
-- this table) and the check shared_pools_distributed cross-check it.
CREATE OR REPLACE TABLE {{ ds }}.mart_shared_pools AS
WITH pools AS (
{%- for p in pools %}
  SELECT {{ lit(p.name) }} AS pool, {{ lit(p.method) }} AS pool_method
  {%- if not loop.last %}
  UNION ALL
  {%- endif %}
{%- endfor %}
),

pool_lines AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    department AS pool,
    COUNT(*) AS pool_line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS pool_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department IN ({{ pool_list }})
  GROUP BY billing_month, billing_currency, department

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    department AS pool,
    COUNT(*) AS pool_line_count,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS pool_cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE department IN ({{ pool_list }})
  GROUP BY billing_month, billing_currency, department
),

receivers AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    COUNT(*) AS receiver_count,
    SUM(direct_cost) AS receiver_direct_cost
  FROM {{ ds }}.mart_department_monthly
  WHERE NOT is_unallocated
    AND NOT is_unspread_pool
    AND direct_cost > 0
  GROUP BY billing_month, billing_currency, cost_metric
)

SELECT
  l.billing_month,
  l.billing_currency,
  l.cost_metric,
  l.pool,
  p.pool_method,
  l.pool_line_count,
  l.pool_cost,
  COALESCE(r.receiver_count, 0) AS receiver_count,
  CAST(
    CASE
      WHEN r.receiver_count IS NULL THEN 0
      WHEN p.pool_method = 'even' THEN r.receiver_count
      ELSE r.receiver_direct_cost
    END AS {{ MONEY }}
  ) AS allocation_base,
  r.receiver_count IS NOT NULL AS is_spread,
  {{ lit(rules_version) }} AS rules_version
FROM pool_lines AS l
INNER JOIN pools AS p
  ON p.pool = l.pool
LEFT JOIN receivers AS r
  ON r.billing_month = l.billing_month
  AND r.billing_currency = l.billing_currency
  AND r.cost_metric = l.cost_metric
