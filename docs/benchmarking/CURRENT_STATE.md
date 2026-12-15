# Current state assessment

Phase 1 of the benchmarking. What VarianceLens actually does today, based on
the code, configuration and test and run evidence on branch
`feat/real-gcp-focus-data` (last commit `0d19c33`, plus the uncommitted
scaffolding from 2026-12-12). Assessed 2026-12-12/13.

Every statement cites a file or a command that was run. "Implemented" means
the code exists; "verified" means a test or a reproducible run shows it
working. Nothing here was inferred from file names alone.

## 1. Evidence collected

| Command | Result |
|---|---|
| `uv run pytest -q` | 133 passed, 0 skipped (126 existing tests + 7 scaffolding import tests) |
| `make test` (`uv run pytest -q --ignore=tests/integration`) | 133 passed |
| `make lint` (ruff on `src/variancelens`, `tests/unit`) | passed |
| `uv run python -m finops_reporter.pipeline --no-notify` | exit 0; source `focus-gcp`, 115 rows, month 2024-03, all blocking checks pass, 2 warnings (`report_month_complete`, `focus_value_conformance`), 0 findings, commentary verified 2/2 numbers |
| `uv run python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --no-notify` | exit 0; 131,400 FOCUS + 4,772 GCP native + 130 budget rows; all 9 checks pass; 6 findings; verified 79/79 numbers |
| same, `--skip-load --model offline-flaky` | attempt 1 rejected (77/80 matched: changed unallocated amount and invented number caught), attempt 2 verified 79/79 |
| same, `--skip-load --model offline-faulty` | both attempts rejected; data-only report written; alert raised (`outputs/alerts.log`) |
| `grep '"backend": "bigquery"' runs/*.json` | no match in 23 run logs: **no recorded run against BigQuery** |

Tests per file: `test_allocate.py` 13, `test_verify.py` 13,
`test_focus_gcp_source.py` 11, `test_quality.py` 11, `test_variance.py` 9,
`test_summarize.py` 6, `test_llm_usage.py` 6, `test_config.py` 5,
`test_known_anomalies.py` 5, `test_bigquery_sql.py` 3 (all in `tests/`),
plus `tests/unit/test_package_skeleton.py` (7 parametrized cases).
No local `.env` exists, so every run above was a dry run (DuckDB, offline
model, nothing sent).

## 2. Architecture

### 2.1 Technology stack versus the confirmed decisions (Section 4)

