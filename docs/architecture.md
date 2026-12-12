# Architecture

**Principle: numbers are computed by SQL, words are written by the LLM, and
code checks that the two agree.** The LLM never calculates anything; it only
describes a JSON of results that SQL already produced.

```mermaid
flowchart LR
  subgraph Sources
    A[FOCUS sample schema<br/>+ synthetic 12 months<br/>AWS / Azure / OCI]
    B[GCP billing export<br/>native format]
    C[budget.csv]
    D[allocation_rules.yaml]
  end
  subgraph Warehouse["BigQuery (DuckDB locally)"]
    R[(finops_raw)]
    S[staging<br/>stg_billing]
    M[marts<br/>allocation, variance,<br/>drivers, anomalies]
    Q{{sql/checks}}
    U[(llm_usage<br/>ai_summaries)]
  end
  A & B & C -->|load.py| R --> S --> M
  D -->|allocate.py compiles CASE| M
  M --> Q
  M -->|variance.py thresholds| V[facts JSON]
  V -->|summarize.py LiteLLM| L[commentary JSON]
  L -->|verify.py| X{numbers match?}
  X -->|yes| N[notify.py Slack / email]
  X -->|no: retry once, then data only + alert| N
  L -. tokens and cost .-> U
  M --> LS[Looker Studio]
  U --> LS
```

## Data flow

| Step | Module | What happens |
|---|---|---|
| 1 Load | `load.py` | Raw files -> `finops_raw.*` with WRITE_TRUNCATE (idempotent; survives sandbox expiry). Log tables are created if missing, never truncated. |
| 2 Staging | `sql/staging/` | Rename to project columns, map GCP native -> FOCUS, union, drop exact duplicates, extract normalized tag columns. |
| 3 Allocation | `allocate.py` + `sql/marts/mart_cost_allocated.sql` | YAML rules compiled into one SQL `CASE` (first match wins); every line gets exactly one department and the name of the rule that matched. |
| 4 Marts | `sql/marts/` | Shared pool redistributed proportionally; budget variance, MoM, drivers, daily anomalies, unallocated, service view, LLM usage. |
| 5 Checks | `quality.py` + `sql/checks/` | Error checks block the report; warnings do not. |
| 6 Variance | `variance.py` | Applies `config/thresholds.yaml`, ranks findings, builds the ID-free facts JSON. |
| 7 Commentary | `summarize.py` + `llm_usage.py` | Versioned prompt, LiteLLM call, token/cost caps, usage logged. |
| 8 Verify | `verify.py` | Shape, coverage, structured numbers, every number in free text. Retry once with feedback, then fall back to the data table and alert. |
| 9 Deliver | `report.py` + `notify.py` | Markdown/HTML/Slack; dry run when nothing is configured. |

## Tables

| Table | Grain | Purpose |
|---|---|---|
| `finops_raw.focus_billing` | billing line (day) | FOCUS 1.0 lines for AWS, Azure, OCI |
| `finops_raw.gcp_billing_export` | billing line (day) | GCP standard export, nested fields flattened |
| `finops_raw.budget` | department x month | budget in USD |
| `finops_raw.llm_usage` | LLM call | tokens, USD, model, prompt version, input hash, output |
| `finops_raw.ai_summaries` | pipeline run | final status, verification counts, commentary, report |
| `finops_mart.stg_billing` | billing line | unified, de-duplicated, FOCUS-shaped, tag columns |
| `finops_mart.mart_cost_allocated` | day x account x service x department | allocation result with rule name and rules version |
| `finops_mart.mart_department_monthly` | department x month | direct + shared = total; Unallocated kept separate |
| `finops_mart.mart_budget_variance` | department x month | actual, budget, variance, MoM, 3-month average |
| `finops_mart.mart_variance_drivers` | department x service x month | change vs last month, ranked |
| `finops_mart.mart_daily_anomalies` | department x day | trailing 28-day mean, stddev, z-score |
| `finops_mart.mart_unallocated` | month (+ top 5 sources) | unallocated and shared-pool share of total |
| `finops_mart.mart_service_monthly` | provider x service x month | billed / effective / list cost, savings |
| `finops_mart.mart_llm_usage_monthly` | month x model x prompt | the reporter's own AI spend |

## Two backends, one set of SQL

`warehouse.py` renders each SQL file with Jinja and a dialect object. Only five
macros differ (`regex_match`, `json_str`, `month_str`, `add_days`, type names).
DuckDB runs everything locally and in CI with no credentials;
`tests/test_bigquery_sql.py` parses every rendered file as BigQuery SQL with
sqlglot so BigQuery-only syntax errors are caught before they reach GCP.
Only load jobs and DDL are used, never DML, so the BigQuery sandbox works.

## Access control

| Identity | Permissions | Why |
|---|---|---|
| Service account `finops-reporter` | `roles/bigquery.jobUser` on the project | run query and load jobs |
| same | `roles/bigquery.dataEditor` on `finops_raw` and `finops_mart` only | read/write only its own datasets |
| GitHub Actions | `roles/iam.workloadIdentityUser` on that service account, via a Workload Identity Pool whose provider only accepts tokens from this repository | short-lived credentials, no key file anywhere |
| Looker Studio viewers | `roles/bigquery.dataViewer` on `finops_mart` (or a viewer-credentials data source) | dashboards read marts, never raw |

Setup: `scripts/setup_gcp_wif.sh` (one-time, run by a project owner).

## Secrets

API keys, Slack webhooks and SMTP passwords live in GitHub Secrets and are
passed as environment variables. The repository holds only `.env.example`
(variable names). `.gitignore` excludes `.env` and key files. Enable GitHub
secret scanning and push protection on the repository.

## Responsible AI

| Risk | Control |
|---|---|
| Wrong numbers | LLM never computes; every number is verified against SQL (0.5% tolerance), retry once, then data-only fallback + alert |
| Invented causes | prompt allows only the `drivers` from SQL as causes; unexplained -> "needs confirmation from the budget owner" |
| Data leakage | only aggregates and names go to the LLM; no account IDs, resource IDs, raw lines or tags (`tests/test_summarize.py::test_no_identifiers_sent_to_llm`) |
| Silent prompt drift | prompts are versioned files; version, model, input hash and output logged per call |
| Runaway AI cost | per-run token and USD caps checked before each call; refused calls logged |
| Unreviewed output | every report states the model, prompt version and "N/N numbers matched SQL" |
