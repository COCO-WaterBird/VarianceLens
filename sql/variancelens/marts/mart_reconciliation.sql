-- Cost reconciliation (REQ-006): the line count and each cost metric's total
-- at every layer, per source system, billing month and billing currency.
-- BilledCost and EffectiveCost are separate rows (cost_metric) and are never
-- added together; currencies are never mixed. The check
-- checks/11_cost_reconciliation.sql compares every layer with 'raw'.
--
-- Raw totals are the source files as loaded. For the GCP native export they
-- use the same documented formula as staging (cost + credits for both
-- metrics, docs/data_dictionary.md), so this proves nothing is lost or
-- doubled between layers; the mapping itself is tested in tests/unit.
--
-- Layers: raw (1), staged (2), mart_cost_monthly (3), allocated (4,
-- mart_cost_allocated), department (5, mart_department_monthly after the shared
-- pool is spread). Layers 1-4 have a row per source system and an 'ALL' row;
-- department totals mix sources once the pool is spread, so that layer has
-- only 'ALL' rows and no line count (NULL). The report total (REQ-009) joins
-- here as a further layer.
CREATE OR REPLACE TABLE {{ ds }}.mart_reconciliation AS
WITH layer_totals AS (
  SELECT
    'raw' AS layer,
    1 AS layer_rank,
    'FOCUS' AS source_system,
    {{ month_str('CAST(BillingPeriodStart AS ' ~ TIMESTAMP ~ ')') }} AS billing_month,
    BillingCurrency AS billing_currency,
    COUNT(*) AS line_count,
    CAST(SUM(BilledCost) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(EffectiveCost) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.raw_focus_billing
  GROUP BY
    {{ month_str('CAST(BillingPeriodStart AS ' ~ TIMESTAMP ~ ')') }},
    BillingCurrency

  UNION ALL

  SELECT
    'raw' AS layer,
    1 AS layer_rank,
    'GCP_NATIVE' AS source_system,
    CONCAT(SUBSTR(invoice_month, 1, 4), '-', SUBSTR(invoice_month, 5, 2)) AS billing_month,
    currency AS billing_currency,
    COUNT(*) AS line_count,
    CAST(SUM(cost + COALESCE(credits_amount, 0)) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(cost + COALESCE(credits_amount, 0)) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.raw_gcp_billing_export
  GROUP BY
    CONCAT(SUBSTR(invoice_month, 1, 4), '-', SUBSTR(invoice_month, 5, 2)),
    currency

  UNION ALL

  -- Cloudability-format export (REQ-019, mocked format): the usage month, as staged
  SELECT
    'raw' AS layer,
    1 AS layer_rank,
    'CLOUDABILITY' AS source_system,
    {{ month_str('CAST(usage_date AS ' ~ TIMESTAMP ~ ')') }} AS billing_month,
    currency AS billing_currency,
    COUNT(*) AS line_count,
    CAST(SUM(unblended_cost) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(amortized_cost) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.raw_cloudability_costs
  GROUP BY
    {{ month_str('CAST(usage_date AS ' ~ TIMESTAMP ~ ')') }},
    currency

  UNION ALL

  SELECT
    'staged' AS layer,
    2 AS layer_rank,
    source_system,
    billing_month,
    billing_currency,
    COUNT(*) AS line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.stg_billing
  GROUP BY source_system, billing_month, billing_currency

  UNION ALL

  SELECT
    'mart_cost_monthly' AS layer,
    3 AS layer_rank,
    source_system,
    billing_month,
    billing_currency,
    SUM(line_count) AS line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.mart_cost_monthly
  GROUP BY source_system, billing_month, billing_currency

  UNION ALL

  SELECT
    'allocated' AS layer,
    4 AS layer_rank,
    source_system,
    billing_month,
    billing_currency,
    COUNT(*) AS line_count,
    CAST(SUM(billed_cost) AS {{ MONEY }}) AS billed_cost,
    CAST(SUM(effective_cost) AS {{ MONEY }}) AS effective_cost
  FROM {{ ds }}.mart_cost_allocated
  GROUP BY source_system, billing_month, billing_currency
),

by_source AS (
  SELECT
    layer,
    layer_rank,
    source_system,
    billing_month,
    billing_currency,
    'BilledCost' AS cost_metric,
    line_count,
    billed_cost AS amount
  FROM layer_totals

  UNION ALL

  SELECT
    layer,
    layer_rank,
    source_system,
    billing_month,
    billing_currency,
    'EffectiveCost' AS cost_metric,
    line_count,
    effective_cost AS amount
  FROM layer_totals
)

SELECT
  layer,
  layer_rank,
  source_system,
  billing_month,
  billing_currency,
  cost_metric,
  line_count,
  amount
FROM by_source

UNION ALL

SELECT
  layer,
  layer_rank,
  'ALL' AS source_system,
  billing_month,
  billing_currency,
  cost_metric,
  SUM(line_count) AS line_count,
  CAST(SUM(amount) AS {{ MONEY }}) AS amount
FROM by_source
GROUP BY layer, layer_rank, billing_month, billing_currency, cost_metric

UNION ALL

SELECT
  'department' AS layer,
  5 AS layer_rank,
  'ALL' AS source_system,
  billing_month,
  billing_currency,
  cost_metric,
  CAST(NULL AS {{ INT }}) AS line_count,
  CAST(SUM(total_cost) AS {{ MONEY }}) AS amount
FROM {{ ds }}.mart_department_monthly
GROUP BY billing_month, billing_currency, cost_metric
