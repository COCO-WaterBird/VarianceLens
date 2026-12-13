# Third-party data and software

## Data

| What | Source | License | How it is used |
|---|---|---|---|
| FOCUS 1.0 sample billing data, full table (`FOCUS-1.0/focus_data_table.csv.gz`, SHA-256 `c198cda74cbde4b11b9be289815bda7e9ac62042f1d023ad9bc8fbf7bff1018c`) | https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data/tree/main/FOCUS-1.0 (described at https://www.finops.org/insights/focus-sandbox/) | CC BY 4.0 | **Default input.** Downloaded at run time by `scripts/download_sample.py`, checked against its SHA-256, and its 115 `ProviderName = 'Google Cloud'` rows are extracted unchanged to `data/raw/focus_gcp/` (not committed). Real billing data, anonymized by the FinOps Foundation; billing period 2024-03. Attribution: FinOps Foundation, FOCUS Sample Data. |
| FOCUS 1.0 sample billing data (`focus_sample_10000.csv`) | https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data | CC BY 4.0 | Synthetic demo only. Downloaded at run time by `scripts/download_sample.py --dataset sample-10000` (not committed). Its schema, providers, accounts, services, regions, SKUs and tags are the templates for the synthetic history. Attribution: FinOps Foundation, FOCUS Sample Data. |
| FOCUS specification (column names and semantics) | https://focus.finops.org | CC BY 4.0 | Column definitions followed in staging and in the data dictionary. |

## Software used as dependencies (not copied)

| Package | License | Used for |
|---|---|---|
| google-cloud-bigquery, db-dtypes | Apache 2.0 | BigQuery load jobs and queries (`warehouse.py`) |
| LiteLLM | MIT (core) | one interface to Gemini / Claude / OpenAI; `completion_cost`, `token_counter`, `cost_per_token` |
| DuckDB | MIT | local and CI warehouse running the same SQL |
| pandas, pyarrow | BSD-3 / Apache 2.0 | data frames, Parquet |
| Jinja2 | BSD-3 | SQL and prompt templating |
| PyYAML | MIT | config files |
| requests | Apache 2.0 | sample download, Slack webhook |
| pytest | MIT | tests |
| sqlglot | MIT | parsing the BigQuery-dialect SQL in tests |
| focus-validator 1.0.0 (FinOps Foundation) | MIT (see its repository) | CI conformance check, in an isolated venv (`requirements-validator.txt`) |
| google-github-actions/auth, actions/* | Apache 2.0 / MIT | GitHub Actions: Workload Identity Federation, checkout, cache, artifacts |

## Code adapted from other projects

None so far. All SQL and Python in this repository was written for this
project. The FOCUS Use Case Library questions ("cost by service / by
sub-account", "savings vs list price") shaped `mart_service_monthly`, and the
Google Cloud billing export documentation shaped the GCP -> FOCUS mapping in
`sql/staging/stg_gcp_billing.sql`, but no query text was copied.

If code is copied later, keep its original license header, add a row here
(source URL, file, license) and say "adapted from <url>" in the commit message.
