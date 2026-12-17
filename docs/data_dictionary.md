# Data dictionary

The pipeline loads one of two data sources (`--data-source` or
`FINOPS_DATA_SOURCE`). Every report names the source on its first lines, and
`finops_raw.load_manifest` records what was loaded.

## VarianceLens sample `data/sample/` (synthetic, committed)

Input of the `variancelens` package (REQ-001). Written by
`uv run python scripts/make_sample.py` with a fixed seed and exact decimals,
so a fresh run is byte-identical to the committed files
(`tests/unit/test_make_sample.py` fails when they are stale). **Everything is
synthetic**: account, project, resource and tag names are invented; the
provider is labelled Google Cloud because the MVP is GCP first. About 330 KB.

| File | Grain | Content |
|---|---|---|
| `gcp_billing_export.csv` | one export line | 17 lines of a second billing account (`BA-SAMPLE-0002`) in the shape of the Google Cloud standard usage cost export, flattened: `service_description`, `labels` as a JSON object, `credits_amount` = SUM(credits.amount) (negative); `invoice_month` `YYYYMM`; usage with credits, tax, one adjustment |
| `focus_billing.csv` | one billing line | 646 lines, billing periods 2026-08 to 2026-11, FOCUS 1.2 cost-and-usage columns (ProviderName still present, as in 1.2) plus `x_LineId` (line identifier; FOCUS defines none) and `x_RecordType` (which record type the line illustrates) |
| `budget.csv` | department x month | `department`, `month` (`YYYY-MM`), `budget_usd`; 5 departments x 4 months; 105% of each department's mean monthly cost (FOCUS baseline, its GCP native cost and credits, and its proportional share of the shared pool), rounded up to 10 |
| `known_anomalies.json` | | injected anomalies (Marketing budget overrun 2026-11, SRE daily spike 2026-11-18) and one non-anomaly (the 2026-10 correction) |
| `focus_metadata.json` | | FOCUS metadata for `focus_billing.csv`: `DataGenerator` and one `Schema` object with `SchemaId`, `FocusVersion` (`1.2`) and `CreationDate` (fixed values, invented). Optional for other directories: the loader reads only `FocusVersion` (ADR 0001) |

Record types (`x_RecordType`), following `docs/benchmarking/FOCUS_ANALYSIS.md`
section 6:

| x_RecordType | What it shows |
|---|---|
| `usage_on_demand` | daily usage, EC = BC = CC = LC = ListUnitPrice x PricingQuantity (AI, Engineering, Marketing, SRE) |
| `usage_negotiated` | daily Cloud Storage at a negotiated rate: EC = BC = CC < LC (Data) |
| `usage_anomaly_surge`, `usage_anomaly_spike` | the injected anomalies (same columns as on-demand usage) |
| `commitment_purchase` | monthly commitment fee: BC = 300.00, EC = 0 |
| `usage_commitment_used` | usage covered by the commitment: BC = 0, EC = applied share |
| `commitment_unused` | unused part of the commitment: BC = 0, EC > 0, quantities and unit prices empty, LC = CC = 0 (not verified against a FOCUS 1.2 worked example) |
| `usage_partly_covered` | hours of the same VM above the commitment, a separate undiscounted line |
| `usage_shared` | Networking line with no tags (shared pool) |
| `usage_untagged` | usage in an unowned project with no tags (Unallocated) |
| `credit` | negative, EC = LC = CC = BC |
| `tax` | 5% of the month's billed usage and purchases, no quantity, no sub-account |
| `correction` | ChargeClass Correction, billed in 2026-10 for a 2026-09 charge, negative |
| `adjustment` | negative service-level adjustment in 2026-11 |
| `usage_equal_amount` | two lines equal in every column except `x_LineId`; both are real and must be kept |

Per month the commitment lines satisfy sum EffectiveCost = sum BilledCost,
so the file's EffectiveCost and BilledCost totals are equal while 12 lines
differ.

### Raw tables (dataset `variancelens`)

Loaded by `variancelens.ingest.load.load_sample`: every file is read and
checked first, then each table is replaced whole (no append). Text is kept
as written (empty field = NULL); timestamps need a time zone and are stored
in UTC; money and quantities are `DECIMAL(38, 9)` (BigQuery `NUMERIC`), and a
value with more than 9 decimal places is rejected, never rounded.

