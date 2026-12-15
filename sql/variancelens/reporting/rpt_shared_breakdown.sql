-- Looker Studio: where each department's shared cost came from (REQ-018,
-- dashboard page Departments). Grain: billing_month x billing_currency x
-- cost_metric x department x pool x pool_provider_name x pool_service_name
-- (mart_shared_breakdown). Per department and metric shared_amount sums to
-- shared_allocated in rpt_department_month within 0.01 (check
-- shared_breakdown_reconciles).
CREATE OR REPLACE VIEW {{ ds }}.rpt_shared_breakdown AS
SELECT
  CAST(CONCAT(billing_month, '-01') AS DATE) AS month_start,
  billing_month,
  billing_currency,
  cost_metric,
  department,
  pool,
  pool_method,
  pool_provider_name,
  pool_service_name,
  pool_line_count,
  pool_service_cost,
  department_direct_cost,
  allocation_weight,
  allocation_base,
  shared_amount
FROM {{ ds }}.mart_shared_breakdown
