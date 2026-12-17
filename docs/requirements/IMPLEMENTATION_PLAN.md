# Implementation plan

Inputs: [CURRENT_STATE.md](../benchmarking/CURRENT_STATE.md), the
[gap analysis](../benchmarking/GAP_ANALYSIS.md) (G-xx recommendations), the
[PRD](PRD.md) tiers and the [acceptance criteria](ACCEPTANCE_CRITERIA.md).
Each REQ is one branch and one commit off `main`
(`feat(<module>): <description> [REQ-xxx]`), done when its acceptance
criteria pass and the Definition of Done in `AGENTS.md` holds. Work starts
only after approval.

Revised 2026-12-13. The revision of 2026-12-12 and the first-draft plan are
kept below under "Superseded".

## 1. Prioritisation

Order within a milestone is decided by, in this order:

1. **Data dependency**: a step cannot be tested before the data it reads
   exists (ingestion before staging before marts before variance).
2. **Correctness risk**: gaps that make a report wrong today (G-02 credits,
   G-06 corrections, G-11 metric, G-05 duplicates) before gaps that make it
   less useful.
3. **Reuse**: port working `finops_reporter` code and tests first, then close
   the gap, so behaviour is pinned by tests before it changes.
4. **Sandbox fit**: nothing that needs DML, streaming, scheduled queries or
   paid features.
5. **Size**: one REQ per commit; a REQ too big for one reviewable commit is
   split into numbered sub-steps of the same REQ.

## 2. Milestone 0: scaffolding (done, reused)

No REQ; serves NFR-001 and NFR-004. Already in the working tree (not yet
committed):

| Item | State |
|---|---|
| `src/variancelens/` with `ingest`, `transform`, `variance`, `explain`, `report`, `config.py` | docstrings only |
| `pyproject.toml` (uv, `[dependency-groups] dev`, ruff), `uv.lock` | done |
| `Makefile` (`setup`, `lint`, `test`; `rebuild` and `demo` are stubs that exit non-zero) | done |
| `.env.example` (`GCP_PROJECT_ID`, `BQ_DATASET`, `GOOGLE_APPLICATION_CREDENTIALS`, `LLM_API_KEY`) | done |
| `.gitignore` (`.env`, `.agent/`, key and credential files) | done |
| `tests/unit/test_package_skeleton.py`, `tests/integration/`, `evals/`, `data/sample/`, `docs/architecture/adr/` | done (placeholders) |
| CI `unit` job (uv, ruff, unit tests) beside the existing `test` job | done |

Reused without change: `sql/`, `config/`, `prompts/`, `scripts/`, the
existing `tests/` and the `finops_reporter` package, which stays until the
last P0 REQ is ported.

## 3. Milestone 1: P0 thin slice

Goal: `make rebuild` builds every table from `data/sample/` (BigQuery
sandbox, or DuckDB in unit tests) twice with identical results, and
`make demo` produces a verified variance report. Gate: every P0 row in the
matrix is Verified; `make test` and `make lint` pass; one recorded sandbox
rebuild.

### M1-1 REQ-001 Cloud Billing Ingestion

| Field | Value |
|---|---|
| Business objective | anyone can run the product on safe, committed data in minutes |
| Current gap | no `data/sample/`; inputs are a 496 MB download or generated Parquet; synthetic rows are all Usage (CURRENT_STATE C-01, C-02; G-03) |
| Proposed implementation | deterministic generator `scripts/make_sample.py` writing small CSVs (FOCUS 1.2 cost-and-usage, budgets) with every record type of FOCUS_ANALYSIS §6 and invented names; `variancelens.ingest` reads and types them, writes a load manifest with file hash and row count (G-05). As built (2026-12-13): the GCP-native-shaped export and FOCUS version detection moved to M1-2, where the mapping (G-02) and version layer (G-01) that use them are built |
| Files affected | `scripts/make_sample.py`, `data/sample/*.csv`, `src/variancelens/ingest/`, `tests/unit/test_ingest.py`, `docs/data_dictionary.md` |
| Dependencies | Milestone 0 |
| Acceptance criteria | AC-REQ-001-1..4 |
| Test plan | generator twice -> byte-identical files; loader row counts and types; missing file -> `SourceMissing`; same file twice -> detected |
| Security | synthetic data only, no Foundation account or company names; no credentials read |
| BigQuery sandbox | load jobs with `WRITE_TRUNCATE`; no streaming |
| Complexity | M |

### M1-2 REQ-002 FOCUS Data Standardization

| Field | Value |
|---|---|
| Business objective | one trustworthy schema for every provider |
| Current gap | FOCUS 1.0 only, 1.3+ fails; GCP credits mapped against FOCUS semantics; no cost-semantics checks (G-01, G-02, G-04) |
| Proposed implementation | staging targets FOCUS 1.2 column semantics; `COALESCE(ServiceProviderName, ProviderName)`; carry ChargeClass, ListCost, ContractedCost; GCP credits emitted as Credit rows (or netted into BC and EC consistently); synthetic GCP-native export in `data/sample/` and FOCUS version recorded in the load manifest (moved from M1-1). As built (2026-12-13): credits netted into BC and EC; missing columns rendered as typed NULLs; no row de-duplication; version detection not built, because no verified column-to-version rule exists yet (decide with G-01 in an ADR). Update 2026-12-17 (ADR 0001): declared `FocusVersion` from `focus_metadata.json`, else the version range the columns allow, recorded in `raw_load_manifest`; facts and report header follow (ING-04) |
| Files affected | `sql/staging/*` (ported), `src/variancelens/transform/`, `tests/unit/test_staging.py`, `docs/data_dictionary.md` |
| Dependencies | M1-1 |
| Acceptance criteria | AC-REQ-002-1..4 |
| Test plan | 1.0, 1.2 and 1.5-shaped fixtures; GCP credit fixture with hand-calculated BC and EC; one test per record-type rule |
| Security | raw values unchanged in raw layer; no tags or IDs leave the warehouse |
| BigQuery sandbox | `CREATE OR REPLACE` / views only |
| Complexity | M |

