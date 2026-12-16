-- Every raw table holds exactly what the last load wrote (raw_load_manifest) and
-- is not empty. A short or missing table usually means it expired in the
-- BigQuery sandbox (60 days) or a load was interrupted. The Cloudability-format
-- export (REQ-019) is optional: without a file it is empty and has no manifest
-- row, which passes and is left out of the observed text.
WITH counts AS (
  SELECT 'raw_focus_billing' AS table_name, FALSE AS is_optional, COUNT(*) AS n FROM {{ ds }}.raw_focus_billing
  UNION ALL
  SELECT 'raw_gcp_billing_export' AS table_name, FALSE AS is_optional, COUNT(*) AS n
  FROM {{ ds }}.raw_gcp_billing_export
  UNION ALL
  SELECT 'raw_cloudability_costs' AS table_name, TRUE AS is_optional, COUNT(*) AS n
  FROM {{ ds }}.raw_cloudability_costs
  UNION ALL
  SELECT 'raw_budget' AS table_name, FALSE AS is_optional, COUNT(*) AS n FROM {{ ds }}.raw_budget
),

joined AS (
  SELECT
    c.table_name,
    c.n,
    m.row_count
  FROM counts AS c
  LEFT JOIN {{ ds }}.raw_load_manifest AS m ON m.table_name = c.table_name
  -- an optional source that was not loaded: empty and unrecorded is correct
  WHERE NOT (c.is_optional AND m.row_count IS NULL AND c.n = 0)
)

SELECT
  'raw_row_counts' AS check_name,
  'error' AS severity,
  SUM(CASE WHEN row_count IS NOT NULL AND n = row_count AND n > 0 THEN 0 ELSE 1 END) = 0 AS passed,
  STRING_AGG(
    CONCAT(table_name, '=', CAST(n AS {{ STRING }}), '/', COALESCE(CAST(row_count AS {{ STRING }}), '?')),
    ' ' ORDER BY table_name
  ) AS observed,
  'rows = rows in raw_load_manifest, and > 0' AS expected,
  'A short, empty or unrecorded table: run make rebuild (BigQuery sandbox tables expire after 60 days).' AS detail
FROM joined
