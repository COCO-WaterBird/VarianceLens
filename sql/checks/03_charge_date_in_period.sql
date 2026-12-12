-- Every charge falls inside its billing period [start, end).
SELECT
  'charge_date_in_billing_period' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' rows outside their billing period') AS observed,
  '0 rows' AS expected,
  'Late-arriving or mis-dated lines; inspect stg_billing for these rows before sending.' AS detail
FROM {{ mart }}.stg_billing
WHERE charge_date < billing_period_start OR charge_date >= billing_period_end