| Area | Current | Decision | Consistent? |
|---|---|---|---|
| Warehouse | Two backends: DuckDB (default locally and in CI) and BigQuery (`FINOPS_BACKEND=bigquery`, used by `monthly_report.yml`); one Jinja SQL set (`warehouse.py`) | BigQuery sandbox primary | **Partly.** BigQuery path exists and is sandbox-shaped, but has never been run (section 1); DuckDB is the de-facto primary |
| Loading | BigQuery: `load_table_from_dataframe` with `WRITE_TRUNCATE` / `WRITE_APPEND` (`warehouse.py:250-263`); DuckDB: `CREATE TABLE AS` / `INSERT INTO ... BY NAME` (`warehouse.py:209`, local only) | load jobs, no INSERT | Yes for BigQuery |
| Transform | `CREATE OR REPLACE TABLE ... AS SELECT` and `CREATE OR REPLACE VIEW` in `sql/staging`, `sql/marts` | same | Yes |
| Rebuild | one command reloads raw (WRITE_TRUNCATE) and rebuilds all models: `python -m finops_reporter.pipeline` | one command from `data/sample/` | **No**: inputs come from `data/raw/` (download) or `data/synthetic/` (generated); `data/sample/` is empty |
| Data | default `focus-gcp`: 115 Google Cloud rows of the FinOps Foundation FOCUS 1.0 sample ("real billing data, anonymized by the FinOps Foundation", `config.py:41-46`); `synthetic-demo`: amounts generated, but accounts, services, tags and names taken from the Foundation's 10,000-row sample (`scripts/synthesize_history.py:193-213`) | synthetic FOCUS-aligned data in `data/sample/`; no real customer or company billing data | **No** (see C-02) |
| Scheduling | GitHub Actions cron: daily checks-only, monthly report on the 3rd (`.github/workflows/monthly_report.yml`) | GitHub Actions; weekly delivery for P1 | GitHub Actions yes; cadence monthly, not weekly |
| Python tooling | `pip install -e ".[dev,llm,bigquery]"` in both workflows; `uv` + `uv.lock` + Makefile added as scaffolding | uv | **Partly**: new CI `unit` job uses uv; existing jobs use pip |
| Docker | none | none until Milestone 3 | Yes |
| Money precision | `float64` in pandas (`load.py:100,109,121`), `FLOAT64`/`DOUBLE` in SQL (`warehouse.py:97`), rounding in marts | NUMERIC in BigQuery, Decimal in Python | **No** (see C-04) |
| LLM | LiteLLM, any provider; offline deterministic writers for tests | LLM explains only | Yes |
| Settings | `GCP_PROJECT`, `FINOPS_RAW_DATASET`, `FINOPS_MART_DATASET`, ADC (no key file) | `GCP_PROJECT_ID`, `BQ_DATASET`, `GOOGLE_APPLICATION_CREDENTIALS`, `LLM_API_KEY` | **No** (see C-05) |

### 2.2 Directory structure and components

| Path | Responsibility |
|---|---|
| `src/finops_reporter/` | the working pipeline (13 modules, ~2,300 lines) |
| `src/variancelens/` | scaffolding only: empty subpackages `ingest`, `transform`, `variance`, `explain`, `report`, `config.py` |
| `sql/raw`, `sql/staging`, `sql/marts`, `sql/checks` | 1 log-table DDL, 3 staging models, 8 marts, 9 checks |
| `config/` | `allocation_rules.yaml` (v4), `thresholds.yaml` (v3, `finops_reporter` only), `variance_thresholds.yaml` (v1, `variancelens`, added 2026-12-13 for REQ-009; the old file goes when `finops_reporter` is retired), `focus_validator_overrides.yaml` |
| `prompts/` | `variance_summary.md` (1.3.0, `finops_reporter` only), `variancelens_commentary.md` (1.0.0, `variancelens`, added 2026-12-13 for REQ-012: observed drivers and hypotheses as separate fields; the old prompt goes when `finops_reporter` is retired) |
| `scripts/` | download and extract FOCUS sample, synthesize history, export FOCUS CSV, run focus-validator, simulate failures, set up Workload Identity Federation |
| `tests/` | 10 test files (pytest), fixtures `tiny_wh`, `synthetic_wh`, `known_anomalies` in `conftest.py` |
| `docs/` | architecture, runbook, data dictionary, Looker Studio build sheet, development plan (Chinese), benchmarking, requirements |
| `.github/workflows/` | `ci.yml` (unit job + full job), `monthly_report.yml` |

### 2.3 Module dependencies

`pipeline` orchestrates and imports `config`, `load`, `models`, `quality`,
`variance`, `llm_usage`, `summarize`, `verify`, `report`, `notify`,
`warehouse`. Below it: `models -> allocate, warehouse`; `verify ->
summarize, llm_usage`; `report -> summarize, verify`; `notify -> report`;
`load, quality, variance, warehouse -> config`. No cycles; `warehouse` is the
only module that talks to a database.

### 2.4 Data flow and execution model

`pipeline.run()` (`pipeline.py:85-196`) is a single synchronous process:
load (unless `--skip-load`) -> build all models -> pick the month -> run
checks (exit 2 on any `error`) -> stop if `--checks-only` -> variance and
facts -> LLM with caps -> verify, retry once, fallback -> render Markdown,
HTML, JSON -> flush LLM usage and AI summary log -> deliver (unless
`--no-notify`) -> write `runs/run_<id>.json`. All exceptions are caught in
one place, alerted, and mapped to exit codes 0 / 1 / 2.

