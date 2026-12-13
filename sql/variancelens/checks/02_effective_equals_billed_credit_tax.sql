-- FOCUS CAU-EffectiveCost-C-017-C: EffectiveCost equals BilledCost on Tax and
-- Credit lines. A difference means the source or the mapping is wrong, and
-- billed and effective reports would disagree.
SELECT
  'effective_equals_billed_credit_tax' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines') AS observed,
  '0 lines' AS expected,
  'Tax or Credit line with EffectiveCost <> BilledCost (FOCUS CAU-EffectiveCost-C-017-C). Inspect the lines in stg_billing and the source mapping.' AS detail
FROM {{ ds }}.stg_billing
WHERE charge_category IN ('Tax', 'Credit')
  AND effective_cost <> billed_cost
