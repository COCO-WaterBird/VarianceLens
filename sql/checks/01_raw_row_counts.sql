-- Every raw table holds exactly what the last load wrote (finops_raw.load_manifest),
-- billing has at least one line, and every table the data source must supply
-- is non-empty (synthetic-demo: all three; focus-gcp: billing only -- it has no
-- GCP native export and no budget).
WITH counts AS (
  SELECT 'focus_billing' AS table_name, COUNT(*) AS n FROM {{ raw }}.focus_billing
  UNION ALL
  SELECT 'gcp_billing_export' AS table_name, COUNT(*) AS n FROM {{ raw }}.gcp_billing_export
  UNION ALL
  SELECT 'budget' AS table_name, COUNT(*) AS n FROM {{ raw }}.budget
),
joined AS (
  SELECT c.table_name, c.n, m.row_count, m.required_nonempty, m.data_source
  FROM counts AS c
  LEFT JOIN {{ raw }}.load_manifest AS m ON m.table_name = c.table_name
)
SELECT
  'raw_row_counts' AS check_name,
  'error'          AS severity,
  SUM(CASE WHEN row_count IS NOT NULL AND n = row_count AND (n > 0 OR NOT required_nonempty)
           THEN 0 ELSE 1 END) = 0
    AND SUM(CASE WHEN table_name IN ('focus_billing', 'gcp_billing_export') THEN n ELSE 0 END) > 0 AS passed,
  CONCAT(MAX(data_source), ': ',
         STRING_AGG(CONCAT(table_name, '=', CAST(n AS {{ STRING }}), '/',
                           COALESCE(CAST(row_count AS {{ STRING }}), '?')), ' ' ORDER BY table_name)) AS observed,
  'rows = rows loaded (manifest); billing > 0; required tables > 0' AS expected,
  'If a count is short or ?: rerun load (tables may have expired in the BigQuery sandbox).' AS detail
FROM joined
