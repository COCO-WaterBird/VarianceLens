# VarianceLens: Product Requirements Document

Step E of the development workflow. Inputs: the
[current state assessment](../benchmarking/CURRENT_STATE.md) and the
benchmarking analyses ([FOCUS](../benchmarking/FOCUS_ANALYSIS.md),
[OpenCost](../benchmarking/OPENCOST_ANALYSIS.md),
[OpenOps](../benchmarking/OPENOPS_ANALYSIS.md)). Every ID here is tracked in
[REQUIREMENTS_MATRIX.md](REQUIREMENTS_MATRIX.md) and has criteria in
[ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md).

Revised 2026-12-13. Earlier drafts are kept below under "Superseded".

**Primary warehouse: BigQuery (sandbox-compatible).**

## 1. Background

VarianceLens is a FinOps analytics and reporting automation tool. It helps
finance and engineering teams understand, allocate, analyze, forecast and
optimize cloud and AI spending. A working pipeline already exists
(`src/finops_reporter/`): it loads FOCUS billing data, allocates cost to
departments, computes budget variance in SQL and has an LLM write commentary
that code verifies before sending. This PRD defines the target product and
the order in which the existing capability is consolidated into the
`variancelens` package under the platform decisions below.

## 2. Business problems

1. Cloud cost data is scattered across provider exports and formats.
2. Manual cost reporting takes days every month.
3. Department ownership of cost is unclear (untagged and shared resources).
4. Actual cost diverges from budget, and nobody explains why in time.
5. Cloud and AI cost anomalies are found late.
6. Financial figures in reports are not automatically checked.
7. Cost analysis has no automated, repeatable workflow.
8. Budget owners do not receive cost insight when they need it.

## 3. Target users

| Persona | Needs | Touchpoint |
|---|---|---|
| Finance leader (reader) | where spend stands against budget and last period, why, what to do; trust in every figure | report by email or Slack |
| FinOps analyst (operator) | maintain allocation rules, thresholds and budgets; rebuild; trace any figure to SQL | config files, CLI, Looker Studio |
| Budget owner (department, team) | know when their cost moves and why; recurring showback | showback report, notifications |
| Platform / on-call engineer | what failed, for which period, how to recover | alerts, run log, runbooks |

## 4. Product objectives

| Objective | Measure | Target |
|---|---|---|
| Correct figures | amounts in AI text that match deterministic output | 100%; a mismatching summary is never sent |
| Complete allocation | allocated and reported totals vs source | within 0.01 in billing currency, every period |
| Idempotent rebuild | two consecutive rebuilds from `data/sample/` | identical tables, row counts and totals |
| Data honesty | analyses the data cannot support | stated as unavailable, with the reason |
| Timely insight | scheduled delivery | weekly report and anomaly alerts via GitHub Actions (P1) |
| Low effort | clone to first report | `make setup`, `make rebuild`, `make demo`; no cloud account for local runs |
| Bounded AI cost | LLM spend per run | below the configured token and USD caps, logged |

## 5. Functional requirements

### 5.1 P0: MVP thin slice (ingest -> validate -> reconcile -> allocate -> variance -> AI explanation)

| ID | Requirement | Description |
|---|---|---|
| REQ-001 | Cloud Billing Ingestion | Ingest cloud billing and usage data, GCP first. MVP: load synthetic FOCUS-aligned files from `data/sample/` into BigQuery with load jobs. A real GCP billing export is an optional, unverified input |
| REQ-002 | FOCUS Data Standardization | Standardize billing data to the selected FOCUS version and validate cost field semantics |
| REQ-003 | BigQuery Integration | BigQuery is the primary warehouse; query, process and rebuild datasets sandbox-compatibly (no DML, idempotent rebuild) |
| REQ-004 | SQL Data Transformation | Clean, transform, aggregate and prepare cost data in SQL with `CREATE OR REPLACE TABLE ... AS SELECT` or views |
| REQ-005 | Data Quality Validation | Validate required fields, types, missing values, invalid records, duplicate ingestion and business rules |
| REQ-006 | Cost Reconciliation | Reconcile totals between source, transformed data, allocation results and report outputs, with one cost metric, currency and period at a time, within a documented tolerance (default 0.01 in billing currency) |
| REQ-007 | Cost Allocation | Allocate cost by department, team, application, project, service or resource ownership; support shared and unallocated cost |
| REQ-009 | Variance Analysis | Actual vs budget, month-over-month and period-over-period variance, absolute and percentage, with major cost drivers |
| REQ-012 | LLM-assisted Variance Summaries | LLM writes understandable summaries from validated figures; observed cost drivers are clearly separated from unverified hypotheses |