## 3. Business logic

| Capability | Evidence | Assessment |
|---|---|---|
| Billing ingestion | `load.py` types FOCUS and GCP native files, writes `load_manifest`; `test_focus_gcp_source.py` (11 tests), check 01 | Works, verified locally. Inputs are not in `data/sample/`. A FOCUS file without `ProviderName` fails in staging (`stg_focus_billing.sql` selects it directly) |
| FOCUS mapping | `stg_focus_billing.sql` (FOCUS 1.0 columns only, ChargeCategory case-insensitive); `stg_gcp_billing.sql` (native -> FOCUS) | Works for 1.0. **Suspected mapping error**: GCP native `BilledCost = cost` excludes credits while `EffectiveCost = cost + credits` (`stg_gcp_billing.sql` header, lines 8-10). On a GCP invoice credits reduce the amount due, so billed totals are likely overstated; to be confirmed against the FOCUS BilledCost definition (FOCUS_ANALYSIS.md). ServiceCategory for native rows is a hard-coded list |
| Cost calculation | sums in SQL; EffectiveCost drives allocation, variance, drivers, anomalies, reconciliation; BilledCost and ListCost carried and shown | One metric used consistently for variance. BilledCost is not reconciled. On `focus-gcp` EffectiveCost is 0 on every row, so the headline is $0.00 (report states both) |
| Cost allocation | `allocate.py` compiles ordered YAML rules into one SQL CASE; rule name and version on each line; shared pool redistributed proportionally (`mart_department_monthly.sql`); Unallocated kept separate; `test_allocate.py` (13), check 05 | Verified locally, including hand-calculated tests. One pool, one method |
| Showback | department table in every report (direct, shared, total; billed and effective for `focus-gcp`); `mart_department_monthly`, `mart_service_monthly` | Implemented inside the monthly report; no separate showback report |
| Variance | `mart_budget_variance.sql` (actual vs budget, MoM, trailing 3-month average), `variance.py` thresholds (% and $), `mart_variance_drivers.sql` | Verified (`test_variance.py`, `test_known_anomalies.py`: 5 of 5, 0 false alerts in 2026-08). **Defect**: MoM uses `LAG` over rows, so a department missing a month is compared with an older month. Prior-period corrections (`ChargeClass`) are not read |
| Anomaly detection | `mart_daily_anomalies.sql` z-score vs trailing 28 rows; thresholds in `thresholds.yaml` | Verified on synthetic data. **Defect**: window is 28 *rows*, not 28 days; days with no cost are absent rather than zero |
| Forecasting | none: `grep -rli forecast src sql config` finds only advice text in the offline writer (`summarize.py:128`) and the new empty `variancelens/variance/__init__.py` docstring | Missing |
| AI / LLM cost analysis | own LLM usage: `llm_usage` log table and `mart_llm_usage_monthly` view; per-call tokens, USD, model, prompt version | VarianceLens's own spend only. AI services in the bill appear only as a ServiceCategory, with no dedicated analysis or token metrics |
| LLM-assisted reporting | `summarize.py`, `verify.py`, `llm_usage.py`, prompt 1.3.0; ID-free facts (`test_no_identifiers_sent_to_llm`); every number checked (0.5%); retry once; fallback; caps | Verified locally with offline models (section 1). Not measured with a real model. Causes are limited to SQL drivers; the output has no separate field for unverified hypotheses (explanations and "needs confirmation" share one text field) |

## 4. Engineering quality

