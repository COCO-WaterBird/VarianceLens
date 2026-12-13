-- Staging: Google Cloud billing export (standard usage cost, native format) -> FOCUS.
--
-- The native export has nested fields; raw.gcp_billing_export stores them
-- flattened (service.description -> service_description, labels ARRAY<STRUCT>
-- -> JSON object string, SUM(credits.amount) -> credits_amount).
--
-- Mapping (see docs/data_dictionary.md for the full table):
--   project.id / project.name   -> SubAccountId / SubAccountName
--   service.description         -> ServiceName
--   cost                        -> BilledCost
--   cost + SUM(credits.amount)  -> EffectiveCost   (credits are negative)
--   cost_at_list                -> ListCost
--   cost_type                   -> ChargeCategory
--   invoice.month (YYYYMM)      -> billing period
CREATE OR REPLACE VIEW {{ mart }}.stg_gcp_billing AS
WITH base AS (
  SELECT
    *,
    CONCAT(SUBSTR(invoice_month, 1, 4), '-', SUBSTR(invoice_month, 5, 2)) AS inv_month
  FROM {{ raw }}.gcp_billing_export
)
SELECT
  'GCP_NATIVE'                                AS source_system,
  'Google Cloud'                              AS provider_name,
  billing_account_id                          AS billing_account_id,
  project_id                                  AS sub_account_id,
  project_name                                AS sub_account_name,
  service_description                         AS service_name,
  CASE
    WHEN service_description IN ('Compute Engine', 'Kubernetes Engine', 'Cloud Run', 'Cloud Functions') THEN 'Compute'
    WHEN service_description IN ('Vertex AI', 'Gemini API', 'Cloud Vision API') THEN 'AI and Machine Learning'
    WHEN service_description = 'BigQuery' AND {{ regex_match('sku_description', '(?i)storage') }} THEN 'Storage'
    WHEN service_description IN ('BigQuery', 'Dataflow', 'Dataproc') THEN 'Analytics'
    WHEN service_description IN ('Cloud Storage', 'Filestore') THEN 'Storage'
    WHEN service_description IN ('Cloud SQL', 'Cloud Spanner', 'Firestore', 'Memorystore for Redis') THEN 'Databases'
    WHEN service_description IN ('Networking', 'Cloud Load Balancing', 'Cloud CDN', 'Cloud DNS') THEN 'Networking'
    WHEN service_description IN ('Cloud Logging', 'Cloud Monitoring') THEN 'Management and Governance'
    WHEN service_description IN ('Secret Manager', 'Cloud Key Management Service (KMS)') THEN 'Security'
    ELSE 'Other'
  END                                         AS service_category,
  sku_id                                      AS sku_id,
  CAST(NULL AS {{ STRING }})                  AS resource_id,
  CAST(NULL AS {{ STRING }})                  AS line_id,
  location_region                             AS region_id,
  CASE cost_type
    WHEN 'regular'        THEN 'Usage'
    WHEN 'tax'            THEN 'Tax'
    WHEN 'adjustment'     THEN 'Adjustment'
    WHEN 'rounding_error' THEN 'Adjustment'
    ELSE 'Usage'
  END                                         AS charge_category,
  usage_start_time                            AS charge_period_start,
  {{ to_date('usage_start_time') }}           AS charge_date,
  inv_month                                   AS billing_month,
  CAST(CONCAT(inv_month, '-01') AS DATE)      AS billing_period_start,
  CAST(DATE_ADD(CAST(CONCAT(inv_month, '-01') AS DATE), INTERVAL 1 MONTH) AS DATE) AS billing_period_end,  -- valid in BigQuery and DuckDB
  cost                                        AS billed_cost,
  cost + COALESCE(credits_amount, 0)          AS effective_cost,
  cost_at_list                                AS list_cost,
  currency                                    AS billing_currency,
  COALESCE(labels, '{}')                      AS tags
FROM base