### 5.2 P1: complete product (from "runs" to "delivered weekly")

| ID | Requirement | Description |
|---|---|---|
| REQ-008 | Recurring Showback Reporting | Generate recurring cost reports for internal stakeholders automatically |
| REQ-010 | Cost Anomaly Detection | Identify unusual spending and material cost changes with configurable thresholds and documented rules |
| REQ-011 | Cloud and AI/LLM Spend Analysis | Analyze cloud and AI platform spend, including token consumption when reliable source data exists |
| REQ-013 | Stakeholder Notifications | Notify stakeholders when reports are generated or material anomalies are found |
| REQ-014 | Workflow Automation and Scheduling | Repeatable, scheduled workflows on GitHub Actions |
| REQ-015 | Workflow Monitoring | Track execution status, failures, data freshness and operational metrics |
| REQ-016 | Error Handling and Recovery | Logging, retry policies, failure handling, duplicate prevention and recovery procedures |
| REQ-018 | Looker Studio Integration | Reporting-ready BigQuery datasets for Looker Studio dashboards |
| REQ-020 | API and JSON Integration | Reliable integration through structured formats such as JSON |

### 5.3 P2: optional

| ID | Requirement | Description |
|---|---|---|
| REQ-017 | Cost Forecasting | Baseline forecasts from historical spend and available budgets |
| REQ-019 | Cloudability-format Data Import | Import cost data exported from Apptio Cloudability as CSV. No live API; any interface design or mock is labelled as such |

## 6. Non-functional requirements

Apply to every requirement; part of the Definition of Done, not scheduled
separately.

| ID | Former ID | Requirement | Description |
|---|---|---|---|
| NFR-001 | REQ-021 | Unit and Integration Testing | Tests for financial calculations, validation, business logic, integrations and workflow reliability; unit tests need no BigQuery or network |
| NFR-002 | REQ-022 | Access Control and Security | Secure credentials, least privilege, sensitive-data protection, secure API use; keys and `.env` never committed |
| NFR-003 | REQ-023 | Responsible AI | LLM output grounded in validated data; no invented amounts, no silent data changes, no authoritative calculations; every amount matches deterministic output |
| NFR-004 | REQ-024 | Documentation and Runbooks | Architecture, workflows, integrations, setup, testing, monitoring and recovery documented |

## 7. Data sources

| Source | Status | Notes |
|---|---|---|
| Synthetic FOCUS-aligned sample (`data/sample/`) | MVP source (to be created in REQ-001) | invented accounts, services and tags; covers usage, discounts, credits, commitment purchases and usage, adjustments, corrections and tax (record types in FOCUS_ANALYSIS.md); budgets for every department and period |
| Real GCP billing export (BigQuery standard export) | optional | **Not verified against live billing data**; the sandbox cannot receive a billing export |
| Cloudability CSV export | P2, optional | file import only |
| Existing inputs (`focus-gcp` FinOps Foundation sample rows, `synthetic-demo` built on Foundation sample names) | to be retired or made optional | conflict C-02 in CURRENT_STATE.md |

No real customer or company billing data is used.

## 8. Financial calculation principles

1. Every amount is computed by deterministic SQL or Python. The LLM never
   computes, changes or invents an amount.
2. Exact numeric types: `NUMERIC` in BigQuery, `Decimal` in Python.
3. One cost metric, one currency, one period per figure; the metric is named
   (EffectiveCost for showback and variance by default, BilledCost for
   invoice views; see FOCUS_ANALYSIS.md).
4. Totals reconcile within 0.01 in billing currency at every stage.
5. Prior-period corrections are reported separately from current spend.
6. Duplicates are identified by line identity, never by equal amounts alone.

## 9. System architecture (BigQuery sandbox-compatible)

```
data/sample/*.csv
  -> ingest (Python, BigQuery load jobs, WRITE_TRUNCATE)      raw_*
  -> transform (SQL views / CREATE OR REPLACE TABLE AS SELECT) stg_*, mart_*
  -> checks (SQL, one row each; error blocks)                  reconciliation within 0.01
  -> variance (SQL marts + Python thresholds)                  facts JSON (aggregates only)
  -> explain (LLM via SDK, caps)                               verified summary or data-only fallback
  -> report (Markdown, HTML, JSON; Slack, email)               run log
GitHub Actions: CI (unit tests, no credentials); schedule (weekly report, daily checks)
```

