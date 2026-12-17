# Runbook

Who this is for: whoever is on call for the monthly cloud cost report. Every
failure below was reproduced on purpose (`scripts/simulate_failure.py`, or a
pipeline flag) and the log lines are copied from those runs.

## How the pipeline tells you something is wrong

| Signal | Where |
|---|---|
| Exit code `1` (error) or `2` (data-quality block) | GitHub Actions job turns red |
| `ALERT ...` log line | job log; `outputs/alerts.log` |
| Slack message starting with :rotating_light: | `ALERT_SLACK_WEBHOOK_URL` channel |
| `::error::` annotation | GitHub Actions run summary |
| Slack message starting with "VarianceLens alert:" (`variancelens`) | `ALERT_SLACK_WEBHOOK_URL`, else `SLACK_WEBHOOK_URL` channel (section 13) |
| Report subject ends in "(data only)" | the report itself: AI commentary was withheld |
| `status` exit 1 or 2, `"healthy": false` (`variancelens`) | `python -m variancelens status --month <month>`; every command's outcome in `runs/variancelens/steps.jsonl` (section 15) |

Every run also writes `runs/run_<run_id>.json` (checks, status, token use) and
the workflow uploads `outputs/` and `runs/` as an artifact for 90 days.

Quick health check at any time:

```bash
python -m finops_reporter.pipeline --checks-only                                          # default: real FOCUS GCP rows
python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --checks-only
```

The drills below use the synthetic demo, because only it has budgets,
history and findings. Load it once with
`python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --no-notify`;
`--skip-load` then keeps using it.

---

## 1. Warehouse table missing (BigQuery sandbox expiry or deletion)

**Symptom** (exit code 1):

```
ERROR finops_reporter.notify: ALERT pipeline error for 2026-11 (synthetic-demo): CatalogException: Catalog Error:
Table with name focus_billing does not exist!
Hint: a warehouse table is missing (BigQuery sandbox tables expire after 60 days).
Rerun without --skip-load to reload it. See docs/runbook.md#1.
```

On BigQuery the message reads `NotFound: 404 Not found: Table <project>:finops_raw.focus_billing`.

**Cause.** BigQuery sandbox tables expire 60 days after creation, or someone
dropped a table. Only a run with `--skip-load` (reuse raw tables) can hit this;
a normal run reloads everything first.

**Fix.**
1. Rerun without `--skip-load` (same `--data-source` as before):
   `python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11`.
   `load.py` recreates the raw tables (WRITE_TRUNCATE) and every model is rebuilt.
2. If the source files are missing too: `python scripts/download_sample.py`
   (real GCP rows; the SHA-256 and the published totals are checked again), or
   for the demo `python scripts/download_sample.py --dataset sample-10000` then
   `python scripts/synthesize_history.py` (deterministic: same seed, same numbers).
3. History lost with an expired table: `llm_usage` and `ai_summaries` are
   append-only logs. Their local copy is `runs/llm_usage.jsonl` and the
   workflow artifacts. Note the gap in CHANGELOG.md.

**Prevent.** Upgrade from the sandbox to a billed project and set dataset
default expiration to never, or keep the monthly workflow running (it reloads).

Drill: `python scripts/simulate_failure.py drop-raw` then
`python -m finops_reporter.pipeline --month 2026-11 --skip-load`.

---

## 2. Data-quality check failed (report NOT sent)

**Symptom** (exit code 2):

```
ERROR finops_reporter.quality: [ERROR] charge_date_in_billing_period: 40 rows outside their billing period
ERROR finops_reporter.notify: ALERT data-quality check failed for 2026-11; report NOT sent:
charge_date_in_billing_period: 40 rows outside their billing period (expected 0 rows).
Late-arriving or mis-dated lines; inspect stg_billing for these rows before sending.
```

**Cause.** One of the assertions in `sql/checks/` failed. Severity `error`
blocks sending; `warn` (e.g. `budget_coverage`) does not.

**Decide: fix the data, or hold the report.**

1. Find the failing check in the log or `runs/run_<id>.json` -> `checks`.
2. Look at the offending rows. For the check above:
   ```sql
   SELECT source_system, provider_name, sub_account_name, service_name, charge_date,
          billing_period_start, billing_period_end, effective_cost
   FROM finops_mart.stg_billing
   WHERE charge_date < billing_period_start OR charge_date >= billing_period_end;
   ```
3. Use this table:

| Check | Usual cause | Action |
|---|---|---|
| `raw_row_counts` | empty or missing export file; a raw table that no longer holds what the last load wrote (`load_manifest`) | re-export / reload, then rerun |
| `staging_key_fields_not_null` | provider changed the export schema | fix the mapping in `sql/staging/`, add a test |
| `charge_date_in_billing_period` | late-arriving lines, wrong invoice month | wait for the export to settle; if the provider confirms, rerun |
| `focus_conformance` | new ChargeCategory value or second currency | extend the mapping or add FX conversion before sending |
| `allocation_reconciles_to_source` | a rules change broke the "exactly once" property | revert `config/allocation_rules.yaml`, run `pytest tests/test_allocate.py` |
| `report_month_complete` | month not finished / export delayed. Blocks when the month has a budget or earlier data to compare with; otherwise a warning (the real FOCUS GCP rows cover one day of 2024-03, and the report says "partial month") | wait; the 3rd-of-month schedule normally avoids this |
| `budget_coverage` (warn) | a department with spend has no budget row | add the budget row; until then its budget columns show n/a |
| `focus_value_conformance` (warn) | raw ChargeCategory / ServiceCategory outside FOCUS 1.0 values (the real GCP rows: `usage`, `GCP`) | ask the data provider to fix the export; category-based allocation rules do not apply to those lines |
| `duplicates_removed` (warn) | staging dropped exact duplicate lines | expected only for a re-delivered file; otherwise the duplicate key in `stg_billing.sql` is too coarse (it was once: hourly lines and `Id`-only differences, see CHANGELOG) |

Checks of the new `variancelens` package (`sql/variancelens/checks/`, run by
`variancelens.transform.quality.run_checks` over `variancelens.stg_billing`):

