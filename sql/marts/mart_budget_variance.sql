-- Actual vs. budget per department and month, plus month-over-month change.
-- Numbers are rounded here (money to cents, percentages to 0.1) so the values
-- handed to the LLM are exactly the values stored in the warehouse.
CREATE OR REPLACE TABLE {{ mart }}.mart_budget_variance AS
WITH actual AS (
  SELECT billing_month, department, total_cost, direct_cost, shared_allocated
  FROM {{ mart }}.mart_department_monthly
  WHERE NOT is_unallocated
),
budget AS (
  SELECT month AS billing_month, department, budget_usd
  FROM {{ raw }}.budget
),
months AS (
  SELECT DISTINCT billing_month FROM actual
),
joined AS (
  SELECT
    COALESCE(a.billing_month, b.billing_month)  AS billing_month,
    COALESCE(a.department, b.department)        AS department,
    COALESCE(a.total_cost, 0)                   AS actual_cost,
    COALESCE(a.direct_cost, 0)                  AS direct_cost,
    COALESCE(a.shared_allocated, 0)             AS shared_allocated,
    b.budget_usd                                AS budget
  FROM actual AS a
  FULL OUTER JOIN budget AS b
    ON a.billing_month = b.billing_month AND a.department = b.department
  -- keep budget-only rows only for months we have actuals for
  WHERE COALESCE(a.billing_month, b.billing_month) IN (SELECT billing_month FROM months)
),
with_history AS (
  SELECT
    *,
    LAG(actual_cost) OVER (PARTITION BY department ORDER BY billing_month) AS prior_month_cost,
    AVG(actual_cost) OVER (PARTITION BY department ORDER BY billing_month
                           ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING)  AS trailing_3m_avg
  FROM joined
)
SELECT
  billing_month,
  department,
  ROUND(actual_cost, 2)                                       AS actual_cost,
  ROUND(direct_cost, 2)                                       AS direct_cost,
  ROUND(shared_allocated, 2)                                  AS shared_allocated,
  ROUND(budget, 2)                                            AS budget,
  ROUND(actual_cost - budget, 2)                              AS variance_amount,
  ROUND(100 * (actual_cost - budget) / NULLIF(budget, 0), 1)  AS variance_pct,
  ROUND(prior_month_cost, 2)                                  AS prior_month_cost,
  ROUND(actual_cost - prior_month_cost, 2)                    AS mom_change_amount,
  ROUND(100 * (actual_cost - prior_month_cost) / NULLIF(prior_month_cost, 0), 1) AS mom_change_pct,
  ROUND(trailing_3m_avg, 2)                                   AS trailing_3m_avg,
  ROUND(100 * actual_cost / NULLIF(budget, 0), 1)             AS budget_utilization_pct
FROM with_history
