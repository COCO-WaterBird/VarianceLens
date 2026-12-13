# Changelog

One line per change or fix. Newest first.

## 2026-12-13

- REQ-007: `variancelens` allocation from the unchanged `config/allocation_rules.yaml`: `mart_cost_allocated` gives every staged line one department, rule name and rules version (first match wins, else Unallocated); `mart_department_monthly` spreads the shared pool in proportion to direct cost, per month, currency and cost metric, keeps Unallocated with its share and no shared cost, and keeps a pool nobody can receive. Allocated and department layers added to `mart_reconciliation`; check `budget_coverage` (warn) ported; dialect helpers `regex_match`, `json_str` [REQ-007].
- REQ-006: `mart_reconciliation` holds line counts and totals per layer (raw, staged, `mart_cost_monthly`), source, month, currency and cost metric (BilledCost and EffectiveCost as separate rows); check `cost_reconciliation` (error) fails when a layer differs from raw by a line or by 0.01 or more, and names the largest difference. Tolerance in `config.RECONCILIATION_TOLERANCE`; dialect helper `money_str` [REQ-006].
- REQ-005: five more `variancelens` checks: raw row counts against the load manifest, staging key fields not NULL, charge period inside billing period (corrections exempt), single billing currency, and duplicate ingestion by source line id (lines are reported, never dropped; equal amounts are not duplicates). Any failing `error` check makes `rebuild` exit 2 [REQ-005].
- REQ-004: model registry (`variancelens.transform.models.MODELS`) builds every staging and mart table in dependency order; tests check that it covers every file and matches each file's table references. First mart `mart_cost_monthly` (month x source x sub-account x service x charge category and class; each metric summed on its own, exact decimals). `make rebuild` builds all models [REQ-004].
- REQ-003: `variancelens` BigQuery backend (Parquet load jobs with WRITE_TRUNCATE, DDL only, ADC auth) behind the same `Warehouse` methods as DuckDB; settings `VARIANCELENS_BACKEND`, `GCP_PROJECT_ID`, `BQ_DATASET`, `BQ_LOCATION`, `VARIANCELENS_DUCKDB_PATH`; `make rebuild` prints a JSON summary and exits 0 / 1 / 2. Manual sandbox test in `tests/integration/` [REQ-003].
- Fix: a DuckDB file named like the dataset (`variancelens.duckdb`) made every query ambiguous; the default is now `data/local_warehouse.duckdb` and such names are refused [REQ-003].
- REQ-002: `variancelens.stg_billing` stages FOCUS lines and a synthetic Google Cloud native export (`data/sample/gcp_billing_export.csv`) as one FOCUS 1.2-shaped table; GCP credits are netted into both BilledCost and EffectiveCost (the old mapping excluded them from billed cost); provider falls back to ServiceProviderName so FOCUS 1.4+ files stage; no amount-based de-duplication. Five checks: ChargeCategory values (warn) and four FOCUS cost-semantics rules (error) [REQ-002].
- Tests: `tests/test_bigquery_sql.py::test_every_sql_file_is_covered` ignores `sql/variancelens/`, which `tests/unit/test_sql_bigquery.py` covers [REQ-002].
- REQ-001: synthetic `data/sample/` (646 FOCUS 1.2 lines covering usage, negotiated rates, commitments, credit, tax, correction, adjustment, shared, untagged and equal-amount lines; budgets; known anomalies) from `scripts/make_sample.py`, and `variancelens.ingest.load_sample` loading it into the raw layer with exact decimals, whole-table replace and a manifest with SHA-256 [REQ-001].
- Docs: `docs/development_plan.md` rewritten as a neutral project plan; employer, job-requisition, interview and CV references removed, technical content unchanged (CURRENT_STATE C-06) [NFR-004].
- Docs: benchmarking and requirements documents (CURRENT_STATE, FOCUS / OpenCost / OpenOps analyses, gap analysis G-01..G-29, PRD, matrix, acceptance criteria, implementation plan) [NFR-004].

## 2026-12-12

- Data: default input is now the 115 Google Cloud rows of the official FOCUS 1.0 full sample (`focus_data_table.csv.gz`, SHA-256 checked, streamed, values unchanged); the 12-month synthetic set is the explicit `--data-source synthetic-demo` mode. Reports print the data source and covered dates; demo reports carry `[synthetic demo data]` in the subject.
- Real-data mode: no budget or history is mixed in. Budget variance, month-over-month, drivers, daily spikes, unallocated share and full-month coverage are marked unavailable with a reason (facts `availability`, report section "Not available for this data"). BilledCost is shown next to EffectiveCost, never in its place.
- Fix: staging de-duplication keyed on the charge *day*, which silently merged distinct hourly lines (11 of the 115 real GCP rows). Key is now the charge period start timestamp plus the source's line `Id`: five line pairs differ only in `Id` (with the timestamp alone, 5 lines and 0.057214 USD billed were still dropped).
- New warning checks: 08 `focus_value_conformance` (real GCP rows say ChargeCategory `usage` and ServiceCategory `GCP`) and 09 `duplicates_removed` (lines and billed cost dropped by de-duplication).
- Check 01 now compares every raw table with `finops_raw.load_manifest` (written by each load) and requires only the tables the source must have. Check 06 blocks an incomplete month when it would be compared with a budget or an earlier month, and otherwise warns.
- Staging matches the five FOCUS ChargeCategory values case-insensitively; the raw value is kept.
- Fix: all-null text columns (e.g. SubAccountName in the GCP rows) were typed DOUBLE or DuckDB `NULL`; text columns are now loaded as strings.
- Fix: `.env` values kept inline comments (`FINOPS_BACKEND=duckdb   # ...` from `.env.example` gave an invalid backend).
- `--skip-load` reuses the loaded data source and refuses a different `--data-source`; `--month` defaults to the previous month if present in the data, else the latest month.
- Prompt `variance_summary` 1.3.0: rules for unavailable analyses, billed vs effective cost, synthetic-data caveat. `thresholds.yaml` version 3: `daily_anomaly.min_baseline_days: 7`.
- CI downloads the full sample once (cached extract, archive deleted) and runs the pipeline on both sources.
- Initial version: load -> staging -> allocation -> marts -> checks -> variance -> LLM commentary -> verification -> report -> notify, on DuckDB and BigQuery.
- Data: FOCUS 1.0 sample contains no GCP rows and anonymized amounts (~$101 total); amounts are synthetic and a GCP-native export is generated so the GCP -> FOCUS mapping is exercised. Documented in docs/data_dictionary.md.
- Fix: DuckDB rejects `DATE_ADD(x, INTERVAL -1 DAY)`; added the `add_days` dialect macro (check 06).
- Fix: anomaly A3 (Engineering database decommission) was too small to cross the 15% under-budget threshold; Engineering's main database moved to Cloud SQL in the synthetic GCP estate.
- Fix: focus-validator 1.0.0 needs `multimethod==1.10` and `sqlalchemy<2` (pinned in requirements-validator.txt), must run from its package directory (currency-code file path), and still uses pre-GA column names (5 rules overridden in config/focus_validator_overrides.yaml).
- Synthetic FOCUS export now carries all FOCUS 1.0 columns (validator flagged ChargeClass, CommitmentDiscount*, ListUnitPrice... as missing).
- Pipeline error alert now includes a recovery hint when a warehouse table is missing (runbook drill 1).