| Check | Usual cause | Action |
|---|---|---|
| `charge_category_values` (warn) | ChargeCategory outside the five FOCUS values after case normalisation, or a new GCP `cost_type` | ask the provider to fix the export, or extend the map in `sql/variancelens/staging/stg_billing.sql` with a test |
| `effective_equals_billed_credit_tax` | Tax or Credit line with EffectiveCost <> BilledCost (FOCUS CAU-EffectiveCost-C-017-C) | inspect the lines; for GCP data check the credits mapping |
| `commitment_purchase_effective_zero` | commitment Purchase with EffectiveCost <> 0 (FOCUS CAU-EffectiveCost-C-020-C): amortized cost would count the purchase twice | report to the data provider; do not send effective-cost figures until fixed |
| `contracted_equals_list_without_negotiated_rate` | ContractedUnitPrice = ListUnitPrice but ContractedCost <> ListCost | inspect the prices of the lines; usually a provider export defect |
| `commitment_cost_coverage` | per commitment and month, sum of EffectiveCost <> sum of BilledCost: purchase, used and unused lines do not add up | check that all three line kinds arrived for the month (late export) before escalating |
| `raw_row_counts` | a raw table is empty, missing from `raw_load_manifest`, or holds a different row count than the load wrote (sandbox expiry, interrupted load). The optional `raw_cloudability_costs` may be empty without a manifest row (no export loaded) | run `make rebuild` (section 8) |
| `staging_key_fields_not_null` | a field every figure depends on (provider, service, service category, charge category, charge and billing period start, billing month, currency, billed and effective cost) is NULL or blank: the provider changed the export | fix the source or the map in `sql/variancelens/staging/stg_billing.sql`, with a test |
| `charge_period_in_billing_period` | a charge starts outside its billing period and is not `ChargeClass = Correction` (corrections for earlier periods are exempt): mis-dated or late lines | inspect the lines in `stg_billing`; confirm with the provider before sending |
| `single_billing_currency` | more than one BillingCurrency; there is no FX conversion, and currencies are never added together | report each currency separately until FX conversion exists |
| `duplicate_line_ids` | the same source line id (`x_LineId`) appears more than once: a file delivered or appended twice. Lines are never dropped and equal amounts are not duplicates; GCP native lines have no line id and are not checked (the count is shown) | replace the source file with a single copy and run `make rebuild` |
| `cost_reconciliation` | a layer (staged, `mart_cost_monthly`, allocated, department; later the report) has a different line count than raw, or a BilledCost or EffectiveCost total 0.01 or more away from raw, for some source (or `ALL` sources), month and currency. The department layer is compared on amounts only, for `ALL` sources. `observed` names the largest difference | `SELECT * FROM variancelens.mart_reconciliation WHERE billing_month = '<month>' ORDER BY cost_metric, source_system, layer_rank` shows where the cost changed; fix that model (usually a join or filter dropping or repeating lines, or a shared pool not fully spread) and run `make rebuild` |
| `budget_coverage` (warn) | a department has cost in a month that has budget rows, but no budget row of its own (Unallocated and an unspread pool are exempt) | add the budget row (`scripts/make_sample.py` for the sample) and run `make rebuild`; until then its budget variance is n/a |
| `shared_breakdown_reconciles` | for some department, month and metric, the rows of `mart_shared_breakdown` do not sum to its `shared_allocated` in `mart_department_monthly` within 0.01 (or one of the two is missing): the two marts were built from different data or one was changed after the build. `observed` names the largest difference | run `make rebuild`; if it persists, `SELECT * FROM variancelens.mart_shared_breakdown WHERE billing_month = '<month>' AND department = '<department>'` against the department row, and fix whichever mart no longer spreads the pool as `sql/variancelens/marts/mart_department_monthly.sql` does |
| `shared_pools_distributed` | for some pool, month and metric, the cost in `mart_shared_pools` is 0.01 or more away from what `mart_shared_breakdown` spread from it plus its unspread row in `mart_department_monthly`: a pool lost or gained cost on the way (a wrong base, a receiver counted twice, a pool row dropped). `observed` names the pool, month, metric and difference (spread minus pool cost) | run `make rebuild`; if it persists, `SELECT * FROM variancelens.mart_shared_pools WHERE billing_month = '<month>' AND pool = '<pool>'` against `SUM(shared_amount)` in `mart_shared_breakdown` for that pool, and check that pool's `method` in `config/allocation_rules.yaml` (`shared_costs`) |
| `cloudability_overlap` | a provider and billing month appear both in the Cloudability-format export and in another source (FOCUS or the GCP export): the same bill would be counted twice (REQ-019). `observed` gives the count and the first provider-month | remove those rows from `cloudability_costs.csv` or from the other file, then `make rebuild`. If the names differ only in spelling (for example `Google` and `Google Cloud`), they are already matched by `provider_names` in `config/cloudability_import.yaml`; add a missing spelling there (section 18) |

4. Never bypass a blocking check to "just send it": a wrong number in front
   of the CFO costs more than a late report. Tell the report audience it is
   delayed and why.

Drill: `python scripts/simulate_failure.py bad-dates` then
`python -m finops_reporter.pipeline --month 2026-11 --skip-load`; recover with a
normal run (it reloads clean files).

---

## 3. AI commentary failed number verification (report sent as data only)

**Symptom** (exit code 0, report subject ends in "(data only)"):

```
INFO  finops_reporter.verify: attempt 1 verification: FAIL (77/80 numbers matched)
WARNING finops_reporter.verify:   F1: numbers.unallocated_cost = 23549.92 but FACTS has 21805.48
WARNING finops_reporter.verify:   F1.explanation: '$4,750.00' does not match any number in FACTS
INFO  finops_reporter.verify: attempt 2 verification: FAIL (77/80 numbers matched)
ERROR finops_reporter.notify: ALERT AI commentary failed verification for 2026-11: AI commentary failed
verification after 2 attempt(s); sending the data table only.
```

**Cause.** The model changed or invented a number. `verify.py` rejected it,
retried once with the problems as feedback, rejected it again, and the
pipeline fell back to the SQL table. This is the system working as designed:
no unverified number reached the reader.

**Fix.**
1. Read both attempts: `outputs/report_<month>.json` -> `attempt_history`, and
   the raw model outputs in `finops_raw.llm_usage.output_text` (or
   `runs/llm_usage.jsonl`) filtered by `run_id`.
2. Typical patterns and fixes:
   - Rounded numbers ("about $10.7k" is accepted, "35%" for 34.7% is not):
     tighten the instruction in `prompts/variance_summary.md`.
   - Computed totals ("together $93,801"): add an example of what not to do.
   - Wrong finding mapping: check that `finding_id`s are present in FACTS.
3. Bump the prompt `version` in its front matter, add a CHANGELOG line, rerun:
   `python -m finops_reporter.pipeline --month <month> --skip-load`.
4. If a model keeps failing, switch `LLM_MODEL` (repository variable) to a
   stronger one; the token and cost caps still apply.

Drill: `python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --model offline-faulty`
(always wrong) or `--model offline-flaky` (wrong once, passes on retry).

---

## 4. LLM token or cost cap reached (AI commentary skipped)

**Symptom** (exit code 0, data-only report):

```
ERROR finops_reporter.verify: LLM budget cap reached: token cap: used 0 + next call up to 4101
> LLM_MAX_TOKENS_PER_RUN=1000
ERROR finops_reporter.notify: ALERT AI commentary skipped for 2026-11: LLM budget cap reached ...
The data-only report was sent.
```

The refused call is still logged in `llm_usage` with `status = 'refused_budget'`.
A provider-side quota error (HTTP 429 / `RateLimitError`) shows up as
`status = 'error'` and ends in the same data-only fallback.

