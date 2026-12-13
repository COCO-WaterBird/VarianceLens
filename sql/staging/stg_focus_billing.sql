-- Staging: FOCUS-format billing -> project column names.
-- One row per cost line. Types are fixed at load time (load.py), so this view
-- only renames, trims and derives the billing month.
--
-- ChargeCategory: the five FOCUS 1.0 values are matched case-insensitively
-- (the FOCUS sample's Google Cloud rows say 'usage'). The raw value is kept in
-- finops_raw; sql/checks/08_focus_value_conformance.sql reports such rows.
CREATE OR REPLACE VIEW {{ mart }}.stg_focus_billing AS
SELECT
  'FOCUS'                                     AS source_system,
  TRIM(ProviderName)                          AS provider_name,
  BillingAccountId                            AS billing_account_id,
  SubAccountId                                AS sub_account_id,
  NULLIF(TRIM(SubAccountName), '')            AS sub_account_name,
  TRIM(ServiceName)                           AS service_name,
  COALESCE(NULLIF(TRIM(ServiceCategory), ''), 'Other') AS service_category,
  SkuId                                       AS sku_id,
  ResourceId                                  AS resource_id,
  Id                                          AS line_id,
  NULLIF(TRIM(RegionId), '')                  AS region_id,
  CASE LOWER(TRIM(ChargeCategory))
    WHEN 'usage'      THEN 'Usage'
    WHEN 'purchase'   THEN 'Purchase'
    WHEN 'tax'        THEN 'Tax'
    WHEN 'credit'     THEN 'Credit'
    WHEN 'adjustment' THEN 'Adjustment'
    ELSE ChargeCategory
  END                                         AS charge_category,
  ChargePeriodStart                           AS charge_period_start,
  {{ to_date('ChargePeriodStart') }}          AS charge_date,
  {{ month_str('BillingPeriodStart') }}       AS billing_month,
  {{ to_date('BillingPeriodStart') }}         AS billing_period_start,
  {{ to_date('BillingPeriodEnd') }}           AS billing_period_end,
  BilledCost                                  AS billed_cost,
  EffectiveCost                               AS effective_cost,
  ListCost                                    AS list_cost,
  BillingCurrency                             AS billing_currency,
  COALESCE(Tags, '{}')                        AS tags
FROM {{ raw }}.focus_billing