Sandbox limits and how they are met: no DML (load jobs and DDL only); no
streaming; no scheduled queries or Data Transfer Service (GitHub Actions);
60-day expiry (one-command rebuild; logs also kept as JSON artifacts). Local
unit tests run the same SQL on a local engine without BigQuery.

## 10. Integration requirements

* BigQuery: Python client, load jobs; project and dataset from settings.
* LLM: provider SDK behind one interface; offline deterministic writers for
  tests and drills.
* Slack incoming webhook and SMTP with timeouts and bounded retries.
* JSON outputs (facts, report, run log) with documented, versioned shapes.
* Looker Studio reads `mart_*` tables or views.
* Cloudability: CSV only (P2).

## 11. Security requirements

* Workload Identity Federation in CI; Application Default Credentials
  locally; no service-account keys in the repository.
* Least privilege: BigQuery Job User on the project, Data Editor on the
  VarianceLens dataset only.
* Secrets only in environment variables or GitHub Secrets; `.env`, `.agent/`
  and key files are git-ignored.
* Only aggregates and names are sent to the LLM; no account or resource IDs,
  raw lines or tags.

## 12. Reliability requirements

* Idempotent rebuild; reruns do not duplicate data or notifications.
* Blocking data-quality checks before any analysis or AI step.
* Bounded retries for transient errors (LLM, Slack, SMTP); permanent errors
  fail fast with an actionable alert.
* Exit codes 0 / 1 / 2 as a contract with the workflow; per-step run log.

## 13. Responsible AI requirements

* The LLM receives validated aggregates and explains them; it never computes.
* Every amount and percentage in the summary is checked against the facts
  (relative tolerance 0.5%); a failing summary is retried once with feedback,
  then replaced by the data-only report and an alert.
* Observed drivers (from SQL) and unverified hypotheses are separate fields;
  hypotheses are labelled as needing confirmation.
* Prompts are versioned; model, prompt version, input hash, tokens and cost
  are logged per call; per-run token and USD caps.
* `evals/` cases measure number accuracy, finding coverage and grounding.

## 14. FinOps for AI versus AI for FinOps

* **REQ-011, FinOps for AI:** analysing what the organisation spends on AI
  platforms (AI services in the bill, LLM API spend, VarianceLens's own LLM
  calls), with token metrics only when the source data is reliable.
* **REQ-012, AI for FinOps:** using an LLM to explain FinOps figures. It is
  bound by NFR-003: the model writes words, never figures.

## 15. Scope

In scope: requirements REQ-001 to REQ-020 by tier, NFR-001 to NFR-004, the
synthetic sample, BigQuery sandbox, GitHub Actions, Slack and email, Looker
Studio datasets.

## 16. Out of scope

* Live Apptio Cloudability API integration.
* Docker in the MVP (a Dockerfile is added in the last milestone and built
  only in CI).
* Paid BigQuery features that require a billing account (DML, streaming,
  scheduled queries, Data Transfer Service).
* Real customer or company billing data.
* Visual workflow builders and Kubernetes-specific cost models.
* Remediation actions on cloud resources, commitment purchase
  recommendations, a web UI, multi-tenant RBAC.
* Multi-cloud expansion, advanced forecasting models, multi-agent systems,
  large-scale enterprise architecture, unless a clear business need appears.

## 17. Open questions

1. Retire the `focus-gcp` source (real, anonymized Foundation data) or keep
   it as an optional, labelled input? (CURRENT_STATE C-02)
2. Weekly delivery: month-to-date against the monthly budget, plus the
   monthly close report?
3. One BigQuery dataset with table prefixes instead of two datasets?
   (CURRENT_STATE C-05)
4. Keep append-only log tables as a 60-day window with JSON artifacts as the
   durable record? (CURRENT_STATE C-07)

---

## Superseded: revision of 2026-12-12 (first REQ-ID version)

Replaced by the sections above. Changes: the project-to-role alignment
sentence was removed (no recruitment references in project files); the data
source question is settled (synthetic `data/sample/`); P0 now includes
reconciliation explicitly in the thin slice; NFR names follow the latest
wording ("Unit and Integration Testing"). No other content was lost: the
requirement tables above supersede the earlier ones one for one.

