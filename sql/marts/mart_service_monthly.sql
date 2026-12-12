-- Cost by provider, service category and service per month, with list-price
-- savings. The FOCUS Use Case Library questions "what is my cost by service /
-- by sub-account" and "how much did negotiated discounts save" answered on our
-- unified table.
CREATE OR REPLACE TABLE {{ mart }}.mart_service_monthly AS
SELECT
  billing_month,
  provider_name,
  service_category,
  service_name,
  ROUND(SUM(billed_cost), 2)                   AS billed_cost,
  ROUND(SUM(effective_cost), 2)                AS effective_cost,
  ROUND(SUM(list_cost), 2)                     AS list_cost,
  ROUND(SUM(list_cost) - SUM(effective_cost), 2) AS savings_vs_list
FROM {{ mart }}.mart_cost_allocated
GROUP BY billing_month, provider_name, service_category, service_name
