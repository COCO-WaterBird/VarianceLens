-- Staging: FOCUS cost-and-usage lines, the Google Cloud native export and the
-- optional Cloudability-format export (REQ-019, mocked format) as one
-- FOCUS 1.2-shaped table (REQ-002). Column meanings follow FOCUS 1.2; names are
-- snake_case; money is exact decimal. Columns: docs/data_dictionary.md.
--
-- FOCUS input: values are renamed and typed, not changed, except
--   * ChargeCategory and ChargeClass are matched case-insensitively to the FOCUS
--     values (the raw value stays in raw_focus_billing; check 01 reports values
--     outside the five categories);
--   * provider_name = ServiceProviderName, else ProviderName: ProviderName was
--     deprecated in FOCUS 1.3 and removed in 1.4, ServiceProviderName exists
--     from 1.3. Columns a file lacks become typed NULLs (col()).
--
-- Google Cloud native export (flattened by the loader): credits are netted into
-- both BilledCost and EffectiveCost (cost + SUM(credits.amount); credits are
-- negative), so the two metrics agree as FOCUS requires for lines without
-- commitments, and billed cost reflects discounts (gap analysis G-02).
-- ContractedCost = cost (price before credits). Not verified against a live
-- export or the FOCUS converters.
--
-- No line is dropped: equal amounts never mean a duplicate (FOCUS defines no
-- row identifier). Duplicate deliveries are found at the file level (REQ-005).
CREATE OR REPLACE TABLE {{ ds }}.stg_billing AS
WITH focus AS (
  SELECT
    'FOCUS' AS source_system,
    {{ col('x_LineId', STRING) }} AS line_id,
    {{ col('BillingAccountId', STRING) }} AS billing_account_id,
    {{ col('BillingAccountName', STRING) }} AS billing_account_name,
    {{ col('SubAccountId', STRING) }} AS sub_account_id,
    {{ col('SubAccountName', STRING) }} AS sub_account_name,
    COALESCE(
      NULLIF(TRIM({{ col('ServiceProviderName', STRING) }}), ''),
      NULLIF(TRIM({{ col('ProviderName', STRING) }}), '')
    ) AS provider_name,
    {{ col('PublisherName', STRING) }} AS publisher_name,
    {{ col('InvoiceIssuerName', STRING) }} AS invoice_issuer_name,
    {{ col('ServiceName', STRING) }} AS service_name,
    {{ col('ServiceCategory', STRING) }} AS service_category,
    {{ col('ServiceSubcategory', STRING) }} AS service_subcategory,
    {{ col('SkuId', STRING) }} AS sku_id,
    {{ col('ResourceId', STRING) }} AS resource_id,
    {{ col('ResourceName', STRING) }} AS resource_name,
    {{ col('RegionId', STRING) }} AS region_id,
    CASE LOWER(TRIM({{ col('ChargeCategory', STRING) }}))
      WHEN 'usage' THEN 'Usage'
      WHEN 'purchase' THEN 'Purchase'
      WHEN 'tax' THEN 'Tax'
      WHEN 'credit' THEN 'Credit'
      WHEN 'adjustment' THEN 'Adjustment'
      ELSE {{ col('ChargeCategory', STRING) }}
    END AS charge_category,
    CASE
      WHEN LOWER(TRIM({{ col('ChargeClass', STRING) }})) = 'correction' THEN 'Correction'
      ELSE {{ col('ChargeClass', STRING) }}
    END AS charge_class,
    {{ col('ChargeFrequency', STRING) }} AS charge_frequency,
    {{ col('ChargeDescription', STRING) }} AS charge_description,
    {{ col('CommitmentDiscountId', STRING) }} AS commitment_discount_id,
    {{ col('CommitmentDiscountStatus', STRING) }} AS commitment_discount_status,
    CAST(ChargePeriodStart AS {{ TIMESTAMP }}) AS charge_period_start,
    CAST({{ col('ChargePeriodEnd', TIMESTAMP) }} AS {{ TIMESTAMP }}) AS charge_period_end,
    CAST(BillingPeriodStart AS {{ TIMESTAMP }}) AS billing_period_start,
    CAST({{ col('BillingPeriodEnd', TIMESTAMP) }} AS {{ TIMESTAMP }}) AS billing_period_end,
    {{ month_str('CAST(BillingPeriodStart AS ' ~ TIMESTAMP ~ ')') }} AS billing_month,
    BillingCurrency AS billing_currency,
    CAST(BilledCost AS {{ MONEY }}) AS billed_cost,
    CAST(EffectiveCost AS {{ MONEY }}) AS effective_cost,
    CAST({{ col('ListCost', MONEY) }} AS {{ MONEY }}) AS list_cost,
    CAST({{ col('ContractedCost', MONEY) }} AS {{ MONEY }}) AS contracted_cost,
    CAST({{ col('ListUnitPrice', MONEY) }} AS {{ MONEY }}) AS list_unit_price,
    CAST({{ col('ContractedUnitPrice', MONEY) }} AS {{ MONEY }}) AS contracted_unit_price,
    CAST({{ col('PricingQuantity', MONEY) }} AS {{ MONEY }}) AS pricing_quantity,
    {{ col('PricingUnit', STRING) }} AS pricing_unit,
    CAST({{ col('ConsumedQuantity', MONEY) }} AS {{ MONEY }}) AS consumed_quantity,
    {{ col('ConsumedUnit', STRING) }} AS consumed_unit,
    {{ col('Tags', STRING) }} AS tags
  FROM {{ ds }}.raw_focus_billing
),

