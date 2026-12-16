-- No cloud's month is counted twice (REQ-019). A Cloudability cost report is
-- usually built from the same cloud bills VarianceLens can load directly
-- (FOCUS or the GCP export), so a provider and billing month present both in
-- the Cloudability-format export and in another source would double the
-- cost. Provider names are compared after the provider_names map of
-- config/cloudability_import.yaml. Passes when no export was loaded.
WITH sources AS (
  SELECT DISTINCT
    billing_month,
    provider_name,
    source_system = 'CLOUDABILITY' AS is_cloudability
  FROM {{ ds }}.stg_billing
),

overlap AS (
  SELECT
    billing_month,
    provider_name
  FROM sources
  GROUP BY billing_month, provider_name
  HAVING COUNT(DISTINCT is_cloudability) = 2
)

SELECT
  'cloudability_overlap' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(
    CAST(COUNT(*) AS {{ STRING }}),
    ' provider-months in both the Cloudability export and another source',
    -- CASE, not COALESCE: DuckDB's CONCAT skips NULLs where BigQuery's returns NULL
    CASE WHEN COUNT(*) > 0 THEN CONCAT('; first: ', MIN(CONCAT(billing_month, ' ', provider_name))) ELSE '' END
  ) AS observed,
  '0 provider-months' AS expected,
  'The same cloud and month would be counted twice. Remove those rows from cloudability_costs.csv or the other source file, then make rebuild. If the vendor names differ only in spelling, fix provider_names in config/cloudability_import.yaml.' AS detail
FROM overlap
