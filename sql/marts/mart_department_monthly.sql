-- Monthly cost per department after redistributing the shared pool.
--
-- shared_allocated = shared_pool x (department direct cost / sum of all
-- departments' direct cost). Unallocated cost keeps its own line and receives
-- no shared cost, so the month total is preserved exactly:
--   SUM(total_cost) = SUM(direct cost of every line)
CREATE OR REPLACE TABLE {{ mart }}.mart_department_monthly AS
WITH direct AS (
  SELECT billing_month, department, SUM(effective_cost) AS direct_cost
  FROM {{ mart }}.mart_cost_allocated
  GROUP BY billing_month, department
),
pool AS (
  SELECT
    billing_month,
    SUM(CASE WHEN department = {{ lit(pool) }} THEN direct_cost ELSE 0 END) AS shared_pool,
    SUM(CASE WHEN department NOT IN ({{ lit(pool) }}, {{ lit(unallocated) }}) THEN direct_cost ELSE 0 END) AS allocatable_base,
    SUM(direct_cost) AS month_total
  FROM direct
  GROUP BY billing_month
),
allocated AS (
  SELECT
    d.billing_month,
    d.department,
    d.direct_cost,
    CASE
      WHEN d.department IN ({{ lit(pool) }}, {{ lit(unallocated) }}) OR p.allocatable_base = 0 THEN 0
      ELSE p.shared_pool * d.direct_cost / p.allocatable_base
    END AS shared_allocated,
    p.month_total
  FROM direct AS d
  JOIN pool AS p ON p.billing_month = d.billing_month
  -- The shared pool disappears once spread; keep it only if there was nobody to spread it over.
  WHERE d.department <> {{ lit(pool) }} OR p.allocatable_base = 0
)
SELECT
  billing_month,
  department,
  direct_cost,
  shared_allocated,
  direct_cost + shared_allocated                          AS total_cost,
  100 * (direct_cost + shared_allocated) / NULLIF(month_total, 0) AS pct_of_month_total,
  department = {{ lit(unallocated) }}                     AS is_unallocated
FROM allocated