| Table | Content |
|---|---|
| `raw_focus_billing` | `focus_billing.csv`, all columns |
| `raw_gcp_billing_export` | `gcp_billing_export.csv`, all columns; `cost`, `cost_at_list`, `credits_amount`, `usage_amount` decimal |
| `raw_budget` | `budget.csv`; a duplicate department x month is rejected |
| `raw_cloudability_costs` | optional `cloudability_costs.csv`, a Cloudability-format cost report (REQ-019, **mocked format**: see "Cloudability-format import" below). Columns renamed by `config/cloudability_import.yaml`: `usage_date` (DATE), `vendor`, `account_id`, `account_name`, `service_name`, `region`, `currency` (`default_currency` when the export has no currency column), `unblended_cost`, `amortized_cost` (decimal). Unmapped columns are not loaded. Without the file: an empty table and no manifest row |
| `raw_load_manifest` | one row per loaded raw table (the Cloudability export only when present): `data_source` (`sample`), `table_name`, `source_file`, `row_count`, `file_sha256`, `loaded_at` (UTC); for `raw_focus_billing` only (NULL for the other tables): `focus_version` (the FOCUS version, NULL when only a range is known), `focus_version_min`, `focus_version_max` (the range the column names allow) and `focus_version_source` (`metadata`: declared in `focus_metadata.json`; `columns`: read from the column names). A declared version outside the column range, an unknown version, unreadable metadata or columns from versions that exclude each other stop the load (ADR 0001). The committed sample records `1.2` from `metadata` |
| `raw_llm_usage` | `runs/variancelens/llm_usage.jsonl`, loaded by `variancelens.ingest.llm_usage.load_llm_usage` when `ai-spend` runs (REQ-011), not by `make rebuild`; replaced whole. Every line is checked first (`status` in `ok`, `error`, `refused_budget`; `attempt` and token counts integers >= 0; `called_at` a timestamp with time zone; `cost_usd` decimal); a bad line names its line number. Only run, call, month, model, prompt, status, token, time and cost fields are loaded: no prompt text, output or input hash |

### Cloudability-format import (REQ-019, mocked format)

**Mocked.** The export shape is assumed, not taken from or checked against a
real Cloudability export, and there is no API integration. The example
`data/examples/cloudability/cloudability_costs.csv` is synthetic.

| `stg_billing` column | From the export | Assumption |
|---|---|---|
| `source_system` | `'CLOUDABILITY'` | |
| `provider_name`, `publisher_name`, `invoice_issuer_name` | `vendor`, through `provider_names` (for example `Amazon` -> `Amazon Web Services`); unlisted vendors keep their value | the vendor is the provider and the invoice issuer |
| `sub_account_id`, `sub_account_name` | `account_id`, `account_name` | |
| `service_name`, `service_category` | `service_name`; category through `service_categories`, else `Other` | the export has no FOCUS ServiceCategory |
| `region_id` | `region` | |
| `charge_category`, `charge_frequency` | `Usage`, `Usage-Based` | every row is usage. Credits, purchases, tax and corrections cannot be told apart, and no row is a correction |
| `charge_period_start` / `_end` | `usage_date` to the next day (UTC) | one row is one day |
| `billing_period_start` / `_end`, `billing_month` | the calendar month of `usage_date` | the billing month is the usage month |
| `billed_cost` | `unblended_cost` | unblended cost is what is invoiced (BilledCost) |
| `effective_cost` | `amortized_cost` | amortized cost spreads commitment purchases over their use (EffectiveCost) |
| `line_id`, billing account, SKU, resource, prices, quantities, `tags` | NULL | not in the assumed export; tag rules do not match these lines |

Check `cloudability_overlap` (error) blocks a provider and billing month that
is in the export and in another source, so a cloud bill is never counted twice.

### Staging: `variancelens.stg_billing` (one row per source line)

Built by `variancelens.transform.staging.build_staging` from
`sql/variancelens/staging/stg_billing.sql` (REQ-002). Column meanings are
FOCUS 1.2; names are snake_case. Nothing is de-duplicated: every raw line is
one staged line. Money and quantities are exact decimals; timestamps are UTC.

| Column | From FOCUS | From GCP native export |
|---|---|---|
| `source_system` | `FOCUS` | `GCP_NATIVE` |
| `line_id` | `x_LineId` | NULL (the export has no line id) |
| `billing_account_id`, `billing_account_name` | BillingAccountId, BillingAccountName | billing_account_id, NULL |
| `sub_account_id`, `sub_account_name` | SubAccountId, SubAccountName | project_id, project_name |
| `provider_name` | ServiceProviderName, else ProviderName (removed in FOCUS 1.4) | `Google Cloud` |
| `publisher_name`, `invoice_issuer_name` | PublisherName, InvoiceIssuerName | `Google Cloud` |
| `service_name`, `service_category`, `service_subcategory` | ServiceName, ServiceCategory, ServiceSubcategory | service_description, category by service name (else `Other`), NULL |
| `sku_id`, `resource_id`, `resource_name`, `region_id` | SkuId, ResourceId, ResourceName, RegionId | sku_id, NULL, NULL, location_region |
| `charge_category` | ChargeCategory, case-insensitive to Usage / Purchase / Tax / Credit / Adjustment; other values kept | cost_type: regular -> Usage, tax -> Tax, adjustment and rounding_error -> Adjustment; other values kept |
| `charge_class` | ChargeClass (`Correction`, case-insensitive) | NULL |
| `charge_frequency`, `charge_description` | ChargeFrequency, ChargeDescription | NULL, sku_description |
| `commitment_discount_id`, `commitment_discount_status` | CommitmentDiscountId, CommitmentDiscountStatus | NULL |
| `charge_period_start`, `charge_period_end` | ChargePeriodStart, ChargePeriodEnd | usage_start_time, usage_end_time |
| `billing_period_start`, `billing_period_end`, `billing_month` | BillingPeriodStart, BillingPeriodEnd, `YYYY-MM` of the start (UTC) | first day of invoice_month, one month later, `YYYY-MM` |
| `billing_currency` | BillingCurrency | currency |
| `billed_cost` | BilledCost | cost + credits_amount |
| `effective_cost` | EffectiveCost | cost + credits_amount |
| `list_cost`, `contracted_cost` | ListCost, ContractedCost | cost_at_list, cost |
| `list_unit_price`, `contracted_unit_price`, `pricing_quantity`, `pricing_unit` | ListUnitPrice, ContractedUnitPrice, PricingQuantity, PricingUnit | NULL |
| `consumed_quantity`, `consumed_unit` | ConsumedQuantity, ConsumedUnit | usage_amount, usage_unit |
| `tags` | Tags (JSON text) | labels (JSON text) |