## Superseded: first draft requirement IDs (2026-12-12)

The first draft used area-based IDs (ING, ALC, VAR, AI, RPT, OPS, ENG). They
are replaced by the IDs above. The mapping is kept so the benchmarking and
gap analysis references stay traceable:

| Old ID | New ID | Note |
|---|---|---|
| ING-01, ING-04, ING-05 | REQ-001 | |
| ING-02, ING-03, OPS-05 | REQ-002 | |
| ING-06 | REQ-011, REQ-020 | adapter for non-cloud (e.g. LLM API) spend |
| ENG-08 | REQ-003, REQ-004 | |
| OPS-01 | REQ-005 | |
| ALC-02 | REQ-006 | |
| ALC-01, ALC-03, ALC-05, ALC-06 | REQ-007 | |
| ALC-04, RPT-01 | REQ-008, REQ-013 | |
| VAR-01, VAR-02, VAR-03, VAR-04, VAR-06 | REQ-009 | |
| VAR-05, VAR-08 | REQ-010 | |
| AI-01 to AI-05 | REQ-012, NFR-003 | |
| RPT-02, RPT-03, RPT-05, RPT-06 | REQ-013 | |
| OPS-03 | REQ-015 | |
| OPS-02, OPS-04 | REQ-016 | |
| VAR-07 | REQ-017 | |
| ENG-04, ENG-05, ENG-09 | NFR-001 | |
| ENG-06, ENG-07 | NFR-004 | |
| ENG-01, ENG-02 | scaffolding (no REQ) | package layout and Makefile, done as scaffolding |
| ENG-03 | Milestone 3 | Docker no longer in the MVP |
| RPT-04 | none | findings ledger; candidate for a new REQ if wanted |

The first draft follows unchanged for reference.

## VarianceLens: Product Requirements Document

Step E of the development workflow. Input: the
[open-source benchmarking](../benchmarking/README.md). Requirement IDs here
are tracked in [REQUIREMENTS_MATRIX.md](REQUIREMENTS_MATRIX.md).

Status: draft, 2026-12-12.

### 1. Problem

Every month, finance spends days turning the cloud bill into a department
budget variance pack and writing the explanation for leadership. The figures
are spread across provider exports, cost allocation is a spreadsheet of tag
rules, and the narrative is written by hand. When an LLM is used to speed up
the writing, nobody can tell whether the numbers it wrote are right.

### 2. Product statement

VarianceLens turns a FOCUS billing export into a department-level budget
variance report with plain-English commentary, where **numbers are computed
by SQL, words are written by an LLM, and code proves the two agree before
anything is sent.**

### 3. Users

| Persona | Needs | Touchpoint |
|---|---|---|
| Finance leader (reader) | One page: where spend is versus budget, why, what to do next. Trust that the numbers are right | emailed / Slack report |
| FinOps analyst (operator) | Maintain allocation rules, thresholds and budgets; rerun a month; explain a figure back to SQL | config files, CLI, Looker Studio |
| Budget owner (department) | Know when their department is flagged, and record the explanation once | report, findings follow-up |
| On-call engineer | Know what failed, for which month, and what to do | alerts, runbook, run log |

### 4. Goals and success metrics

| Goal | Metric | Target |
|---|---|---|
| Correct numbers | numbers in commentary that match SQL | 100% of sent reports; mismatches never sent |
| Find what matters | injected anomalies detected on the synthetic set | 5 of 5, 0 false alerts in the quiet month |
| Complete allocation | allocated total vs source total | 0.00 difference every month |
| Honest about data | analyses the data cannot support | stated as unavailable with the reason, never guessed |
| Standard input | FOCUS versions read | 1.0 to 1.5 |
| Low effort to run | time from clone to first report | under 15 minutes, one command (`make demo`), no cloud account |
| Bounded AI cost | LLM spend per run | below the configured USD cap, logged |

### 5. Scope

#### 5.1 In scope

1. **Ingest** FOCUS cost and usage data (1.0 to 1.5) and the GCP native
   export; detect and record the FOCUS version and coverage.
2. **Transform**: ordered allocation rules to exactly one department per
   line; shared pools with a chosen split method; unallocated kept visible.
3. **Variance**: budget variance, month-over-month, service drivers, daily
   anomalies, forecast to month end, on a declared cost metric, with
   prior-period corrections reported separately.
