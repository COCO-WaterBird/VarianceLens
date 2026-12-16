# Gap analysis

Phase 6 of the benchmarking: VarianceLens compared with FOCUS, OpenCost and
OpenOps, turned into classified recommendations. Inputs:
[CURRENT_STATE.md](CURRENT_STATE.md), [FOCUS_ANALYSIS.md](FOCUS_ANALYSIS.md),
[OPENCOST_ANALYSIS.md](OPENCOST_ANALYSIS.md),
[OPENOPS_ANALYSIS.md](OPENOPS_ANALYSIS.md). Output feeds the
[implementation plan](../requirements/IMPLEMENTATION_PLAN.md).

Revised 2026-12-13. The first gap analysis is kept below under "Superseded".

A feature is recommended only for a business need in the PRD, never because
a reference project has it.

## 1. P0 requirement status

"Exists" = works and is tested in `src/finops_reporter/` today (DuckDB);
"partial" = some of the requirement is missing; "missing" = nothing.

| REQ | Status | What exists | What is missing |
|---|---|---|---|
| REQ-001 Cloud Billing Ingestion | partial | idempotent loader with manifest (`load.py`) | synthetic `data/sample/`; BigQuery load never run; inputs are real or derived Foundation data (CURRENT_STATE C-01, C-02) |
| REQ-002 FOCUS Data Standardization | partial | FOCUS 1.0 + GCP native staging, ChargeCategory normalisation, value check | FOCUS 1.2 target and 1.3+ input; GCP credits mapping (G-02); cost-semantics checks (G-04) |
| REQ-003 BigQuery Integration | partial | sandbox-shaped BigQuery backend (load jobs, DDL only) | never executed; settings and dataset layout (C-05); log-table expiry (C-07) |
| REQ-004 SQL Data Transformation | exists | layered `CREATE OR REPLACE` models, dialect macros, coverage test | exact decimal money (G-07); port |
| REQ-005 Data Quality Validation | partial | 9 blocking/warning checks | FOCUS semantic checks; duplicate ingestion by identity, not amounts (G-05) |
| REQ-006 Cost Reconciliation | partial | allocation and department totals within 0.01 (EffectiveCost) | BilledCost and report-total reconciliation |
| REQ-007 Cost Allocation | exists | ordered rules, one department per line, proportional shared pool, Unallocated | team / application dimensions; further sharing modes are P1 (G-09) |
| REQ-009 Variance Analysis | partial | budget variance, MoM, drivers, thresholds | MoM over missing months; period-over-period; corrections (G-06); metric choice (G-11) |
| REQ-012 LLM-assisted Variance Summaries | partial | ID-free facts, number verification, retry, fallback, caps | separate hypotheses field; `evals/` |

Totals: 2 exist, 7 partial, 0 missing.

## 2. Classification

| Class | Meaning |
|---|---|
| Adopt Directly | a standard, specification rule or permitted design taken as is |
| Adapt | the idea is taken and fitted to a batch, cloud-bill, sandbox tool |
| Reference Only | worth knowing; not brought into VarianceLens now |
| Skip | unrelated, too costly, or adds needless complexity |

## 3. Recommendations: Adopt Directly and Adapt

Abbreviations: `S15` = FOCUS_Spec at v1.5 (`09d09ab07fbbb098eea09452222154c5d14eb407`);
`V` = focus_validator v2.3.0 (`a1447352ba73cc652b8bd5213c2a8a67f8f05500`);
`OC` = opencost at `d14ddb5c52e48ff9b7cde35ba60e5aa30a5b4853` (release
v1.121.5 = `32dbf049c84c66db1efeb9fc9a98e5042f076cf1`); `OO` = openops at
`7e74a9a7c397125619699d0f0ad60062bbf8abfc` (release 0.7.1 =
`6f85a06d305446733234067ed82a68b427d12354`). Full URLs:
`https://github.com/<org>/<repo>/blob/<sha>/<path>#L<a>-L<b>` (see each
analysis page). Licences: FOCUS spec CC BY 4.0 (attribution in
`THIRD_PARTY.md` when spec text or rules are reproduced); focus_validator MIT;
OpenCost Apache-2.0; OpenOps Apache-2.0. No reference code is copied by any
recommendation below; only designs and specification rules are used.

### G-01 Target FOCUS 1.2 semantics with a version compatibility layer

