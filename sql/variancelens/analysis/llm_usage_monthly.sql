-- VarianceLens's own LLM spend in one calendar month (REQ-011): one row per
-- model, prompt name and prompt version, from raw_llm_usage (the usage log
-- runs/variancelens/llm_usage.jsonl, loaded by variancelens.ingest.llm_usage).
-- The month is the UTC month of called_at: when the money was spent, not the
-- report month the call was for. Refused calls (a cap reached before the call)
-- are counted but carry no tokens and no cost. A query, not a table: the log
-- is outside data/sample/ and is loaded only on request.
SELECT
  model,
  prompt_name,
  prompt_version,
  COUNT(*) AS calls,
  SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok_calls,
  SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_calls,
  SUM(CASE WHEN status = 'refused_budget' THEN 1 ELSE 0 END) AS refused_calls,
  SUM(prompt_tokens) AS prompt_tokens,
  SUM(completion_tokens) AS completion_tokens,
  SUM(total_tokens) AS total_tokens,
  CAST(SUM(cost_usd) AS {{ MONEY }}) AS cost_usd
FROM {{ ds }}.raw_llm_usage
WHERE {{ month_str('called_at') }} = {{ lit(month) }}
GROUP BY model, prompt_name, prompt_version
ORDER BY cost_usd DESC, total_tokens DESC, model, prompt_name, prompt_version
