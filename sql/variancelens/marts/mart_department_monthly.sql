-- Department cost per month after spreading the shared pool (REQ-007).
-- Grain: billing_month x billing_currency x cost_metric x department.
-- BilledCost and EffectiveCost are separate rows and each is spread on its own:
--
--   shared_allocated = pool x department direct cost / sum of direct cost of
--                      all departments (not the pool, not {{ unallocated }})
--
-- {{ unallocated }} keeps its own row, receives no shared cost and shows its
-- share of the month, so tagging gaps stay visible. The pool row disappears
-- once spread; when nobody can receive it (no department has cost) it stays as
-- its own row. Month totals are preserved: SUM(total_cost) = SUM(direct cost)
-- up to the 9-decimal rounding of each share, checked by cost_reconciliation.
-- correction_cost is the part of direct_cost from ChargeClass 'Correction'
-- lines (charges for an earlier period billed now); variance analysis keeps it
-- out of the current month and reports it separately (REQ-009).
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

months AS (
  SELECT
    billing_month,
    billing_currency,
    cost_metric,
    SUM(CASE WHEN department = {{ lit(pool) }} THEN direct_cost ELSE 0 END) AS shared_pool,
    SUM(
      CASE WHEN department NOT IN ({{ lit(pool) }}, {{ lit(unallocated) }}) THEN direct_cost ELSE 0 END
    ) AS allocation_base,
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
    CASE
      WHEN d.department IN ({{ lit(pool) }}, {{ lit(unallocated) }}) OR m.allocation_base = 0
        THEN CAST(0 AS {{ MONEY }})
      ELSE CAST(m.shared_pool * d.direct_cost / m.allocation_base AS {{ MONEY }})
    END AS shared_allocated,
    m.month_total
  FROM direct AS d
  INNER JOIN months AS m
    ON m.billing_month = d.billing_month
    AND m.billing_currency = d.billing_currency
    AND m.cost_metric = d.cost_metric
  WHERE d.department <> {{ lit(pool) }} OR m.allocation_base = 0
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
  department = {{ lit(pool) }} AS is_unspread_pool,
  {{ lit(rules_version) }} AS rules_version
FROM spread
