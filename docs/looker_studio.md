# Looker Studio dashboard (REQ-018)

Looker Studio is built in its web UI. This file is the build sheet, so anyone
can recreate the dashboard by hand.

The dashboard reads only the six `rpt_` views of the `variancelens` dataset
(`BQ_DATASET`, default `variancelens`). `make rebuild` creates them after the
marts (`sql/variancelens/reporting/`). The views are plain `CREATE OR REPLACE
VIEW` statements over the marts. They compute nothing new: every figure
already reconciles in `mart_reconciliation`, and `tests/unit/test_reporting.py`
checks the views against the report. The dashboard has no ids (accounts,
resources, lines, commitments) and no tags.

Status: **the views are implemented and tested on DuckDB. The dashboard has
not been built yet, and the views have not been run on BigQuery** (the
sandbox run is due at the milestone gate).

## Rules every page follows

- **One cost metric at a time.**
  - Every view with money has one row per `cost_metric` (`BilledCost`,
    `EffectiveCost`).
  - Add one report-level drop-down control on `cost_metric`: **single select,
    no "all" option, default `EffectiveCost`**. Untick "Allow multiple
    selections" and set a default selection.
  - A chart that sums `cost` without this filter adds BilledCost to
    EffectiveCost, which is wrong. To guard against it, add a chart-level
    filter `cost_metric` = `EffectiveCost` to any chart that does not inherit
    the report control.
- **One currency.** Show `billing_currency` in the scorecard subtitle. The
  sample has one currency (USD); with several, also add a `billing_currency`
  single-select control.
- **Name the metric.** Every chart title ends in "(metric: …)", using the
  control value.
- **Corrections stay visible.** Charges for earlier periods are shown
  separately:
  - `rpt_department_month.correction_cost`;
  - `rpt_service_month.charge_class` = `Correction`.
- **Month control.** Use a date range control on `month_start` (type Date,
  granularity Year Month). The default is the last full month; on the sample
  that is 2026-11.

## Data sources

Add each view as a BigQuery data source: project = `GCP_PROJECT_ID`, dataset
= `variancelens`. Field types to set after adding it:

| Data source | View | Grain | Field types |
|---|---|---|---|
| Departments | `rpt_department_month` | month x currency x metric x department | `month_start` Date (Year Month); money fields Currency (USD); `variance_pct`, `mom_change_pct` Number with suffix "%" (already percentages, 53.0 = 53%: the Percent type would show 5300%); `share_of_month_total` Percent (a fraction, 0.14 = 14%) |
| Services | `rpt_service_month` | month x metric x provider x service x charge category x charge class | `month_start` Date; `cost` Currency |
| Daily cost | `rpt_daily_cost` | charge day x metric x department | `charge_date` Date; `cost`, `trailing_mean`, `excess_cost` Currency; `is_spike` Boolean |
| Shared costs | `rpt_shared_breakdown` | month x metric x department x pool service | `month_start` Date; money fields Currency |
| AI spend | `rpt_ai_spend` | month x metric x provider x AI service x department | `month_start` Date; `cost` Currency |
| Data freshness | `rpt_data_freshness` | one row per loaded source table | `loaded_at` Date & Time |

Column definitions: `docs/data_dictionary.md`, "Reporting views".

## Page 1: Budget overview

- **Scorecards** (`rpt_department_month`), summed over departments for the
  selected month:
  - `rpt_department_month.total_cost`;
  - `rpt_department_month.actual_cost` against `rpt_department_month.budget`;
  - `rpt_department_month.variance_amount`.
- **Unallocated share.** A scorecard of `rpt_department_month.total_cost`
  filtered to `rpt_department_month.is_unallocated` = true, next to the
  total. Add a reference line at 5%.
- **Variance by department.** A bar chart of
  `rpt_department_month.variance_amount` by `rpt_department_month.department`,
  sorted descending. Colour by `rpt_department_month.budget_status`: over
  budget red, under budget green, no budget grey.
- **Department table.** Columns:
  - `rpt_department_month.department`, `rpt_department_month.direct_cost`,
    `rpt_department_month.shared_allocated`,
    `rpt_department_month.correction_cost`,
    `rpt_department_month.actual_cost`, `rpt_department_month.budget`;
  - `rpt_department_month.variance_pct`,
    `rpt_department_month.mom_change_amount`,
    `rpt_department_month.mom_change_pct`,
    `rpt_department_month.share_of_month_total`.
- **Trend.** A time series over all months (ignore the date control for this
  chart) of `rpt_department_month.actual_cost` and
  `rpt_department_month.budget`.

## Page 2: Services and providers

- **Provider and category mix.** A stacked column chart of
  `rpt_service_month.cost` by `rpt_service_month.month_start`, broken down by
  `rpt_service_month.provider_name`; add a second chart broken down by
  `rpt_service_month.service_category`.
- **Top services.** A table of `rpt_service_month.service_name`,
  `rpt_service_month.charge_category`, `rpt_service_month.charge_class`,
  `rpt_service_month.line_count` and `rpt_service_month.cost`, sorted by cost.
- **Corrections.** The same table with a filter on
  `rpt_service_month.charge_class` = `Correction`.

