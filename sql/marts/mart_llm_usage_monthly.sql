-- The reporter's own AI spend, shown next to the cloud spend it explains.
CREATE OR REPLACE VIEW {{ mart }}.mart_llm_usage_monthly AS
SELECT
  report_month,
  model,
  prompt_version,
  COUNT(*)                     AS calls,
  SUM(prompt_tokens)           AS prompt_tokens,
  SUM(completion_tokens)       AS completion_tokens,
  SUM(total_tokens)            AS total_tokens,
  ROUND(SUM(cost_usd), 6)      AS cost_usd,
  SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS successful_calls
FROM {{ raw }}.llm_usage
GROUP BY report_month, model, prompt_version