A FOCUS column the file lacks is staged as a typed NULL. The GCP mapping of
credits (netted into both billed and effective cost) and of contracted cost
(= cost before credits) follows the FOCUS definitions but is **not verified
against a live export or the FOCUS converters**.

### Marts (dataset `variancelens`)

Built in registry order by `variancelens.transform.models.build_models`
(`MODELS` lists every staging and mart file with the tables it reads).

| Table | Grain | Columns |
|---|---|---|
| `mart_cost_monthly` | billing_month x billing_currency x source_system x provider_name x sub_account_id x sub_account_name x service_category x service_name x charge_category x charge_class | the grain columns, `line_count`, and `billed_cost`, `effective_cost`, `list_cost`, `contracted_cost` each summed on its own (exact decimal). Before allocation; corrections stay identifiable through `charge_class` |
| `mart_cost_allocated` | one row per `stg_billing` line | every `stg_billing` column, `tag_<key>` for each key under `tag_keys` in `config/allocation_rules.yaml` (first non-blank raw variant), `department` (first matching rule; `Unallocated` when none; `Shared` for the pool), `allocation_rule` (rule name or `(no rule matched)`), `rules_version` |
| `mart_department_monthly` | billing_month x billing_currency x cost_metric x department | `cost_metric` (`BilledCost` or `EffectiveCost`, each spread on its own), `line_count` (direct lines), `direct_cost`, `shared_allocated` (sum over the shared pools of each pool's share, 9-decimal: `proportional_to_direct` pool x direct / direct of all receivers, `even` pool / number of receivers; receivers are departments with positive direct cost, so a department with net credits gets 0), `total_cost`, `correction_cost` (part of `total_cost` from ChargeClass `Correction` lines, which correct an earlier period), `share_of_month_total` (fraction of the month's total of that metric), `is_unallocated` (no shared cost), `is_unspread_pool` (a pool kept as its own row in a month with no receiver), `rules_version` |
| `mart_shared_pools` | billing_month x billing_currency x cost_metric x pool | each shared pool declared in `shared_costs` (REQ-007, G-09): `pool`, `pool_method` (`proportional_to_direct` or `even`), `pool_line_count`, `pool_cost` (exact decimal, from `mart_cost_allocated`), `receiver_count` (departments with positive direct cost, not Unallocated, not an unspread pool), `allocation_base` (their direct cost summed for `proportional_to_direct`, their number for `even`; 0 when none), `is_spread` (false: the pool stays as its own row in `mart_department_monthly`), `rules_version`. Per pool, spread plus unspread equals `pool_cost` within 0.01 (check `shared_pools_distributed`) |
| `mart_shared_breakdown` | billing_month x billing_currency x cost_metric x department x pool x pool_provider_name x pool_service_name | which pool and shared service a receiving department's `shared_allocated` came from (REQ-008, G-10; several pools G-09): `pool`, `pool_method`, `pool_line_count`, `pool_service_cost` (that service's part of the pool), `department_direct_cost`, `allocation_weight` (the department's direct cost for `proportional_to_direct`, 1 for `even`), `allocation_base` (from `mart_shared_pools`), `shared_amount` = pool_service_cost x allocation_weight / allocation_base (9-decimal), `rules_version`. Receiving departments only (positive direct cost, not Unallocated, not an unspread pool); no rows for a pool nobody can receive. Per department and metric the rows sum to `shared_allocated` within 0.01 (check `shared_breakdown_reconciles`) |
| `mart_daily_anomalies` | charge_date x billing_currency x cost_metric x department | daily usage cost against a calendar-day baseline (REQ-010): one row for every day from the department's first day of daily usage to the last such day in the data (a day without usage is 0.00). `charge_month` (`YYYY-MM` of the charge date, UTC), `line_count`, `cost`, `baseline_days` (rows in the window: the `baseline_days` calendar days before, fewer at the start), `trailing_mean`, `trailing_stddev` (sample), `excess_cost` (cost - trailing_mean), `z_score` (excess / stddev, 2 decimals; NULL when the stddev is 0 or NULL). Daily lines only: ChargeFrequency `Usage-Based` (or none and ChargeCategory `Usage`), charge period of at most one day, not ChargeClass `Correction`. Thresholds in `config/variance_thresholds.yaml` (`daily_anomaly`) are applied by `variancelens.variance` |
| `mart_ai_spend` | billing_month x billing_currency x cost_metric x provider_name x service_name x department | AI services in the bill (REQ-011): allocated lines with ServiceCategory `AI and Machine Learning`, each metric on its own. `line_count`, `cost` (exact decimal, corrections included as billed), `token_lines` (lines whose ConsumedUnit, trimmed and lower-cased, is exactly `token` or `tokens`), `token_quantity` (ConsumedQuantity of those lines). A unit such as `1K Tokens` is not counted as tokens: it would need a scale factor |
| `mart_reconciliation` | layer x source_system x billing_month x billing_currency x cost_metric | `layer` (`raw` 1, `staged` 2, `mart_cost_monthly` 3, `allocated` 4, `department` 5; the report total is checked against `staged` by `variance.find_variances`, AC-REQ-006-3), `layer_rank`, `source_system` (`FOCUS`, `GCP_NATIVE`, or `ALL` for the sum of sources; `department` has `ALL` rows only), `cost_metric` (`BilledCost` or `EffectiveCost`: one row each, never added together), `line_count` (NULL for `department`), `amount` (exact decimal). Raw GCP totals use the staging formula cost + credits for both metrics |
| `mart_budget_variance` | billing_month x billing_currency x cost_metric x department | every month from the first to the last month in the data (a month with no cost is 0.00, so the prior month is never skipped), `is_unallocated`, `actual_cost` (`total_cost` - `correction_cost`: current-period cost), `correction_cost`, `total_cost`, `budget` (USD only; NULL = no budget), `variance_amount`, `variance_pct` (NULL when the budget is NULL or 0), `prior_month`, `prior_month_cost` (NULL in the first month of the data), `mom_change_amount`, `mom_change_pct` (NULL when the prior cost is NULL or 0). Amounts rounded to 0.01 before differences are taken |
| `mart_forecast` | billing_month x billing_currency x cost_metric x department | month-end forecast (REQ-017), the rows of `mart_budget_variance`: `is_unallocated`, `forecast_status` (`forecast`: the month's charges do not yet cover its billing period; `complete`: they do, the actuals are final; `no_daily_usage`: no daily usage line in the month), `as_of_date` (last day with daily usage in the month, same for every department of the month, currency and metric), `days_in_month` (billing period), `days_elapsed`, `run_rate_days` (`forecast.run_rate_days`, fewer when fewer days have passed), `remaining_days`, `cost_to_date` (`actual_cost`), `daily_run_rate` (the department's daily usage in the window / `run_rate_days`; 0 for a spread pool), `projected_direct_cost` (window usage x `remaining_days` / `run_rate_days`), `projected_shared_cost` (each spread pool's projection x `allocation_weight` / `allocation_base` of `mart_shared_breakdown`), `forecast_cost` (the sum of the three; these four are NULL unless `forecast`), `budget`, `forecast_variance_amount`, `forecast_variance_pct`, `trailing_mean_cost` (mean `actual_cost` of up to `forecast.trailing_months` previous months; NULL in the first month), `trailing_months`. Daily usage: the lines of `mart_daily_anomalies`, in the month of their charge date; fees, purchases, credits and corrections are never extrapolated. Money rounded to 0.01 |
| `mart_variance_drivers` | billing_month x billing_currency x cost_metric x department x provider_name x service_name | `cost`, `prior_cost` (previous calendar month, 0.00 when absent), `change_amount`, `change_pct`, `change_rank` (1 = largest absolute change in the department-month). Corrections excluded; only rows with cost in either month |

Analysis queries (`sql/variancelens/analysis/`, run by `variancelens.variance`
with parameters, not stored as tables): `period_departments.sql` sums
`actual_cost` per department over two windows of whole months, plus an
`(all departments)` row; `period_drivers.sql` ranks provider x service by the
absolute change between the windows (top N per department, unchanged rows
dropped); `llm_usage_monthly.sql` sums `raw_llm_usage` per model and
prompt version for the UTC month of the call (calls by status, tokens,
estimated USD). Thresholds for findings: `config/variance_thresholds.yaml` (a
finding needs both the percentage and the amount; a `daily_spike` finding needs enough baseline days, the amount and the z-score, and carries `date`, `day_cost`, `baseline_mean`, `baseline_days`, `excess_cost`, `z_score` (null for a flat baseline) and no drivers).

Checks (`sql/variancelens/checks/`): cost semantics on `stg_billing`
(`charge_category_values` (warn), `effective_equals_billed_credit_tax`,
`commitment_purchase_effective_zero`,
`contracted_equals_list_without_negotiated_rate`, `commitment_cost_coverage`),
data quality (`raw_row_counts`, `staging_key_fields_not_null`,
`charge_period_in_billing_period`, `single_billing_currency`,
`duplicate_line_ids`) and `cost_reconciliation` over `mart_reconciliation`
(every layer has raw's line count and a total less than 0.01 away, per
metric), `budget_coverage` over `mart_department_monthly` and
`raw_budget`, `cloudability_overlap` (no provider and billing month in both the Cloudability export and another source, REQ-019), `shared_pools_distributed` (each pool of `mart_shared_pools` is spread or kept unspread in full, within 0.01 per pool, month and metric), and `shared_breakdown_reconciles` (`mart_shared_breakdown`
sums to `shared_allocated` per department, month and metric).
`charge_category_values` and `budget_coverage` warn; the rest are errors. Causes and actions: `docs/runbook.md` section 2.

### Reporting views (dataset `variancelens`, for Looker Studio)

**Where they come from.** `sql/variancelens/reporting/rpt_*.sql`, REQ-018.
They are `CREATE OR REPLACE VIEW` statements, last in `MODELS`, rebuilt by
`make rebuild`.

**Rules shared by every view:**
- They repeat mart figures and compute nothing new.
- No ids, no tags.
- Each has `month_start` (DATE, the first day of the billing month) for
  Looker's date controls.
- Money is exact decimal (`{{ MONEY }}`).
- One row per `cost_metric`: a chart filters one metric and never adds the
  two (build sheet: `docs/looker_studio.md`).

| View | Grain | Columns |
|---|---|---|
| `rpt_department_month` | billing_month x billing_currency x cost_metric x department | `month_start`, `billing_month`, `billing_currency`, `cost_metric`, `department`, `is_unallocated`; `direct_cost`, `shared_allocated` (`mart_department_monthly`, 0.00 for a month without cost); `total_cost`, `correction_cost`, `actual_cost`, `budget`, `variance_amount`, `variance_pct` (percent), `prior_month_cost`, `mom_change_amount`, `mom_change_pct` (percent), all from `mart_budget_variance`; `budget_status` (`no budget` when the budget is NULL, else `over budget` / `under budget` / `on budget` by the sign of `variance_amount`; the findings and their thresholds stay in the report); `share_of_month_total` (a fraction, 0.14 = 14%) |
| `rpt_service_month` | billing_month x billing_currency x cost_metric x provider_name x service_category x service_name x charge_category x charge_class | `mart_cost_monthly` with sub-accounts and sources summed away. `line_count`; `cost` (`billed_cost` in the BilledCost rows, `effective_cost` in the EffectiveCost rows). Per month and metric it sums to the `staged` total of `mart_reconciliation` |
| `rpt_daily_cost` | charge_date x billing_currency x cost_metric x department | `mart_daily_anomalies` without `trailing_stddev`, plus `month_start` (of the charge month) and `is_spike`. `is_spike` uses the rule the report uses for `daily_spike` findings: `spike_condition()` in `variancelens/variance/analysis.py`, thresholds from `config/variance_thresholds.yaml`, written into the view when it is built. After a threshold change, run `make rebuild` |
| `rpt_shared_breakdown` | as `mart_shared_breakdown` | `month_start` plus every `mart_shared_breakdown` column except `rules_version` (`pool`, `pool_method` and `allocation_weight` since G-09) |
| `rpt_ai_spend` | as `mart_ai_spend` | `month_start` plus `mart_ai_spend` (`token_lines` as integer) |
| `rpt_data_freshness` | one row per raw table in `raw_load_manifest` | `table_name`, `source_file`, `data_source`, `row_count`, `loaded_at`. Billing tables also have `first_billing_month`, `last_billing_month` and `staged_lines` from `stg_billing`; for the budget these are NULL |

### Report outputs and LLM usage log (generated, git-ignored)

JSON contracts (REQ-020): every document below, and the stdout of `rebuild`,
`variance` and `evals`, starts with `schema` (its name) and `schema_version`
(`MAJOR.MINOR`: `1.0`, except `notify_summary`, `report`, `showback`, `step_record` and `workflow_status` `1.1`). Each is described by a JSON Schema (Draft
2020-12) in `schemas/variancelens/<schema>.schema.json`; shared definitions
(money, percentages, months, findings, facts) are in `common.schema.json`.

| Schema | Produced by |
|---|---|
| `variance_facts` | `variance` stdout |
| `report` | `report_<month>.json`. 1.1 (ING-04) adds the optional `focus_version` |
| `run` | `run_<id>.json` and `report` stdout |
| `showback` | `showback_<month>.json` |
| `ai_spend` | `ai-spend` stdout |
| `forecast` | `forecast` stdout (REQ-017) |
| `rebuild_summary` | `rebuild` stdout |
| `evals_summary` | `evals` stdout |
| `llm_usage_record` | each line of `llm_usage.jsonl` |
| `notify_summary` | `notify` stdout and, on a dry run, `outbox_<month>.json`. 1.1 (REQ-016) adds the optional `attempts` per channel: delivery attempts made, 0 when skipped |
| `notification` | each line of `notifications.jsonl` |
| `step_record` | each line of `steps.jsonl`. 1.1 (REQ-017) adds the step `forecast` |
| `workflow_status` | `status` stdout. 1.1 (REQ-017) adds the step `forecast` |

Conventions:

* Money is a string with two decimal places (`"1234.50"`) and a percentage
  a string with one (`"19.6"`), never a JSON number.
* Estimated LLM USD in the run record, usage log and evals summary is an
  exact decimal string and may use an exponent for tiny amounts (`"1.2E-7"`).
* `null` means not available, and an availability object says why.
* Documents built from SQL reject unknown fields. The model-written
  commentary guarantees only what verification enforces (see below).
* Usage-log lines written before REQ-020 have no stamp; read them as 1.0.

Validation: `variancelens.schemas.validator("<schema>")` returns a
`jsonschema` validator with every schema registered (`jsonschema` is in the
dev group).

Versioning: a new optional field is a minor bump; removing, renaming or
retyping a field is a major bump. `tests/unit/test_schemas.py` records each
file's version and SHA-256, so an unversioned change fails CI.

| File | One per | Fields |
|---|---|---|
| `outputs/variancelens/report_<month>.md` | report | header with cost metric, config versions and the FOCUS version of the input (declared, exact from the columns, or a range; ADR 0001); totals, findings with SQL drivers, departments, corrections, unavailable analyses; with a verified commentary also the summary, explanations, actions and the hypotheses under their own heading |
| `outputs/variancelens/report_<month>.json` | report | `run_id`, `status` (`verified` or `fallback`), `model`, `prompt` (name, version), `verification` (numbers checked and matched, problems), `focus_version` (from `raw_load_manifest`: `version`, null for a range, `minimum`, `maximum`, `source` `metadata` or `columns`; `null` without a FOCUS file; not sent to the model), `facts` (what the model saw: findings numbered `F1`..., `data_source`), `commentary` (`null` unless verified) |
| `outputs/variancelens/showback_<month>.md` | showback | per cost metric (EffectiveCost, then BilledCost, never added): department table (lines, direct, shared, total, share of month; Unallocated and every unspread pool on their own rows; total row), each shared pool with its method and services, and what each department received from each pool and service. No AI text |
| `outputs/variancelens/showback_<month>.json` | showback | `report` (`showback`), `report_month`, `currency`, `rules_version`, `data_source` (`name`, `synthetic`), `metrics[]` of `cost_metric`, `metric_meaning`, `totals` (`direct_cost`, `shared_cost`, `total_cost`, `lines`: every allocated line of the month, the pool's included), `departments[]` (`department`, `lines`, `direct_cost`, `shared_cost`, `total_cost`, `share_pct`), `unallocated`, `unspread_shared_pool` (same shape or `null`: the first unspread pool), `unspread_shared_pools[]` (every one, schema 1.1), `shared_pool_services[]` (`pool`, `method`, `provider`, `service`, `lines`, `cost`), `shared_breakdown[]` (`department`, `pool`, `provider`, `service`, `amount`); `pool` and `method` since schema 1.1 (G-09). Money as `"123.45"`, percent as `"12.3"`; no run id or timestamp, so a rerun on the same data is byte-identical |
| `ai-spend` output (stdout, JSON; not written to a file) | command run | `report` (`ai_spend`), `report_month`, `cost_metric`, `currency`, `data_source`; `cloud_ai`: `available`, `reason`, `lines`, `total_cost`, `share_of_month_pct` (of the month's total in the same metric), `prior_month`, `prior_month_cost`, `change_amount` (both `null` when the prior month has no billing data; see `month_over_month`), `services[]` (`provider`, `service`, `lines`, `cost`, `prior_cost`, `change_amount`, `change_pct`, `tokens` {`available`, `reason`, `token_quantity`, `cost_per_million_tokens`}: only when every line of the service is in tokens), `departments[]` (`department`, `lines`, `cost`); `own_llm_usage`: `available`, `reason`, `note` (estimated, not billed), `calls`, `total_tokens`, `cost_usd` (6 decimals), `models[]` (`model`, `prompt_name`, `prompt_version`, `calls`, `ok_calls`, `error_calls`, `refused_calls`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `cost_usd`). The two parts are never added together; no IDs |
| `forecast` output (stdout, JSON; not written to a file) | command run | REQ-017: `report` (`forecast`), `report_month`, `cost_metric`, `currency`, `data_source`, `thresholds_version`, `forecast` (`available`, `reason`: why there is none), `method` (text), `calendar` (`as_of_date`, `days_in_month`, `days_elapsed`, `remaining_days`, `run_rate_days`), `total` (`cost_to_date` as the variance report states it, `forecast_cost`, `budget`, `budgeted_forecast_cost` (departments with a budget), `forecast_variance_amount`, `forecast_variance_pct`), `departments[]` (`department`, the `mart_forecast` amounts, `trailing_months`, `forecast_over_budget`: both `budget_variance.over_budget` thresholds met), `unallocated` (same amounts), `flagged[]` (department names). Without a forecast `method`, `calendar`, `total` and `unallocated` are `null` and the lists empty. Department figures are rounded one by one, so they may differ from the total by cents; no IDs |
| `runs/variancelens/run_<id>.json` | run | `status`, `attempts`, file paths, `tokens_used`, `cost_usd`, `alerts`, `verification` |
| `runs/variancelens/llm_usage.jsonl` | LLM call (appended) | `run_id`, `call_id`, `called_at` (UTC), `report_month`, `attempt`, `model`, `prompt_name`, `prompt_version`, `input_sha256`, `input_chars`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `cost_usd` (decimal string, from LiteLLM's price map; 0 for offline models), `latency_ms`, `status` (`ok`, `error`, `refused_budget`), `error`, `output_text` (first 20,000 characters) |
| `outputs/variancelens/outbox_<month>.json` | dry run of `notify` | what would have been sent (REQ-013): `report_month`, `mode` (`dry_run`), `report_status`, `facts_sha256`, `message` (`kind`, `subject`, `text`: figures from the facts, owner per finding, AI headline only if verified, report file name), `channels` (empty). No timestamp, so a rerun is byte-identical |
| `runs/variancelens/notifications.jsonl` | delivered message (appended) | `sent_at` (UTC), `kind` (`report`), `report_month`, `channel` (`slack`, `email`), `report_status`, `facts_sha256` (SHA-256 of the report's facts, sorted keys), `dedupe_key` (SHA-256 of kind, month, channel, status and facts hash; a key already present is not sent again unless `--force-send`), `subject`, `text_sha256`. Holds no message text and no secret |
| `runs/variancelens/steps.jsonl` (or `VARIANCELENS_STEP_LOG`) | command run (appended; `status` is not recorded) | REQ-015: `run_id` (12 hex, not the report's), `step` (`rebuild`, `variance`, `report`, `showback`, `ai-spend`, `forecast`, `notify`, `evals`), `report_month` (`null` for `rebuild` and `evals`), `started_at`, `finished_at` (UTC), `duration_seconds`, `status` (`ok` exit 0, `blocked` exit 2, `error` exit 1), `exit_code`, `error` (first error logged, the command's own line first, secrets redacted, at most 500 characters; `null` on success), `backend` (`null` when the settings could not be read) |
| `status` output (stdout, JSON; not written to a file) | command run | REQ-015: `report_month`, `checked_at`, `healthy`, `exit_code` (0 healthy, 1 tables missing or a step whose last run failed, 2 a blocking check or no billing line for the month), `problems[]`, `warnings[]`, `next_action`, `warehouse` (`backend`, `dataset`, `tables_present`), `sources[]` (one per raw table of the load manifest: `table_name`, `source_file`, `rows_loaded`, `loaded_at`, `lines_in_month`, `first_charge_date` and `last_charge_date` (charge start dates, corrections of earlier periods left out; `null` for the budget), `status`: `ok`, `partial` (charges do not cover the whole billing period: the report's full-month rule), `missing_data`; from `sql/variancelens/analysis/source_status.sql`), `checks` (`run`, `passed`, `failed_errors[]`, `failed_warnings[]`), `steps[]` (each step's last run for the month, the last run for `rebuild` and `evals`: `step`, `last_status` (`ok`, `blocked`, `error`, `not_run`), `run_id`, `finished_at`, `duration_seconds`, `exit_code`, `error`), `step_log` (`file` name only, `records`, `unreadable_lines`) |

Budget owners (`config/owners.yaml`, version 1, REQ-013): one entry per
department of `config/allocation_rules.yaml` plus `Unallocated` and
`Shared`, each with `name`, `slack` (`@handle` or `<@MEMBER_ID>`) and
`email`. The committed values are synthetic (`example.com`).

Delivery retry policy (`config/delivery.yaml`, version 1, REQ-016):
`retry.max_attempts` (3), `retry.base_delay_seconds` (1; the wait doubles
after each failed attempt), `retry.max_delay_seconds` (30; also caps a
`Retry-After` header). Used by `notify` and by the alerts of `report`; only
transient errors are retried (runbook section 13).

Commentary shape (prompt `prompts/variancelens_commentary.md`): `headline`,
`overview`, `items[]` (`finding_id`, `department`, `kind`, `title`,
`explanation`, `observed_drivers[]` of `provider` and `service` from that
finding's SQL drivers, `hypotheses[]` of `statement` and `status` =
`unverified: needs confirmation by the budget owner`, `recommended_action`,
`numbers`), `data_caveats[]`. Guaranteed in a verified report (schema
`report`): `headline`, `overview` and `items`, and in each item
`finding_id` (a finding of the facts), `department`, `kind`, `explanation`,
`numbers`, `observed_drivers` and `hypotheses` (each object or array, or
`null`); hypotheses carry the exact unverified status. `title`,
`recommended_action` and `data_caveats` are asked for but not enforced, and
the model may add keys. Evaluation cases: `evals/README.md`.

## Default source `focus-gcp`: real Google Cloud rows of the FOCUS 1.0 sample

| Item | Value |
|---|---|
| Publisher | FinOps Foundation, [FOCUS-Sample-Data](https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data/tree/main/FOCUS-1.0) (see also the [FOCUS sandbox](https://www.finops.org/insights/focus-sandbox/)); CC BY 4.0 |
| File | `FOCUS-1.0/focus_data_table.csv.gz` (full table, 496,305,507 bytes, 5,488,359 rows), served by Git LFS |
| Integrity | SHA-256 `c198cda74cbde4b11b9be289815bda7e9ac62042f1d023ad9bc8fbf7bff1018c` (the published Git LFS object id), checked before extraction |
| Filter | `ProviderName = 'Google Cloud'`, streamed; all 44 columns and every value copied unchanged |
| Output | `data/raw/focus_gcp/focus_gcp_billing.csv` + `extract_manifest.json` (source URL, hashes, counts); not committed |
| Rows | 115 (the 10,000-row sample used by the demo has no Google Cloud rows) |
| Billing period | 2024-03 (`BillingPeriodStart` `2024-03-01 08:00:00`, `BillingPeriodEnd` `2024-03-31 07:00:00`, as published) |
| Charge period | `ChargePeriodStart` from 2024-03-20 15:00 to 2024-03-21 14:00, hourly lines: about one day of the month |
| Currency | USD |
| Amounts | BilledCost total 3.108526; EffectiveCost total 0 (every line); ListCost equals BilledCost |
| Anonymization | done by the FinOps Foundation before publication (see the FOCUS-Sample-Data repository); this project does not de-anonymize or alter anything |
| Budget, history | none |

`scripts/download_sample.py` checks the row count, currency, billing month,
charge period range and both cost totals above after every extraction and
fails if any differs.

What the pipeline does with it:

* **Budget, month-over-month, drivers, daily spikes**: no data, so the facts
  mark them `available: false` with the reason and the report lists them
  under "Not available for this data". No synthetic budget or history is
  loaded (`data/budget.csv` is ignored), no month is filled in, no date is
  changed. `FINOPS_BUDGET_PATH` loads a real budget if one exists.
* **Billed vs effective cost**: department tables use EffectiveCost (0 here);
  billed cost is shown next to it in the totals, the direct-cost table and
  the service table. One is never used in place of the other.
* **Partial month**: check 06 warns instead of blocking because nothing is
  compared (no budget, no earlier month). With a budget or history it blocks.
* **Quirks, kept as delivered** (check 08 warns):
  ChargeCategory is `usage` (FOCUS: `Usage`). Staging matches the five FOCUS
  values case-insensitively, and the raw table keeps `usage`. ServiceCategory
  is `GCP`, which is not a FOCUS value, so the `shared-platform-services` rule
  (by category) does not apply to the Networking lines. SubAccountName,
  ResourceId, ChargeFrequency and ChargeClass are empty. PricingCategory is
  `standard`. Timestamps have no `T` / `Z`.
* **Allocation**: 26 lines have tags; `business_unit` `RiyadhProcurement`
  (19 lines) and `JeddahIT` (7) map to Procurement and IT through the existing
  suffix rules. The other 89 lines are Unallocated.
* **Duplicates**: the file's `Id` column (a line id; not a FOCUS 1.0 column)
  is part of the staging duplicate key. Five pairs of Networking lines differ
  only in `Id` and are separate charges: all 115 lines are kept.
* **focus-validator** (`scripts/run_focus_validator.py` on the extract) fails
  7 rules, all from the published file: the four `*Period*` columns are not
  ISO 8601 with `Z`, ChargeFrequency is null, PricingCategory `standard` is
  not capitalized, and ServiceCategory `GCP` is not allowed. The CI validator
  step checks the synthetic export, which conforms.

## Demo source `synthetic-demo`

| Data | Source | Real or synthetic |
|---|---|---|
| Schema, providers, accounts, services, regions, SKUs, tag sets | FinOps Foundation FOCUS 1.0 sample (`focus_sample_10000.csv`, CC BY 4.0) | real (anonymized by the Foundation) |
| Cost amounts and the daily series 2025-12 .. 2026-11 | `scripts/synthesize_history.py`, seed 20261130 | synthetic |
| Google Cloud billing lines | same script, GCP standard-export format | synthetic (exercises the GCP native export mapping) |
| `data/budget.csv` | same script: trailing 6-month mean of anomaly-free cost x (1 + 5..10%), rounded to $100 | synthetic |
| Five injected anomalies | same script; ground truth in `data/synthetic/known_anomalies.json` | synthetic |

Why synthetic amounts: the sample's costs are anonymized (about $101 in total
for one month), which cannot support a budget variance story. Reports from this
source carry `[synthetic demo data]` in the subject.

## raw: `finops_raw.load_manifest`

One row per raw table per load: data_source, data_label, is_synthetic,
table_name, source_file, row_count, required_nonempty, loaded_at. Check 01
compares each raw table with it; `--skip-load` reads the data source from it.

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
| line_id | string | the source's own line id, used only in the duplicate key | Id (FOCUS sample column, not FOCUS 1.0; empty if absent) | NULL |
| region_id | string | region | RegionId | location.region |
| charge_category | string | Usage, Purchase, Tax, Credit, Adjustment | ChargeCategory (the five values matched case-insensitively; others unchanged) | cost_type: regular -> Usage, tax -> Tax, adjustment / rounding_error -> Adjustment |
| charge_period_start | timestamp | start of the charge period; part of the duplicate key | ChargePeriodStart | usage_start_time |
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