### M1-3 REQ-003 BigQuery Integration

| Field | Value |
|---|---|
| Business objective | the warehouse runs at no cost and is rebuilt by one command |
| Current gap | BigQuery path never executed; two datasets vs `BQ_DATASET`; log tables expire after 60 days (C-03, C-05, C-07) |
| Proposed implementation | warehouse client with load jobs and DDL only, settings `GCP_PROJECT_ID` / `BQ_DATASET` read in `variancelens.config`, ADC or WIF auth; DuckDB engine behind the same interface for unit tests; `make rebuild`; run log written as JSON artifact so expiry loses nothing |
| Files affected | `src/variancelens/warehouse.py`, `src/variancelens/config.py`, `Makefile`, `tests/unit/test_warehouse_sql.py`, `tests/integration/test_rebuild.py`, `docs/runbook.md` |
| Dependencies | M1-1 |
| Acceptance criteria | AC-REQ-003-1..4 |
| Test plan | unit: every rendered SQL parses as BigQuery (sqlglot), no DML token; integration (manual): rebuild twice, identical row counts and totals |
| Security | no key files; least-privilege roles documented; `.env` ignored |
| BigQuery sandbox | the point of the task; no DML, scheduled queries or DTS |
| Complexity | M |

### M1-4 REQ-004 SQL Data Transformation

| Field | Value |
|---|---|
| Business objective | every figure traceable to versioned SQL |
| Current gap | money in FLOAT64 (G-07); code lives in `finops_reporter` |
| Proposed implementation | port the model registry and marts; dialect type `{{ MONEY }}` = `NUMERIC` / `DECIMAL(38, 9)`; `Decimal` at Python boundaries. As built (2026-12-13): registry plus the pre-allocation `mart_cost_monthly`; department marts come with REQ-007, which also proves AC-REQ-004-2 |
| Files affected | `sql/marts/*`, `src/variancelens/transform/models.py`, `src/variancelens/warehouse.py`, `tests/unit/test_models.py` |
| Dependencies | M1-2, M1-3 |
| Acceptance criteria | AC-REQ-004-1..3 |
| Test plan | registry covers every SQL file; staged money columns are decimal; many-small-amounts sum exact |
| Security | none beyond invariants |
| BigQuery sandbox | NUMERIC and CTAS available |
| Complexity | M |

### M1-5 REQ-005 Data Quality Validation

| Field | Value |
|---|---|
| Business objective | bad data never reaches a report |
| Current gap | no FOCUS semantic checks; duplicates detected by equal amounts (G-04, G-05) |
| Proposed implementation | port the 9 checks; add checks named after FOCUS rule IDs (EC = BC for Credit and Tax, Purchase EC = 0, ListCost >= 0 where required); duplicate ingestion by file hash and line id only |
| Files affected | `sql/checks/*`, `src/variancelens/transform/quality.py`, `tests/unit/test_quality.py`, `docs/runbook.md` |
| Dependencies | M1-4 |
| Acceptance criteria | AC-REQ-005-1..4 |
| Test plan | each check fails on one broken row; equal-amount rows kept; `error` gives exit 2 |
| Security | check output contains counts, not raw lines |
| BigQuery sandbox | SELECT-only checks |
| Complexity | M |

### M1-6 REQ-006 Cost Reconciliation

| Field | Value |
|---|---|
| Business objective | finance can trust that nothing is lost or counted twice |
| Current gap | EffectiveCost only; no report-total check |
| Proposed implementation | reconciliation per metric (BilledCost and EffectiveCost separately, never summed): raw -> staged -> allocated -> department -> report, within 0.01. As built (2026-12-13): `mart_reconciliation` (one row per layer, source, month, currency and metric) and check 11 over the layers that exist (raw, staged, `mart_cost_monthly`); REQ-007 adds the allocated and department layers (done), REQ-009 the report total (done, checked in `variance.find_variances`) |
| Files affected | `sql/checks/05_allocation_reconciles.sql` (ported, extended), new report-total check, `tests/unit/test_reconcile.py` |
| Dependencies | M1-4 (allocation join comes in M1-7; the check is extended there) |
| Acceptance criteria | AC-REQ-006-1..3 |
| Test plan | hand-calculated totals on the sample; one cent removed -> check fails; assert total, per-department and count (G-12) |
| Security | none beyond invariants |
| BigQuery sandbox | SELECT-only |
| Complexity | S |

### M1-7 REQ-007 Cost Allocation

