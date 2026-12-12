-- The month being reported has data, and the month is complete (data up to
-- its last day). A partial month would make every department look under budget.
SELECT
  'report_month_complete' AS check_name,
  'error' AS severity,
  COUNT(*) > 0 AND MAX(charge_date) >= {{ add_days('MIN(billing_period_end)', -1) }} AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines; last charge date ',
         COALESCE(CAST(MAX(charge_date) AS {{ STRING }}), 'none')) AS observed,
  CONCAT('> 0 lines covering all of ', {{ lit(month) }}) AS expected,
  'If incomplete: wait for the billing export to settle, then rerun.' AS detail
FROM {{ mart }}.stg_billing
WHERE billing_month = {{ lit(month) }}