| Area | Evidence | Assessment |
|---|---|---|
| Data validation | 9 SQL checks (`sql/checks/01`-`09`), `error` blocks with exit 2 | Good coverage of row counts, nulls, dates, ChargeCategory values, single currency, reconciliation, month completeness, budget coverage, duplicates |
| Financial reconciliation | check 05: allocated and department totals within 0.01 of staging, line counts equal | EffectiveCost only; staging vs raw is checked by check 09 on BilledCost; report totals are not checked against marts separately |
| Duplicate handling | `stg_billing.sql` drops rows equal on source, line id, account, service, SKU, resource, region, tags, charge period start, category and both costs | **Risk**: for GCP native rows `line_id` and `resource_id` are NULL, so two legitimate identical charges in the same hour would be collapsed; duplicates are judged partly by equal amounts |
| API integrations | Slack incoming webhook (`requests`, 20 s timeout), SMTP (30 s timeout), LiteLLM (`timeout=120`, `num_retries=1`) | No retry for Slack or email; a failed delivery exits 1 with an alert. No inbound API |
| Error handling | specific exceptions (`RuleError`, `SourceMissing`, `BudgetExceeded`, `LLMCallError`, `DeliveryError`); single catch in `pipeline.run`; exit codes; sandbox-expiry hint in the error alert | Good. No notification dedupe across runs: a rerun sends the report again |
| Logging and monitoring | `logging` per module; `runs/run_<id>.json` (checks, status, tokens); `outputs/alerts.log`; Actions artifact kept 90 days; workflow-level failure alert | Whole-run status only; no per-step durations; data freshness only via `report_month_complete` |
| Security | Workload Identity Federation (`scripts/setup_gcp_wif.sh`: `bigquery.jobUser` on the project, `bigquery.dataEditor` on the two datasets); secrets from env; `.env` ignored; identifier guard `check_identifier` | Good. `GOOGLE_APPLICATION_CREDENTIALS` in the new `.env.example` invites a key file, against the WIF design (C-05) |
| Automated testing | 126 tests on DuckDB; BigQuery SQL parsed with sqlglot; known-anomaly end-to-end; drills | Good locally. No test runs against BigQuery; no `tests/integration` content; no `evals/` cases |
| Documentation | `README.md`, `docs/architecture.md`, `docs/runbook.md` (7 failure sections with real log excerpts), `docs/data_dictionary.md`, `docs/looker_studio.md`, `THIRD_PARTY.md` | Thorough. `docs/development_plan.md` contained employer, job-description and interview references (C-06, resolved 2026-12-13) |

## 5. BigQuery sandbox compatibility

| Question | Evidence | Answer |
|---|---|---|
| Does pipeline SQL use DML? | `grep -rniE "\b(insert|update|delete|merge)\b" sql` finds none; log tables use `CREATE TABLE IF NOT EXISTS`; the only `INSERT` is the DuckDB-only append path (`warehouse.py:209`) | No DML in BigQuery paths |
| Streaming or scheduled queries? | no `insert_rows`, no scheduled query or transfer config anywhere; scheduling is `monthly_report.yml` | None |
| One-command rebuild after expiry? | raw tables are WRITE_TRUNCATE and models are `CREATE OR REPLACE` on every run; runbook section 1 documents the expiry case | Yes for raw and marts, from downloaded or generated files (not `data/sample/`). **No** for the append-only log tables `llm_usage` and `ai_summaries`: they expire after 60 days and cannot be rebuilt |
| Ever run on BigQuery? | no `bigquery` backend in any run log | **Not verified** |

## 6. Conflicts with the confirmed decisions, and proposed migrations

Not migrated in this phase.