| Field | Value |
|---|---|
| Business objective | every dollar has an owner department |
| Current gap | code in `finops_reporter`; no guard that all financial cases run (G-12) |
| Proposed implementation | port YAML rules -> SQL CASE, rule name and version per line, proportional shared pool, Unallocated kept; collected-case count test. As built (2026-12-13): the committed rules file is reused unchanged (version 4); `mart_cost_allocated` is one row per staged line; `mart_department_monthly` spreads the pool per month, currency and cost metric (BilledCost and EffectiveCost separately); the allocated and department layers joined `mart_reconciliation`; budget coverage check ported; the pandas reference oracle was not ported (hand-calculated tests instead) |
| Files affected | `src/variancelens/transform/allocate.py`, `config/allocation_rules.yaml`, `sql/marts/mart_cost_allocated.sql`, `sql/marts/mart_department_monthly.sql`, `tests/unit/test_allocate.py` |
| Dependencies | M1-4, M1-6 |
| Acceptance criteria | AC-REQ-007-1..4 |
| Test plan | port hand-calculated `tiny_wh` tests; bad rule -> `RuleError`; pool with no receivers kept as its own line |
| Security | tags stay in the warehouse |
| BigQuery sandbox | CTAS only |
| Complexity | S |

### M1-8 REQ-009 Variance Analysis

| Field | Value |
|---|---|
| Business objective | leadership sees where spend differs from plan and why |
| Current gap | metric hard-coded and not named; MoM skips missing months; corrections counted as current (G-06, G-11) |
| Proposed implementation | setting `cost_metric` (default EffectiveCost) named on every figure; month spine so a missing month gives $0.00 prior; ChargeClass Correction excluded from variance and shown separately; budget and period-over-period variance with drivers and thresholds. As built (2026-12-13): MoM lives in `mart_budget_variance` (no separate `mart_mom`); period-over-period runs as parameterised queries in `sql/variancelens/analysis/` (any window length, not stored); thresholds in a new `config/variance_thresholds.yaml` (version 1) because `config/thresholds.yaml` is still read by `finops_reporter` and is scaled for its 12-month demo; the report total is checked against the staged total in `variance.find_variances` (AC-REQ-006-3, exit 2 on failure); sample budgets regenerated to include GCP native and shared cost, so only the injected Marketing overrun is flagged; command `python -m variancelens variance` prints the facts JSON (no report yet: REQ-012) |
| Files affected | `sql/marts/mart_budget_variance.sql`, `mart_mom.sql`, `mart_variance_drivers.sql`, `src/variancelens/variance/`, `config/thresholds.yaml` (version bump), `tests/unit/test_variance.py` |
| Dependencies | M1-7 |
| Acceptance criteria | AC-REQ-009-1..4 |
| Test plan | hand-calculated variances; metric switch changes figures and label; missing month; correction excluded but reconciled |
| Security | facts carry aggregates and names only |
| BigQuery sandbox | CTAS; date spine via `GENERATE_DATE_ARRAY` helper |
| Complexity | M |

### M1-9 REQ-012 LLM-assisted Variance Summaries

| Field | Value |
|---|---|
| Business objective | plain-English commentary finance can send without rechecking numbers |
| Current gap | hypotheses not labelled separately; no `evals/` |
| Proposed implementation | port prompt, caps, verification, retry and fallback; facts gain `drivers` (observed) vs `hypotheses` (unverified) fields; first `evals/` cases run offline. As built (2026-12-13): a new prompt `prompts/variancelens_commentary.md` (1.0.0) instead of a version bump of `variance_summary.md`, which `finops_reporter` still reads with the old shape; the commentary (not the facts) carries `observed_drivers` and `hypotheses`; identifier fields in the facts are refused in code; five eval cases are SQL facts from the sample (`scripts/make_eval_cases.py`); alerts are logged and kept in the run file (delivery is REQ-013); the usage log is `runs/variancelens/llm_usage.jsonl`, no warehouse table yet (C-07); `make demo` and `make evals` added |
| Files affected | `src/variancelens/explain/`, `prompts/variance_summary.md` (version bump), `evals/`, `tests/unit/test_summarize.py`, `tests/unit/test_verify.py` |
| Dependencies | M1-8 |
| Acceptance criteria | AC-REQ-012-1..4, AC-NFR-003-1..4 |
| Test plan | offline, offline-flaky, offline-faulty writers; no identifiers sent; every amount matches facts; evals pass at 100% offline |
| Security | no IDs, tags or raw lines to the LLM; API key from environment only |
| BigQuery sandbox | usage log appended by load job; JSON artifact is the durable record |
| Complexity | M |

## 4. Milestone 2: P1 complete product

Gate: every P1 row Verified; one scheduled GitHub Actions run delivers a
report end to end on the sandbox.

