-- Staging: one unified, de-duplicated FOCUS-shaped table across all sources,
-- with the tag keys the allocation rules need extracted into columns.
--
-- Exact duplicate lines (same source, line id, account, service, SKU,
-- resource, region, tags, charge period start, charge category and cost) are
-- dropped: re-delivered export files are the most common cause of
-- double-counted cloud spend. Two details matter for real exports such as the
-- FOCUS sample's Google Cloud rows: the key uses the charge period start
-- timestamp, not the day (hourly lines with the same SKU and cost on one day
-- are not duplicates), and it includes the source's own line id when the file
-- has one (two forwarding-rule charges with no ResourceId differ only there).
-- sql/checks/09_duplicates_removed.sql reports how many lines were dropped.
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
    PARTITION BY source_system, line_id, provider_name, sub_account_id, service_name, sku_id,
                 resource_id, region_id, tags, charge_period_start, charge_category,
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
