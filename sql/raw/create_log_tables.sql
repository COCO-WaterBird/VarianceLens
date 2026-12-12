-- Append-only log tables written by the pipeline itself. Created if missing,
-- never truncated by load.py.
CREATE TABLE IF NOT EXISTS {{ raw }}.llm_usage (
  run_id             {{ STRING }},
  call_id            {{ STRING }},
  called_at          TIMESTAMP,
  report_month       {{ STRING }},
  attempt            {{ INT }},
  model              {{ STRING }},
  prompt_version     {{ STRING }},
  input_sha256       {{ STRING }},
  input_chars        {{ INT }},
  prompt_tokens      {{ INT }},
  completion_tokens  {{ INT }},
  total_tokens       {{ INT }},
  cost_usd           {{ FLOAT }},
  latency_ms         {{ INT }},
  status             {{ STRING }},
  error              {{ STRING }},
  output_text        {{ STRING }}
);
CREATE TABLE IF NOT EXISTS {{ raw }}.ai_summaries (
  run_id             {{ STRING }},
  created_at         TIMESTAMP,
  report_month       {{ STRING }},
  status             {{ STRING }},
  model              {{ STRING }},
  prompt_version     {{ STRING }},
  attempts           {{ INT }},
  verified           {{ BOOL }},
  numbers_checked    {{ INT }},
  numbers_matched    {{ INT }},
  headline           {{ STRING }},
  summary_json       {{ STRING }},
  report_markdown    {{ STRING }}
)
