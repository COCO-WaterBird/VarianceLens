-- AI and machine-learning spend in the bill (REQ-011, FinOps for AI).
-- Grain: billing_month x billing_currency x cost_metric x provider_name x
-- service_name x department. A line is AI spend when its ServiceCategory is the
-- FOCUS value 'AI and Machine Learning' (GCP native rows get it from the
-- staging map). BilledCost and EffectiveCost are separate rows.
--
-- Tokens are counted only from lines whose ConsumedUnit is exactly 'Tokens'
-- (any case; '1K Tokens' and other scaled units are not counted, since their
-- quantity is not a token count); token_lines says how many lines that is, so a
-- reader can tell whether the token figure covers the whole cost
-- (token_lines = line_count) or only part of it. Costs per token are derived
-- only in the first case (variancelens.variance.ai_spend).
CREATE OR REPLACE TABLE {{ ds }}.mart_ai_spend AS
WITH ai_lines AS (
  SELECT
    billing_month,
    billing_currency,
    provider_name,
    service_name,
    department,
    billed_cost,
    effective_cost,
    COALESCE({{ regex_match('LOWER(TRIM(consumed_unit))', '^tokens?$') }}, FALSE) AS is_token_line,
    consumed_quantity
  FROM {{ ds }}.mart_cost_allocated
  WHERE service_category = 'AI and Machine Learning'
)

SELECT
  billing_month,
  billing_currency,
  'BilledCost' AS cost_metric,
  provider_name,
  service_name,
  department,
  COUNT(*) AS line_count,
  CAST(SUM(billed_cost) AS {{ MONEY }}) AS cost,
  SUM(CASE WHEN is_token_line THEN 1 ELSE 0 END) AS token_lines,
  CAST(SUM(CASE WHEN is_token_line THEN consumed_quantity ELSE 0 END) AS {{ MONEY }}) AS token_quantity
FROM ai_lines
GROUP BY billing_month, billing_currency, provider_name, service_name, department

UNION ALL

SELECT
  billing_month,
  billing_currency,
  'EffectiveCost' AS cost_metric,
  provider_name,
  service_name,
  department,
  COUNT(*) AS line_count,
  CAST(SUM(effective_cost) AS {{ MONEY }}) AS cost,
  SUM(CASE WHEN is_token_line THEN 1 ELSE 0 END) AS token_lines,
  CAST(SUM(CASE WHEN is_token_line THEN consumed_quantity ELSE 0 END) AS {{ MONEY }}) AS token_quantity
FROM ai_lines
GROUP BY billing_month, billing_currency, provider_name, service_name, department
