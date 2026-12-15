# AI FinOps Variance Reporter

**Every month, turn the cloud bill into a department-level budget variance
report with a plain-English explanation for finance leadership, where every
number in the explanation has been checked against SQL.**

Numbers are computed by SQL. Words are written by an LLM. Code checks that
the two agree before anything is sent.

By default it runs on **real, anonymized Google Cloud billing data**: the
Google Cloud rows of the FinOps Foundation's official FOCUS 1.0 sample. A
12-month **synthetic demo** (budgets, history, injected anomalies) is kept as
an explicit second mode to show the full variance analysis.

```mermaid
flowchart LR
  S[FOCUS billing: real GCP sample rows<br/>or synthetic demo + budget<br/>allocation_rules.yaml] -->|load.py| R[(raw)]
  R --> ST[staging] --> M[marts: allocation,<br/>variance, drivers, anomalies]
  M --> Q{{data-quality checks}}
  M -->|variance.py| F[facts JSON]
  F -->|summarize.py / LiteLLM| C[commentary JSON]
  C -->|verify.py| V{numbers match SQL?}
  V -->|yes| N[Slack / email]
  V -->|no: retry once, then data table only + alert| N
  M --> L[Looker Studio]
```

Full design: [docs/architecture.md](docs/architecture.md) · Fixing failures:
[docs/runbook.md](docs/runbook.md) · Columns and sources:
[docs/data_dictionary.md](docs/data_dictionary.md) · Dashboard build sheet:
[docs/looker_studio.md](docs/looker_studio.md) · Original plan (Chinese):
[docs/development_plan.md](docs/development_plan.md)

## Two data sources

| | `focus-gcp` (default) | `synthetic-demo` |
|---|---|---|
| Billing data | The 115 Google Cloud rows of the FinOps Foundation's official FOCUS 1.0 sample (`focus_data_table.csv.gz`): real billing data, anonymized by the FinOps Foundation, loaded unchanged | 12 months (2025-12 to 2026-11) of generated FOCUS lines plus a generated GCP native export |
| Period | Billing period 2024-03; charges from 2024-03-20 15:00 to 2024-03-21 14:00 (about one day) | Full months |
| Amounts | BilledCost total **3.108526 USD**, EffectiveCost total **0 USD**, as published. The two are reported side by side and never substituted for each other | Synthetic, fixed seed |
| Budget, history | None. Budget variance, month-over-month change, drivers and daily spikes are reported as **not available**, with the reason | Synthetic budget, history and five injected anomalies |
| How the report says so | `Data source: FinOps Foundation FOCUS 1.0 sample data, Google Cloud rows ...` and the covered dates | `[synthetic demo data]` in the subject, plus the data source line |

Nothing synthetic is ever mixed into a `focus-gcp` run: no budget, no history,
no filled-in months, no rewritten dates. A real budget can be supplied with
`FINOPS_BUDGET_PATH` (CSV with `department,month,budget_usd`).

## Example output, default mode (2024-03, from `outputs/report_2024-03.md`)

> **Data source:** FinOps Foundation FOCUS 1.0 sample data, Google Cloud rows (real billing data, anonymized by the FinOps Foundation; CC BY 4.0)
> **Coverage:** charges dated 2024-03-20 to 2024-03-21 (115 lines on 2 day(s)); billing period 2024-03-01 to 2024-03-31 (end exclusive) -- partial month
>
> **2024-03 cloud spend was $0.00 in effective cost ($3.11 billed); no budget comparison is available.**
>
> Effective cost (amortized, after credits): $0.00 · Billed cost (invoiced): $3.11 · List cost: $3.11
>
> **Not available for this data:** budget comparison (no budget rows for 2024-03), month-over-month comparison
> and service-level drivers (no billing data before 2024-03), daily spike detection (fewer than 7 earlier days),
> unallocated share (total effective cost is zero), full-month coverage (charges cover 2024-03-20 to 2024-03-21 only).
>
> | Department | Billed cost | Effective cost | Lines |
> |---|---|---|---|
> | Unallocated | $2.22 | $0.00 | 89 |
> | Procurement | $0.89 | $0.00 | 19 |
> | IT | $0.00 | $0.00 | 7 |

All blocking data-quality checks pass. Two warnings are logged with the run:
`report_month_complete` (the month is partial) and `focus_value_conformance`
(all 115 rows spell ChargeCategory `usage` instead of `Usage` and have
ServiceCategory `GCP`, which is not a FOCUS value). All 115 lines reach the
report: none is dropped as a duplicate, and billed cost reconciles to 3.108526.

## Example output, synthetic demo (2026-11, from `outputs/report_2026-11.md`)

> **2026-11 cloud spend was $291,525.68 in effective cost ($292,888.81 billed); departments ran $14,020.19 (5.5%) over budget, led by Data.**
>
> **Data 19.6% over budget.** Data spent $71,749.14 against a budget of $60,000.00, $11,749.14 (19.6%) over.
> The largest driver was AWS Amazon Simple Storage Service (Storage), which rose $6,024.40 versus last month
> (162.9%). Google Cloud BigQuery also rose $3,097.75.
>
> *Next step:* Confirm with the Data budget owner whether this increase is planned and will continue ...
>
> Numbers computed in SQL; commentary checked by code: 79/79 numbers matched SQL. Status: **verified**.

This example was written by the built-in deterministic `offline` writer (no
API key needed). Set `LLM_MODEL=gemini/gemini-2.5-flash` and `GEMINI_API_KEY`
to have Gemini write it; the same verification applies.