gcp_base AS (
  SELECT
    *,
    CAST(CONCAT(SUBSTR(invoice_month, 1, 4), '-', SUBSTR(invoice_month, 5, 2), '-01') AS DATE) AS invoice_date
  FROM {{ ds }}.raw_gcp_billing_export
),

gcp AS (
  SELECT
    'GCP_NATIVE' AS source_system,
    CAST(NULL AS {{ STRING }}) AS line_id,
    billing_account_id,
    CAST(NULL AS {{ STRING }}) AS billing_account_name,
    {{ gcp_col('project_id', STRING) }} AS sub_account_id,
    {{ gcp_col('project_name', STRING) }} AS sub_account_name,
    'Google Cloud' AS provider_name,
    'Google Cloud' AS publisher_name,
    'Google Cloud' AS invoice_issuer_name,
    service_description AS service_name,
    CASE
      WHEN service_description IN ('Compute Engine', 'Kubernetes Engine', 'Cloud Run', 'Cloud Functions')
        THEN 'Compute'
      WHEN service_description IN ('Vertex AI', 'Gemini API', 'Cloud Vision API') THEN 'AI and Machine Learning'
      WHEN service_description IN ('BigQuery', 'Dataflow', 'Dataproc') THEN 'Analytics'
      WHEN service_description IN ('Cloud Storage', 'Filestore') THEN 'Storage'
      WHEN service_description IN ('Cloud SQL', 'Cloud Spanner', 'Firestore') THEN 'Databases'
      WHEN service_description IN ('Cloud Load Balancing', 'Cloud CDN', 'Cloud DNS', 'Networking') THEN 'Networking'
      WHEN service_description IN ('Cloud Logging', 'Cloud Monitoring') THEN 'Management and Governance'
      ELSE 'Other'
    END AS service_category,
    CAST(NULL AS {{ STRING }}) AS service_subcategory,
    {{ gcp_col('sku_id', STRING) }} AS sku_id,
    CAST(NULL AS {{ STRING }}) AS resource_id,
    CAST(NULL AS {{ STRING }}) AS resource_name,
    {{ gcp_col('location_region', STRING) }} AS region_id,
    CASE cost_type
      WHEN 'regular' THEN 'Usage'
      WHEN 'tax' THEN 'Tax'
      WHEN 'adjustment' THEN 'Adjustment'
      WHEN 'rounding_error' THEN 'Adjustment'
      ELSE cost_type
    END AS charge_category,
    CAST(NULL AS {{ STRING }}) AS charge_class,
    CAST(NULL AS {{ STRING }}) AS charge_frequency,
    {{ gcp_col('sku_description', STRING) }} AS charge_description,
    CAST(NULL AS {{ STRING }}) AS commitment_discount_id,
    CAST(NULL AS {{ STRING }}) AS commitment_discount_status,
    CAST(usage_start_time AS {{ TIMESTAMP }}) AS charge_period_start,
    CAST({{ gcp_col('usage_end_time', TIMESTAMP) }} AS {{ TIMESTAMP }}) AS charge_period_end,
    CAST(invoice_date AS {{ TIMESTAMP }}) AS billing_period_start,
    CAST(DATE_ADD(invoice_date, INTERVAL 1 MONTH) AS {{ TIMESTAMP }}) AS billing_period_end,
    CONCAT(SUBSTR(invoice_month, 1, 4), '-', SUBSTR(invoice_month, 5, 2)) AS billing_month,
    currency AS billing_currency,
    CAST(cost + COALESCE(credits_amount, 0) AS {{ MONEY }}) AS billed_cost,
    CAST(cost + COALESCE(credits_amount, 0) AS {{ MONEY }}) AS effective_cost,
    CAST({{ gcp_col('cost_at_list', MONEY) }} AS {{ MONEY }}) AS list_cost,
    CAST(cost AS {{ MONEY }}) AS contracted_cost,
    CAST(NULL AS {{ MONEY }}) AS list_unit_price,
    CAST(NULL AS {{ MONEY }}) AS contracted_unit_price,
    CAST(NULL AS {{ MONEY }}) AS pricing_quantity,
    CAST(NULL AS {{ STRING }}) AS pricing_unit,
    CAST({{ gcp_col('usage_amount', MONEY) }} AS {{ MONEY }}) AS consumed_quantity,
    {{ gcp_col('usage_unit', STRING) }} AS consumed_unit,
    {{ gcp_col('labels', STRING) }} AS tags
  FROM gcp_base
),

