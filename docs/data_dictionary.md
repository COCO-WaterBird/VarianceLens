# Data dictionary

## What is real and what is synthetic

| Data | Source | Real or synthetic |
|---|---|---|
| Schema, providers, accounts, services, regions, SKUs, tag sets | FinOps Foundation FOCUS 1.0 sample (`focus_sample_10000.csv`, CC BY 4.0) | real (anonymized by the Foundation) |
| Cost amounts and the daily series 2025-12 .. 2026-11 | `scripts/synthesize_history.py`, seed 20261130 | synthetic |
| Google Cloud billing lines | same script, GCP standard-export format | synthetic (the FOCUS 1.0 sample has no GCP rows) |
| `data/budget.csv` | same script: trailing 6-month mean of anomaly-free cost x (1 + 5..10%), rounded to $100 | synthetic |
| Five injected anomalies | same script; ground truth in `data/synthetic/known_anomalies.json` | synthetic |

Why synthetic amounts: the sample's costs are anonymized (about $101 in total
for one month), which cannot support a budget variance story.

## staging: `finops_mart.stg_billing`

| Column | Type | Meaning | FOCUS column | GCP standard export field |
|---|---|---|---|---|
| source_system | string | `FOCUS` or `GCP_NATIVE` | - | - |
| provider_name | string | cloud provider | ProviderName | constant `Google Cloud` |
| billing_account_id | string | billing account | BillingAccountId | billing_account_id |
| sub_account_id | string | account / subscription / project | SubAccountId | project.id |
| sub_account_name | string | its display name | SubAccountName | project.name |
| service_name | string | service | ServiceName | service.description |
| service_category | string | FOCUS service category | ServiceCategory | mapped from service.description (CASE in `stg_gcp_billing.sql`) |
| sku_id | string | SKU | SkuId | sku.id |
| resource_id | string | resource | ResourceId | (not in the standard export) |
| region_id | string | region | RegionId | location.region |
| charge_category | string | Usage, Purchase, Tax, Credit, Adjustment | ChargeCategory | cost_type: regular -> Usage, tax -> Tax, adjustment / rounding_error -> Adjustment |
| charge_date | date | day of the charge | ChargePeriodStart (date part) | usage_start_time (date part) |
| billing_month | string `YYYY-MM` | invoice month | BillingPeriodStart | invoice.month (`YYYYMM`) |
| billing_period_start / _end | date | invoice period [start, end) | BillingPeriodStart / End | first day of invoice.month / +1 month |
| billed_cost | float | amount invoiced | BilledCost | cost |
| effective_cost | float | amortized cost after discounts: **the measure used for allocation and budgets** | EffectiveCost | cost + SUM(credits.amount) |
| list_cost | float | cost at public list price | ListCost | cost_at_list |
| billing_currency | string | ISO currency | BillingCurrency | currency |
| tags | string (JSON) | raw tags / labels | Tags | labels (ARRAY<STRUCT<key,value>> -> JSON object) |
| tag_business_unit, tag_application, tag_environment, tag_cost_department, tag_cost_center, tag_org | string | normalized tag values; key variants coalesced per `tag_keys` in `allocation_rules.yaml` (e.g. `org` and `" org"`) | from Tags | from labels |
| rules_version | string | version of `allocation_rules.yaml` used | - | - |

## marts

### mart_budget_variance (department x month)

| Column | Meaning |
|---|---|
| actual_cost | direct_cost + shared_allocated, rounded to cents |
| direct_cost | cost of lines allocated to the department |
| shared_allocated | share of the Shared pool: pool x direct / sum of all departments' direct |
| budget | from `budget.csv` (NULL = no budget) |
| variance_amount | actual_cost - budget (positive = over budget, unfavorable) |
| variance_pct | 100 x variance_amount / budget, 0.1 precision |
| prior_month_cost, mom_change_amount, mom_change_pct | change vs previous month |
| trailing_3m_avg | average of the three previous months |
| budget_utilization_pct | 100 x actual / budget |

### mart_variance_drivers (department x provider x service x month)

cost, prior_cost, change_amount, change_pct, change_rank (1 = largest absolute
change in that department-month). Direct cost only. Dense grid, so a service
that started or stopped still shows its change.

### mart_daily_anomalies (department x day)

cost, trailing_mean / trailing_stddev over the previous 28 days,
excess_cost = cost - trailing_mean, z_score = excess / stddev.

### mart_unallocated (month, top 5 sources)

total_cost, unallocated_cost / pct, shared_pool_cost / pct, plus the five
largest unallocated sub-accounts.

### llm_usage (one row per LLM call)

run_id, call_id, called_at, report_month, attempt, model, prompt_version
(`name@version`), input_sha256, input_chars, prompt_tokens, completion_tokens,
total_tokens, cost_usd (LiteLLM `completion_cost`), latency_ms,
status (`ok` / `error` / `refused_budget`), error, output_text (first 20k chars).

## Departments and rules

Departments come from the `business_unit` tag suffix (`TempeAI` -> AI,
`PeoriaData` -> Data), then older tag conventions (`Cost department`,
`org`), then sub-account ownership. Networking, Security, Management and
Governance and Identity go to the Shared pool. See
`config/allocation_rules.yaml` for the ordered list.
