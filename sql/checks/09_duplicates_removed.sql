-- How many raw billing lines staging dropped as exact duplicates (warning only).
-- Dropping re-delivered lines is intended, but every dropped line is money that
-- leaves the report, so the number is always shown.
SELECT
  'duplicates_removed' AS check_name,
  'warn' AS severity,
  r.n = s.n AS passed,
  CONCAT(CAST(r.n - s.n AS {{ STRING }}), ' of ', CAST(r.n AS {{ STRING }}),
         ' raw lines dropped as exact duplicates (raw billed ',
         CAST(ROUND(r.billed, 6) AS {{ STRING }}), ', staged billed ',
         CAST(ROUND(s.billed, 6) AS {{ STRING }}), ')') AS observed,
  '0 lines dropped' AS expected,
  'Expected only when an export file was delivered twice. Otherwise check the duplicate key in sql/staging/stg_billing.sql.' AS detail
FROM (
  SELECT SUM(n) AS n, SUM(billed) AS billed FROM (
    SELECT COUNT(*) AS n, COALESCE(SUM(BilledCost), 0) AS billed FROM {{ raw }}.focus_billing
    UNION ALL
    SELECT COUNT(*) AS n, COALESCE(SUM(cost), 0) AS billed FROM {{ raw }}.gcp_billing_export
  ) AS u
) AS r
CROSS JOIN (
  SELECT COUNT(*) AS n, COALESCE(SUM(billed_cost), 0) AS billed FROM {{ mart }}.stg_billing
) AS s
