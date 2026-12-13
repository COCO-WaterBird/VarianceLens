-- ChargeCategory must be one of the five FOCUS values after case normalisation
-- in staging. Other values are kept (never guessed) and reported here; the line
-- is still counted in every total.
SELECT
  'charge_category_values' AS check_name,
  'warn' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines') AS observed,
  '0 lines' AS expected,
  'ChargeCategory outside Usage, Purchase, Tax, Credit, Adjustment (FOCUS). Check the source export or extend the staging map.' AS detail
FROM {{ ds }}.stg_billing
WHERE charge_category IS NULL
  OR charge_category NOT IN ('Usage', 'Purchase', 'Tax', 'Credit', 'Adjustment')