| # | REQ | Main work | Gap items | Complexity |
|---|---|---|---|---|
| 1 | REQ-008 Showback Reporting | department direct / shared / total per metric; shared breakdown. As built (2026-12-13): `mart_shared_breakdown` per pool service (one pool, so the breakdown is by service), check 13, command `python -m variancelens showback` (both metrics in one file, no LLM, deterministic output); scheduling left to REQ-014 | G-10 | S |
| 2 | REQ-010 Anomaly Detection | calendar-day baseline over a date spine. As built (2026-12-14): `mart_daily_anomalies` over a day spine (dialect helpers `day_spine`, `seconds_between`), daily usage lines only, thresholds in `config/variance_thresholds.yaml` version 2; spikes are findings of kind `daily_spike` in the variance facts and report (prompt 1.1.0, eval cases regenerated); no service drivers or alerts yet | (first-draft VAR-05) | M |
| 3 | REQ-011 AI/LLM Spend Analysis | AI services in the bill plus own LLM usage mart | none | M |
| 4 | REQ-020 API & JSON Integration | documented JSON shapes for facts, report and run log | G-14 | S |
| 5 | REQ-013 Stakeholder Notifications | Slack, email, dry run, owner per finding, cross-run dedupe | G-16 | M |
| 6 | REQ-016 Error Handling & Recovery | bounded retry on transient delivery errors; safe rerun | G-15 | S |
| 7 | REQ-015 Workflow Monitoring | per-step run log, coverage window and source status | G-13, G-14 | S |
| 8 | REQ-014 Workflow Automation | weekly cron plus monthly close, manual dispatch, WIF | G-17 | S |
| 9 | REQ-018 Looker Studio Integration | marts and build sheet on the sandbox. As built (2026-12-14): six read-only `rpt_*` views in `sql/variancelens/reporting/` (long format, one row per cost metric, `month_start` DATE, no ids), registered last in `MODELS`; the daily-spike rule shared with the report through `spike_condition`; `docs/looker_studio.md` rewritten as the build sheet for these views; dashboard itself not built (manual, after the sandbox run) | none | S |
| also | REQ-007 / REQ-002 extensions | sharing modes and pools; focus-validator 2.3.0. As built (2026-12-15, G-09): `shared_costs.pools` with `proportional_to_direct` or `even` per pool (the `pool` / `method` shorthand kept, committed file unchanged), receivers with positive direct cost only, `mart_shared_pools`, pool and method in `mart_shared_breakdown` and the showback (schema 1.1), check `shared_pools_distributed`. G-08 waits for G-01 and G-03 | G-09, G-08 | M |
| also | NFR-002 | log redaction. As built (2026-12-15): `variancelens.redaction` (secret settings, secret-named environment and `.env` variables, credential patterns), applied to every log record and uncaught traceback by a log-record factory the CLI installs, and to alerts and notifications | G-18 | S |

Each M2 row gets the same 11-field block as M1 when it is started; its
acceptance criteria are written then (stubs in ACCEPTANCE_CRITERIA.md).

## 5. Milestone 3: P2 and container

| # | Item | Notes | Complexity |
|---|---|---|---|
| 1 | REQ-017 Cost Forecasting | month-end forecast in SQL (run rate and trailing mean); no ML. As built (2026-12-15): `mart_forecast` (department x month x metric, rows of `mart_budget_variance`): cost to date + trailing-7-day daily-usage run rate x days left, each spread pool's projection split by its allocation weights, trailing 3-month mean; only months whose charges do not yet cover the billing period. `forecast --month` command and schema `forecast` 1.0; over-budget flag with the `budget_variance.over_budget` thresholds; settings in `config/variance_thresholds.yaml` `forecast` (version 3). Report, prompt, dashboard view and scheduled workflow not changed (later step) | M |
| 2 | REQ-019 Cloudability-format CSV import | CSV file only, mocked shape, labelled as such; no live API. As built (2026-12-15): optional `cloudability_costs.csv` in the data directory, column mapping and provider / category maps in `config/cloudability_import.yaml` (version 1, MOCKED FORMAT), loaded into `raw_cloudability_costs` (empty without a file), staged as `source_system = 'CLOUDABILITY'`, reconciled and allocated like the other sources; error check `cloudability_overlap` against double counting; mocked example in `data/examples/cloudability/` | M |
| 3 | optional approval gate | GitHub environment reviewers before delivery (G-19). As built (2026-12-15, REQ-013, AC-REQ-013-6..7): `variancelens.yml` split into `prepare` (rebuild, report, showback, status) and `deliver` (notify) jobs; `deliver` runs in the environment `variancelens-delivery`, held while required reviewers are set on it; `notify --prepared-at --max-age-hours` refuses an approval later than `VARIANCELENS_APPROVAL_MAX_AGE_HOURS` (default 72) with exit 1 and an alert; only `verified` or `fallback` report files are sent; per-job concurrency so a waiting approval holds up no status run | M |
| 4 | Dockerfile | built only in CI; no credentials in the image. As built (2026-12-16, ENG-03, AC-NFR-001-4, AC-NFR-002-7): `Dockerfile` (`python:3.11-slim-bookworm`, uv 0.8.23, `uv sync --locked --no-dev`, named folders only, non-root, the `make demo` commands on DuckDB with the offline model), `docker-compose.yml` (one service, `outputs/` and `runs/` mounted, no env file), `.dockerignore`; CI job `container` builds, runs the demo and checks the exported image with `scripts/check_container_image.py` | S |

## 6. Not recommended unless a clear business need appears

Multi-cloud expansion beyond FOCUS input, advanced forecasting models,
complex workflow builders, Kubernetes-specific capabilities, advanced
multi-agent systems, large-scale enterprise architecture; also the Skip rows
of the gap analysis (G-25 to G-29).

## 7. Cross-cutting

NFR-001 to NFR-004 apply to every REQ through the Definition of Done and the
NFR acceptance criteria. Every commit records its verification evidence in
the matrix.

---

## Superseded: revision of 2026-12-12

Replaced by the sections above: same M1 content, now with an 11-field block
per REQ, G-xx references and REQ-006 before REQ-007 as in the requested
order.

### Approach

A working pipeline already exists in `src/finops_reporter/` (see the gap
analysis). Each REQ below is built in `src/variancelens/<module>/` by
**porting** the matching code and tests from `finops_reporter`, adapting
them to the decisions (BigQuery sandbox primary, `data/sample/`, uv), and
then closing the REQ's gaps. When the last P0 REQ is Done, the remaining
`finops_reporter` code is removed in a separate, approved change. Until
then both packages coexist and the existing CI job keeps testing
`finops_reporter`.

Scaffolding (package skeleton, `pyproject.toml`, `Makefile`, `.env.example`,
CI unit job) is in place and carries no REQ.

### Milestone 1: P0 thin slice

Goal: `make rebuild` builds every table from `data/sample/` in BigQuery (or
the local test engine) twice with identical results, and `make demo` produces
a verified variance report.

