# Requirements matrix

One row per requirement in the [PRD](PRD.md). Agents start each session here
and pick the highest-priority row that is not Verified (under the Definition
of Done), in the order of the [implementation plan](IMPLEMENTATION_PLAN.md).

Updated 2026-12-13 from [CURRENT_STATE.md](../benchmarking/CURRENT_STATE.md).

## Status values

| Status | Meaning |
|---|---|
| Not Assessed | not yet examined |
| Not Started | no code |
| In Progress | partly built: some of the requirement exists, some does not |
| Implemented | code exists for the requirement, but there is no passing test or reproducible run proving it |
| Verified | a passing test or a recorded reproducible run proves the behaviour |
| Mocked | works only against a stand-in; never a real integration |
| Blocked | cannot proceed without a decision or access |

**Scope of the status column:** it describes the capability as it exists
today, almost all of it in `src/finops_reporter/`, run locally on DuckDB.
Under the Definition of Done (code in `src/variancelens/`, input from
`data/sample/`, run in the BigQuery sandbox) **no requirement is Verified
yet**; that is what "Remaining gaps" records.

Evidence commands (run 2026-12-12/13, details in CURRENT_STATE.md §1):
E1 `uv run pytest -q` -> 133 passed; E2 pipeline `--no-notify` (focus-gcp)
-> exit 0, verified 2/2; E3 pipeline synthetic-demo 2026-11 -> exit 0, 9
checks pass, 6 findings, verified 79/79; E4 `--model offline-flaky` -> retry
verified; E5 `--model offline-faulty` -> data-only fallback plus alert;
E6 no run log with backend bigquery; E7 (2026-12-13, REQ-001)
`uv run pytest tests/unit -q` -> 30 passed and `uv run pytest -q` -> 156
passed, `make lint` clean; E8 (2026-12-13, REQ-002) `uv run pytest
tests/unit -q` -> 59 passed and `uv run pytest -q` -> 185 passed, `make
lint` clean; E9 (2026-12-13, REQ-003) `uv run pytest -q` -> 197 passed, 1
skipped (manual BigQuery integration test), `make lint` clean, `make
rebuild` (DuckDB) exit 0; E10 (2026-12-13, REQ-004) `uv run pytest -q` ->
208 passed, 1 skipped, `make lint` clean, `make rebuild` (DuckDB) exit 0
with `mart_cost_monthly` 63 rows; E11 (2026-12-13, REQ-005) `uv run pytest
-q` -> 228 passed, 1 skipped, `make lint` clean, `make rebuild` (DuckDB)
exit 0 with all 10 checks passing; E12 (2026-12-13, REQ-006) `uv run
pytest -q` -> 239 passed, 1 skipped, `make lint` clean, `make rebuild`
(DuckDB) exit 0, `cost_reconciliation` "0 of 32 totals differ from raw";
E13 (2026-12-13, REQ-007) `uv run pytest -q` -> 267 passed, 1 skipped,
`make lint` clean, `make rebuild` (DuckDB) exit 0 with all 12 checks
passing, `cost_reconciliation` "0 of 80 totals differ from raw",
`mart_cost_allocated` 663 rows, `mart_department_monthly` 48 rows; E14
(2026-12-13, REQ-009) `uv run pytest -q` -> 302 passed, 1 skipped, `make
lint` clean, `make rebuild` (DuckDB) exit 0 with all 12 checks passing,
`mart_budget_variance` 48 rows, `mart_variance_drivers` 60 rows; `uv run
python -m variancelens variance --month 2026-11 --period-months 2` exit 0:
EffectiveCost total 4,449.17 USD equals the staged total, findings
`Unallocated` 5.8% (alert) and Marketing over budget 627.26 vs 410.00
(+217.26, 53.0%, driver Cloud Run +225.20); E15 (2026-12-13, REQ-012)
`uv run pytest -q` -> 329 passed, 1 skipped, `make lint` clean, `make demo`
(DuckDB, offline model) exit 0 with the 2026-11 report verified on attempt 1
(27 of 27 figures matched); `report --model offline-flaky` verified on
attempt 2; `report --model offline-faulty` gave the data-only report and the
alert; `LLM_MAX_TOKENS_PER_RUN=500` gave no call, a `refused_budget` usage row,
the data-only report and the alert; `uv run python -m variancelens evals`
(offline) 5 of 5 cases passed on the first attempt. No real model was called.
E16 (2026-12-13, REQ-008) `uv run pytest -q` -> 343 passed, 1 skipped,
`make lint` clean, `make demo` (DuckDB, offline model) exit 0 with all 13
checks passing (`shared_breakdown_reconciles` "0 of 40 department shares
differ from their breakdown", `mart_shared_breakdown` 40 rows) and
`outputs/variancelens/showback_2026-11.{md,json}` written: EffectiveCost
total 4,449.17 USD (direct 4,339.17 + shared 110.00, the pool being Cloud
Load Balancing), Marketing 627.26 as in the variance facts; a second
`showback --month 2026-11` gave the same SHA-256 for both files (`.md`
25dd9669..., `.json` 5c739427...).

## Matrix

| ID | Requirement | Description | Priority | Status | Implementation source | Test file | AC IDs | Verification evidence | Remaining gaps | Reference project | Recommended next action |
|---|---|---|---|---|---|---|---|---|---|---|---|
| REQ-001 | Cloud Billing Ingestion | Load synthetic FOCUS files from `data/sample/` into BigQuery with load jobs; GCP export optional | P0 | Implemented | `scripts/make_sample.py`, `data/sample/`, `src/variancelens/ingest/load.py`, `src/variancelens/warehouse.py` (DuckDB) | `tests/unit/test_ingest.py`, `tests/unit/test_make_sample.py` | AC-REQ-001-1..4 | E7: `uv run pytest tests/unit -q` 30 passed, every AC-REQ-001 test passes on DuckDB (646 FOCUS rows, 20 budget rows, cost sums exact); generator output byte-identical to the committed files | BigQuery load job not built or run (REQ-003), so not Verified; GCP native export sample added with REQ-002; FOCUS version detection not built | FOCUS | REQ-003 adds the BigQuery backend behind `replace_table` |
| REQ-002 | FOCUS Data Standardization | Standardize to the selected FOCUS version, validate cost semantics | P0 | Implemented | `sql/variancelens/staging/stg_billing.sql`, `sql/variancelens/checks/01..05`, `src/variancelens/transform/staging.py`, `src/variancelens/transform/quality.py`, `data/sample/gcp_billing_export.csv` | `tests/unit/test_staging.py`, `tests/unit/test_sql_bigquery.py` | AC-REQ-002-1..4 | E8: every AC-REQ-002 test passes on DuckDB (663 staged lines = 646 FOCUS + 17 GCP; per-source billed and effective sums exact; GCP 1,601.35 worked by hand; 5 checks pass on the sample, each fails on its broken line); all variancelens SQL parses as BigQuery with and without ProviderName | not run on BigQuery (REQ-003); GCP credits and contracted-cost mapping not verified against a live export; FOCUS version not recorded (detection rule unverified, see G-01); old `finops_reporter` staging still has the credits mapping and amount-based de-duplication | FOCUS | focus-validator 2.3.0 on a 1.2 export (G-08, M2) |
| REQ-003 | BigQuery Integration | Primary warehouse, sandbox-compatible, idempotent rebuild | P0 | Implemented | `src/variancelens/warehouse.py` (`BigQueryWarehouse`, `DuckDBWarehouse`, `Warehouse`), `src/variancelens/config.py` (`Settings`), `src/variancelens/pipeline.py` (`rebuild`), `Makefile` (`rebuild`) | `tests/unit/test_bigquery_warehouse.py`, `tests/unit/test_sql_bigquery.py`, `tests/integration/test_rebuild_bigquery.py` | AC-REQ-003-1..4 | E9: AC-REQ-003-1..3 pass with a fake client (Parquet load jobs, WRITE_TRUNCATE, no streaming insert, dataset from settings, no DML in any `sql/` file); `make rebuild` on DuckDB twice gives identical summaries (663 staged lines, FOCUS 15,433.83 / GCP 1,601.35 billed and effective) | AC-REQ-003-4 not run: no sandbox run recorded, so not Verified; old `finops_reporter` BigQuery path unchanged (two datasets, C-05); log tables (C-07) arrive with REQ-012 | none | Owner runs `make rebuild` twice on the sandbox and the integration test (runbook section 8) |
| REQ-004 | SQL Data Transformation | Layered SQL with `CREATE OR REPLACE` tables or views | P0 | Implemented | `src/variancelens/transform/models.py` (`MODELS`, `build_models`), `sql/variancelens/staging/stg_billing.sql`, `sql/variancelens/marts/*.sql` | `tests/unit/test_models.py`, `tests/unit/test_allocation.py`, `tests/unit/test_sql_bigquery.py` | AC-REQ-004-1..3 | E10: AC-REQ-004-1 and -3 pass on DuckDB (registry covers every file, dependency order matches the SQL references; two builds give the same counts and totals); `mart_cost_monthly` equals hand values on a 6 + 2 line fixture; 1,000 x 0.001 and 0.1 + 0.2 sum exactly (decimal money, G-07). E13: AC-REQ-004-2 department-month totals equal the hand calculation on a 9-line fixture, for BilledCost and EffectiveCost | not run on BigQuery, so not Verified; old `finops_reporter` marts still float | FOCUS use cases | Sandbox run at the M1 gate |
| REQ-005 | Data Quality Validation | Required fields, types, missing, invalid, duplicates, business rules | P0 | Implemented | `sql/variancelens/checks/01..10`, `src/variancelens/transform/quality.py`, `src/variancelens/ingest/load.py` (types, decimal places, time zones and required columns checked before load), `src/variancelens/pipeline.py` (exit 2) | `tests/unit/test_data_quality.py`, `tests/unit/test_ingest.py`, `tests/unit/test_staging.py` | AC-REQ-005-1..4 | E11: every AC-REQ-005 test passes on DuckDB: 10 checks each return one contract row; a blank ServiceName fails `staging_key_fields_not_null` (error) and `rebuild` exits 2; two charges moved out of their billing period give observed "2 lines outside their billing period" while the sample's Correction line passes; the FOCUS file delivered twice gives 646 repeated line ids with every line kept; two equal-amount lines without ResourceId are both kept and not flagged | not run on BigQuery (REQ-003 gate), so not Verified; GCP native lines have no line id, so a repeated GCP export is not detected (the count is shown in observed); report-month completeness reported, not blocking: REQ-009 facts carry `availability.full_month` and the coverage dates (a partial month is labelled, not refused); budget coverage ported with REQ-007 (check 12, warn); no report exists yet, so "no report produced" is shown only as exit 2; old `finops_reporter` checks still de-duplicate on amounts | FOCUS validator | Decide whether a partial report month should block (with REQ-012) |
| REQ-006 | Cost Reconciliation | Source = transformed = allocated = reported within 0.01, one metric | P0 | Implemented | `sql/variancelens/marts/mart_reconciliation.sql`, `sql/variancelens/checks/11_cost_reconciliation.sql`, `src/variancelens/config.py` (`RECONCILIATION_TOLERANCE`), `src/variancelens/warehouse.py` (`money_str`), `src/variancelens/variance/analysis.py` (report total) | `tests/unit/test_reconcile.py`, `tests/unit/test_variance_analysis.py` | AC-REQ-006-1..3 | E12, E13: AC-REQ-006-1 passes on DuckDB for raw, staged, `mart_cost_monthly`, allocated (per source and all sources) and department totals after the shared pool (all sources, within 0.01): BilledCost and EffectiveCost as separate rows, line counts unchanged (FOCUS 646 lines 15,433.83, GCP 17 lines 1,601.35 for each metric); hand-calculated raw rows on a 3 + 1 line fixture; AC-REQ-006-2: one 36.00 line dropped from `mart_cost_allocated` gives `error` with observed "6 of 80 totals differ from raw; largest: allocated ALL 2026-08 USD BilledCost difference -36.00, lines -1"; one cent fails, 0.009 passes; a missing month fails. E14: AC-REQ-006-3: the report's grand total equals the staged total for both metrics on the sample; a staged total changed by 0.01 raises `ReconciliationError` ("reported total 1630.01 USD != staged total 1630.00 USD") and `variance` exits 2 with no output | department totals carry no line count (lines of the spread pool belong to no department); not run on BigQuery (`money_str` uses `FORMAT('%.2f', NUMERIC)`, parsed but not executed); old `finops_reporter` check reconciles EffectiveCost only | OpenCost (contrast) | Sandbox run at the M1 gate |
| REQ-007 | Cost Allocation | Department/team/application/service ownership; shared and unallocated | P0 | Implemented | `src/variancelens/transform/allocate.py`, `config/allocation_rules.yaml` (unchanged, version 4), `sql/variancelens/marts/mart_cost_allocated.sql`, `sql/variancelens/marts/mart_department_monthly.sql`, `sql/variancelens/checks/12_budget_coverage.sql` | `tests/unit/test_allocation.py` | AC-REQ-007-1..4 | E13: every AC-REQ-007 test passes on DuckDB against hand values on a 9-line fixture with its own rules: two matching rules -> the first wins, every line has one department, rule and version; an unmatched line is Unallocated with no shared cost and share 50 / 740; pool 90 over 100 / 200 / 300 gives 15 / 30 / 45 for both metrics; a pool with no receivers stays as its own row; unknown department, field, tag, operator, bad regex, duplicate name and missing version raise `RuleError` naming the rule; the committed rules place every sample record type as intended | not run on BigQuery, so not Verified; department is the only owner dimension (no team, application or project); one shared pool, proportional to direct cost only; shares are 9-decimal, so department totals can differ from the source by a few 1e-9 (within the 0.01 tolerance); old `finops_reporter` allocation unchanged | OpenCost | Owner dimensions and sharing modes (P1) |
| REQ-009 | Variance Analysis | Budget, MoM, period-over-period, absolute, %, drivers | P0 | Implemented | `sql/variancelens/marts/mart_budget_variance.sql`, `sql/variancelens/marts/mart_variance_drivers.sql`, `sql/variancelens/analysis/period_departments.sql`, `sql/variancelens/analysis/period_drivers.sql`, `src/variancelens/variance/analysis.py`, `config/variance_thresholds.yaml` (version 1), `src/variancelens/config.py` (`VARIANCELENS_COST_METRIC`), `src/variancelens/warehouse.py` (`month_spine`), `src/variancelens/pipeline.py` (`variance`) | `tests/unit/test_variance_analysis.py` | AC-REQ-009-1..4 | E14: every AC-REQ-009 test passes on DuckDB against hand values: actual 1,150.00 vs budget 1,000.00 gives 150.00 and 15.0% with the metric named in the facts, and BilledCost gives 200.00 / 20.0%; MoM 1,200 vs 1,000 gives 200.00 / 20.0%; a department with cost in 2026-09 and 2026-11 only gets prior 0.00 (2026-10), not the 2026-09 amount; the first month in the data is reported unavailable with the reason; 12% / 300 not flagged, 12% / 600 flagged; two quarters give +30.00 / 6.7% and drivers Compute Engine +60.00, Cloud Run -30.00; a -20.00 correction is shown separately, not as a variance (G-11); facts carry no account or resource ids | not run on BigQuery (`GENERATE_DATE_ARRAY` month spine and NUMERIC percentage rounding parsed, not executed), so not Verified; budgets are USD only (other currencies get no budget variance); thresholds are absolute per department, not scaled to department size; the sample's `Unallocated` share (mostly tax, which no rule allocates) is above 5% every month and alerts each time; old `finops_reporter` variance and `config/thresholds.yaml` unchanged | FOCUS use cases | Sandbox run at the M1 gate |
| REQ-012 | LLM-assisted Variance Summaries | Summaries from validated figures; drivers vs hypotheses separated | P0 | Implemented | `src/variancelens/explain/commentary.py`, `src/variancelens/explain/verify.py`, `src/variancelens/explain/llm.py`, `src/variancelens/explain/evals.py`, `src/variancelens/report/markdown.py`, `src/variancelens/report/monthly.py`, `src/variancelens/pipeline.py` (`report`, `evals`), `prompts/variancelens_commentary.md` (1.0.0), `evals/cases/`, `scripts/make_eval_cases.py`, `Makefile` (`demo`, `evals`) | `tests/unit/test_commentary.py`, `tests/unit/test_evals.py` | AC-REQ-012-1..4 | E15: every AC-REQ-012 test passes offline: AC-1 none of the sample's line, account, resource, commitment ids or tag texts (over 600 values) appears in the messages, and facts with an identifier field are refused before any call; AC-2 a figure 0.52% from every fact fails, 0.34% passes, a structured number must equal its own finding, offline-flaky is verified on the retry whose prompt carries the problems, offline-faulty gives the data-only report (no AI text, SQL tables kept) and the alert; AC-3 an observed driver not among the finding's SQL drivers fails, a hypothesis without the exact unverified status or statement fails, hypotheses render only under their own heading; AC-4 the offline model passes 5 of 5 eval cases and the scorer catches an invented figure, a skipped finding, an invented driver and an unlabelled hypothesis | no real model measured (needs an API key; `make evals` with `LLM_MODEL`); alerts are logged and kept in the run file, not delivered (Slack and email are REQ-013); the usage log is a JSONL file, not a warehouse table (C-07); free text is checked for figures, not for causes named outside `observed_drivers`; old `finops_reporter` summary path and prompt unchanged | OpenOps (contrast) | Measure one real model with `make evals`; delivery in REQ-013 |
| REQ-008 | Recurring Showback Reporting | Recurring stakeholder cost reports | P1 | Implemented | `sql/variancelens/marts/mart_shared_breakdown.sql`, `sql/variancelens/checks/13_shared_breakdown_reconciles.sql`, `src/variancelens/report/showback.py`, `src/variancelens/transform/models.py`, `src/variancelens/pipeline.py` (`showback`), `Makefile` (`demo`) | `tests/unit/test_showback.py` | AC-REQ-008-1..4 | E16: every AC-REQ-008 test passes on DuckDB against hand values on a 9-line fixture placed by the committed rules: AC-1 pool 90 over 100 / 200 / 300 gives 115 / 230 / 345 (BilledCost) and, with one department discounted to 240 effective, 116.67 / 233.33 / 280.00 (EffectiveCost), separate tables naming the metric; AC-2 pool services 60 and 30 give 10 / 5, 20 / 10, 30 / 15 (and 11.11 / 5.56 ... for EffectiveCost), summing to each department's shared cost; a breakdown row moved by 0.01 fails `shared_breakdown_reconciles` as an error; AC-3 Unallocated 50 (7.4%) gets no shared cost, October's pool with no receiver is its own row, a department total 0.01 off raises `ReconciliationError` and writes nothing, a staged line changed by 0.01 makes `showback` exit 2 with no file; AC-4 the command writes `.md` and `.json`, a rerun is byte-identical, the files name month, currency, metric and rules version, label synthetic data, and contain no account id, sub-account name, tag key or value or line id | not run on BigQuery, so not Verified; not scheduled or delivered (REQ-014, REQ-013); department is the only owner dimension; one pool spread proportionally (G-09 sharing modes not built); old `finops_reporter` report unchanged | OpenCost (`SharedCostBreakdown`, design only) | Sandbox run; schedule with REQ-014 |
| REQ-010 | Cost Anomaly Detection | Configurable thresholds, documented rules | P1 | Implemented | `sql/marts/mart_daily_anomalies.sql`, `variance.py` | `tests/test_known_anomalies.py` | AC-REQ-010 (TODO) | known daily spike detected | window is 28 rows, not days; department only; no alert outside the monthly report | FOCUS use cases | Calendar-day baseline; anomaly alerts |
| REQ-011 | Cloud and AI/LLM Spend Analysis | Cloud and AI platform spend, tokens when reliable | P1 | In Progress | `sql/raw/create_log_tables.sql` (`llm_usage`), `mart_llm_usage_monthly.sql`, `llm_usage.py` | `tests/test_llm_usage.py` | AC-REQ-011 (TODO) | E1 | own LLM spend only; AI services in the bill not analysed | OpenCost (OpenAI plugin) | AI service-category mart from FOCUS rows |
| REQ-013 | Stakeholder Notifications | Notify on report and material anomalies | P1 | Implemented | `src/finops_reporter/notify.py` | none for delivery | AC-REQ-013 (TODO) | dry runs only | never delivered for real; no retry; no dedupe; no owner routing | OpenOps | Retry, dedupe key, owners |
| REQ-014 | Workflow Automation and Scheduling | Scheduled workflows on GitHub Actions | P1 | Implemented | `.github/workflows/monthly_report.yml` | none | AC-REQ-014 (TODO) | none (no run history inspected) | monthly not weekly; pip not uv | OpenOps | Weekly schedule after M1 |
| REQ-015 | Workflow Monitoring | Status, failures, freshness, metrics | P1 | In Progress | `pipeline.py` (`runs/run_<id>.json`), `notify.send_alert`, check 06 | none | AC-REQ-015 (TODO) | E2-E5 run logs written | no per-step status or duration; freshness only via month completeness | OpenOps, OpenCost | Per-step run log |
| REQ-016 | Error Handling and Recovery | Logging, retries, duplicate prevention, recovery | P1 | In Progress | `pipeline.py`, `verify.py`, `llm_usage.py`, `docs/runbook.md` | `tests/test_known_anomalies.py::test_pipeline_end_to_end`, `tests/test_verify.py` | AC-REQ-016 (TODO) | E4, E5 drills | no delivery retry; no notification dedupe; no resume from a step | OpenOps | Delivery retry policy, dedupe |
| REQ-018 | Looker Studio Integration | Reporting-ready datasets | P1 | Implemented | `sql/marts/*`, `docs/looker_studio.md` | none | AC-REQ-018 (TODO) | none (no dashboard) | dashboard not built; marts on DuckDB only | none | After BigQuery run |
| REQ-020 | API and JSON Integration | Structured integrations (JSON) | P1 | In Progress | `pipeline.py` (`report_<month>.json`, `run_<id>.json`) | none for shape | AC-REQ-020 (TODO) | E2, E3 JSON files | no documented or versioned JSON schema; no API | OpenOps | JSON schema files and tests |
| REQ-017 | Cost Forecasting | Baseline forecasts | P2 | Not Started | none | none | AC-REQ-017 (TODO) | grep finds no forecast code | everything | FOCUS use cases | Milestone 3 |
| REQ-019 | Cloudability-format Data Import | Cloudability CSV import; no live API | P2 | Not Started | none | none | AC-REQ-019 (TODO) | none | everything | OpenOps (Cloudability block, reference only) | Milestone 3 |
| NFR-001 | Unit and Integration Testing | Unit tests without BigQuery; integration manual | NFR | In Progress | `tests/`, `tests/unit/`, `.github/workflows/ci.yml` | 11 files | AC-NFR-001-1..3 | E1 | `tests/integration/` empty; `evals/` added with REQ-012 (offline only) | OpenCost (test patterns) | Each REQ adds AC-cited tests |
| NFR-002 | Access Control and Security | Least privilege, no committed secrets | NFR | Implemented | `scripts/setup_gcp_wif.sh`, `.gitignore`, `.env.example`, `config.py` | none | AC-NFR-002-1..3 | safety check: no secrets tracked | WIF never exercised (no BigQuery run); `GOOGLE_APPLICATION_CREDENTIALS` in `.env.example` | OpenOps (redaction) | Document local-only key use; log redaction |
| NFR-003 | Responsible AI | Grounded output, no invented amounts | NFR | Implemented | `src/variancelens/explain/` (`verify.py`, `llm.py`, `commentary.py`), `prompts/variancelens_commentary.md`; old: `verify.py`, `summarize.py`, `llm_usage.py` | `tests/unit/test_commentary.py`, `tests/unit/test_evals.py`, `tests/test_verify.py`, `tests/test_summarize.py` | AC-NFR-003-1..4 | E4, E5; E15: AC-1 every figure in a sent commentary matches the facts (verified or not sent); AC-2 each call logs model, prompt name and version, input SHA-256, tokens and USD cost (`runs/variancelens/llm_usage.jsonl`); AC-3 a finding without SQL drivers must say the cause needs the budget owner's confirmation, hypotheses are labelled and shown apart; AC-4 a token cap of 500 makes no call, logs `refused_budget`, sends data only and alerts; the cost cap counts what the run already spent | real model unmeasured; alerts not delivered (REQ-013) | OpenOps, OpenCost (contrast) | Real-model eval run |
| NFR-004 | Documentation and Runbooks | Architecture, workflows, setup, testing, monitoring, recovery | NFR | Implemented | `README.md`, `docs/*.md` | none | AC-NFR-004-1..2 | runbook drills cite real logs | no ADRs; docs describe `finops_reporter` | none | Update docs per REQ |

## ID mapping

* **REQ-021 -> NFR-001** (Unit and Integration Testing), **REQ-022 ->
  NFR-002** (Access Control and Security), **REQ-023 -> NFR-003**
  (Responsible AI), **REQ-024 -> NFR-004** (Documentation and Runbooks).
* First-draft area IDs (ING-, ALC-, VAR-, AI-, RPT-, OPS-, ENG-) map to these
  IDs in the PRD section "Superseded: first draft requirement IDs".

---

## Superseded: revision of 2026-12-12 (first REQ-ID matrix)

Its single status column marked every row Not Started, because it counted
only code in `src/variancelens/`. Replaced by the table above, which records
the existing capability and its evidence separately from the Definition of
Done.

## Superseded: first-draft matrix (2026-12-12)

Kept for traceability. Its IDs and Met / Partial / Gap status describe the
`finops_reporter` code and are replaced by the table above.

## Requirements matrix

Traces every requirement in the [PRD](PRD.md) to its benchmark source, the
code that implements it today, how it is verified, and its status.

Status: **Met** (implemented and tested), **Partial**, **Gap** (not
implemented). Status reflects commit `0d19c33` on `feat/real-gcp-focus-data`.
Paths are today's; after ENG-01 they move under `src/variancelens/`.

| ID | Pri | Benchmark | Implemented in | Verified by | Status |
|---|---|---|---|---|---|
| ING-01 | Must | FOCUS 1.0 | `load.py`, `sql/staging/stg_focus_billing.sql` | `tests/test_focus_gcp_source.py`, check 01 | Met |
| ING-02 | Must | FOCUS §2 | `sql/staging/stg_gcp_billing.sql` | `tests/test_known_anomalies.py` (synthetic export), check 04 | Met |
| ING-03 | Must | FOCUS §1, §2 | none (1.0 columns only) | none | Gap |
| ING-04 | Must | FOCUS §6 | `load.py` (`load_manifest`), `variance.py` (`data_source`, `coverage`) | report header | Partial: no FOCUS version |
| ING-05 | Must | layout | none (demo data is generated, 496 MB download) | none | Gap |
| ING-06 | Could | OpenCost §5 | none | none | Gap |
| ALC-01 | Must | OpenCost §4 | `allocate.py`, `config/allocation_rules.yaml` | `tests/test_allocate.py` | Met |
| ALC-02 | Must | OpenCost §8 | `mart_cost_allocated.sql` | check 05 | Met |
| ALC-03 | Should | OpenCost §2 | `mart_department_monthly.sql` (one pool, proportional) | `tests/test_allocate.py` | Partial |
| ALC-04 | Should | OpenCost §9 | `mart_unallocated.sql` (after only) | report | Partial |
| ALC-05 | Should | FOCUS §2 | none | none | Gap |
| ALC-06 | Could | OpenCost §2 | none | none | Gap |
| VAR-01 | Must | FOCUS use cases | `mart_budget_variance.sql`, `variance.py`, `config/thresholds.yaml` | `tests/test_variance.py`, `tests/test_known_anomalies.py` | Met |
| VAR-02 | Must | FOCUS use cases | `mart_variance_drivers.sql` | `tests/test_variance.py` | Met |
| VAR-03 | Must | FOCUS §3 | EffectiveCost hard-coded in marts | none | Gap |
| VAR-04 | Must | FOCUS §3 | ChargeClass not read | none | Gap |
| VAR-05 | Must | code review | `mart_daily_anomalies.sql` uses `ROWS BETWEEN 28 PRECEDING` | none | Partial |
| VAR-06 | Should | FOCUS §2 | none | none | Gap |
| VAR-07 | Should | FOCUS use cases | none | none | Gap |
| VAR-08 | Could | FOCUS use cases | department only | none | Gap |
| AI-01 | Must | OpenCost §7 (contrast) | `variance.py` facts, `summarize.py` | `tests/test_summarize.py::test_no_identifiers_sent_to_llm` | Met |
| AI-02 | Must | OpenOps §5 (contrast) | `verify.py` | `tests/test_verify.py`, `offline-faulty` drill | Met |
| AI-03 | Must | OpenOps §5 (contrast) | `llm_usage.py` | `tests/test_llm_usage.py` | Met |
| AI-04 | Must | none | `prompts/variance_summary.md`, `verify.py` | `tests/test_verify.py` | Met |
| AI-05 | Must | layout | none (`verify.py` result per run only) | none | Gap |
| RPT-01 | Must | OpenOps §4 | `report.py`, `notify.py` | `tests/test_focus_gcp_source.py::test_offline_commentary_verifies_and_report_labels_source`, dry run | Met |
| RPT-02 | Should | OpenOps §3 | none | none | Gap |
| RPT-03 | Should | OpenOps §2 | none | none | Gap |
| RPT-04 | Should | OpenOps §3 | none (`ai_summaries` logs runs, not findings) | none | Gap |
| RPT-05 | Could | OpenOps §8 | none | none | Gap |
| RPT-06 | Could | OpenOps §2 | none | none | Gap |
| OPS-01 | Must | none in references | `quality.py`, `sql/checks/` | `tests/test_quality.py` | Met |
| OPS-02 | Must | none | `pipeline.py`, `notify.send_alert` | `tests/test_known_anomalies.py::test_pipeline_end_to_end`, runbook drills | Met |
| OPS-03 | Should | OpenOps §2 | `runs/run_<id>.json` (whole run) | none | Partial |
| OPS-04 | Could | OpenOps §2 | none | none | Gap |
| OPS-05 | Should | FOCUS §5 | `scripts/run_focus_validator.py` on 1.0.0 | CI | Partial |
| ENG-01 | Must | layout | `src/finops_reporter/` flat | none | Gap |
| ENG-02 | Must | layout | none | none | Gap |
| ENG-03 | Must | layout | none | none | Gap |
| ENG-04 | Must | layout | none | none | Gap |
| ENG-05 | Must | layout | `tests/` flat | none | Gap |
| ENG-06 | Must | layout | `docs/architecture.md`, `docs/runbook.md` (single files) | none | Partial |
| ENG-07 | Should | layout | README has positioning and quick start, no screenshot | none | Partial |
| ENG-08 | Must | none | `warehouse.py` dialects | `tests/test_bigquery_sql.py` | Met |
| ENG-09 | Must | none | offline models, DuckDB | CI | Met |

### Totals

| Status | Must | Should | Could | All |
|---|---|---|---|---|
| Met | 15 | 0 | 0 | 15 |
| Partial | 3 | 5 | 0 | 8 |
| Gap | 10 | 6 | 6 | 22 |
| **All** | 28 | 11 | 6 | 45 |

