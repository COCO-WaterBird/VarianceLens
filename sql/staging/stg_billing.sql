-- Staging: one unified, de-duplicated FOCUS-shaped table across all sources,
-- with the tag keys the allocation rules need extracted into columns.
--
-- Exact duplicate lines (same source, account, service, SKU, resource, region,
-- tags, day, charge category and cost) are dropped: re-delivered export files
-- are the most common cause of double-counted cloud spend.
CREATE OR REPLACE TABLE {{ mart }}.stg_billing AS
WITH unioned AS (
  SELECT * FROM {{ mart }}.stg_focus_billing
  UNION ALL
  SELECT * FROM {{ mart }}.stg_gcp_billing
),
deduped AS (
  SELECT *
  FROM unioned
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY source_system, provider_name, sub_account_id, service_name, sku_id,
                 resource_id, region_id, tags, charge_date, charge_category,
                 effective_cost, billed_cost
    ORDER BY billing_month
  ) = 1
)
SELECT
  deduped.*,
{%- for item in tag_select %}
  {{ item }},
{%- endfor %}
  {{ lit(rules_version) }} AS rules_version
FROM deduped
