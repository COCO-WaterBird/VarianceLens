-- Fields every report figure depends on are never NULL after staging. A NULL
-- here would drop the line from a grouping or a total without anyone noticing.
SELECT
  'staging_key_fields_not_null' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines with a NULL key field') AS observed,
  '0 lines' AS expected,
  'Key fields: provider_name, service_name, service_category, charge_category, charge_period_start, billing_period_start, billing_month, billing_currency, billed_cost, effective_cost. Usually the provider changed the export; fix the source or the staging map.' AS detail
FROM {{ ds }}.stg_billing
WHERE provider_name IS NULL
  OR service_name IS NULL
  OR service_category IS NULL
  OR charge_category IS NULL
  OR charge_period_start IS NULL
  OR billing_period_start IS NULL
  OR billing_month IS NULL
  OR billing_currency IS NULL
  OR billed_cost IS NULL
  OR effective_cost IS NULL