4. **Explain**: LLM commentary from an ID-free facts JSON, verified number
   by number, with caps, retry and data-only fallback; an evaluation set that
   measures commentary quality.
5. **Report and follow-up**: Markdown, HTML, JSON, Slack, email; named
   owners per finding; optional approval before sending; a findings ledger
   so open items carry over to next month.
6. **Operate**: blocking data-quality checks, per-step run log, runbooks,
   CI, container and Makefile entry points, DuckDB and BigQuery backends.

#### 5.2 Out of scope (non-goals)

* Kubernetes or container cost allocation (OpenCost's domain).
* Remediation actions on cloud resources (deleting, resizing, purchasing).
* A visual workflow builder or a general automation engine (OpenOps' domain).
* Commitment purchase recommendations.
* A web UI; dashboards stay in Looker Studio.
* Multi-tenant RBAC; access control stays at the warehouse and CI level.

### 6. Requirements

Priorities use MoSCoW. Every requirement has acceptance criteria in
[ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md) once it is scheduled.

#### 6.1 Ingest (ING)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| ING-01 | Load FOCUS 1.0 cost and usage files unchanged into the raw layer, idempotently | Must | existing |
| ING-02 | Map the GCP native standard export to FOCUS columns | Must | existing |
| ING-03 | Read FOCUS 1.1 to 1.5 files: detect the version, use ServiceProviderName when ProviderName is absent, carry ServiceSubcategory, ChargeClass, ContractedCost and Allocated* columns into staging | Must | FOCUS §2 |
| ING-04 | Record data source, FOCUS version, file, row count and coverage in the load manifest and the report | Must | FOCUS §6 |
| ING-05 | Commit a small deterministic sample dataset under `data/sample/` so the demo runs with no download | Must | repo layout |
| ING-06 | Adapter contract (time window in, FOCUS rows out) for non-cloud spend such as SaaS and LLM APIs | Could | OpenCost §5 |

#### 6.2 Transform and allocation (ALC)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| ALC-01 | Ordered YAML rules, first match wins, compiled to one SQL CASE; rule name and rules version on each line | Must | existing |
| ALC-02 | Every line in exactly one department; allocated total equals source total to the cent (blocking) | Must | existing |
| ALC-03 | Several shared pools, each with a method: `proportional`, `even`, or `fixed` weights | Should | OpenCost §2 |
| ALC-04 | Report shared and unallocated cost both before and after redistribution | Should | OpenCost §9 |
| ALC-05 | When provider Allocated* columns are present, use them and do not re-split the same cost | Should | FOCUS §2 |
| ALC-06 | Fixed overhead entries (cost not on the bill) declared in YAML and shared like a pool, labelled as non-bill cost | Could | OpenCost §2 |

#### 6.3 Variance (VAR)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| VAR-01 | Budget variance per department with both a % and a $ threshold | Must | existing |
| VAR-02 | Month-over-month change and top service drivers per flagged department | Must | existing |
| VAR-03 | The cost metric for variance is configurable (`EffectiveCost` or `BilledCost`) and named on every figure in the report and facts | Must | FOCUS §3 |
| VAR-04 | Rows with ChargeClass = Correction stay in allocation (totals still reconcile) but are excluded from current-month variance, MoM and anomalies, and are reported in their own section per department (FOCUS 1.0 does not say which earlier period a correction belongs to) | Must | FOCUS §3 |
| VAR-05 | Daily anomaly baseline uses a calendar window of 28 days, not 28 rows, so missing days do not stretch it | Must | code review |
| VAR-06 | Drivers can use ServiceSubcategory when present | Should | FOCUS §2 |
| VAR-07 | Month-end forecast (run rate and trailing trend) per department against budget, computed in SQL | Should | FOCUS use cases |
| VAR-08 | Daily anomalies by sub-account, region and service, not only department | Could | FOCUS use cases |

#### 6.4 Explain (AI)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| AI-01 | Facts JSON holds only aggregates and names; no account IDs, resource IDs, raw lines or tags | Must | existing |
| AI-02 | Every number in the commentary is checked against facts (0.5%); retry once with feedback, then data-only report plus alert | Must | existing |
| AI-03 | Per-run token and USD caps checked before each call; usage logged | Must | existing |
| AI-04 | Causes come only from SQL drivers; unexplained variance says it needs the budget owner's confirmation | Must | existing |
| AI-05 | An evaluation set under `evals/` scores commentary on number match rate, cause grounding, coverage of flagged findings and forbidden content; runs offline in CI and with a real model on demand | Must | repo layout |

#### 6.5 Report and follow-up (RPT)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| RPT-01 | Markdown, HTML and JSON outputs; Slack and email; dry run when nothing is configured | Must | existing |
| RPT-02 | `config/owners.yaml` maps each department to an owner name, Slack handle and email; each finding names its owner | Should | OpenOps §8 |
| RPT-03 | Optional approval gate: the verified draft goes to a reviewer and is delivered only after approval (GitHub Actions environment with required reviewers) | Should | OpenOps §2 |
| RPT-04 | Findings ledger: append-only `finding_events` table keyed by month, department and finding type with status (open, acknowledged, explained, dismissed, snoozed); the next report lists findings still open | Should | OpenOps §3 |
| RPT-05 | Idempotent follow-up: at most one ticket or direct message per finding key | Could | OpenOps §8 |
| RPT-06 | A cap on outbound messages per run | Could | OpenOps §2 |

#### 6.6 Operate (OPS)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| OPS-01 | SQL data-quality checks; `error` blocks the report, `warn` does not | Must | existing |
| OPS-02 | Exit codes 0 / 1 / 2 and alerts that say what failed, for which month, and what to do | Must | existing |
| OPS-03 | Run log records each step's status, duration and outcome; `--resume-from <step>` reruns from a step | Should | OpenOps §2 |
| OPS-04 | Retry policy for delivery steps declared in config | Could | OpenOps §2 |
| OPS-05 | Conformance check with focus-validator 2.x; overrides retired or re-justified | Should | FOCUS §5 |

#### 6.7 Engineering (ENG)

| ID | Requirement | Priority | Source |
|---|---|---|---|
| ENG-01 | Package `variancelens` with subpackages `ingest`, `transform`, `variance`, `explain`, `report` and `config.py`; clean rename from `finops_reporter`, no shim | Must | repo layout |
| ENG-02 | `Makefile` targets `setup`, `test`, `run`, `demo` | Must | repo layout |
| ENG-03 | `Dockerfile` and `docker-compose.yml` that run the demo on DuckDB with the offline model, no credentials | Must | repo layout |
| ENG-04 | ruff lint and format config in `pyproject.toml`, `ruff` in the `dev` extra, enforced in CI | Must | repo layout |
| ENG-05 | Tests split into `tests/unit/` and `tests/integration/` | Must | repo layout |
| ENG-06 | Docs: `docs/architecture/OVERVIEW.md`, ADRs under `docs/architecture/adr/`, runbooks under `docs/runbooks/` | Must | repo layout |
| ENG-07 | README: one-line positioning, screenshot or GIF, quick start | Should | repo layout |
| ENG-08 | One SQL set for DuckDB and BigQuery; no DML; dialect helpers only | Must | existing |
| ENG-09 | Local runs and CI need no cloud credentials or API keys | Must | existing |

### 7. Constraints

* Invariants in `AGENTS.md` hold for every change (SQL computes, LLM
  describes, code verifies; no DML; config versions bumped; synthetic data
  deterministic).
* BigQuery sandbox: tables expire after 60 days; no DML.
* No new dependencies beyond those approved: ruff (dev), Docker, Make.

### 8. Risks

| Risk | Mitigation |
|---|---|
| The package rename breaks CI, the monthly workflow and docs at once | do it first, as a pure move with no behaviour change, in its own PR |
| FOCUS 1.4/1.5 sample files are not available to test against | build fixtures from the published column lists; mark tests that need real files as skipped when absent |
| Allocated* semantics are not fully verified | implement behind a check that fails loudly when both provider and own sharing would apply |
| A committed sample dataset grows | cap `data/sample/` at a few hundred rows and test the size |
| Approval gate delays the monthly report | gate is optional and off by default |

### 9. Open questions

1. Should budget variance default to EffectiveCost (current) or BilledCost
   (FOCUS budget use case)? Proposed: keep EffectiveCost, make it a setting.
2. Which ticketing target, if any, for RPT-05? Proposed: defer until a team
   asks.
3. Should `data/sample/` be FOCUS 1.5 shaped, to exercise the newest path in
   the demo? Proposed: yes, with a 1.0 fixture kept in tests.
