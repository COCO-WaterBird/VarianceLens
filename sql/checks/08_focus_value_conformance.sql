-- Raw FOCUS values outside the FOCUS 1.0 allowed values (warning only).
-- Staging matches ChargeCategory case-insensitively, so 'usage' still counts as
-- Usage; ServiceCategory is passed through as delivered (e.g. 'GCP' in the
-- FOCUS sample's Google Cloud rows), which means category-based allocation
-- rules do not apply to those lines. The raw table is never modified.
SELECT
  'focus_value_conformance' AS check_name,
  'warn' AS severity,
  SUM(CASE WHEN bad_charge OR bad_service THEN 1 ELSE 0 END) = 0 AS passed,
  CONCAT(CAST(SUM(CASE WHEN bad_charge THEN 1 ELSE 0 END) AS {{ STRING }}),
         ' rows with a non-FOCUS ChargeCategory spelling; ',
         CAST(SUM(CASE WHEN bad_service THEN 1 ELSE 0 END) AS {{ STRING }}),
         ' rows with a non-FOCUS ServiceCategory') AS observed,
  '0 rows' AS expected,
  'Values are used as delivered (ChargeCategory case-insensitively). Ask the data provider to fix the export, or add an allocation rule that does not depend on ServiceCategory.' AS detail
FROM (
  SELECT
    COALESCE(ChargeCategory, '') NOT IN ('Usage', 'Purchase', 'Tax', 'Credit', 'Adjustment') AS bad_charge,
    COALESCE(ServiceCategory, '') NOT IN (
      'AI and Machine Learning', 'Analytics', 'Business Applications', 'Compute', 'Databases',
      'Developer Tools', 'Multicloud', 'Identity', 'Integration', 'Internet of Things',
      'Management and Governance', 'Media', 'Migration', 'Mobile', 'Networking', 'Security',
      'Storage', 'Web', 'Other') AS bad_service
  FROM {{ raw }}.focus_billing
) AS v
