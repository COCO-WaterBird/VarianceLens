-- FOCUS CAU-EffectiveCost-C-020-C: a commitment Purchase has EffectiveCost 0;
-- its cost reaches EffectiveCost through the covered usage and the unused
-- remainder. Otherwise the purchase would be counted twice in effective cost.
-- The FOCUS validator skips this rule (dynamic); on our own data it is checkable.
SELECT
  'commitment_purchase_effective_zero' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines') AS observed,
  '0 lines' AS expected,
  'Commitment Purchase line with EffectiveCost <> 0 (FOCUS CAU-EffectiveCost-C-020-C). Effective cost would double-count the commitment.' AS detail
FROM {{ ds }}.stg_billing
WHERE charge_category = 'Purchase'
  AND commitment_discount_id IS NOT NULL
  AND effective_cost <> 0