-- Cloudability-format export (REQ-019), MOCKED FORMAT: an assumed cost report
-- shape, not verified against a real export (config/cloudability_import.yaml).
-- One row is one day of a vendor, account, service and region. Assumptions:
-- unblended cost is BilledCost and amortized cost is EffectiveCost; every row
-- is usage-based usage covering its day; the billing month is the usage
-- month. Empty unless data/<dir>/cloudability_costs.csv was loaded.
cloudability_base AS (
  SELECT
    *,
    CAST(CONCAT({{ month_str('CAST(usage_date AS ' ~ TIMESTAMP ~ ')') }}, '-01') AS DATE) AS usage_month_start
  FROM {{ ds }}.raw_cloudability_costs
),

cloudability AS (
  SELECT
    'CLOUDABILITY' AS source_system,
    CAST(NULL AS {{ STRING }}) AS line_id,
    CAST(NULL AS {{ STRING }}) AS billing_account_id,
    CAST(NULL AS {{ STRING }}) AS billing_account_name,
    account_id AS sub_account_id,
    account_name AS sub_account_name,
    {{ cloudability_provider }} AS provider_name,
    {{ cloudability_provider }} AS publisher_name,
    {{ cloudability_provider }} AS invoice_issuer_name,
    service_name,
    {{ cloudability_category }} AS service_category,
    CAST(NULL AS {{ STRING }}) AS service_subcategory,
    CAST(NULL AS {{ STRING }}) AS sku_id,
    CAST(NULL AS {{ STRING }}) AS resource_id,
    CAST(NULL AS {{ STRING }}) AS resource_name,
    region AS region_id,
    'Usage' AS charge_category,
    CAST(NULL AS {{ STRING }}) AS charge_class,
    'Usage-Based' AS charge_frequency,
    CAST(NULL AS {{ STRING }}) AS charge_description,
    CAST(NULL AS {{ STRING }}) AS commitment_discount_id,
    CAST(NULL AS {{ STRING }}) AS commitment_discount_status,
    CAST(usage_date AS {{ TIMESTAMP }}) AS charge_period_start,
    CAST(DATE_ADD(usage_date, INTERVAL 1 DAY) AS {{ TIMESTAMP }}) AS charge_period_end,
    CAST(usage_month_start AS {{ TIMESTAMP }}) AS billing_period_start,
    CAST(DATE_ADD(usage_month_start, INTERVAL 1 MONTH) AS {{ TIMESTAMP }}) AS billing_period_end,
    {{ month_str('CAST(usage_date AS ' ~ TIMESTAMP ~ ')') }} AS billing_month,
    currency AS billing_currency,
    CAST(unblended_cost AS {{ MONEY }}) AS billed_cost,
    CAST(amortized_cost AS {{ MONEY }}) AS effective_cost,
    CAST(NULL AS {{ MONEY }}) AS list_cost,
    CAST(NULL AS {{ MONEY }}) AS contracted_cost,
    CAST(NULL AS {{ MONEY }}) AS list_unit_price,
    CAST(NULL AS {{ MONEY }}) AS contracted_unit_price,
    CAST(NULL AS {{ MONEY }}) AS pricing_quantity,
    CAST(NULL AS {{ STRING }}) AS pricing_unit,
    CAST(NULL AS {{ MONEY }}) AS consumed_quantity,
    CAST(NULL AS {{ STRING }}) AS consumed_unit,
    CAST(NULL AS {{ STRING }}) AS tags
  FROM cloudability_base
)

SELECT * FROM focus
UNION ALL
SELECT * FROM gcp
UNION ALL
SELECT * FROM cloudability
