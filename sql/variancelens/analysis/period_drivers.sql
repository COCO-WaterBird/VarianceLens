-- Top cost drivers between two periods (REQ-009, AC-REQ-009-4): direct cost
-- per department x provider x service in the current window
-- [current_first, current_last] against the prior window
-- [prior_first, prior_last], for one cost metric and one currency, ranked by
-- absolute change within the department. Correction lines and services whose
-- cost did not change are left out. Only the top `top_n` per department are
-- returned. A query, not a table.
WITH lines AS (
  SELECT
    billing_month,
    department,
    provider_name,
    service_name,
    {% if cost_metric == 'BilledCost' %}billed_cost{% else %}effective_cost{% endif %} AS cost
  FROM {{ ds }}.mart_cost_allocated
  WHERE billing_currency = {{ lit(currency) }}
    AND (charge_class IS NULL OR charge_class <> 'Correction')
),

windows AS (
  SELECT
    department,
    provider_name,
    service_name,
    ROUND(SUM(
      CASE WHEN billing_month BETWEEN {{ lit(current_first) }} AND {{ lit(current_last) }} THEN cost ELSE 0 END
    ), 2) AS current_cost,
    ROUND(SUM(
      CASE WHEN billing_month BETWEEN {{ lit(prior_first) }} AND {{ lit(prior_last) }} THEN cost ELSE 0 END
    ), 2) AS prior_cost
  FROM lines
  GROUP BY department, provider_name, service_name
),

ranked AS (
  SELECT
    *,
    ROW_NUMBER() OVER (
      PARTITION BY department
      ORDER BY ABS(current_cost - prior_cost) DESC, provider_name, service_name
    ) AS change_rank
  FROM windows
  WHERE current_cost <> prior_cost  -- no change, no driver
)

SELECT
  department,
  provider_name,
  service_name,
  CAST(current_cost AS {{ MONEY }}) AS current_cost,
  CAST(prior_cost AS {{ MONEY }}) AS prior_cost,
  CAST(current_cost - prior_cost AS {{ MONEY }}) AS change_amount,
  CASE
    WHEN prior_cost = 0 THEN NULL
    ELSE CAST(ROUND(100 * (current_cost - prior_cost) / prior_cost, 1) AS {{ MONEY }})
  END AS change_pct,
  change_rank
FROM ranked
WHERE change_rank <= {{ top_n }}
ORDER BY department, change_rank