Order follows data dependencies:

| # | REQ | Builds on | Main work | Ports from `finops_reporter` |
|---|---|---|---|---|
| 1 | REQ-001 Cloud Billing Ingestion | none | populate `data/sample/` (PRD open question 3); read and type files; load manifest | `load.py`, `scripts/download_sample.py` extract |
| 2 | REQ-002 FOCUS Data Standardization | REQ-001 | staging to FOCUS shape; GCP native mapping; ChargeCategory normalisation; ServiceProviderName fallback; de-duplication | `sql/staging/*`, check 08 |
| 3 | REQ-003 BigQuery Integration | REQ-001 | warehouse client: load jobs with `WRITE_TRUNCATE`, DDL only, settings `GCP_PROJECT_ID` / `BQ_DATASET`; local engine for unit tests; `make rebuild` | `warehouse.py`, `tests/test_bigquery_sql.py` |
| 4 | REQ-004 SQL Data Transformation | REQ-002, REQ-003 | model registry in dependency order; marts | `models.py`, `sql/marts/*` |
| 5 | REQ-005 Data Quality Validation | REQ-004 | check runner; error blocks, warn does not; exit code 2 | `quality.py`, `sql/checks/*`, `tests/test_quality.py` |
| 6 | REQ-007 Cost Allocation | REQ-004 | YAML rules -> SQL CASE; shared pool; Unallocated | `allocate.py`, `config/allocation_rules.yaml`, `tests/test_allocate.py` |
| 7 | REQ-006 Cost Reconciliation | REQ-007 | reconciliation check within 0.01, lines preserved; report total check | check 05 |
| 8 | REQ-009 Variance Analysis | REQ-006 | budget and prior-period variance; thresholds; cost metric named; facts | `variance.py`, `mart_budget_variance.sql`, `mart_variance_drivers.sql`, `tests/test_variance.py` |
| 9 | REQ-012 LLM-assisted Variance Summary | REQ-009 | prompt, LLM call with caps, verification, retry and fallback; first `evals/` cases | `summarize.py`, `verify.py`, `llm_usage.py`, `prompts/`, `tests/test_summarize.py`, `tests/test_verify.py`, `tests/test_llm_usage.py` |

Gate: every P0 row in the matrix is Done; `make rebuild` twice gives
identical results *(integration, manual on the sandbox)*; `make test` and
`make lint` pass.

### Milestone 2: P1 complete product (weekly automated delivery)

Order: reports before delivery, delivery before automation.

| # | REQ | Notes |
|---|---|---|
| 1 | REQ-008 Showback Reporting | department direct / shared / total, billed and effective |
| 2 | REQ-010 Anomaly Detection | calendar-day baseline (fixes the 28-row window) |
| 3 | REQ-011 AI/LLM Spend Analysis | AI services in the bill plus own LLM usage mart. As built: `mart_ai_spend` (FOCUS AI category, tokens only for `token`/`tokens` units) and `ai-spend` JSON command with the usage log loaded into `raw_llm_usage`; not yet in the monthly report |
| 4 | REQ-020 API & JSON Integration | documented JSON shapes for facts, report and run log. As built: JSON Schema per document in `schemas/variancelens/`, `schema` / `schema_version` stamped on every output, versions fingerprinted in tests; no HTTP API |
| 5 | REQ-013 Stakeholder Notifications | Slack, email, dry run, owner per finding. As built: `notify` command reading `report_<month>.json`, owners in `config/owners.yaml`, outbox file on a dry run, sent log `notifications.jsonl` against repeats (G-16), alerts of `report` delivered, secrets redacted; retries left to REQ-016 |
| 6 | REQ-016 Error Handling & Recovery | exceptions, exit codes, alerts, safe rerun. As built: retry policy `config/delivery.yaml` (transient vs permanent errors, backoff, Retry-After) for `notify` and alerts, `attempts` in `notify_summary` 1.1; outputs written atomically (`variancelens.files`); missing tables fail fast with `make rebuild` instead of a data-quality block; runbook section 14 recovery procedure. No resume from a step (REQ-015) |
| 7 | REQ-015 Workflow Monitoring | per-step run log; daily checks-only run. As built: every command appends a `step_record` to `runs/variancelens/steps.jsonl` (G-14); `status --month` prints each step's last outcome, each source's coverage of the month from SQL (G-13), the checks and the next action, exit 0 / 1 / 2; no `--resume-from` (the commands are separate steps; `status` names the one to rerun); the daily schedule is REQ-014 |
| 8 | REQ-014 Workflow Automation | weekly GitHub Actions schedule, manual dispatch, Workload Identity Federation. As built: `.github/workflows/variancelens.yml` (daily `status`, Monday month-to-date, close on the 3rd, dispatch with mode, month and model; delivery and step logs carried between runs in the Actions cache), command `month --pick previous|latest`; backend from `VARIANCELENS_BACKEND` (DuckDB until set); `monthly_report.yml` manual only (owner decisions 2026-12-14) |
| 9 | REQ-018 Looker Studio Integration | marts and build sheet. As built: six `rpt_*` views over the marts for Looker Studio (single-select cost metric, spike flag from the report rule, data freshness); build sheet in `docs/looker_studio.md`; the dashboard is built by hand after the sandbox run |

Gate: every P1 row Done; one scheduled run delivers a report end to end.

### Milestone 3: P2 and container

