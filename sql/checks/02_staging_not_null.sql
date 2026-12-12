-- Key fields are never NULL after staging.
SELECT
  'staging_key_fields_not_null' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' rows with a NULL key field') AS observed,
  '0 rows' AS expected,
  'Columns: provider_name, service_name, service_category, charge_category, charge_date, billing_month, effective_cost, billing_currency' AS detail
FROM {{ mart }}.stg_billing
WHERE provider_name IS NULL OR service_name IS NULL OR service_category IS NULL
   OR charge_category IS NULL OR charge_date IS NULL OR billing_month IS NULL
   OR effective_cost IS NULL OR billing_currency IS NULL
