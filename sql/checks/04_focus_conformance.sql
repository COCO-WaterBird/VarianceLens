-- Minimal FOCUS 1.0 conformance on the unified table (the full check is
-- focus_validator in CI): allowed ChargeCategory values and a single currency.
SELECT
  'focus_conformance' AS check_name,
  'error' AS severity,
  SUM(CASE WHEN charge_category NOT IN ('Usage', 'Purchase', 'Tax', 'Credit', 'Adjustment') THEN 1 ELSE 0 END) = 0
    AND COUNT(DISTINCT billing_currency) = 1 AS passed,
  CONCAT(CAST(SUM(CASE WHEN charge_category NOT IN ('Usage', 'Purchase', 'Tax', 'Credit', 'Adjustment') THEN 1 ELSE 0 END) AS {{ STRING }}),
         ' bad ChargeCategory; currencies=', CAST(COUNT(DISTINCT billing_currency) AS {{ STRING }})) AS observed,
  '0 bad ChargeCategory; 1 currency' AS expected,
  'A second currency needs FX conversion before allocation.' AS detail
FROM {{ mart }}.stg_billing