| Field | Value |
|---|---|
| Requirement | REQ-002 |
| Dimension | data standard, version compatibility |
| Current | FOCUS 1.0 columns only; `ProviderName` selected directly, so 1.3+ files fail (`sql/staging/stg_focus_billing.sql`) |
| Reference | FOCUS_Spec; focus_validator |
| Source URL / lines | S15/CHANGELOG.md#L274, #L449 (ProviderName deprecated 1.3, removed 1.4); S15/specification/datasets/cost_and_usage/columns/serviceprovidername.md#L13-L17; V/focus_validator/main.py#L143 (default 1.2) |
| Version | FOCUS v1.5 tag; focus_validator v2.3.0 |
| Verified behaviour | validator defaults to 1.2 and ships the 1.2 model; no model for 1.0/1.1; ServiceProviderName replaces ProviderName |
| Gap | no declared target version; 1.3+ input breaks staging |
| Improvement | declare FOCUS 1.2 as target; staging maps 1.0 and 1.3+ to it (`COALESCE(ServiceProviderName, ProviderName)`), records the detected version in the load manifest |
| Business value | accepts current provider exports; validation possible with maintained tooling |
| Complexity | M |
| Dependencies | G-03 (sample data in 1.2 shape) |
| Priority | P0 |
| Acceptance criteria | AC-REQ-002-1, AC-REQ-002-3 |
| Required tests | staging on 1.0, 1.2 and 1.5-shaped fixtures; version recorded |
| Licence | CC BY 4.0 (spec rules, attribution) |
| BigQuery sandbox | views / CTAS only; compatible |
| Class | **Adopt Directly** |

### G-02 Correct the GCP native credits mapping

| Field | Value |
|---|---|
| Requirement | REQ-002 (also REQ-006) |
| Dimension | field mapping, cost semantics |
| Current | `BilledCost = cost` (credits excluded), `EffectiveCost = cost + credits` (`sql/staging/stg_gcp_billing.sql`, mapping header) |
| Reference | FOCUS_Spec; OpenCost GCP mapping |
| Source URL / lines | S15/specification/datasets/cost_and_usage/columns/billedcost.md#L13-L23; S15/.../effectivecost.md#L20; OC/pkg/cloud/gcp/bigqueryintegration_types.go#L226-L256 |
| Version | FOCUS v1.5; OpenCost develop `d14ddb5` |
| Verified behaviour | BilledCost reflects discounts and matches the invoice; EC = BC for Credit; OpenCost treats net (invoiced placeholder) = cost + credits |
| Gap | billed totals overstate the invoice; EC and BC disagree on credits |
| Improvement | emit credits as separate `Credit` rows (BC = EC = credit amount) or net them into both BC and EC consistently; document as "Not verified against live billing data" |
| Business value | billed and effective totals both trustworthy |
| Complexity | S |
| Dependencies | none |
| Priority | P0 |
| Acceptance criteria | AC-REQ-002-1 |
| Required tests | GCP fixture with credits: staged BC and EC equal the hand-calculated values |
| Licence | design only |
| BigQuery sandbox | view change; compatible |
| Class | **Adopt Directly** |

### G-03 Synthetic `data/sample/` covering FOCUS record types

| Field | Value |
|---|---|
| Requirement | REQ-001, NFR-001 |
| Dimension | test data, cost semantics coverage |
| Current | no `data/sample/`; synthetic FOCUS rows are all Usage with BC = EC = CC (`scripts/synthesize_history.py:320-328`); default source is real anonymized data |
| Reference | FOCUS_Spec |
| Source URL / lines | S15/specification/datasets/cost_and_usage/columns/effectivecost.md#L13-L26; S15/specification/datasets/cost_and_usage/dataset.md#L188-L189; S15/specification/appendix/commitment_discounts/aura_web_flexible_spend_plan_all_upfront_50pct.md#L19-L32 |
| Version | FOCUS v1.5 (rules shared with 1.2 used) |
| Verified behaviour | 13 record types and their relationships, FOCUS_ANALYSIS.md §6 |
| Gap | discounts, credits, commitments, tax, corrections, adjustments never tested |
| Improvement | deterministic generator writing small CSVs (a few hundred rows, invented names) to `data/sample/`, committed; budgets included |
| Business value | MVP runs without downloads; every cost rule has data that exercises it |
| Complexity | M |
| Dependencies | G-01 |
| Priority | P0 |
| Acceptance criteria | AC-REQ-001-1, AC-REQ-002-4 |
| Required tests | generator determinism; one test per record-type relationship |
| Licence | none (original data) |
| BigQuery sandbox | loaded with load jobs; compatible |
| Class | **Adopt Directly** |

