-- Department cost per month after spreading the shared pools (REQ-007, G-09).
-- Grain: billing_month x billing_currency x cost_metric x department.
-- BilledCost and EffectiveCost are separate rows and each is spread on its own.
--
-- Each pool in shared_costs ({{ pool_list }}) is spread on its own over the
-- receiving departments: every department except the pools and
-- {{ unallocated }} whose direct cost in the month and metric is positive (a
-- department with net credits receives nothing). Per pool:
--
--   proportional_to_direct: share = pool x department direct cost / sum of
--                           receivers' direct cost
--   even:                   share = pool / number of receivers
--
-- and shared_allocated is the sum over the pools. {{ unallocated }} keeps its
-- own row, receives no shared cost and shows its share of the month, so
-- tagging gaps stay visible. A pool's row disappears once spread; when nobody
-- can receive it (no receiver that month) it stays as its own row. Month
-- totals are preserved: SUM(total_cost) = SUM(direct cost) up to the 9-decimal
-- rounding of each share, checked by cost_reconciliation and, per pool, by
-- shared_pools_distributed. correction_cost is the part of direct_cost from
-- ChargeClass 'Correction' lines (charges for an earlier period billed now);
-- variance analysis keeps it out of the current month and reports it
-- separately (REQ-009).
CREATE OR REPLACE TABLE {{ ds }}.mart_department_monthly AS
WITH direct AS (
  SELECT
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    department,
    COUNT(*) AS line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS direct_cost,
    CAST(SUM(CASE WHEN charge_class = 'Correction' THEN billed_cost ELSE 0 END) AS {{ MONEY }}) AS correction_cost
  FROM {{ ds }}.mart_cost_allocated
  GROUP BY billing_month, billing_currency, department

  UNION ALL

  SELECT
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    department,
    COUNT(*) AS line_count,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS direct_cost,
    CAST(SUM(CASE WHEN charge_class = 'Correction' THEN effective_cost ELSE 0 END) AS {{ MONEY }}) AS correction_cost
  FROM {{ ds }}.mart_cost_allocated
  GROUP BY billing_month, billing_currency, department
),

pools AS (
{%- for p in pools %}
  SELECT {{ lit(p.name) }} AS pool, {{ lit(p.method) }} AS pool_method
  {%- if not loop.last %}
  UNION ALL
  {%- endif %}
{%- endfor %}
),

receivers AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    department,
    direct_cost
  FROM direct
  WHERE department NOT IN ({{ pool_list }}, {{ lit(unallocated) }})
    AND direct_cost > 0
),

bases AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    SUM(direct_cost) AS proportional_base,
    COUNT(*) AS receiver_count
  FROM receivers
  GROUP BY billing_month, billing_currency, cost_metric
),

pool_costs AS (
  SELECT
    d.billing_month,
    d.billing_currency,
    d.cost_metric,
    p.pool_method,
    d.direct_cost AS pool_cost
  FROM direct AS d
  INNER JOIN pools AS p
    ON p.pool = d.department
),

shares AS (
  SELECT
    r.billing_month,
    r.billing_currency,
    r.cost_metric,
    r.department,
    SUM(
      CASE
        WHEN c.pool_method = 'even' THEN CAST(c.pool_cost / b.receiver_count AS {{ MONEY }})
        ELSE CAST(c.pool_cost * r.direct_cost / b.proportional_base AS {{ MONEY }})
      END
    ) AS shared_allocated
  FROM receivers AS r
  INNER JOIN bases AS b
    ON b.billing_month = r.billing_month
    AND b.billing_currency = r.billing_currency
    AND b.cost_metric = r.cost_metric
  INNER JOIN pool_costs AS c
    ON c.billing_month = r.billing_month
    AND c.billing_currency = r.billing_currency
    AND c.cost_metric = r.cost_metric
  GROUP BY r.billing_month, r.billing_currency, r.cost_metric, r.department
),

months AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    SUM(direct_cost) AS month_total
  FROM direct
  GROUP BY billing_month, billing_currency, cost_metric
),

spread AS (
  SELECT
    d.billing_month,
    d.billing_currency,
    d.cost_metric,
    d.department,
    d.line_count,
    d.direct_cost,
    d.correction_cost,
    CAST(COALESCE(s.shared_allocated, 0) AS {{ MONEY }}) AS shared_allocated,
    d.department IN ({{ pool_list }}) AS is_pool,
    m.month_total
  FROM direct AS d
  INNER JOIN months AS m
    ON m.billing_month = d.billing_month
    AND m.billing_currency = d.billing_currency
    AND m.cost_metric = d.cost_metric
  LEFT JOIN shares AS s
    ON s.billing_month = d.billing_month
    AND s.billing_currency = d.billing_currency
    AND s.cost_metric = d.cost_metric
    AND s.department = d.department
  LEFT JOIN bases AS b
    ON b.billing_month = d.billing_month
    AND b.billing_currency = d.billing_currency
    AND b.cost_metric = d.cost_metric
  -- a pool leaves once spread; it stays only in a month with no receiver
  WHERE d.department NOT IN ({{ pool_list }}) OR b.receiver_count IS NULL
)

SELECT
  billing_month,
  billing_currency,
  cost_metric,
  department,
  line_count,
  direct_cost,
  correction_cost,
  shared_allocated,
  CAST(direct_cost + shared_allocated AS {{ MONEY }}) AS total_cost,
  CASE
    WHEN month_total = 0 THEN NULL
    ELSE CAST((direct_cost + shared_allocated) / month_total AS {{ MONEY }})
  END AS share_of_month_total,
  department = {{ lit(unallocated) }} AS is_unallocated,
  is_pool AS is_unspread_pool,
  {{ lit(rules_version) }} AS rules_version
FROM spread
