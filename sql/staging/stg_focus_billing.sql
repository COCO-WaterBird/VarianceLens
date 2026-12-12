-- Staging: FOCUS-format billing (AWS, Azure, OCI) -> project column names.
-- One row per cost line. Types are fixed at load time (load.py), so this view
-- only renames, trims and derives the billing month.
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
  NULLIF(TRIM(RegionId), '')                  AS region_id,
  ChargeCategory                              AS charge_category,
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
