-- FOCUS ContractedCost: equals ListCost when no negotiated rate applies
-- (contractedcost.md). A line whose contracted and list unit prices are equal
-- has no negotiated rate, so its contracted and list costs must be equal too.
SELECT
  'contracted_equals_list_without_negotiated_rate' AS check_name,
  'error' AS severity,
  COUNT(*) = 0 AS passed,
  CONCAT(CAST(COUNT(*) AS {{ STRING }}), ' lines') AS observed,
  '0 lines' AS expected,
  'Line with ContractedUnitPrice = ListUnitPrice but ContractedCost <> ListCost (FOCUS ContractedCost). Inspect the source prices.' AS detail
FROM {{ ds }}.stg_billing
WHERE contracted_unit_price IS NOT NULL
  AND contracted_unit_price = list_unit_price
  AND contracted_cost <> list_cost
