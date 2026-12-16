-- Looker Studio: what data the dashboard shows and when it was loaded (REQ-018,
-- every page's "data as of" line). Grain: one row per raw table in the load
-- manifest. Billing tables also give their first and last billing month and
-- staged line count, so a reader sees how far the data reaches; the budget
-- gives its row count only. Read-only view of the manifest and stg_billing.
CREATE OR REPLACE VIEW {{ ds }}.rpt_data_freshness AS
WITH billing AS (
  SELECT
    CASE source_system
      WHEN 'FOCUS' THEN 'raw_focus_billing'
      WHEN 'CLOUDABILITY' THEN 'raw_cloudability_costs'
      ELSE 'raw_gcp_billing_export'
    END AS table_name,
    MIN(billing_month) AS first_billing_month,
    MAX(billing_month) AS last_billing_month,
    COUNT(*) AS staged_lines
  FROM {{ ds }}.stg_billing
  GROUP BY source_system
)
SELECT
  m.table_name,
  m.source_file,
  m.data_source,
  m.row_count,
  m.loaded_at,
  b.first_billing_month,
  b.last_billing_month,
  b.staged_lines
FROM {{ ds }}.raw_load_manifest AS m
LEFT JOIN billing AS b
  ON b.table_name = m.table_name
