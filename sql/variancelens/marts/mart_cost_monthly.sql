-- Mart: cost per billing month, source, sub-account, service, charge category
-- and charge class, before allocation (REQ-004). Every cost metric is summed on
-- its own and never added to another; the currency is part of the grain so
-- amounts in different currencies are never summed together.
--
-- charge_class stays in the grain so later marts can keep corrections to
-- earlier periods apart from current spend (gap analysis G-06).
CREATE OR REPLACE TABLE {{ ds }}.mart_cost_monthly AS
SELECT
  billing_month,
  billing_currency,
  source_system,
  provider_name,
  sub_account_id,
  sub_account_name,
  service_category,
  service_name,
  charge_category,
  charge_class,
  COUNT(*) AS line_count,
  CAST(SUM(billed_cost) AS {{ MONEY }}) AS billed_cost,
  CAST(SUM(effective_cost) AS {{ MONEY }}) AS effective_cost,
  CAST(SUM(list_cost) AS {{ MONEY }}) AS list_cost,
  CAST(SUM(contracted_cost) AS {{ MONEY }}) AS contracted_cost
FROM {{ ds }}.stg_billing
GROUP BY
  billing_month,
  billing_currency,
  source_system,
  provider_name,
  sub_account_id,
  sub_account_name,
  service_category,
  service_name,
  charge_category,
  charge_class