### G-04 FOCUS cost-semantics checks

| Field | Value |
|---|---|
| Requirement | REQ-005 |
| Dimension | data validation |
| Current | checks cover counts, nulls, dates, ChargeCategory values, currency, reconciliation, completeness, budgets, duplicates; no cost-relationship rules |
| Reference | FOCUS requirements model; focus_validator |
| Source URL / lines | S15/specification/requirements_model/releases/1.5/model_rules/datasets/cost_and_usage/columns/effectivecost.json#L153-L174, #L607-L650, #L707-L736; V/README.md#L127-L131 |
| Version | FOCUS v1.5 model; validator v2.3.0 |
| Verified behaviour | static rules (e.g. `CAU-EffectiveCost-C-017-C`: EC = BC when Tax or Credit) are machine-checkable; dynamic rules (Purchase EC = 0) are skipped by the validator |
| Gap | violations of cost semantics pass silently |
| Improvement | SQL checks named after the rule IDs for the rules VarianceLens relies on, including the Purchase EC = 0 rule the validator skips (checkable on our own data) |
| Business value | wrong cost semantics are caught before reporting |
| Complexity | M |
| Dependencies | G-03 |
| Priority | P0 |
| Acceptance criteria | AC-REQ-002-4, AC-REQ-005-1 |
| Required tests | each check fails on one deliberately broken sample row |
| Licence | CC BY 4.0 (rule IDs and wording cited) |
| BigQuery sandbox | SELECT-only checks; compatible |
| Class | **Adapt** |

### G-05 Duplicate ingestion by identity, never by amounts

| Field | Value |
|---|---|
| Requirement | REQ-005, REQ-016 |
| Dimension | data validation, duplicate prevention |
| Current | staging drops rows equal on key columns including both costs; GCP native rows have no line id (`sql/staging/stg_billing.sql`) |
| Reference | FOCUS_Spec |
| Source URL / lines | S15/specification/attributes/delivery_handling.md#L11-L18, #L48-L52; S15/specification/attributes/dataset_completeness.md#L15, #L25-L27; S15/.../resourceid.md#L11-L17 |
| Version | FOCUS v1.5 |
| Verified behaviour | no row identifier is defined; practitioners must not need to deduplicate; ResourceId is per resource, not per row |
| Gap | legitimate equal-amount rows can be dropped; re-delivered files are detected only by equal rows |
| Improvement | file-level hash and row count in the load manifest; refuse or report a file loaded twice; row de-duplication only on a source line id |
| Business value | no lost money, no double counting |
| Complexity | S |
| Dependencies | G-03 |
| Priority | P0 |
| Acceptance criteria | AC-REQ-005-4 |
| Required tests | same file twice -> detected; two equal-amount rows -> both kept |
| Licence | none |
| BigQuery sandbox | manifest written by load job; compatible |
| Class | **Adapt** |

### G-06 Separate prior-period corrections from current variance

| Field | Value |
|---|---|
| Requirement | REQ-009 |
| Dimension | variance correctness |
| Current | ChargeClass not read; corrections count as current spend |
| Reference | FOCUS_Spec |
| Source URL / lines | S15/specification/datasets/cost_and_usage/columns/chargeclass.md#L9-L13; S10/specification/columns/chargeclass.md#L5 (`S10` = v1.0 `f7f58a0a7e545258779839d4f2114819f278c6f3`) |
| Version | FOCUS v1.5 and v1.0 |
| Verified behaviour | "Correction" marks corrections to a closed (1.0: previous) billing period |
| Gap | a refund for an earlier month looks like a favourable variance now |
| Improvement | corrections stay in allocation and reconciliation but are excluded from variance, MoM and anomalies and reported in their own section |
| Business value | variance explains this period's behaviour, not accounting fixes |
| Complexity | S |
| Dependencies | G-01, G-03 |
| Priority | P0 |
| Acceptance criteria | AC-REQ-009-1, AC-REQ-006-1 |
| Required tests | correction row excluded from variance, still reconciled |
| Licence | CC BY 4.0 |
| BigQuery sandbox | compatible |
| Class | **Adopt Directly** |

### G-07 Exact decimal money

