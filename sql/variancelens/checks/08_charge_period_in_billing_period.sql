-- Every charge starts inside its billing period [start, end). Corrections are
-- exempt: FOCUS ChargeClass 'Correction' marks a charge for an earlier, closed
-- period that is billed in this one, so its charge period is outside by design.
SELECT
  'charge_period_in_billing_period' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines outside their billing period') AS observed,
  '0 lines' AS expected,
  'Mis-dated or late lines that are not marked as corrections. Inspect them in stg_billing and ask the provider before sending.' AS detail
FROM {{ ds }}.stg_billing
WHERE (charge_class IS NULL OR charge_class <> 'Correction')
  AND (charge_period_start < billing_period_start OR charge_period_start >= billing_period_end)
