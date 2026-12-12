-- Every raw source loaded something.
SELECT
  'raw_row_counts' AS check_name,
  'error'          AS severity,
  (f.n > 0 AND g.n > 0 AND b.n > 0) AS passed,
  CONCAT('focus=', CAST(f.n AS {{ STRING }}), ' gcp=', CAST(g.n AS {{ STRING }}),
         ' budget=', CAST(b.n AS {{ STRING }})) AS observed,
  'every raw table has > 0 rows' AS expected,
  'If 0: rerun load (tables may have expired in the BigQuery sandbox).' AS detail
FROM (SELECT COUNT(*) AS n FROM {{ raw }}.focus_billing) AS f
CROSS JOIN (SELECT COUNT(*) AS n FROM {{ raw }}.gcp_billing_export) AS g
CROSS JOIN (SELECT COUNT(*) AS n FROM {{ raw }}.budget) AS b