| Field | Value |
|---|---|
| Requirement | REQ-004, REQ-006 |
| Dimension | numeric precision |
| Current | `float64` / `FLOAT64` (`load.py:100`, `warehouse.py:97`) |
| Reference | FOCUS_Spec (and OpenCost as a counter-example) |
| Source URL / lines | S15/specification/attributes/numeric_format.md#L3, #L9-L39; OC/core/pkg/opencost/allocation_json.go#L134-L143 (float, rounding only at output) |
| Version | FOCUS v1.5; OpenCost develop `d14ddb5` |
| Verified behaviour | FOCUS cost columns are Decimal; OpenCost uses float64 with no rounding policy |
| Gap | float accumulation error; harder 0.01 reconciliation guarantees |
| Improvement | `NUMERIC` (BigQuery) / `DECIMAL(38, 9)` (DuckDB) via a dialect type; `Decimal` at Python boundaries; round only for presentation |
| Business value | reconciliations hold exactly |
| Complexity | M |
| Dependencies | REQ-003 dialect layer |
| Priority | P0 |
| Acceptance criteria | AC-REQ-006-1 |
| Required tests | sums of many small amounts reconcile exactly; type assertions on staged columns |
| Licence | none |
| BigQuery sandbox | NUMERIC is available in the sandbox |
| Class | **Adopt Directly** |

### G-08 focus-validator 2.3.0 in CI

| Field | Value |
|---|---|
| Requirement | REQ-002, NFR-001 |
| Dimension | schema validation |
| Current | focus-validator 1.0.0 (pre-GA names), 5 overrides (`config/focus_validator_overrides.yaml`) |
| Reference | focus_validator |
| Source URL / lines | V/pyproject.toml#L1-L19 (Python 3.12); V/focus_validator/rules/spec_rules.py#L82-L170 |
| Version | v2.3.0 |
| Verified behaviour | validates 1.2 offline; other versions downloaded; dynamic rules skipped |
| Gap | conformance checked against an outdated rule set |
| Improvement | separate Python 3.12 virtualenv; export the sample as FOCUS 1.2; retire overrides |
| Business value | credible conformance claim |
| Complexity | M |
| Dependencies | G-01, G-03 |
| Priority | P1 |
| Acceptance criteria | AC-REQ-002 (TODO in M2) |
| Required tests | CI step passes on the sample export |
| Licence | MIT (tool used, not vendored) |
| BigQuery sandbox | not involved |
| Class | **Adopt Directly** |

### G-09 Sharing modes and several shared pools

| Field | Value |
|---|---|
| Requirement | REQ-007 |
| Dimension | shared cost allocation |
| Current | one pool, proportional to direct cost (`sql/marts/mart_department_monthly.sql`) |
| Reference | OpenCost |
| Source URL / lines | OC/core/pkg/opencost/allocation.go#L39-L47, #L1738-L1746, #L2229-L2304, #L2048-L2088 |
| Version | develop `d14ddb5` (v1.121.5) |
| Verified behaviour | shared rows removed first; even or weighted split; weight = cost minus already-shared cost; per-receiver breakdown; zero or negative weights silently zeroed (anti-pattern) |
| Gap | no even split, no second pool |
| Improvement | pools in YAML with `proportional` or `even`; weights from positive direct cost only; a check fails if a pool is not fully distributed |
| Business value | allocation matches how finance actually splits platform cost |
| Complexity | M |
| Dependencies | REQ-007 ported |
| Priority | P1 |
| Acceptance criteria | AC-REQ-007-5..8 (built 2026-12-15 in `variancelens`: `shared_costs.pools`, methods `proportional_to_direct` and `even`, `mart_shared_pools`, check `shared_pools_distributed`; negative weights excluded explicitly, not silently zeroed) |
| Required tests | hand-calculated per mode; conservation within 0.01 |
| Licence | Apache-2.0 (design only) |
| BigQuery sandbox | CTAS; compatible |
| Class | **Adapt** |

### G-10 Per-receiver shared-cost breakdown

| Field | Value |
|---|---|
| Requirement | REQ-007, REQ-008 |
| Dimension | allocation transparency, showback |
| Current | `shared_allocated` per department, no source pool |
| Reference | OpenCost |
| Source URL / lines | OC/core/pkg/opencost/allocation.go#L2048-L2088 (`SharedCostBreakdown`) |
| Version | develop `d14ddb5` |
| Verified behaviour | each receiver records which pool contributed how much |
| Gap | budget owners cannot see why they received shared cost |
| Improvement | mart `mart_shared_breakdown` (period x pool x department x amount) |
| Business value | fewer disputes over showback |
| Complexity | S |
| Dependencies | G-09 |
| Priority | P1 |
| Acceptance criteria | AC-REQ-008-2 (built 2026-12-13 as `mart_shared_breakdown`, per pool service; one pool until G-09) |
| Required tests | breakdown sums to `shared_allocated` |
| Licence | Apache-2.0 (design only) |
| BigQuery sandbox | compatible |
| Class | **Adapt** |

