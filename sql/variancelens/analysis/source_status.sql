-- Coverage of one month per loaded source (REQ-015): one row per raw table in
-- the load manifest, with when and from which file it was loaded, and what it
-- holds for the month. Billing sources are judged like the report's
-- full-month check (variancelens.variance.analysis._coverage): charges from
-- the first to the last instant of the billing period, corrections of earlier
-- periods left out. The budget counts its rows for the month. A query, not a
-- table: `status` runs it on demand and Python only labels the result.
WITH billing AS (
  SELECT
    CASE source_system
      WHEN 'FOCUS' THEN 'raw_focus_billing'
      WHEN 'CLOUDABILITY' THEN 'raw_cloudability_costs'
      ELSE 'raw_gcp_billing_export'
    END AS table_name,
    COUNT(*) AS lines_in_month,
    CAST(CAST(MIN(charge_period_start) AS DATE) AS {{ STRING }}) AS first_charge_date,
    CAST(CAST(MAX(charge_period_start) AS DATE) AS {{ STRING }}) AS last_charge_date,
    COALESCE(
      MIN(charge_period_start) <= MIN(billing_period_start)
      AND MAX(charge_period_end) >= MAX(billing_period_end),
      FALSE
    ) AS month_complete
  FROM {{ ds }}.stg_billing
  WHERE billing_month = {{ lit(month) }}
    AND (charge_class IS NULL OR charge_class <> 'Correction')
  GROUP BY source_system
),
budget AS (
  SELECT
    'raw_budget' AS table_name,
    COUNT(*) AS lines_in_month,
    CAST(NULL AS {{ STRING }}) AS first_charge_date,
    CAST(NULL AS {{ STRING }}) AS last_charge_date,
    COUNT(*) > 0 AS month_complete
  FROM {{ ds }}.raw_budget
  WHERE month = {{ lit(month) }}
),
coverage AS (
  SELECT * FROM billing
  UNION ALL
  SELECT * FROM budget
)
SELECT
  m.table_name,
  m.source_file,
  m.row_count,
  m.loaded_at,
  COALESCE(c.lines_in_month, 0) AS lines_in_month,
  c.first_charge_date,
  c.last_charge_date,
  COALESCE(c.month_complete, FALSE) AS month_complete
FROM {{ ds }}.raw_load_manifest AS m
LEFT JOIN coverage AS c
  ON c.table_name = m.table_name
ORDER BY m.table_name
