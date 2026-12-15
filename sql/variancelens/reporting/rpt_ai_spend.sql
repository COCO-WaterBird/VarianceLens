-- Looker Studio: AI services in the bill per month (REQ-018, dashboard page AI
-- spend). Grain: billing_month x billing_currency x cost_metric x
-- provider_name x service_name x department (mart_ai_spend). Billed cloud AI
-- only: VarianceLens's own estimated LLM usage is not in the warehouse tables
-- (it lives in runs/variancelens/llm_usage.jsonl) and is never added to it.
-- token_quantity counts only lines priced in tokens (token_lines).
CREATE OR REPLACE VIEW {{ ds }}.rpt_ai_spend AS
SELECT
  CAST(CONCAT(billing_month, '-01') AS DATE) AS month_start,
  billing_month,
  billing_currency,
  cost_metric,
  provider_name,
  service_name,
  department,
  line_count,
  cost,
  CAST(token_lines AS {{ INT }}) AS token_lines,
  token_quantity
FROM {{ ds }}.mart_ai_spend
