# Looker Studio dashboard (stage 3)

Looker Studio is built in its web UI; this file is the build sheet so the
dashboard can be recreated by anyone. All pages read `finops_mart` (never
`finops_raw` except the two log tables, through the mart view).

## Data sources

Add each as a BigQuery data source (project = `GCP_PROJECT`):

| Data source | Table | Notes |
|---|---|---|
| Department monthly | `finops_mart.mart_budget_variance` | set `billing_month` type to Text, or add a calculated field `PARSE_DATE("%Y-%m", billing_month)` as Year Month |
| Allocated cost | `finops_mart.mart_cost_allocated` | `charge_date` as Date; enables daily charts and rule drill-down |
| Unallocated | `finops_mart.mart_unallocated` | filter `account_rank = 1` for one row per month |
| Daily anomalies | `finops_mart.mart_daily_anomalies` | |
| Drivers | `finops_mart.mart_variance_drivers` | |
| Services | `finops_mart.mart_service_monthly` | provider / service view, savings vs list |
| AI summaries | `finops_raw.ai_summaries` | latest run per month: filter on max `created_at` |
| LLM usage | `finops_mart.mart_llm_usage_monthly` | |

Report-level control: a drop-down on `billing_month`, default = latest.

## Page 1 - Overview

- Scorecards: total cost (`mart_unallocated.total_cost`), department actual vs
  budget, total variance %, unallocated %.
- Time series: monthly `actual_cost` vs `budget` summed over departments, 12 months.
- Stacked bar: `mart_service_monthly.effective_cost` by provider, by month.

## Page 2 - Department allocation

- Table: department, direct_cost, shared_allocated, actual_cost (from `mart_budget_variance`).
- Stacked bar by department and service category (`mart_cost_allocated`).
- Table: allocation_rule x cost, to show which rules carry the money (rules audit).
- Unallocated trend line with a 5% reference line.

## Page 3 - Variance and AI commentary

- Bar: variance_amount by department, sorted, conditional color (over red / under green).
- Table: drivers for the selected department (`mart_variance_drivers`, `change_rank <= 3`).
- Daily cost line per department with anomaly points (`z_score >= 4`).
- Text: `ai_summaries.headline` and `report_markdown` for the selected month,
  plus `status` and `numbers_matched / numbers_checked` so readers see the
  commentary was verified.

## Page 4 - LLM spend

- Scorecards: calls, total tokens, cost_usd this month.
- Table: model x prompt_version x calls / tokens / cost / successful_calls.
- Line: cost_usd by month next to total cloud cost (the reporter's AI cost
  as a share of the spend it explains).

## Sharing

Use "Viewer's credentials" for finance users with `bigquery.dataViewer` on
`finops_mart`, or "Owner's credentials" for a read-only service account. Do
not share edit access to the data sources.
