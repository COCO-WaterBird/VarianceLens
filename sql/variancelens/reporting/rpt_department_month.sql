-- Looker Studio: department cost and budget per month (REQ-018, dashboard
-- pages Overview and Departments). Grain: billing_month x billing_currency x
-- cost_metric x department, every month from the first to the last in the
-- data (mart_budget_variance). BilledCost and EffectiveCost are separate rows:
-- every chart must filter one cost_metric (docs/looker_studio.md), never add
-- the two. month_start is a DATE for Looker's date controls. No figure is new:
-- direct and shared cost come from mart_department_monthly, everything else
-- from mart_budget_variance; budget_status only names the sign of the variance
-- (findings and their thresholds stay in the report).
CREATE OR REPLACE VIEW {{ ds }}.rpt_department_month AS
SELECT
  CAST(CONCAT(b.billing_month, '-01') AS DATE) AS month_start,
  b.billing_month,
  b.billing_currency,
  b.cost_metric,
  b.department,
  b.is_unallocated,
  CAST(COALESCE(d.direct_cost, 0) AS {{ MONEY }}) AS direct_cost,
  CAST(COALESCE(d.shared_allocated, 0) AS {{ MONEY }}) AS shared_allocated,
  b.total_cost,
  b.correction_cost,
  b.actual_cost,
  b.budget,
  b.variance_amount,
  b.variance_pct,
  CASE
    WHEN b.budget IS NULL THEN 'no budget'
    WHEN b.variance_amount > 0 THEN 'over budget'
    WHEN b.variance_amount < 0 THEN 'under budget'
    ELSE 'on budget'
  END AS budget_status,
  b.prior_month_cost,
  b.mom_change_amount,
  b.mom_change_pct,
  CAST(COALESCE(d.share_of_month_total, 0) AS {{ MONEY }}) AS share_of_month_total
FROM {{ ds }}.mart_budget_variance AS b
LEFT JOIN {{ ds }}.mart_department_monthly AS d
  ON d.billing_month = b.billing_month
  AND d.billing_currency = b.billing_currency
  AND d.cost_metric = b.cost_metric
  AND d.department = b.department