| ID | Conflict | Proposed migration |
|---|---|---|
| C-01 | Inputs are `data/raw/` (download) and `data/synthetic/` (generated), not `data/sample/` | REQ-001: commit a small synthetic FOCUS-aligned dataset to `data/sample/`; make it the default source. **Partly resolved 2026-12-13**: `data/sample/` exists and `variancelens.ingest` loads it; the `finops_reporter` pipeline still reads `data/raw/` and `data/synthetic/` until it is retired |
| C-02 | Default source `focus-gcp` is real (anonymized) billing data; the synthetic demo reuses names, accounts and tags from the Foundation sample | REQ-001: generate `data/sample/` from scratch with invented names; keep `focus-gcp` only as an optional, clearly labelled input or remove it (decision needed). **Partly resolved 2026-12-13**: `data/sample/` uses only invented names; the decision on `focus-gcp` and `synthetic-demo` is still open |
| C-03 | DuckDB is the de-facto primary; BigQuery never run | REQ-003: keep DuckDB as the local test engine for SQL unit tests (no BigQuery needed), make BigQuery the documented primary, add a manual `tests/integration` rebuild test and record its evidence |
| C-04 | Money as float64 / FLOAT64 | REQ-004: `NUMERIC` in BigQuery tables (`DECIMAL(38,9)` in DuckDB) via a dialect type, `Decimal` at Python boundaries; tolerance stays 0.01 |
| C-05 | Settings names and two datasets vs `GCP_PROJECT_ID` + one `BQ_DATASET`; ADC/WIF vs `GOOGLE_APPLICATION_CREDENTIALS` | REQ-003: read the new names (old names as fallback during migration); one dataset with `raw_` / `stg_` / `mart_` prefixes; keep `GOOGLE_APPLICATION_CREDENTIALS` optional and documented as local-only, WIF in CI |
| C-06 | `docs/development_plan.md` named an employer, a job requisition and interview preparation | **resolved 2026-12-13**: rewritten as a neutral project plan (capability mapping and design points; technical content unchanged) |
| C-07 | Append-only log tables expire in the sandbox | REQ-015/REQ-012: also write LLM usage and run summaries as JSON files uploaded as Actions artifacts (already partly done: `runs/llm_usage.jsonl`); treat the tables as a 60-day window |
| C-08 | Existing CI jobs and `monthly_report.yml` use pip | Milestone 1: switch to `uv sync` once `finops_reporter` is ported |
| C-09 | Delivery cadence monthly (P1 asks for weekly) | REQ-014: add a weekly month-to-date run; keep the monthly close report. **Resolved 2026-12-14** in `variancelens.yml` (daily status, Monday month-to-date, close on the 3rd) |
| C-10 | Two scheduled pipelines would report the same month twice; `monthly_report.yml` failed daily at sign-in (no WIF variables set) | **Decided 2026-12-14 (owner)**: `monthly_report.yml` runs only by hand; remove it when `finops_reporter` is retired. `variancelens.yml` uses `VARIANCELENS_BACKEND` (DuckDB until set to `bigquery`) |

## 7. Coverage summary

Details, evidence and next actions per ID are in
[REQUIREMENTS_MATRIX.md](../requirements/REQUIREMENTS_MATRIX.md).

| Status (capability, in `finops_reporter`) | Requirements |
|---|---|
| Verified locally | REQ-004, REQ-005, REQ-006, REQ-007 |
| Implemented, partly verified | REQ-001, REQ-002, REQ-009, REQ-012, REQ-008, REQ-010, REQ-013, REQ-016 |
| Implemented, not verified | REQ-003 (BigQuery never run), REQ-014 (no scheduled run evidence), REQ-015, REQ-018 (no dashboard), REQ-020 (JSON files only) |
| Partial | REQ-011 (own LLM spend only) |
| Not started | REQ-017, REQ-019 |

None is Done under the Definition of Done, which requires the code in
`src/variancelens/` and synthetic `data/sample/` input.

## 8. Not verified

* Any run on BigQuery (sandbox or otherwise).
* Any scheduled GitHub Actions run, Slack or email delivery: no workflow
  run history was inspected (not available locally).
* Commentary quality with a real LLM (only offline writers were run).
* The Looker Studio dashboard (build sheet only).
* The suspected GCP native BilledCost mapping error (needs the FOCUS
  definition and a real export).
