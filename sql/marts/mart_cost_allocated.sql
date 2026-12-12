-- Every staged cost line assigned to exactly one department by the ordered
-- rules in config/allocation_rules.yaml (compiled by allocate.py into the
-- CASE expressions below), aggregated to day x account x service x department.
CREATE OR REPLACE TABLE {{ mart }}.mart_cost_allocated AS
WITH assigned AS (
  SELECT
    s.*,
    {{ department_case }} AS department,
    {{ rule_case }} AS allocation_rule
  FROM {{ mart }}.stg_billing AS s
)
SELECT
  billing_month,
  charge_date,
  source_system,
  provider_name,
  sub_account_name,
  service_name,
  service_category,
  department,
  allocation_rule,
  rules_version,
  COUNT(*)            AS line_count,
  SUM(billed_cost)    AS billed_cost,
  SUM(effective_cost) AS effective_cost,
  SUM(list_cost)      AS list_cost
FROM assigned
GROUP BY billing_month, charge_date, source_system, provider_name, sub_account_name,
         service_name, service_category, department, allocation_rule, rules_version
