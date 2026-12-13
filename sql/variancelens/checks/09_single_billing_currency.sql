-- All lines are in one billing currency. Amounts in different currencies are
-- never added together, and there is no FX conversion yet, so a second
-- currency would leave department and report totals incomplete.
SELECT
  'single_billing_currency' AS check_name,
  'error' AS severity,
  COUNT(DISTINCT billing_currency) = 1 AS passed,
  CONCAT(
    CAST(COUNT(DISTINCT billing_currency) AS {{ STRING }}), ' currencies: ',
    COALESCE(STRING_AGG(DISTINCT billing_currency, ', ' ORDER BY billing_currency), 'none')
  ) AS observed,
  '1 currency' AS expected,
  'A second currency needs FX conversion before totals can be reported; until then report each currency separately.' AS detail
FROM {{ ds }}.stg_billing