### G-11 Name the cost metric; keep several cost bases per line

| Field | Value |
|---|---|
| Requirement | REQ-002, REQ-009 |
| Dimension | cost metric consistency |
| Current | variance on EffectiveCost only; both printed; EC = 0 on the real GCP rows gives a $0 headline |
| Reference | OpenCost; FOCUS_Spec |
| Source URL / lines | OC/core/pkg/opencost/cloudcost.go#L12-L22; S15/.../effectivecost.md#L13-L26 |
| Version | OpenCost develop `d14ddb5`; FOCUS v1.5 |
| Verified behaviour | OpenCost keeps five cost bases per line; FOCUS defines four cost columns with distinct meanings |
| Gap | metric not configurable or named on every figure |
| Improvement | carry BC, EC, LC, CC through staging; a setting chooses the variance metric (default EffectiveCost); every figure and the facts name it |
| Business value | no confusion between invoice and amortized views |
| Complexity | S |
| Dependencies | G-01 |
| Priority | P0 |
| Acceptance criteria | AC-REQ-009-1 |
| Required tests | metric switch changes the figures and the label |
| Licence | design only |
| BigQuery sandbox | compatible |
| Class | **Adapt** |

### G-12 Conservation tests per sharing mode and a "no skipped cases" guard

| Field | Value |
|---|---|
| Requirement | NFR-001, REQ-006 |
| Dimension | financial testing |
| Current | hand-calculated `tiny_wh` tests; reconciliation check in the pipeline |
| Reference | OpenCost |
| Source URL / lines | OC/core/pkg/opencost/allocation_test.go#L571-L616 (total, per-key, count triple), #L1931-L1934 (all but one case skipped), #L1523-L1540 (known-wrong assertion) |
| Version | develop `d14ddb5`; skip line also in v1.121.5 |
| Verified behaviour | good assertion triple; most conservation cases disabled |
| Gap | no explicit guard that parametrised financial cases all run |
| Improvement | every allocation test asserts total, per-department amounts and row count; a test asserts the number of collected financial cases |
| Business value | allocation regressions cannot hide |
| Complexity | S |
| Dependencies | none |
| Priority | P0 |
| Acceptance criteria | AC-REQ-006-1, AC-REQ-007-3, AC-NFR-001-2 |
| Required tests | as described |
| Licence | design only |
| BigQuery sandbox | not involved |
| Class | **Adapt** |

### G-13 Ingestion status and coverage in the run log

| Field | Value |
|---|---|
| Requirement | REQ-015 |
| Dimension | monitoring, data freshness |
| Current | load manifest (source, file, rows); month completeness check |
| Reference | OpenCost |
| Source URL / lines | OC/pkg/cloud/connectionstatus.go#L3-L38; OC/pkg/cloudcost/ingestor.go#L18-L27 |
| Version | develop `d14ddb5` |
| Verified behaviour | statuses InvalidConfiguration, FailedConnection, MissingData, SuccessfulConnection; coverage window per ingestor |
| Gap | no freshness indicator or coverage window in run logs |
| Improvement | run log records data coverage (first and last charge date) and a source status |
| Business value | stale data is visible before a report goes out |
| Complexity | S |
| Dependencies | REQ-001 |
| Priority | P1 |
| Acceptance criteria | TODO (M2) |
| Required tests | missing file -> status MissingData; coverage dates in run log |
| Licence | design only |
| BigQuery sandbox | compatible |
| Class | **Adapt** |

### G-14 Per-step run record

| Field | Value |
|---|---|
| Requirement | REQ-015 |
| Dimension | execution monitoring |
| Current | whole-run status in `runs/run_<id>.json` |
| Reference | OpenOps |
| Source URL / lines | OO/packages/shared/src/lib/flow-run/execution/step-output.ts#L5-L49; OO/packages/server/api/src/app/flows/flow-run/flow-run-service.ts#L437-L532 |
| Version | main `7e74a9a` (after 0.7.1) |
| Verified behaviour | per-step status, duration, error, retry metadata; final runs never overwritten |
| Gap | cannot tell which step failed or how long each took without reading logs |
| Improvement | `steps` list (name, status, start, duration, error) added to the run log; additive, backward compatible |
| Business value | faster triage |
| Complexity | S |
| Dependencies | none |
| Priority | P1 |
| Acceptance criteria | TODO (M2) |
| Required tests | failing step recorded with its error; existing keys unchanged |
| Licence | design only |
| BigQuery sandbox | not involved |
| Class | **Adapt** |

