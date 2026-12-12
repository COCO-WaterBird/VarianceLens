-- Tagging hygiene: how much cost no rule could place, and where it comes from.
CREATE OR REPLACE TABLE {{ mart }}.mart_unallocated AS
WITH totals AS (
  SELECT billing_month,
         SUM(effective_cost) AS total_cost,
         SUM(CASE WHEN department = {{ lit(unallocated) }} THEN effective_cost ELSE 0 END) AS unallocated_cost,
         SUM(CASE WHEN department = {{ lit(pool) }} THEN effective_cost ELSE 0 END)        AS shared_pool_cost
  FROM {{ mart }}.mart_cost_allocated
  GROUP BY billing_month
),
by_account AS (
  SELECT billing_month, provider_name, sub_account_name, SUM(effective_cost) AS cost
  FROM {{ mart }}.mart_cost_allocated
  WHERE department = {{ lit(unallocated) }}
  GROUP BY billing_month, provider_name, sub_account_name
)
SELECT
  t.billing_month,
  ROUND(t.total_cost, 2)                                       AS total_cost,
  ROUND(t.unallocated_cost, 2)                                 AS unallocated_cost,
  ROUND(100 * t.unallocated_cost / NULLIF(t.total_cost, 0), 1) AS unallocated_pct,
  ROUND(t.shared_pool_cost, 2)                                 AS shared_pool_cost,
  ROUND(100 * t.shared_pool_cost / NULLIF(t.total_cost, 0), 1) AS shared_pool_pct,
  a.provider_name                                              AS top_provider,
  a.sub_account_name                                           AS top_sub_account,
  ROUND(a.cost, 2)                                             AS top_sub_account_cost,
  a.account_rank
FROM totals AS t
LEFT JOIN (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY billing_month ORDER BY cost DESC, sub_account_name) AS account_rank
  FROM by_account
) AS a
  ON a.billing_month = t.billing_month AND a.account_rank <= 5
