-- Every staged line with exactly one department (REQ-007): the ordered rules
-- of config/allocation_rules.yaml, compiled by variancelens.transform.allocate
-- into the CASE expressions below; the first matching rule wins, a line no rule
-- matches goes to {{ unallocated }}. Grain: one row per stg_billing line, so any
-- line can be traced to the rule and the rules version that placed it.
-- Tags are read from the JSON tags column into normalised tag_<key> columns.
CREATE OR REPLACE TABLE {{ ds }}.mart_cost_allocated AS
WITH tagged AS (
  SELECT
    s.*
    {%- for item in tag_selects %},
    {{ item }}
    {%- endfor %}
  FROM {{ ds }}.stg_billing AS s
)

SELECT
  t.*,
  {{ department_case }} AS department,
  {{ rule_case }} AS allocation_rule,
  {{ lit(rules_version) }} AS rules_version
FROM tagged AS t