### G-15 Bounded retry for transient delivery errors

| Field | Value |
|---|---|
| Requirement | REQ-016 |
| Dimension | retry policy |
| Current | Slack and SMTP single attempt with timeouts; LiteLLM `num_retries=1` |
| Reference | OpenOps |
| Source URL / lines | OO/packages/engine/src/lib/helper/error-handling.ts#L31-L73, #L195-L253; OO/packages/engine/src/lib/handler/context/engine-constants.ts#L24-L34 |
| Version | main `7e74a9a` |
| Verified behaviour | exponential backoff, max 4 attempts, Retry-After honoured with a cap, no retry on permanent 4xx |
| Gap | a transient Slack error fails delivery |
| Improvement | retry timeouts, 5xx and 429 (Retry-After, capped) up to 3 attempts; never other 4xx; settings in config |
| Business value | fewer missed reports |
| Complexity | S |
| Dependencies | none |
| Priority | P1 |
| Acceptance criteria | TODO (M2) |
| Required tests | mocked 503 then 200 -> delivered; 400 -> no retry |
| Licence | design only |
| BigQuery sandbox | not involved |
| Class | **Adapt** |

### G-16 Notification dedupe across runs

| Field | Value |
|---|---|
| Requirement | REQ-013, REQ-016 |
| Dimension | duplicate prevention |
| Current | a rerun sends the report again |
| Reference | OpenOps |
| Source URL / lines | OO/packages/server/api/src/app/flows/trigger/dedupe/index.ts#L10-L94 (30 s key) |
| Version | main `7e74a9a` |
| Verified behaviour | payload dedupe key with 30 s expiry; no cross-run dedupe |
| Gap | duplicate reports and alerts on rerun |
| Improvement | persistent key (period, report hash, channel) in a sent-log (JSON artifact plus append-only table); skip when already sent unless `--force-send` |
| Business value | stakeholders trust notifications |
| Complexity | S |
| Dependencies | G-14 |
| Priority | P1 |
| Acceptance criteria | TODO (M2) |
| Required tests | second run with the same report sends nothing |
| Licence | design only |
| BigQuery sandbox | append via load job; 60-day expiry means the JSON artifact is the durable record |
| Class | **Adapt** |

### G-17 Weekly schedule and manual dispatch

| Field | Value |
|---|---|
| Requirement | REQ-014 |
| Dimension | scheduling |
| Current | daily checks and monthly report in `monthly_report.yml` |
| Reference | OpenOps |
| Source URL / lines | OO/packages/blocks/schedule/src/lib/triggers/cron-expression.trigger.ts#L10-L58 |
| Version | main `7e74a9a` |
| Verified behaviour | cron with timezone, validated expression |
| Gap | no weekly delivery |
| Improvement | weekly cron (month-to-date) plus the monthly close report, both on GitHub Actions |
| Business value | earlier insight |
| Complexity | S |
| Dependencies | M1 done |
| Priority | P1 |
| Acceptance criteria | TODO (M2) |
| Required tests | workflow lint; manual dispatch run recorded |
| Licence | design only |
| BigQuery sandbox | GitHub Actions instead of scheduled queries; compatible |
| Class | **Adopt Directly** |

### G-18 Redact secrets from logs

| Field | Value |
|---|---|
| Requirement | NFR-002 |
| Dimension | security |
| Current | secrets only from environment; logs not filtered |
| Reference | OpenOps |
| Source URL / lines | OO/packages/server/shared/src/lib/logger/log-cleaner.ts#L7-L43 |
| Version | main `7e74a9a` |
| Verified behaviour | keys matching password, token, secret are redacted |
| Gap | an exception message could include a webhook URL |
| Improvement | logging filter redacting webhook URLs, API keys and SMTP passwords; applied to run logs and alerts |
| Business value | no credential leaks via logs or artifacts |
| Complexity | S |
| Dependencies | none |
| Priority | P1 |
| Acceptance criteria | AC-NFR-002-4..6 (built 2026-12-15: `variancelens.redaction`, log-record factory and excepthook installed by the CLI) |
| Required tests | logged exception with a fake webhook URL is redacted |
| Licence | design only |
| BigQuery sandbox | not involved |
| Class | **Adapt** |

