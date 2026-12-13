-- FOCUS EffectiveCost: over a commitment's covering and covered lines (purchase,
-- used and unused), the sum of EffectiveCost equals the sum of BilledCost
-- (effectivecost.md). Checked per commitment and billing month; a gap means
-- amortization added or lost money.
SELECT
  'commitment_cost_coverage' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' commitment months') AS observed,
  '0 commitment months' AS expected,
  'Commitment where sum of EffectiveCost <> sum of BilledCost in a billing month (FOCUS EffectiveCost). Inspect its purchase, used and unused lines.' AS detail
FROM (
  SELECT
    commitment_discount_id,
    billing_month
  FROM {{ ds }}.stg_billing
  WHERE commitment_discount_id IS NOT NULL
  GROUP BY commitment_discount_id, billing_month
  HAVING SUM(effective_cost) <> SUM(billed_cost)
) AS gaps