## Results on the synthetic dataset

| What | Result | Where it is checked |
|---|---|---|
| Injected anomalies detected (AI training spike, Data storage step-up, Engineering DB decommission, untagged GCP project, IT one-day runaway job) | **5 of 5** | `tests/test_known_anomalies.py` |
| False alerts in a month with no injected anomaly (2026-08) | **0** | same |
| Allocation reconciles to source, every month | **$0.00** difference, 0 lines lost | `sql/checks/05_allocation_reconciles.sql` |
| Numbers in the commentary that match SQL (offline writer) | **79 / 79** | `verify.py`, logged per run |
| Deliberately wrong commentary caught (`offline-faulty`) | changed number and invented number both rejected; data-only report + alert | runbook drill 3 |
| FOCUS 1.0 conformance of the synthetic export | `focus-validator` passes (5 validator rules overridden, each documented) | CI |
| Tests | 126 passing (including the real FOCUS extract when downloaded) | `pytest` |

The match rate with a real model is not measured yet: it needs a run with an
API key (`runs/run_<id>.json` records it as `numbers_matched / numbers_checked`).

## Run it (no cloud account needed)

```bash
# 1. Install (Python 3.11+)
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,llm,bigquery]"

# 2. Real data (default): download the official FOCUS 1.0 table (~496 MB, SHA-256 checked),
#    stream out the 115 Google Cloud rows to data/raw/focus_gcp/focus_gcp_billing.csv
python scripts/download_sample.py

# 3. Report on it (local DuckDB warehouse, offline writer; month defaults to the data's 2024-03)
python -m finops_reporter.pipeline --no-notify
#    -> outputs/report_2024-03.md (.html for email, .json with facts + verification)
```

Synthetic demo (full variance analysis with budgets, history and anomalies):

```bash
python scripts/download_sample.py --dataset sample-10000
python scripts/synthesize_history.py
python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --no-notify
#    -> outputs/report_2026-11.md
```

Tests: `pytest -q` (the known-anomaly tests need the demo data, the real-extract
test needs step 2; each is skipped otherwise).

Use BigQuery and a real model instead:

```bash
cp .env.example .env    # set FINOPS_BACKEND=bigquery, GCP_PROJECT, LLM_MODEL, GEMINI_API_KEY
gcloud auth application-default login
python -m finops_reporter.pipeline
```

Failure drills on the demo data (see the runbook): `--model offline-flaky`
(retry succeeds), `--model offline-faulty` (fallback), `LLM_MAX_TOKENS_PER_RUN=1000`
(cost cap), `python scripts/simulate_failure.py drop-raw|bad-dates` then
`--skip-load`. With `--skip-load` the data source already in the warehouse is
used; naming a different one with `--data-source` is an error.

## What is real and what is synthetic

* `focus-gcp`: every billing line, date and amount is the FinOps Foundation's
  published sample, unchanged (anonymized by the FinOps Foundation; CC BY 4.0).
  The only derived values are the staging conveniences documented in
  [docs/data_dictionary.md](docs/data_dictionary.md), such as matching
  ChargeCategory case-insensitively. The raw table keeps the original value.
* `synthetic-demo`: the schema, providers, accounts, services, regions and tags
  come from the FOCUS 1.0 sample. All cost amounts, the 12-month history, the
  Google Cloud native export lines, the budget and the five anomalies are
  generated by `scripts/synthesize_history.py`. Budgets are the trailing
  6-month mean of anomaly-free cost plus 5 to 10%.

## Repository layout

```
config/       allocation_rules.yaml (Cloudability-style business mapping), thresholds.yaml,
              focus_validator_overrides.yaml
data/         budget.csv (synthetic demo, committed); raw/ (downloads and the GCP extract) and
              synthetic/*.parquet (generated): both ignored by Git
scripts/      download_sample, synthesize_history, refresh_data, export_focus_csv,
              run_focus_validator, simulate_failure, setup_gcp_wif.sh, profile_sample
sql/          raw/ (log tables), staging/, marts/, checks/   -- one set of SQL for BigQuery and DuckDB
src/finops_reporter/
              load, models, allocate, quality, variance, summarize, llm_usage, verify,
              report, notify, pipeline, warehouse, config
prompts/      variance_summary.md (versioned prompt)
tests/        allocation, variance, verification, prompt format, LLM caps, data quality,
              BigQuery SQL parsing, known anomalies end to end
docs/         architecture, runbook, data dictionary, Looker Studio build sheet
.github/workflows/  ci.yml (tests + pipeline + focus-validator), variancelens.yml
                    (daily status, weekly and month-end reports), monthly_report.yml
                    (old pipeline, manual runs only)
```

## Scheduling and alerts

`variancelens.yml` rebuilds every table from `data/sample/` on each run and
then runs `status` daily, a month-to-date report, showback and notification
every Monday, and the previous month's on the 3rd (runbook section 16). The
warehouse is the repository variable `VARIANCELENS_BACKEND`: `bigquery`,
signed in with Workload Identity Federation (`scripts/setup_gcp_wif.sh`; no
key file anywhere), or a throwaway DuckDB file while it is unset. A blocking
data-quality failure stops the report; a failed verification or a cost cap
sends the data-only report; both alert Slack. The old `monthly_report.yml`
(`finops_reporter`) now runs only by hand.

## Third-party code and data

See [THIRD_PARTY.md](THIRD_PARTY.md). FOCUS sample data is CC BY 4.0 (FinOps
Foundation). The data is downloaded by `scripts/download_sample.py` and never
committed to this repository.