| # | Item | Notes |
|---|---|---|
| 1 | REQ-017 Cost Forecasting | month-end forecast in SQL |
| 2 | REQ-019 Cloudability-format CSV import | CSV only; no live API |
| 3 | Dockerfile | built only in CI; no credentials in the image |

Gate: P2 REQs Done or explicitly deferred; the Docker build passes in CI.

### Cross-cutting (every REQ)

NFR-001 to NFR-004 apply to each REQ through the Definition of Done in
`.agent/DEV_WORKFLOW.md` and the NFR criteria in
`ACCEPTANCE_CRITERIA.md`.

---

## Superseded: first-draft plan (2026-12-12)

Replaced by the milestones above. Notable changes: Docker moves from M0 to
Milestone 3 (CI build only); the package move happens REQ by REQ instead of
in one restructure PR; Makefile and ruff are now scaffolding. The remaining
technical detail (FOCUS version handling, corrections, sharing methods,
findings ledger, approval gate, forecast) is input for the matching REQs.

## Implementation plan

Step G of the development workflow. Input: the
[gap analysis](../benchmarking/GAP_ANALYSIS.md) priority order. Each
milestone is one branch and one PR off `main`, and is done when its
[acceptance criteria](ACCEPTANCE_CRITERIA.md) pass. Step H (build, test,
validate data, iterate) executes this plan milestone by milestone.

Status: draft, 2026-12-12.

### Overview

| Milestone | Theme | Requirements | Size | Depends on |
|---|---|---|---|---|
| M0 | Restructure (no behaviour change) | ENG-01, ENG-02, ENG-03, ENG-04, ENG-05, ENG-06 | L | none |
| M1 | Committed sample data | ING-05, ENG-07 | M | M0 |
| M2 | Correct numbers on real FOCUS data | VAR-03, VAR-04, VAR-05, ING-03, ING-04 | L | M0 |
| M3 | Commentary evals | AI-05 | M | M2 (facts shape) |
| M4 | focus-validator 2.x | OPS-05 | M | M2 |
| M5 | Allocation fidelity | ALC-03, ALC-04, ALC-05 | M | M2 |
| M6 | Follow-up and run log | RPT-02, RPT-04, RPT-03, OPS-03 | L | M0 |
| M7 | Analysis depth | VAR-07, VAR-06 | M | M2 |
| Backlog | Could items | ING-06, ALC-06, VAR-08, RPT-05, RPT-06, OPS-04 | | on request |

Every milestone ends with the CI checks from `AGENTS.md`: `pytest -q`
(and `make lint` from M0 on), the end-to-end pipeline on DuckDB with
`--no-notify` and again with `--skip-load --model offline-flaky`, the FOCUS
validator when staging or export columns change, a read of the generated
report, and a `CHANGELOG.md` line.

Per-milestone working notes go in `.ai/work/<milestone-name>/`.

---

### M0. Restructure

Goal: the user's target layout, with identical behaviour. Test count and
results, report contents (except paths in footers, if any) and exit codes
must match before and after.

#### Module map

| Today (`src/finops_reporter/`) | Target (`src/variancelens/`) |
|---|---|
| `config.py` | `config.py` |
| `warehouse.py` | `warehouse.py` (shared by every subpackage) |
| `pipeline.py` | `pipeline.py` + `__main__.py` (`python -m variancelens`) |
| `load.py` | `ingest/load.py` |
| `models.py`, `allocate.py`, `quality.py` | `transform/models.py`, `transform/allocate.py`, `transform/quality.py` |
| `variance.py` | `variance/findings.py` |
| `summarize.py`, `verify.py`, `llm_usage.py` | `explain/summarize.py`, `explain/verify.py`, `explain/llm_usage.py` |
| `report.py`, `notify.py` | `report/render.py`, `report/notify.py` |

`sql/`, `prompts/`, `config/`, `scripts/` stay at the repo root.
The distribution name becomes `variancelens` in `pyproject.toml`; the old
`finops_reporter` package is removed (clean rename, no shim).

#### Tasks

1. `git mv` the modules per the map; update imports, `pyproject.toml`
   (`name`, package discovery), `.github/workflows/ci.yml`,
   `.github/workflows/monthly_report.yml`, `scripts/*`, `AGENTS.md`,
   `CLAUDE.md`, `README.md`, every doc that shows a command.
   Keep the CLI flags unchanged.
2. Split tests:
   * `tests/unit/`: `test_allocate.py`, `test_bigquery_sql.py`,
     `test_config.py`, `test_llm_usage.py`, `test_quality.py`,
     `test_summarize.py`, `test_variance.py`, `test_verify.py`
     (in-memory `tiny_wh`, no files on disk).
   * `tests/integration/`: `test_known_anomalies.py`,
     `test_focus_gcp_source.py` (need generated or downloaded data).
   * `tests/conftest.py` stays at the root so both share fixtures.
3. Add `ruff` to the `dev` extra and `[tool.ruff]` to `pyproject.toml`
   (line length 120, matching the code style). Land formatting as a
   separate commit inside the PR so the move stays reviewable.
   CI runs `ruff check` and `ruff format --check`.
4. `Makefile` targets: `setup` (venv + `pip install -e ".[dev,llm,bigquery]"`),
   `test` (`pytest -q`), `lint`, `run` (default source, `--no-notify`),
   `demo` (sample data from M1; until then the synthetic demo), `validate`
   (FOCUS validator). Each recipe line runs one command.
5. `Dockerfile` (python:3.11-slim, installs `.[dev,llm]`, default command
   `make demo`) and `docker-compose.yml` (one service, `outputs/` and
   `runs/` mounted, `LLM_MODEL=offline`). No credentials in the image.
