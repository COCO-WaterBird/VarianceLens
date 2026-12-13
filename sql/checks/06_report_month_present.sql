-- The month being reported has data, and the month is complete (data up to
-- its last day). A partial month would make every department look under
-- budget and every month-over-month change look like a drop.
--
-- Severity: a month with no data always blocks. An incomplete month blocks
-- when it would be compared with something (a budget row for the month, or
-- billing data for an earlier month). With neither -- e.g. the FOCUS sample's
-- Google Cloud rows, which cover about one day of 2024-03 -- it is a warning
-- and the report states the covered dates instead of comparing.
SELECT
  'report_month_complete' AS check_name,
  CASE
    WHEN COUNT(*) = 0 THEN 'error'
    WHEN (SELECT COUNT(*) FROM {{ raw }}.budget WHERE month = {{ lit(month) }}) > 0 THEN 'error'
    WHEN (SELECT COUNT(*) FROM {{ mart }}.stg_billing WHERE billing_month < {{ lit(month) }}) > 0 THEN 'error'
    ELSE 'warn'
  END AS severity,
  COUNT(*) > 0 AND MAX(charge_date) >= {{ add_days('MIN(billing_period_end)', -1) }} AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines; charge dates ',
         COALESCE(CAST(MIN(charge_date) AS {{ STRING }}), 'none'), ' to ',
         COALESCE(CAST(MAX(charge_date) AS {{ STRING }}), 'none')) AS observed,
  CONCAT('> 0 lines covering all of ', {{ lit(month) }}) AS expected,
  'If incomplete: wait for the billing export to settle, then rerun. Not blocking only when there is no budget and no earlier month to compare with.' AS detail
FROM {{ mart }}.stg_billing
WHERE billing_month = {{ lit(month) }}
