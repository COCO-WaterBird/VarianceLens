-- Nothing is lost or counted twice between layers (REQ-006): for every source
-- system, billing month, billing currency and cost metric (BilledCost and
-- EffectiveCost separately), each layer in mart_reconciliation has the same
-- line count as 'raw' and a total less than {{ TOLERANCE }} away from it. A
-- month or currency missing from a layer counts as 0 there, so it fails too.
-- A layer is compared at the levels it has rows for: per source system and/or
-- 'ALL' sources; a layer without line counts (department) is compared on
-- amounts only.
WITH keys AS (
  SELECT DISTINCT
    source_system,
    billing_month,
    billing_currency,
    cost_metric
  FROM {{ ds }}.mart_reconciliation
),

layers AS (
  SELECT DISTINCT
    layer,
    layer_rank,
    source_system = 'ALL' AS all_sources
  FROM {{ ds }}.mart_reconciliation
  WHERE layer <> 'raw'
),

compared AS (
  SELECT
    l.layer,
    l.layer_rank,
    k.source_system,
    k.billing_month,
    k.billing_currency,
    k.cost_metric,
    COALESCE(o.amount, 0) - COALESCE(r.amount, 0) AS difference,
    CASE
      WHEN o.layer IS NULL THEN 0 - COALESCE(r.line_count, 0)
      WHEN o.line_count IS NULL THEN 0
      ELSE o.line_count - COALESCE(r.line_count, 0)
    END AS line_difference
  FROM keys AS k
  INNER JOIN layers AS l
    ON l.all_sources = (k.source_system = 'ALL')
  LEFT JOIN {{ ds }}.mart_reconciliation AS r
    ON r.layer = 'raw'
    AND r.source_system = k.source_system
    AND r.billing_month = k.billing_month
    AND r.billing_currency = k.billing_currency
    AND r.cost_metric = k.cost_metric
  LEFT JOIN {{ ds }}.mart_reconciliation AS o
    ON o.layer = l.layer
    AND o.source_system = k.source_system
    AND o.billing_month = k.billing_month
    AND o.billing_currency = k.billing_currency
    AND o.cost_metric = k.cost_metric
),

failed AS (
  SELECT *
  FROM compared
  WHERE ABS(difference) >= {{ TOLERANCE }} OR line_difference <> 0
)

SELECT
  'cost_reconciliation' AS check_name,
  'error' AS severity,
  (SELECT COUNT(*) FROM failed) = 0 AS passed,
  CONCAT(
    CAST((SELECT COUNT(*) FROM failed) AS {{ STRING }}), ' of ',
    CAST((SELECT COUNT(*) FROM compared) AS {{ STRING }}), ' totals differ from raw',
    COALESCE(
      (
        SELECT
          CONCAT(
            '; largest: ', layer, ' ', source_system, ' ', billing_month, ' ', billing_currency, ' ', cost_metric,
            ' difference ', {{ money_str('difference') }},
            ', lines ', CAST(line_difference AS {{ STRING }})
          )
        FROM failed
        ORDER BY ROUND(ABS(difference), 2) DESC, ABS(line_difference) DESC, layer_rank, source_system, billing_month, cost_metric
        LIMIT 1
      ),
      ''
    )
  ) AS observed,
  'every layer = raw: same lines, difference < {{ TOLERANCE }} per metric' AS expected,
  'A layer lost, doubled or changed cost. Compare the layers in mart_reconciliation for the month shown; never send a report until it passes.' AS detail