6. Docs:
   * `docs/architecture.md` -> `docs/architecture/OVERVIEW.md`.
   * ADRs in `docs/architecture/adr/`: `0001-use-focus-schema.md`,
     `0002-sql-computes-llm-describes-code-verifies.md`,
     `0003-one-sql-set-for-duckdb-and-bigquery.md`,
     `0004-package-layout.md`.
   * `docs/runbook.md` -> `docs/runbooks/report-failures.md` (sections 1 to
     4 and drills) and `docs/runbooks/refresh-data.md` (download, synthesize,
     sandbox expiry).
   * Fix every link (`grep -rn "docs/architecture.md\|docs/runbook.md"`).

#### Done when

`pytest -q` shows the same pass/skip counts as before the move; `make lint`
is clean; `docker compose run --rm variancelens` writes
`outputs/report_2026-11.md` (synthetic demo); `grep -rn finops_reporter`
finds nothing outside `CHANGELOG.md`.

---

### M1. Committed sample data

Goal: `make demo` works on a fresh clone with no download.

1. Extend `scripts/synthesize_history.py` with `--profile sample --out
   data/sample`: 4 months, a handful of departments, one injected anomaly,
   about 300 FOCUS rows plus `budget.csv`, written as CSV. Fixed seed.
2. New data source `sample-demo` in `config.DATA_SOURCES` reading
   `data/sample/`; it is the `make demo` and Docker default.
3. Tag the subject and report `[sample demo data]` like the synthetic demo.
4. Integration test: the sample loads, checks pass, the injected anomaly is
   flagged; a unit test caps `data/sample/` at 1 MB.
5. Update `.gitignore` so `data/sample/` is committed while
   `data/synthetic/*.parquet` stays ignored; document it in
   `docs/data_dictionary.md` and the AGENTS.md "Data" invariant.
6. README: one-line positioning, a screenshot of the HTML report from the
   sample, quick start = `make setup` then `make demo` (ENG-07).

Open decision: regenerating the sample needs the FOCUS template download;
using the sample does not. Accept, or hand-write the templates.

---

### M2. Correct numbers on real FOCUS data

Goal: no report is wrong or misleading because of FOCUS version, corrections,
cost metric or missing days.

1. **ING-03 / ING-04 FOCUS versions.**
   * `ingest/load.py`: add any absent optional column as a typed NULL (as is
     done for `Id`): ProviderName, ServiceProviderName, HostProviderName,
     ChargeClass, ServiceSubcategory, ContractedCost, AllocatedMethodId,
     AllocatedResourceId, AllocatedTags.
   * Detect the version from the columns present (PrincipalId -> 1.5,
     InvoiceDetailId -> 1.4, ServiceProviderName -> 1.3, InvoiceId -> 1.2,
     ServiceSubcategory -> 1.1, else 1.0), or from FOCUS metadata when
     supplied. Store `focus_version` in `load_manifest`, facts and report.
     Superseded 2026-12-17 by ADR 0001: those columns are Conditional, so
     they give only a lowest version; metadata first, else a range.
   * `stg_focus_billing.sql`: `provider_name = COALESCE(ServiceProviderName,
     ProviderName)`; add `charge_class`, `service_subcategory`,
     `contracted_cost`, `allocated_method_id`.
   * Fixtures: one tiny CSV per version (1.0, 1.3, 1.5) built from the
     published column lists.
2. **VAR-04 corrections.** Marts that feed variance, MoM, drivers and
   anomalies filter `charge_class IS DISTINCT FROM 'Correction'` (dialect
   helper if needed). New `mart_corrections` (department x month: count,
   effective and billed cost). Allocation and check 05 still include them.
   Facts gain `corrections`; report gains a "Corrections to earlier billing
   periods" section.
3. **VAR-03 cost metric.** `config/thresholds.yaml` gets
   `cost_metric: effective_cost` (allowed: `effective_cost`, `billed_cost`;
   bump `version`). Marts take `{{ cost_metric }}` from that whitelist only.
   Facts and every report table name the metric; the headline says which
   metric it uses. Decide the `focus-gcp` default (PRD open question 1).
4. **VAR-05 calendar window.** Build a per-department date spine
   (zero-cost days filled in) with a new dialect helper `date_spine(start,
   end)` (DuckDB `generate_series`, BigQuery `GENERATE_DATE_ARRAY`), then
   keep the 28-row window over the spine. Extend
   `tests/test_bigquery_sql.py::test_bigquery_dialect_macros`.
5. Prompt: facts shape changes -> bump `prompts/variance_summary.md`
   version; update the offline writers, `summarize.py`, `verify.py`,
   `report/render.py`, `tests/test_summarize.py`, `tests/test_verify.py`;
   drill `--model offline-faulty`.
6. Docs: `docs/data_dictionary.md` (new columns, version mapping),
   runbook entry for "FOCUS version not recognised".

Data validation: `known_anomalies` 5 of 5 and 0 false alerts in 2026-08
must still hold; `focus-gcp` report states the metric and stays verified.

---

### M3. Commentary evals

Goal: measure commentary quality beyond "numbers match", offline in CI and
with a real model on demand.

1. `evals/cases/*.json`: facts JSON snapshots (aggregates and names only):
   every synthetic month 2026-01 to 2026-11, the `focus-gcp` month, and
   edge cases (no budget, partial month, everything unavailable, all
   departments under budget, corrections present).
2. `evals/expected/*.json`: per case, the findings that must be mentioned and
   the driver names allowed as causes.