### G-19 Optional approval gate with expiry

| Field | Value |
|---|---|
| Requirement | REQ-013 |
| Dimension | human approval |
| Current | built 2026-12-15 (reviewers not configured on the repository yet) |
| Reference | OpenOps |
| Source URL / lines | OO/packages/blocks/approval/src/lib/actions/wait-for-approval.ts#L4-L35 (no timeout); OO/packages/blocks/slack/src/lib/common/wait-for-interaction.ts#L40-L160 (expiry) |
| Version | main `7e74a9a` |
| Verified behaviour | run pauses; Slack variant expires; late approvals refused |
| Gap | no human check before a report reaches leadership |
| Improvement | GitHub Actions environment with required reviewers between draft and delivery; timeout = not approved |
| Business value | optional control for sensitive audiences |
| Complexity | M |
| Dependencies | G-14, G-16 |
| Priority | P2 |
| Acceptance criteria | AC-REQ-013-6..7 (built 2026-12-15: `deliver` job in the environment `variancelens-delivery`, `notify --prepared-at --max-age-hours`) |
| Required tests | delivery job refuses a report not marked verified or data-only; a late approval sends nothing |
| Licence | design only |
| BigQuery sandbox | not involved |
| Class | **Adapt** |

## 4. Recommendations: Reference Only and Skip

| ID | Item | REQ | Reference (URL at the pinned commit) | Verified behaviour | Reason | Class |
|---|---|---|---|---|---|---|
| G-20 | Give back undistributable shared cost as its own line | REQ-007 | OC/core/pkg/opencost/allocation.go#L2105-L2164 | undistributable idle returned as `<id>/__idle__` | VarianceLens already keeps the pool when nothing can receive it (`mart_department_monthly.sql`); keep and test | Reference Only |
| G-21 | Fixed overhead as a synthetic pool | REQ-007 | OC/core/pkg/opencost/allocation.go#L1842-L1865 | hourly overhead becomes `<name>/__shared__` | non-bill cost would break "allocated = source" reconciliation; no business need yet | Reference Only |
| G-22 | Invoice rounding tolerance formula | REQ-006 | S15/specification/appendix/rounding_variance_tolerance.md#L7-L19 | `MAX(100 x Subunit, SQRT(Rows) x 0.5 x Subunit)` | no invoices in the MVP | Reference Only |
| G-23 | Changelog compatibility classes | NFR-004 | S15/CHANGELOG.md#L5, #L13-L46 | Compatible / Migration Compatible / Incompatible | useful convention for config and prompt versions | Reference Only |
| G-24 | Polling "last processed" marker | REQ-015 | OO/packages/blocks/common/src/lib/polling/index.ts#L35-L117 | time-based or last-item marker | batch rebuild makes it unnecessary | Reference Only |
| G-25 | Contract Commitment, Invoice Detail, SKU Price datasets | REQ-002 | S15/specification/datasets/ | new datasets in 1.3-1.5 | no MVP need; sandbox data only | Skip |
| G-26 | Kubernetes idle, asset pricing, per-resource coefficients | none | OC/pkg/costmodel/costmodel.go#L2107-L2197 | Kubernetes-only; clamps negative idle | out of scope | Skip |
| G-27 | Visual workflow builder, block catalogue, Tables, workspaces | none | OO/packages/blocks/ | low-code platform | out of scope; GitHub Actions suffices | Skip |
| G-28 | Unvalidated LLM fallback, no HTTP timeout, TLS checks off, unenforced RBAC | none | OO/packages/blocks/ai/src/lib/actions/ai-step.ts#L105-L129; OO/packages/blocks/common/src/lib/http/axios/axios-http-client.ts#L31-L85; OO/packages/server/api/src/app/user/project-permissions-service.ts#L15-L25 | as named | anti-patterns | Skip |
| G-29 | Silent zero weights and clamp-to-zero | none | OC/core/pkg/opencost/allocation.go#L2293-L2301; OC/pkg/costmodel/costmodel.go#L2145-L2175 | hides non-conserved totals | anti-pattern; fail instead | Skip |

All Reference Only and Skip rows: licence irrelevant (nothing adopted);
BigQuery sandbox impact none.

## 5. Not recommended unless a clear business need appears

Multi-cloud expansion beyond FOCUS input, advanced forecasting models,
complex workflow builders, Kubernetes-specific capabilities, advanced
multi-agent systems, large-scale enterprise architecture.

## 6. Priority summary