**Cause.** The worst case of the next call (prompt tokens + max output
tokens, priced with LiteLLM's model price map) would exceed
`LLM_MAX_TOKENS_PER_RUN` or `LLM_MAX_COST_USD_PER_RUN`. Usually: more findings
than usual (longer prompt), a retry, or a cap set too low after a model change.

**Fix.**
1. Check `finops_mart.mart_llm_usage_monthly` for the trend; a normal run uses
   ~4k tokens per attempt.
2. If the month really has more findings, raise the cap in the repository
   variables (not in code), note it in CHANGELOG.md, and rerun with `--skip-load`.
3. If a provider quota was hit, wait or switch `LLM_MODEL`.

Drill: `LLM_MAX_TOKENS_PER_RUN=1000 python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11`.

---

## 5. Report delivery failed

**Symptom** (exit code 1): `ALERT report delivery failed for <month>: slack: Slack webhook returned 404 ...`

**Fix.** The report is already in `outputs/` and the workflow artifact.
Rotate the webhook / SMTP secret in GitHub Secrets, rerun with `--skip-load`.
Send the artifact manually if the audience is waiting.

---

## 6. `--skip-load` with a different data source

**Symptom** (exit code 1):

```
ERROR finops_reporter.notify: ALERT pipeline error for 2026-11 (synthetic-demo): SourceMismatch: --skip-load:
the warehouse holds 'focus-gcp', not 'synthetic-demo'. Rerun without --skip-load to load 'synthetic-demo'.
```

**Cause.** `--skip-load` reuses the raw tables, which hold the source of the
last load (`finops_raw.load_manifest`), but `--data-source` named the other
one. Without `--data-source`, `--skip-load` simply uses what is loaded.

**Fix.** Rerun without `--skip-load`, or drop `--data-source`.

## 7. Report lists "Not available for this data" (not an error)

The default source (the FOCUS sample's Google Cloud rows) has no budget, no
earlier month and about one day of charges, and its EffectiveCost is 0. The
report says so instead of guessing, and the run exits 0. To get budget
variance on real data, provide a budget CSV with `FINOPS_BUDGET_PATH`. The
partial-month check then blocks, as it should, until a complete month of
billing data is loaded.

---

## 8. `variancelens`: rebuild every table (BigQuery sandbox or local)

`make rebuild` (= `uv run python -m variancelens rebuild`) loads
`data/sample/` with load jobs (Parquet, `WRITE_TRUNCATE`), rebuilds
`stg_billing` with `CREATE OR REPLACE TABLE`, runs the checks and prints a
JSON summary: tables and row counts, cost totals per source, currency and
metric, check results. Exit codes: 0 ok, 1 error, 2 blocking check failed
(section 2). Running it twice must print the same summary.

**First run on the BigQuery sandbox**

1. Create a project in the Google Cloud console without billing (sandbox).
2. In `.env`: `VARIANCELENS_BACKEND=bigquery`, `GCP_PROJECT_ID=<project id>`,
   optionally `BQ_DATASET` (default `variancelens`) and `BQ_LOCATION`
   (default `US`).
3. Sign in: `gcloud auth application-default login`. No key files: leave
   `GOOGLE_APPLICATION_CREDENTIALS` empty.
4. `make rebuild`. The dataset is created if missing.
5. `make integration`: rebuilds twice (AC-REQ-003-4) and compares every
   table and output with DuckDB (AC-NFR-001-5, section 20).

Least privilege for a CI identity (Workload Identity Federation): BigQuery
Job User on the project, BigQuery Data Editor on the `BQ_DATASET` dataset
only.

| Symptom | Cause | Fix |
|---|---|---|
| `cannot connect to the warehouse: VARIANCELENS_BACKEND=bigquery needs GCP_PROJECT_ID` | project not set | set `GCP_PROJECT_ID` in `.env` |
| `DefaultCredentialsError` or 403 on the first load | not signed in, or the account lacks the roles above | `gcloud auth application-default login`; check roles |
| `Not found: Table ... was not found` after some weeks | sandbox tables expire after 60 days | `make rebuild` |
| `... not found. Create it with: uv run python scripts/make_sample.py` | sample file missing or empty | run that command (it rewrites the committed files byte for byte) |
| `Ambiguous reference to catalog or schema` (DuckDB) | DuckDB file named like the dataset | refused since REQ-003; use another `VARIANCELENS_DUCKDB_PATH` |

Not yet done on a real sandbox: no run is recorded (REQ-003 matrix row).

## 9. `variancelens`: variance facts for a month

`uv run python -m variancelens variance --month 2026-11` (optional
`--metric BilledCost`, default from `VARIANCELENS_COST_METRIC`, and
`--period-months 3` for period-over-period) runs the checks on the tables
`make rebuild` built and prints the facts JSON: budget variance,
month-over-month, drivers and findings per department, every figure labelled
with its cost metric and currency. Thresholds: `config/variance_thresholds.yaml`.

| Symptom | Cause | Fix |
|---|---|---|
| exit 2, nothing on stdout, a `[FAIL]` check in the log | a blocking check failed | section 2, then `make rebuild` |
| exit 2, `ReconciliationError: reported total ... != staged total ...` | the report total differs from `stg_billing` by 0.01 or more (AC-REQ-006-3) | compare the layers in `mart_reconciliation` for that month; never send the figures |
| exit 1, `no billing lines for <month>` | month not in the data | pick a month the data covers, or rebuild |
| exit 1, `<month> has 2 billing currencies` | a second currency in the month | not supported until FX conversion exists; report per currency |
| `availability.*.available: false` | no budget rows, no earlier month, or a partial month | not an error; the reason is in the facts |
| `Unallocated` alert every month on the sample | tax lines match no allocation rule | expected on the sample (open decision); add a rule if tax should be allocated |
| a `daily_spike` finding (REQ-010) | one department-day of usage is at least $40 and 4 standard deviations above its average day over the previous 28 calendar days (`config/variance_thresholds.yaml`, `daily_anomaly`) | `SELECT * FROM variancelens.mart_daily_anomalies WHERE department = '<department>' AND charge_date BETWEEN DATE '<28 days before>' AND DATE '<date>'` shows the day and its baseline; ask the budget owner what ran that day. The finding has no SQL driver, so the commentary says the cause needs their confirmation |
| `availability.daily_anomalies.available: false` | no usage line covers one day or less in the month (monthly exports, or only fees and tax), or no day has 7 earlier days of daily usage (the first week of the data, or a one-day extract such as the 115 real GCP rows) | not an error: daily spikes cannot be judged from this data; the reason is in the facts and the report |
| a spike expected but not reported | the day is under $40 or under 4 standard deviations, or the lines span more than a day, are not usage-based, or are corrections | check the day in `mart_daily_anomalies`; change the thresholds only with a `version` bump and the sample test (`tests/unit/test_daily_anomalies.py`) still passing |

## 10. `variancelens`: report with AI commentary (data-only fallback)

`uv run python -m variancelens report --month 2026-11` (`make demo` rebuilds
first) runs the checks, builds the facts, asks `LLM_MODEL` (or `--model`) for
commentary, verifies it, retries once with the problems as feedback, and
writes `outputs/variancelens/report_<month>.md` and `.json`. Each run writes
`runs/variancelens/run_<id>.json` and appends one line per LLM call to
`runs/variancelens/llm_usage.jsonl`. A data-only report still exits 0: the
SQL figures are correct, only the words are missing.

**Symptom** (log and run file):

```text
WARNING variancelens.explain.verify:   F1: numbers.unallocated_cost = 277.87 but FACTS has 257.29
WARNING variancelens.explain.verify:   F1: observed driver Google Cloud Quantum Annealer is not among this finding's drivers in FACTS; put unverified causes in 'hypotheses'
WARNING variancelens.explain.verify:   F1.explanation: '$4,750.00' does not match any number in FACTS
ERROR variancelens.report.monthly: ALERT VarianceLens 2026-11: AI commentary failed verification after 2 attempt(s); the report has data only. See docs/runbook.md section 10.
```

| Symptom | Cause | Fix |
|---|---|---|
| `failed verification after 2 attempt(s)` | the model wrote a figure not in the facts, a driver not in SQL, an unlabelled hypothesis, or skipped a finding | read `verification.problems` in the run file; the data-only report is correct and may be sent as is. Repeated failures: try another model or tighten the prompt (bump its `version`), then `make evals` |
| `LLM cap reached, no call made: token cap ...` or `cost cap ...` | the run would pass `LLM_MAX_TOKENS_PER_RUN` or `LLM_MAX_COST_USD_PER_RUN` | data-only report is sent; raise the cap only after checking `llm_usage.jsonl` (a cap reached on a normal month means the facts or prompt grew) |
| `call failed: ...` twice | provider error, timeout or missing API key | check the provider's key variable (`GEMINI_API_KEY`, ...) and status; rerun the report |
| exit 2, no report written | a blocking check failed or the total does not reconcile | sections 2 and 9; never send a report from those tables |

Alerts are logged at ERROR level and stored in the run file. Delivery to Slack
or email is REQ-013 and not built yet: until then, whoever runs the report
reads the run file.

Drills (no network, no key):

```bash
uv run python -m variancelens report --month 2026-11 --model offline-flaky   # attempt 1 fails, retry verified
uv run python -m variancelens report --month 2026-11 --model offline-faulty  # both fail: data only + alert
LLM_MAX_TOKENS_PER_RUN=500 uv run python -m variancelens report --month 2026-11   # cap: no call, data only + alert
uv run python -m variancelens evals                                            # every case in evals/cases/ passes
```

## 11. `variancelens`: department showback

`uv run python -m variancelens showback --month 2026-11` (also run by
`make demo`) runs the checks on the tables `make rebuild` built and writes
`outputs/variancelens/showback_<month>.md` and `.json`: each department's
direct, shared and total cost for EffectiveCost and BilledCost separately,
and which shared services its shared cost came from. No model is called. The
files carry no run id or timestamp, so a rerun on the same data overwrites
them with identical bytes: rerunning a month is always safe. Scheduling is
REQ-014 (not built for `variancelens` yet).

| Symptom | Cause | Fix |
|---|---|---|
| exit 2, no file written, a `[FAIL]` check in the log | a blocking check failed (often `cost_reconciliation` or `shared_breakdown_reconciles`) | section 2, then `make rebuild` |
| exit 2, `reported total ... != staged total ...; no showback is produced` | the department total of a metric differs from `stg_billing` by 0.01 or more | compare the layers in `mart_reconciliation` for that month; never send the figures |
| exit 1, `no billing lines for <month>` | month not in the data | pick a month the data covers, or rebuild |
| a `Shared (not spread: ...)` row | no department had direct cost that month, so the pool could not be spread | not an error: the pool is shown as its own row and no breakdown is given |
| a department disputes its shared cost | it cannot see why it received shared cost | the "Where each department's shared ... came from" table lists each pool service and the amount it received; the method is in `docs/data_dictionary.md` (`mart_shared_breakdown`) |

## 12. `variancelens`: cloud and AI/LLM spend

`uv run python -m variancelens ai-spend --month 2026-11 [--metric EffectiveCost] [--usage-log PATH]`
runs the checks on the tables `make rebuild` built, loads the LLM usage log
(default `runs/variancelens/llm_usage.jsonl`) into `raw_llm_usage`, and
prints JSON with two parts that are never added together: `cloud_ai` (AI
services in the bill, from `mart_ai_spend`, in the named metric) and
`own_llm_usage` (VarianceLens's own commentary calls, estimated USD). No
model is called and no file is written; rerunning is safe.

| Symptom | Cause | Fix |
|---|---|---|
| exit 2, a `[FAIL]` check in the log | a blocking check failed | section 2, then `make rebuild` |
| exit 1, `llm_usage.jsonl line N: ...` | a usage-log line is malformed (bad status, negative or non-integer tokens, timestamp without time zone, non-decimal cost) | fix or remove that line; the log is append-only, so keep a copy first. Nothing is loaded until every line passes |
| `cloud_ai.available: false`, `no line with ServiceCategory 'AI and Machine Learning'` | the month has no AI lines, or the source does not use the FOCUS category (the real GCP extract has ServiceCategory `GCP`) | not an error; AI services under another category are not recognised (known gap) |
| `tokens.available: false`, `0 of N lines are measured in tokens` | the service is billed in units other than `token`/`tokens` (for example characters, hours or `1K Tokens`) | not an error: a cost per million tokens would not cover the cost, so none is given |
| `month_over_month.available: false` | the previous month has no billing data | not an error; `prior_month_cost` and `change_amount` are `null` |
| `own_llm_usage.available: false`, `no LLM usage log` | no report has run with this log path | run `report` first, or pass `--usage-log` |
| `own_llm_usage.available: false`, `no LLM calls logged in <month>` | calls are counted by the UTC date of the call, not the billing month reported on (a November report run on 3 December is a December call) | not an error. `ai-spend` needs a billing month in the data, so a month with calls but no bill cannot be queried yet (known gap) |
| own LLM cost differs from the provider invoice | `cost_usd` is LiteLLM's price-map estimate at call time, not billed cost | use the provider invoice for accounting; the estimate is for trend and per-run caps |

## 13. `variancelens`: notifications and alerts

`uv run python -m variancelens notify --month 2026-11 [--force-send]` reads
`outputs/variancelens/report_<month>.json` and sends one message to each
configured channel. The figures come from the report's facts, each finding
names its budget owner from `config/owners.yaml`, and the AI headline is
included only when the report is verified.

* **Slack:** `SLACK_WEBHOOK_URL`.
* **Email:** `SMTP_HOST` and `EMAIL_TO`, over STARTTLS; `SMTP_USER` and
  `SMTP_PASSWORD` are used only if both are set.
* **Nothing configured:** a dry run. Nothing is sent, and the message is
  written to `outputs/variancelens/outbox_<month>.json`.

Each delivered message is logged in `runs/variancelens/notifications.jsonl`.
The same report (month, channel, status and facts) is not sent again, so
rerunning is safe. `report` sends its own alerts to `ALERT_SLACK_WEBHOOK_URL`
(else `SLACK_WEBHOOK_URL`): blocked checks, errors, and a data-only fallback.
A failed alert is only logged and does not change the exit code.

Transient delivery errors are retried (REQ-016) with the policy in
`config/delivery.yaml` (version 1: 3 attempts, waits of 1 s then 2 s, a
`Retry-After` header honoured up to 30 s). Transient means a Slack timeout,
connection error, HTTP 429 or 5xx, or an SMTP dropped or refused connection,
timeout or 4xx reply. Anything else (a revoked webhook, HTTP 400/403/404,
an SMTP login failure or 5xx reply) fails at once: retrying cannot help. The
summary gives `attempts` per channel (0 when skipped), and every retry is
logged as a warning: `slack delivery for 2026-11 attempt 1 failed: Slack
webhook returned HTTP 503: ...; retrying in 1.0 s`. If the policy file is
invalid, `notify` exits 1 naming the key, and an alert is still sent once,
without retries. The dry-run outbox, the report and showback files and the
run record are written to a temporary file and then moved into place, so a
crash never leaves half a file.

These variables have the same names as for `finops_reporter`, so one `.env`
configures both. Webhook URLs and the SMTP password never appear in logs,
outputs or error messages; they show as `[redacted]`. So do API keys and other variables named `*_KEY`, `*_TOKEN`, `*_SECRET`, `*PASSWORD` or `*_WEBHOOK_URL` (NFR-002, `variancelens.redaction`). A value is matched only from 6 characters, so check that a real secret is not shorter. If a log line shows `[redacted]` where you expected an ordinary value, that value equals a secret-named variable: rename the variable or change the value.

| Symptom | Cause | Fix |
|---|---|---|
| exit 0, `mode: "dry_run"`, `outbox_<month>.json` written | no webhook and no SMTP host or recipient configured | expected locally. To deliver, set the variables in `.env` or as GitHub secrets |
| exit 1, `no report file report_<month>.json` | `report` has not run for that month in this `--out-dir` | run `report --month` first |
| exit 1, `this version reads 'report' 1.x` | the report file has another schema or major version | regenerate it with this version's `report` command |
| exit 1, `OwnerError: owners.yaml: no owner for X` | a department was added to `allocation_rules.yaml` without an owner, or an owner entry is malformed | add or fix the entry in `config/owners.yaml` and bump its `version` |
| exit 1, `"result": "failed"`, `Slack webhook returned HTTP 403/404` | webhook revoked or wrong | create a new incoming webhook and update the secret. Then rerun: channels already delivered are skipped |
| exit 1, `Slack webhook unreachable (ConnectionError/Timeout) (gave up after 3 attempts)` | network or Slack outage lasting longer than the retries (about 3 s) | rerun later (section 14); only the failed channel is sent |
| exit 1, `Slack webhook returned HTTP 503: ... (gave up after 3 attempts)` | Slack is down or rate-limiting (429) | rerun later (section 14). Raise `max_attempts` or `max_delay_seconds` in `config/delivery.yaml` (bump its `version`) only for a recurring problem |
| warning `... attempt 1 failed: ...; retrying in 1.0 s`, then exit 0 | a transient error that the retry absorbed | nothing to do; `attempts` is 2 or 3 in the summary |
| exit 1, `ValueError: delivery.yaml: retry.max_attempts = 0 must be a whole number >= 1` | the retry policy was edited and is invalid | fix the key named in the message and rerun; alerts are still sent once (`retry policy unusable ...; sending the alert once without retries`) |
| exit 1, `email failed (SMTPAuthenticationError ...)` | wrong SMTP user or password, or the provider needs an app password | fix the secret and rerun |
| exit 0, `"result": "skipped_already_sent"` | this report was already delivered on that channel | intended. Use `--force-send` to send it again on purpose |
| a stakeholder got the same month twice | the report changed between sends (status, for example fallback then verified, or figures after a rebuild) | intended: a changed report is a new message. Check `report_status` and `facts_sha256` in `notifications.jsonl` |
| "VarianceLens alert: ... report blocked" | a blocking check failed or the total did not reconcile | section 2 |
| "VarianceLens alert: ... report sent as data only" | the AI commentary failed verification, a cap was reached or the call failed | section 10; the data-only report is still correct |
| exit 1, `has status 'draft'; only verified or fallback reports are sent` | the report file was edited or produced by something other than `report` | regenerate it with `report --month` |
| exit 1, alert "<month> report not sent: approval window passed" | the delivery was approved more than `--max-age-hours` after the report was prepared (see below) | run the workflow again for that month and approve the new run in time |
| exit 1, `--prepared-at ... is in the future` | the clock of the machine that prepared the report is ahead by more than 5 minutes, or the time was typed by hand | pass the real UTC time (`date -u +%Y-%m-%dT%H:%M:%SZ`) |

**Approval window (G-19).** In the scheduled workflow, `notify` runs in a
separate `deliver` job (section 16) with `--prepared-at` (when the report was
finished, UTC) and `--max-age-hours` (repository variable
`VARIANCELENS_APPROVAL_MAX_AGE_HOURS`, default 72). When someone approves
later than that, the report may no longer match the data, so nothing is
sent: no message, no outbox and no record. `notify` exits 1 and sends the
alert. A late approval is treated as not approved. To deliver, prepare a
fresh report and approve that one. Locally, the options are optional and
`notify` behaves as before:

```bash
uv run python -m variancelens notify --month 2026-11 --prepared-at 2026-12-03T15:20:00Z --max-age-hours 72
```

## 14. `variancelens`: recover a failed monthly run

Every step can be rerun on its own, and a rerun is safe (REQ-016):

* `make rebuild` replaces every table.
* `variance`, `showback`, `ai-spend` and `forecast` only read tables.
* `report` and `showback` replace their files whole: a failed write
  leaves the previous files unchanged.
* `notify` never resends a channel that already received the same report.

**Symptom: tables missing** (exit 1; empty, expired or deleted dataset):

```
ERROR variancelens.pipeline: report for 2026-11 failed: 14 warehouse table(s) missing in dataset variancelens: raw_focus_billing, raw_gcp_billing_export, raw_budget and 11 more (run `make rebuild` first if tables are missing)
ERROR variancelens.report.notify: ALERT VarianceLens alert: 2026-11 report failed | LookupError: 14 warehouse table(s) missing in dataset variancelens: raw_focus_billing, raw_gcp_billing_export, raw_budget and 11 more. Run `make rebuild` first if tables are missing (docs/runbook.md section 1).
```

`variance`, `showback`, `ai-spend` and `forecast` print the same first line with their own
name. No output file is written. Before REQ-016 the same condition ran every
check, logged 13 "check could not run" errors and exited 2, as if the data
were bad.

**Procedure.** Find the step that failed with
`uv run python -m variancelens status --month <month>` (section 15: its
`next_action` names the command) or in the job log, then start from the
first matching row and run every later step in order:

| Failed step | Exit | Do this first | Then rerun |
|---|---|---|---|
| any command: `warehouse table(s) missing` | 1 | `make rebuild` (section 8; the BigQuery sandbox expires tables after 60 days) | the command that failed, then the later steps |
| `rebuild`, a source file missing or invalid | 1 | restore `data/sample/` (`uv run python scripts/make_sample.py`) | `make rebuild` |
| any command: `blocking checks failed` | 2 | section 2; never weaken the check | `make rebuild` once the data is fixed, then the steps |
| `report`: `failed` with another error | 1 | read the error; the previous `report_<month>.*` pair is intact | `report --month` |
| `report` exit 0, data only | 0 | nothing blocks delivery; section 10 for the cause | optionally `report` with a working model, then `notify` (a verified report is a new message) |
| `notify`: a channel `failed` | 1 | section 13 (wrong secret or outage) | `notify --month`: only the failed channel is sent |

Order of a full month: `make rebuild`, `variance`, `report`, `showback`,
`ai-spend`, `notify`. Do not use `--force-send` to recover: it resends to
channels that already got the message.

Drill (local, nothing is sent):

```bash
VARIANCELENS_DUCKDB_PATH=data/recovery_drill.duckdb uv run python -m variancelens report --month 2026-11   # exit 1, the lines above
VARIANCELENS_DUCKDB_PATH=data/recovery_drill.duckdb make rebuild                                           # then rerun: exit 0
rm data/recovery_drill.duckdb
```

## 15. `variancelens`: workflow status and the step log

Every command except `status` appends one line to the step log
`runs/variancelens/steps.jsonl` (REQ-015). To write it elsewhere, set
`VARIANCELENS_STEP_LOG`. Each line holds:
* the step and month;
* start and end time (UTC) and the duration;
* the outcome: `ok` for exit 0, `blocked` for exit 2, `error` for exit 1;
* the first error the command logged, with secrets redacted.

The log is append-only. Upload it with the run artifacts, because a CI runner
does not keep it.

```bash
uv run python -m variancelens status --month 2026-11
```

`status` changes nothing. It prints JSON with:
* the last outcome of every step for the month;
* each loaded source: file, rows, load time, and for the month its lines,
  first and last charge start date, and a status (`ok`, `partial`,
  `missing_data`);
* the checks, rerun on the current tables;
* `problems`, `warnings` and `next_action`.

It exits 0 when healthy, 1 when tables are missing or a step's last run
failed, and 2 when the data itself blocks the month. It is meant for the
daily checks-only run (scheduling: REQ-014). On the sample after `make demo`
and `notify`, it gives exit 0, `"healthy": true` and `"next_action": null`.

| `status` says | Cause | Do this |
|---|---|---|
| exit 1, `14 warehouse table(s) missing ...` | empty or expired dataset | `make rebuild` (section 1) |
| exit 1, `last report run error (exit 1): report for 2026-11 failed: ...` | the last run of that step failed; the error is the step's own log line | fix the cause, then the command in `next_action` (section 14). The problem disappears with the next successful run of that step |
| exit 1, `last rebuild run blocked (exit 2)` with no failing check | the data was fixed after a blocked run | rerun the step named in `next_action` |
| exit 2, `blocking checks failed: ...` | the current tables fail a blocking check | section 2; never weaken the check |
| exit 2, `no billing lines for <month> in any source` | wrong month, or that month's files are not in `data/sample/` yet | check the month; add the files, then `make rebuild` |
| warning `raw_focus_billing: charges for 2026-11 cover 2026-11-01 to 2026-11-19 only` (`partial`) | the month is still open, or a delivery is late or truncated | expected during the month. After month end, get the full file before `report` (the report says "Full-month coverage" is unavailable) |
| warning `raw_budget: no rows for <month>` | no budget for the month | add it (`scripts/make_sample.py`); without it budget variance is unavailable |
| warning `N line(s) of steps.jsonl could not be read` | a line was cut off or edited | ignored by `status`; restore the line from the artifact if its history matters |
| `next_action: run ...` while healthy | a monthly step (`rebuild`, `report`, `showback`, `notify`) has not run for the month yet | run it when the month is due |

The run's own step record is missing when the step log could not be written
(warning `step log steps.jsonl not written`); the command's exit code is not
affected.

## 16. `variancelens`: the scheduled workflow

`.github/workflows/variancelens.yml` (REQ-014) runs three schedules (UTC):

| Schedule | Mode | Month | Steps after `rebuild` |
|---|---|---|---|
| daily 13:00 | `status` | latest in the data | `status` |
| Mondays 14:00 | `weekly` | latest in the data (month to date) | `report`, `showback`, `status`, then `notify` (job `deliver`) |
| 3rd of the month 15:00 | `close` | the previous calendar month | `report`, `showback`, `status`, then `notify` (job `deliver`) |

**Two jobs (G-19).** `prepare` rebuilds the tables and makes the report,
showback and status. `deliver` sends the notification. It starts only when
the report and showback were made (a failed `status` does not stop it), and
never in a cancelled run. It downloads prepare's artifact, so it needs no
warehouse access and no LLM key. `deliver` runs in the GitHub environment
`variancelens-delivery`:

* **No required reviewers** (the default): it runs at once, as before.
* **Required reviewers** (Settings > Environments > `variancelens-delivery`
  > Required reviewers): the run waits on the Actions page until a reviewer
  approves or rejects. Read the report in the artifact first. Rejecting
  sends nothing. Approving later than `VARIANCELENS_APPROVAL_MAX_AGE_HOURS`
  (default 72) after the report was prepared sends nothing either, and
  alerts (section 13). GitHub itself cancels a job still waiting after 30
  days.

Only one `prepare` runs at a time, and only one `deliver`. A delivery
waiting for approval holds up no daily `status` run. If a second delivery
queues while one waits, GitHub cancels the older pending one.

The month comes from `python -m variancelens month --pick latest|previous`.
`status` runs even after a failed step. Its JSON is
`outputs/variancelens/status_<month>.json`, and its problems and next action
appear in the run's summary page. Every run uploads `outputs/variancelens/`
and `runs/variancelens/` as the artifact `variancelens-<mode>-<run id>`
(90 days).

**Setup** (repository Settings > Secrets and variables > Actions):

| Name | Kind | Needed for |
|---|---|---|
| `VARIANCELENS_BACKEND` | variable | `bigquery` to use the sandbox; unset = a throwaway DuckDB file, rebuilt each run |
| `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT` (`BQ_DATASET`, `BQ_LOCATION` optional) | variables | `bigquery` (`scripts/setup_gcp_wif.sh`) |
| `LLM_MODEL`, `LLM_MAX_TOKENS_PER_RUN`, `LLM_MAX_COST_USD_PER_RUN` | variables | a real model; unset = `offline` |
| `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | secrets | that model's provider |
| `SLACK_WEBHOOK_URL`, `ALERT_SLACK_WEBHOOK_URL`, `SMTP_PASSWORD` | secrets | delivery and alerts; unset = dry run (outbox in the artifact) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `EMAIL_FROM`, `EMAIL_TO` | variables | email |
| `VARIANCELENS_APPROVAL_MAX_AGE_HOURS` | variable | hours an approval may come after the report was prepared; unset = 72 |
| environment `variancelens-delivery` | Settings > Environments | created by the first run; add required reviewers to hold delivery for approval |

With nothing set, every run works: DuckDB, offline model, dry-run
notification. Nothing is sent.

**Run by hand** (also to rerun a failed schedule):

```bash
gh workflow run variancelens.yml -f mode=status
gh workflow run variancelens.yml -f mode=close -f month=2026-11
gh workflow run variancelens.yml -f mode=weekly -f model=offline
```

**Logs between runs.** A runner starts empty, so two logs travel between runs
in the Actions cache: the delivery log `notifications.jsonl`, which stops a
report being sent twice, and the step log `steps.jsonl`, which feeds
`status`. Each run restores the newest copy and saves a new one. GitHub
evicts caches unused for 7 days or above 10 GB per repository. After an
eviction both logs start empty, so the next `weekly` or `close` run sends the
month's report again (once), and `status` sees only that run. The artifacts
keep every copy.

| Symptom | Cause | Fix |
|---|---|---|
| no scheduled run at all | schedules run only from the default branch; GitHub also disables them after 60 days without repository activity (public repositories) | merge to `main`; re-enable the workflow on the Actions page |
| a run starts minutes late | GitHub delays scheduled runs under load | nothing; dispatch by hand when it matters |
| `Authenticate to Google Cloud` fails: `must specify exactly one of "workload_identity_provider" or "credentials_json"` | `VARIANCELENS_BACKEND=bigquery` but the WIF variables are not set | set `GCP_WIF_PROVIDER` and `GCP_SERVICE_ACCOUNT`, or unset the backend |
| `Choose month` fails: `latest billing month unknown` | the rebuild failed before staging existed | read the `Rebuild` step (sections 1, 8) |
| `Choose month` fails: `not a month (YYYY-MM)` | a dispatched `month` input is malformed | dispatch again with `YYYY-MM` |
| `Rebuild` or `Report` exit 2, summary "NOT healthy" | a blocking check (section 2) | fix the data in `data/sample/`, then dispatch again |
| `Notify` fails, others green | a channel failed after its retries (section 13) | dispatch the same mode and month again: only the failed channel is sent |
| run shows "Waiting" at `deliver` | required reviewers are set on `variancelens-delivery` | a reviewer reads the artifact and approves or rejects on the run page |
| `Notify` fails: `approval window passed` | approved too late (section 13) | dispatch the same mode and month again and approve within the window |
| `deliver` skipped | the report or showback step failed, or the run was cancelled | fix the failed step (summary), then dispatch again |
| `Download prepared report` fails: artifact not found | prepare's upload failed or was skipped | read prepare's `Upload outputs and logs` step; dispatch again |
| a stakeholder got the same report twice | the log cache was evicted (see above), or the report changed | check `facts_sha256` in the artifact's `notifications.jsonl` |
| Slack "VarianceLens alert: scheduled workflow failed (mode)" | a step failed before a command could alert by itself (install, sign-in, rebuild) | open the run link in the message |

The old `monthly_report.yml` (`finops_reporter`) has no schedule since
2026-12-14. It ran daily and failed at sign-in, and with WIF set up it would
have reported the same month a second time. Run it only by hand
(`gh workflow run monthly_report.yml`).

## 17. `variancelens`: month-end forecast

`uv run python -m variancelens forecast --month 2026-12 [--metric EffectiveCost]`
runs the checks on the tables `make rebuild` built and prints the month-end
forecast of a month still in progress from `mart_forecast`. Per department
it gives the cost to date, the projection of its daily usage at the run rate
of the last 7 days, its share of each shared pool's projection, the forecast
against the budget, and the mean of up to 3 previous months. Settings:
`forecast` in `config/variance_thresholds.yaml`. The over-budget flag uses
the `budget_variance.over_budget` thresholds. No model is called and no file
is written; rerunning is safe. It is a baseline, not a prediction: no
seasonality and no confidence range.

| Symptom | Cause | Fix |
|---|---|---|
| exit 2, a `[FAIL]` check in the log | a blocking check failed | section 2, then `make rebuild` |
| exit 2, `reported total ... != staged total ...; no forecast is reported` | the month's department total differs from `stg_billing` by 0.01 or more | compare the layers in `mart_reconciliation`; never report the figures |
| exit 1, `no billing lines for <month>` | month not in the data | pick a month the data covers, or rebuild |
| `forecast.available: false`, `<month> is complete` | the charges already cover the billing period: the actuals are final | not an error; use `variance` (section 9). The committed sample has only complete months |
| `forecast.available: false`, `no daily usage line` | the month has only fees, purchases, credits or corrections so far | not an error; there is no run rate to project |
| a department's forecast looks too high or too low | the last 7 days were unusual (a spike, an outage), or a one-off charge landed as daily usage | compare `daily_run_rate` with `trailing_mean_cost`, and look at the days in `rpt_daily_cost` |
| department forecasts differ from `total.forecast_cost` by a few cents | each department figure is rounded on its own | not an error; the total is the month's figure |

## 18. `variancelens`: Cloudability-format CSV import (mocked format)

A Cloudability cost report exported as CSV can be imported as a third
billing source (REQ-019). **The format is mocked.** The column names in
`config/cloudability_import.yaml` are an assumed export shape, not checked
against a real Cloudability export. There is no Cloudability API
integration.

To import: put the export as `cloudability_costs.csv` next to the other
files and rebuild from that directory
(`uv run python -m variancelens rebuild --sample-dir <dir>`).
`data/examples/cloudability/` has a mocked example and the exact commands.
Without the file, `raw_cloudability_costs` is empty and nothing changes.

Every row is checked before any table is written: the required columns,
dates (`YYYY-MM-DD`), amounts (at most 9 decimal places) and currency codes.
Imported lines are staged as `source_system = 'CLOUDABILITY'`, reconciled
with the raw file, allocated by the same rules (by account name, provider,
service, category or region; tags are not imported), and used by every
analysis. Assumptions, all labelled in `docs/data_dictionary.md`:
unblended cost is BilledCost, amortized cost is EffectiveCost, each row is
one day of usage, and the billing month is the usage month.

| Symptom | Cause | Fix |
|---|---|---|
| `rebuild` exit 1, `missing required columns: ['Cost (Unblended) (unblended_cost)'] ... MOCKED FORMAT` | the export names the column otherwise | map the real header under `columns` in `config/cloudability_import.yaml` (bump `version`), then rebuild |
| `rebuild` exit 1, `line N, column Date: ... is not a date YYYY-MM-DD` (or not a number, empty but required, a bad currency) | a value the import cannot type | fix the export, or re-export with ISO dates and plain numbers; nothing was loaded |
| `rebuild` exit 1, `has no data rows; remove the file to import nothing` | header only | remove the file, or export again |
| `columns not imported (...)` in the log | the export has columns the mapping does not name | not an error; map a column if it should be used |
| `cloudability_overlap` fails | the export repeats a cloud and month that another source also has | section 2: remove the duplicate cloud from one of the files |
| imported cost lands in `Unallocated` | no rule matches the account name, provider or service (tags are not imported) | add a rule on `sub_account_name` or `provider` to `config/allocation_rules.yaml` (bump `version`) |
| a service is in category `Other` | it is not listed under `service_categories` | add it there if a rule or the AI spend analysis needs its category |
| `status` warns `raw_cloudability_costs: charges for <month> cover ... only` | the export does not cover the whole month | not an error if the export is month to date; export the whole month for the close |

## 19. `variancelens`: the demo container

The `Dockerfile` (ENG-03) packages the demo:

1. Rebuild every table from `data/sample/` into a throwaway DuckDB file in
   `/tmp`.
2. Write the 2026-11 report with the offline model.
3. Write the showback.

It holds no `.env` and no credentials, so BigQuery, real models and
delivery stay outside it. CI builds and runs it in the `container` job of
`ci.yml`, then checks the exported image with
`scripts/check_container_image.py`. Nothing else needs Docker. To run it
locally:

```bash
mkdir -p outputs runs
VARIANCELENS_UID="$(id -u)" VARIANCELENS_GID="$(id -g)" docker compose run --rm variancelens
```

The report and showback land in `outputs/variancelens/`. The UID and GID
make the files yours. Without them the container writes as user 10001.

| Symptom | Cause | Fix |
|---|---|---|
| `PermissionError: ... /app/outputs/variancelens` | the mounted folder belongs to another user (Linux), or Docker created it as root | create `outputs/` and `runs/` first and pass `VARIANCELENS_UID` / `VARIANCELENS_GID` as above |
| CI `Build the image` fails: `failed to fetch oauth token ... 401 Unauthorized: incorrect username or password` for `library/python` | Docker sent stale credentials from the runner's own Docker config to Docker Hub | the `Use an empty Docker config` step must run first. Its log lists the registries the runner had credentials for (names only) |
| build fails at `uv sync --locked`: lockfile needs to be updated | `pyproject.toml` changed without `uv lock` | run `uv lock`, commit `uv.lock` |
| `::error::app/...: environment file` (or key file, or credential-like value) in the image check | a secret or local file reached the build context | remove it from the folder the Dockerfile copies; add its pattern to `.dockerignore`; never weaken the check |
| `::error::image environment sets X_KEY` | a secret-named `ENV` in the Dockerfile or the base image | delete it: secrets are passed at run time, never built in. Only `GPG_KEY` (the python image's public key fingerprint) is allowed, in `PUBLIC_BASE_IMAGE_VARIABLES`; add another name there only with the same proof that it is public |
| exit 1, `DuckDB file /tmp/variancelens.duckdb must not be named like the dataset 'variancelens'` | `VARIANCELENS_DUCKDB_PATH` set to a file named like the dataset (DuckDB then rejects `dataset.table`) | keep the image's `/tmp/demo_warehouse.duckdb`, or any name other than the dataset |
| the container exits 2 | a blocking check failed on `data/sample/` (section 2) | fix the sample (`scripts/make_sample.py`) |

## 20. `variancelens`: the BigQuery sandbox run (manual integration tests)

Unit tests run every model, check and output on DuckDB only. The same SQL
is rendered for BigQuery and parsed with sqlglot, but parsing proves no
numbers. `make integration` runs `tests/integration/` against the sandbox.
It changes only the tables of `BQ_DATASET`.

1. **Rebuild twice** (`test_rebuild_bigquery.py`, AC-REQ-003-4): the same
   tables, row counts and totals both times.
2. **Parity with DuckDB** (`test_bigquery_parity.py`, AC-NFR-001-5): it
   loads `data/sample/` into BigQuery and into an in-memory DuckDB with the
   same load time and the same synthetic LLM usage log, then compares:
   * every raw table, model and `rpt_*` view, value by value (money within
     0.000001);
   * the checks;
   * the variance facts with period over period, showback, forecast,
     AI spend and source status;
   * the offline 2026-11 report, which must be verified on BigQuery and
     identical to DuckDB's (facts, commentary, Markdown).

Before the first run, do steps 1 to 3 of section 8 (project, `.env`,
`gcloud auth application-default login`). Then:

```bash
make integration
```

Each test is named after the table or output it compares, so a failure
names the model to look at. Record the result in the matrix as evidence
(date, project kind, `N passed`). Only then can a REQ move to Verified.
Without `VARIANCELENS_INTEGRATION=1`, the BigQuery tests are skipped;
`make test` and CI never run them.

| Symptom | Cause | Fix |
|---|---|---|
| `AssertionError: set VARIANCELENS_BACKEND=bigquery` | `.env` or the shell still selects DuckDB | set `VARIANCELENS_BACKEND=bigquery` and `GCP_PROJECT_ID` |
| `DefaultCredentialsError`, or 403 on the first load | not signed in, or the account lacks the roles in section 8 | `gcloud auth application-default login`; check the roles |
| `test_table_matches_duckdb[...]` lists `row N column: DuckDB ..., BigQuery ...` | that SQL gives different values in the two engines, e.g. `CONCAT` with NULL (AGENTS.md "Known Pitfalls"), integer division, rounding mode or timestamp truncation | fix the template or the dialect helper so both engines agree; add a unit test for the DuckDB side. Never loosen the tolerance to pass |
| `... columns` differ | a column name or order differs, e.g. an implicit alias | name every selected column explicitly |
| `N rows in DuckDB, M in BigQuery` | a join or filter behaves differently (NULL handling, time zone of a `DATE()`) | compare the model's SQL on both engines; dates come from UTC timestamps |
| a variance, showback or forecast test differs while every table matches | Python reads a type differently (e.g. NUMERIC vs DECIMAL scale) | normalise in the reader, not in the test |
| `test_every_table_and_view_is_built_in_bigquery` fails | the dataset lacks a model, often after an interrupted rebuild | rerun `make integration` (it rebuilds first) |

## Escalation

Data questions -> FinOps data owner. Allocation disputes -> the budget owner
named in the rule's comment in `config/allocation_rules.yaml`. Every fix gets
one line in `CHANGELOG.md`.