3. `evals/run_evals.py --model <name> --out evals/results/<run>.json`
   scores per case and overall: number match rate, flagged-finding
   coverage, cause grounding (every cause is an SQL driver), forbidden
   content (IDs, tags), unavailable analyses stated, length. Uses
   `summarize.py` and `verify.py`, honours the token and USD caps.
4. `make eval MODEL=offline` in CI with pass thresholds in
   `evals/thresholds.yaml` (offline: 100% on all metrics). Real-model runs
   are manual (`make eval MODEL=gemini/gemini-2.5-flash`), results committed
   as a dated summary in `evals/README.md`; this replaces the README line
   "match rate with a real model is not measured yet" once a run exists.
5. `evals/results/` is git-ignored.

---

### M4. focus-validator 2.x

1. Pin `focus-validator==2.3.0` in `requirements-validator.txt`; adapt
   `scripts/run_focus_validator.py` to the 2.x CLI and report.
2. Confirm which FOCUS versions 2.3.0 validates. If 1.0 is not supported,
   export the synthetic data as the lowest supported version
   (`scripts/export_focus_csv.py --focus-version`).
3. Re-evaluate the 5 overrides in `config/focus_validator_overrides.yaml`:
   delete those no longer needed; keep the rest with a documented reason.
4. Validate the M2 version fixtures as well.

---

### M5. Allocation fidelity

1. **ALC-03 pools.** `shared_costs` becomes a list of pools:
   `{name, method: proportional | even | fixed, weights: {dept: pct},
   targets: [departments] | all}`. `allocate.py` validates (weights sum to
   100, targets exist) and raises `RuleError`. The single-pool form stays
   valid and means one proportional pool. Bump `allocation_rules.yaml`
   `version`.
2. `mart_department_monthly.sql` applies each pool's method; check 05 and a
   new per-pool check (`pool_fully_distributed`) prove totals to the cent.
   Hand-calculated `tiny_wh` tests for each method.
3. **ALC-04.** Report and facts show, per department, direct cost, shared
   received and total, plus pool totals before distribution and the
   unallocated line.
4. **ALC-05.** First read the FOCUS 1.3 split cost allocation section and
   record the rule in an ADR. Then: rows with `allocated_method_id` set are
   allocated on their Allocated* tags and are excluded from our own pools; a
   warn check reports how many rows were provider-allocated.

---

### M6. Follow-up and run log

1. **RPT-02 owners.** `config/owners.yaml` (`version`, department -> name,
   Slack handle, email). Facts carry the owner *name* only (no emails to the
   LLM); the report and Slack message name the owner per finding. Warn check
   when a flagged department has no owner.
2. **RPT-04 findings ledger.**
   * Log table `finops_raw.finding_events` (`CREATE TABLE IF NOT EXISTS`,
     append-only via load jobs): `finding_key` (month, department, type),
     `status`, `owner`, `note`, `actor`, `event_ts`, `run_id`.
   * Each report run appends `open` events for new findings.
   * CLI `python -m variancelens findings set --month --department --type
     --status acknowledged|explained|dismissed|snoozed --note ...` appends
     an event.
   * `mart_findings_current` = latest event per key; the report lists
     findings from earlier months that are still open, and does not re-alert
     on snoozed ones until their date.
   * Document the BigQuery table creation step (no migration of existing
     tables needed: it is new).
3. **RPT-03 approval gate.** `monthly_report.yml` splits into a `draft` job
   (runs the pipeline with `--no-notify`, uploads `outputs/`) and a
   `deliver` job with `environment: report-approval` (required reviewers),
   which runs `python -m variancelens deliver outputs/report_<month>.json`.
   `deliver` sends only a report whose status is `verified` or `data_only`
   and whose facts hash matches the run log. Off unless the repository
   variable `REPORT_APPROVAL` is `true`.
4. **OPS-03 run log.** `runs/run_<id>.json` gains `steps`: name, status,
   start, duration, detail (additive; existing keys unchanged).
   `--resume-from checks|variance|commentary|deliver` reuses the warehouse
   like `--skip-load`.
5. Runbook sections for "approval pending", "finding stuck open" and resume.

---

### M7. Analysis depth

1. **VAR-07 forecast.** `mart_forecast` (department x month, only for the
   current incomplete month): month-to-date, trailing-7-day run rate x
   remaining days, and trailing-3-month mean; forecast vs budget. Threshold
   `forecast_over_budget` in `thresholds.yaml` (bump `version`). Facts,
   prompt (bump), verify and report updated; daily workflow can alert on it.
2. **VAR-06 subcategory drivers.** `mart_variance_drivers` uses
   `COALESCE(service_subcategory, service_name)` when
   `drivers.group_by: subcategory` is set.

---

### Backlog (Could)

ING-06 adapter contract, ALC-06 fixed overhead, VAR-08 anomaly dimensions,
RPT-05 tickets, RPT-06 outbound cap, OPS-04 retry policy. Each gets a
milestone when someone asks for it.

### Risks to the plan

| Risk | Milestone | Plan |
|---|---|---|
| Rename breaks the monthly workflow on BigQuery, which CI does not exercise | M0 | run `monthly_report.yml` by `workflow_dispatch` after merge, checks-only first |
| ruff reformat hides the move in a huge diff | M0 | separate commit; review with `git diff -M` |
| No real FOCUS 1.3+ files to test against | M2 | fixtures from published column lists; skip real-file tests when absent |
| focus-validator 2.3.0 drops 1.0 | M4 | export a supported version |
| Facts shape changes three times (M2, M6, M7) | M2-M7 | evals from M3 catch regressions; prompt version bump each time |