| Priority | Recommendations |
|---|---|
| P0 (Milestone 1) | G-01, G-02, G-03, G-04, G-05, G-06, G-07, G-11, G-12 |
| P1 (Milestone 2) | G-08, G-09, G-10, G-13, G-14, G-15, G-16, G-17, G-18 |
| P2 (Milestone 3) | G-19 |

---

## Superseded: first gap analysis (2026-12-12)

Written before the source-level benchmarking, with the first-draft
area-based IDs. Its findings are carried into the recommendations above;
its priority order is replaced by the implementation plan. Its P0 table
(4 exist, 5 partial) is replaced by section 1, which counts REQ-005 and
REQ-006 as partial after the source-level FOCUS review.

### 0. P0 status (first revision)

| REQ | Status | What exists | What is missing |
|---|---|---|---|
| REQ-001 | partial | idempotent loader with manifest | `data/sample/` |
| REQ-002 | partial | FOCUS 1.0 + GCP native unified; value check 08 | FOCUS 1.3+ input; ChargeClass, ServiceSubcategory, Allocated* |
| REQ-003 | partial | BigQuery backend, load jobs, DDL only | no sandbox run; two datasets vs `BQ_DATASET`; log tables expire |
| REQ-004 | exists | layered CREATE OR REPLACE models | move to `variancelens.transform` |
| REQ-005 | exists | 9 SQL checks | move |
| REQ-006 | exists | check 05 within 0.01 | report-total check |
| REQ-007 | exists | ordered YAML rules, proportional shared pool | one pool and one method |
| REQ-009 | partial | budget variance, MoM, drivers, thresholds | metric hard-coded and not named; corrections counted as current |
| REQ-012 | partial | ID-free facts, verification, retry, fallback, caps | no `evals/` |

Baseline (first draft): 45 requirements; 15 Met, 8 Partial, 22 Gap. Of the
28 Must requirements, 13 are not Met.

### 1. Scoring

* **Impact**: H = a report can be wrong or misleading today; M = right but
  less useful; L = convenience.
* **Effort**: S = under a day, M = 1 to 3 days, L = more than 3 days.
* **Risk** of the change breaking invariants: H / M / L.

### 2. Gaps by theme

#### G1. Report correctness on real FOCUS data (Impact H)

| Req | Gap | Effort | Risk |
|---|---|---|---|
| VAR-04 | prior-period corrections count as current spend | M | M |
| VAR-03 | variance always on EffectiveCost; $0.00 headline on `focus-gcp` | M | M |
| VAR-05 | daily baseline is the previous 28 rows, not days | S | L |
| ING-03 | FOCUS 1.4+ files fail on ProviderName; newer columns dropped | M | M |
| ING-04 | FOCUS version not recorded | S | L |

#### G2. Repository and developer experience

ENG-01 package rename (L/H), ENG-05 test split (S/L), ENG-02/03 Makefile and
container (S/L), ENG-04 linter (S/M), ENG-06 docs layout (M/L), ING-05
committed `data/sample/` (M/L), ENG-07 screenshot (S/L). Root cause: the
project grew as a single script set.

#### G3. Commentary quality measurement

AI-05: nothing measures coverage of findings, driver-only causes or quality
across months and models (M/L).

#### G4. Allocation fidelity

ALC-03 one pool, proportional only (M/M); ALC-04 shared shown only after
redistribution (S/L); ALC-05 provider Allocated* ignored (M/M); ALC-06 no
non-bill overhead (M/M).

#### G5. Analysis depth

VAR-07 no forecast (M/L); VAR-06 drivers only by ServiceName (S/L); VAR-08
anomalies only by department (M/M).

#### G6. After the report is sent

RPT-02 owner directory (S/L); RPT-04 findings ledger (M/M); RPT-03 approval
gate (M/L); OPS-03 per-step run status (M/L); RPT-05/06, OPS-04 tickets,
outbound cap, retry (M/L).

#### G7. Conformance tooling

OPS-05 focus-validator 1.0.0 with 5 overrides (M/M).

### 3. Deliberate non-gaps

No Kubernetes allocation, remediation actions or workflow builder; no LLM
tool access to the warehouse (the LLM sees only the ID-free facts JSON); code
verification, not human review, stays the AI gate.

### 4. Priority order (superseded on 2026-12-12)

1 G2 restructure; 2 G1 correctness; 3 G3 evals; 4 G7 conformance; 5 G4
allocation; 6 G6 follow-up; 7 G5 depth; 8 Could items.

