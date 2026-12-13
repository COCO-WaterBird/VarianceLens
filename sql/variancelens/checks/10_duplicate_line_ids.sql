-- Duplicate ingestion: the same billing line (same source line id) appears more
-- than once, e.g. an export file delivered twice. Lines are never dropped and
-- equal amounts never count as duplicates (FOCUS defines no row identifier);
-- only a repeated source line id does. Lines without a line id (the GCP native
-- export) cannot be checked this way, and the count of them is shown.
SELECT
  'duplicate_line_ids' AS check_name,
  'error' AS severity,
  COALESCE(SUM(n - 1), 0) = 0 AS passed,
  CONCAT(
    CAST(COALESCE(SUM(n - 1), 0) AS {{ STRING }}), ' repeated lines (',
    CAST(COUNT(*) AS {{ STRING }}), ' line ids); ',
    CAST((SELECT COUNT(*) FROM {{ ds }}.stg_billing WHERE line_id IS NULL) AS {{ STRING }}),
    ' lines without a line id not checked'
  ) AS observed,
  '0 repeated lines' AS expected,
  'A billing line was ingested more than once (usually a file delivered twice). Totals would be double counted: replace the source file and run make rebuild.' AS detail
FROM (
  SELECT
    source_system,
    line_id,
    COUNT(*) AS n
  FROM {{ ds }}.stg_billing
  WHERE line_id IS NOT NULL
  GROUP BY source_system, line_id
  HAVING COUNT(*) > 1
) AS repeated
