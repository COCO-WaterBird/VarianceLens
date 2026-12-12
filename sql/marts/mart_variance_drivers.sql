-- What moved? Direct cost per department x provider x service, this month vs.
-- last month, ranked by absolute change. These are the only "reasons" the LLM
-- is allowed to cite.
CREATE OR REPLACE TABLE {{ mart }}.mart_variance_drivers AS
WITH monthly AS (
  SELECT billing_month, department, provider_name, service_name, service_category,
         SUM(effective_cost) AS cost
  FROM {{ mart }}.mart_cost_allocated
  GROUP BY billing_month, department, provider_name, service_name, service_category
),
keys AS (
  SELECT DISTINCT department, provider_name, service_name, service_category FROM monthly
),
months AS (
  SELECT DISTINCT billing_month FROM monthly
),
grid AS (
  -- dense grid so a service that stopped (or started) still shows its change
  SELECT m.billing_month, k.department, k.provider_name, k.service_name, k.service_category,
         COALESCE(x.cost, 0) AS cost
  FROM months AS m
  CROSS JOIN keys AS k
  LEFT JOIN monthly AS x
    ON x.billing_month = m.billing_month AND x.department = k.department
   AND x.provider_name = k.provider_name AND x.service_name = k.service_name
   AND x.service_category = k.service_category
),
changes AS (
  SELECT
    *,
    LAG(cost) OVER (PARTITION BY department, provider_name, service_name, service_category
                    ORDER BY billing_month) AS prior_cost
  FROM grid
)
SELECT
  billing_month,
  department,
  provider_name,
  service_name,
  service_category,
  ROUND(cost, 2)                                              AS cost,
  ROUND(prior_cost, 2)                                        AS prior_cost,
  ROUND(cost - prior_cost, 2)                                 AS change_amount,
  ROUND(100 * (cost - prior_cost) / NULLIF(prior_cost, 0), 1) AS change_pct,
  ROW_NUMBER() OVER (PARTITION BY billing_month, department
                     ORDER BY ABS(cost - COALESCE(prior_cost, 0)) DESC, service_name) AS change_rank
FROM changes
WHERE prior_cost IS NOT NULL
  AND (cost <> 0 OR prior_cost <> 0)