## Page 3: Daily cost and spikes

- **Daily cost.** A line chart of `rpt_daily_cost.cost` by
  `rpt_daily_cost.charge_date`, broken down by `rpt_daily_cost.department`.
  Add `rpt_daily_cost.trailing_mean` as a dashed series for the selected
  department.
- **Spike table.** Filter `rpt_daily_cost.is_spike` = true; columns
  `rpt_daily_cost.charge_date`, `rpt_daily_cost.department`,
  `rpt_daily_cost.cost`, `rpt_daily_cost.trailing_mean`,
  `rpt_daily_cost.excess_cost`, `rpt_daily_cost.z_score`.
  - `is_spike` uses the same rule as the report's `daily_spike` findings
    (`spike_condition` in `variance/analysis.py`, thresholds in
    `config/variance_thresholds.yaml`). Do not rebuild the rule in Looker
    with a z-score filter.

## Page 4: Shared costs

- **Who pays for the shared pool.** A stacked bar of
  `rpt_shared_breakdown.shared_amount` by `rpt_shared_breakdown.department`,
  broken down by `rpt_shared_breakdown.pool_service_name`.
- **Basis table.** Columns `rpt_shared_breakdown.department`,
  `rpt_shared_breakdown.pool`, `rpt_shared_breakdown.pool_method`,
  `rpt_shared_breakdown.department_direct_cost`,
  `rpt_shared_breakdown.allocation_weight`,
  `rpt_shared_breakdown.allocation_base`,
  `rpt_shared_breakdown.pool_service_cost` and
  `rpt_shared_breakdown.shared_amount`.
  - A department's shared amount is the pool service's cost times its
    weight, divided by the base.
  - The weight is its direct cost (`proportional_to_direct`) or 1 (`even`).
  - The sum per department equals `rpt_department_month.shared_allocated`.
- **Pool control.** Add a drop-down on `rpt_shared_breakdown.pool` when the
  rules declare more than one pool (the sample has one, `Shared`).

## Page 5: AI spend

- **AI services by month.** A column chart of `rpt_ai_spend.cost` by
  `rpt_ai_spend.month_start`, broken down by `rpt_ai_spend.provider_name`.
- **AI table.** Columns `rpt_ai_spend.service_name`,
  `rpt_ai_spend.department`, `rpt_ai_spend.cost`,
  `rpt_ai_spend.token_lines` and `rpt_ai_spend.token_quantity`.
- VarianceLens's own LLM usage is not in the warehouse yet (C-07). Read it
  from the `ai-spend` command output, and label it as an estimate.

## Page 6: Data freshness

- **Freshness table.** Columns `rpt_data_freshness.table_name`,
  `rpt_data_freshness.data_source`, `rpt_data_freshness.row_count`,
  `rpt_data_freshness.staged_lines`, `rpt_data_freshness.loaded_at`,
  `rpt_data_freshness.first_billing_month` and
  `rpt_data_freshness.last_billing_month`.
- A reader checks here that the last billing month is the month shown before
  trusting the other pages. The `status` command and the daily workflow
  (REQ-015, REQ-014) give the same answer outside the dashboard.

## Sharing and access

- **Viewers.** Grant BigQuery Data Viewer on the `variancelens` dataset only,
  plus BigQuery Job User on the project (needed to run the view queries).
  Set the data sources to "Viewer's credentials".
- **Owner's credentials.** Use them only with a read-only identity. Never give
  dashboard viewers edit access to the data sources.
- **Sandbox expiry.** Tables in the BigQuery sandbox expire after 60 days, and
  a view over an expired table fails. The scheduled workflow
  (`.github/workflows/variancelens.yml`, REQ-014) rebuilds every table on
  each run, daily at the least, which keeps them alive when the repository
  variable `VARIANCELENS_BACKEND` is `bigquery`. If the dashboard shows "table not found",
  run `make rebuild` (runbook section 1).
- AI commentary is not in the warehouse (C-07). Link the report output
  (`outputs/variancelens/report_<month>.md` or the notification) in a text
  box instead.

## Legacy: `finops_reporter` dashboard

This is the older dashboard, which reads the `finops_mart` tables of the old
pipeline. It is kept for reference until that pipeline is retired.

| Data source | Table | Notes |
|---|---|---|
| Department monthly | `finops_mart.mart_budget_variance` | `billing_month` as Text, or calculated `PARSE_DATE("%Y-%m", billing_month)` |
| Allocated cost | `finops_mart.mart_cost_allocated` | `charge_date` as Date |
| Unallocated | `finops_mart.mart_unallocated` | filter `account_rank = 1` |
| Daily anomalies | `finops_mart.mart_daily_anomalies` | |
| Drivers | `finops_mart.mart_variance_drivers` | |
| Services | `finops_mart.mart_service_monthly` | |
| AI summaries | `finops_raw.ai_summaries` | latest run per month: max `created_at` |
| LLM usage | `finops_mart.mart_llm_usage_monthly` | |

The pages were laid out the same way as above: overview, department
allocation, variance with drivers and AI commentary (`ai_summaries.headline`,
`numbers_matched / numbers_checked`), and LLM spend. Share it with
`bigquery.dataViewer` on `finops_mart`.
