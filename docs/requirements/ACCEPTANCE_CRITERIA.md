# Acceptance criteria

Step G of the development workflow, with the
[implementation plan](IMPLEMENTATION_PLAN.md). Each criterion has an ID
`AC-<REQ or NFR ID>-<n>`; the test that proves it cites that ID in its name
or docstring, and the [matrix](REQUIREMENTS_MATRIX.md) links to it.

Revised 2026-12-12. P0 criteria are final; P1 and P2 are stubs to be written
before their milestone starts. The first draft is kept below under
"Superseded".

Format: **Given** a state, **when** an action, **then** an observable result.
Unless marked *(integration)*, a criterion is proved by a unit test that needs
no BigQuery credentials, network or API key (decision 4).

## P0: Milestone 1

### REQ-001 Cloud Billing Ingestion

* **AC-REQ-001-1** Given the billing files in `data/sample/`, when ingestion
  runs, then the raw table has exactly as many rows as the files and the sum
  of BilledCost and EffectiveCost equals the files' sums (values unchanged).
* **AC-REQ-001-2** Given a missing or empty sample file, when ingestion runs,
  then it raises an error that names the file and the command that creates
  it, and loads nothing.
* **AC-REQ-001-3** When ingestion runs twice, then the raw tables are
  identical after each run (replace, not append).
* **AC-REQ-001-4** Then a load manifest records data source, file, row count
  and load time for each raw table.

### REQ-002 FOCUS Data Standardization

* **AC-REQ-002-1** Given FOCUS files and a GCP native export, when staging
  runs, then one table holds both with the documented FOCUS 1.2-shaped
  columns and types; per source, staged BilledCost equals raw BilledCost (for
  the GCP export: `cost` plus credits) and staged EffectiveCost equals raw
  EffectiveCost, within 0.01.
* **AC-REQ-002-2** Given ChargeCategory values in any letter case (e.g.
  `usage`), then staging maps them to the five FOCUS values and the raw value
  is kept unchanged in the raw table; values outside the five are reported by
  a warn check.
* **AC-REQ-002-3** Given a FOCUS 1.3+ file without ProviderName, then the
  provider is taken from ServiceProviderName and staging does not fail.
* **AC-REQ-002-4** Given the `data/sample/` record types (FOCUS_ANALYSIS.md
  §6), then the cost-semantics checks pass: EffectiveCost = BilledCost for
  Credit and Tax rows, EffectiveCost = 0 for commitment Purchase rows,
  ContractedCost = ListCost where no negotiated rate applies, and the sum of
  EffectiveCost equals the sum of BilledCost over each commitment's covering
  and covered rows; a sample row that breaks one rule makes the named check
  fail.
* **AC-REQ-002-5** (written 2026-12-17, G-01, ADR 0001) Given a FOCUS file
  without metadata, when it is loaded, then `raw_load_manifest` records the
  lowest and highest FOCUS version its column names allow (lowest: the
  newest version that introduced a column present; highest: 1.3 with
  ProviderName or PublisherName, 1.2 without either 1.3 Mandatory column,
  else 1.5) and `focus_version` only when the two are equal; columns from
  versions that exclude each other stop the load.
* **AC-REQ-002-6** (written 2026-12-17, G-01, ADR 0001) Given
  `focus_metadata.json` with one `FocusVersion` in its `Schema` objects, then
  that version is recorded with source `metadata`; a version outside the
  column range, an unknown version, several versions or unreadable metadata
  stop the load and no table is written. The committed sample records 1.2.

### REQ-003 BigQuery Integration

* **AC-REQ-003-1** Every SQL file under `sql/` renders and parses as BigQuery
  SQL, and none contains INSERT, UPDATE, DELETE or MERGE (static test).
* **AC-REQ-003-2** With a fake BigQuery client, loading a table calls a load
  job (`load_table_from_dataframe` or `load_table_from_file`) with
  `WRITE_TRUNCATE`, and never a streaming insert (`insert_rows*`).
* **AC-REQ-003-3** Project ID and dataset come from settings
  (`GCP_PROJECT_ID`, `BQ_DATASET`); no dataset name is hard-coded in SQL or
  Python.
* **AC-REQ-003-4** *(integration, manual)* In a BigQuery sandbox project,
  `make rebuild` run twice produces identical table lists, row counts and
  cost totals.

### REQ-004 SQL Data Transformation

* **AC-REQ-004-1** Every staging and mart file is a `CREATE OR REPLACE TABLE
  ... AS SELECT` or `CREATE OR REPLACE VIEW`, is listed in the model registry
  in dependency order, and the registry covers every file.
* **AC-REQ-004-2** Given the hand-checkable fixture, when the models run on
  the local test engine, then department-month totals equal the values
  worked out by hand in the test.
* **AC-REQ-004-3** When the models run twice, then every table has the same
  row count and totals.

### REQ-005 Data Quality Validation

* **AC-REQ-005-1** Every check returns exactly one row with `check_name`,
  `severity` (`error` or `warn`), `passed`, `observed`, `expected`, `detail`.
* **AC-REQ-005-2** Given a NULL in a key field (e.g. ServiceName), then the
  not-null check fails with severity `error` and the pipeline exits with
  code 2 without producing a report.
* **AC-REQ-005-3** Given a charge dated outside its billing period, then the
  date check fails and `observed` states the number of rows.
* **AC-REQ-005-4** Given the same sample file loaded twice into one run
  (duplicate ingestion), then the duplicate rows are detected by line
  identity and reported; given two different rows with equal amounts and no
  ResourceId, then both are kept.

### REQ-006 Cost Reconciliation

* **AC-REQ-006-1** For every billing month, and separately for BilledCost
  and EffectiveCost (never summed together, one currency), the raw total, the
  staged total, the sum of allocated cost and the sum of department totals
  (after shared redistribution) agree within 0.01, and the line count is
  unchanged.
* **AC-REQ-006-2** Given one line deliberately dropped from allocation, then
  the reconciliation check fails with severity `error` and `observed` shows
  the difference.
* **AC-REQ-006-3** The report's grand total equals the staged total within
  0.01.

### REQ-007 Cost Allocation

* **AC-REQ-007-1** Given ordered rules where two match a line, then the
  first wins; each line has exactly one department, the rule name and the
  rules version.
* **AC-REQ-007-2** Given a line no rule matches, then it is assigned to
  `Unallocated`, receives no shared cost, and its share of total is
  reported.
* **AC-REQ-007-3** Given a shared pool of $90 and direct costs of $100,
  $200 and $300, then the departments receive $15, $30 and $45 (by hand).
* **AC-REQ-007-4** Given a rule with an unknown department or field, then
  loading the rules raises `RuleError` naming the rule.

Sharing modes and several pools (G-09, written 2026-12-14). The committed
rules file keeps its single proportional pool, so the sample's figures do
not change.

* **AC-REQ-007-5** Given two pools in `shared_costs.pools`, `Platform`
  ($90, `proportional_to_direct`) and `Office` ($30, `even`), and direct
  costs of $100, $200 and $300:
  * the departments receive $15 + $10, $30 + $10 and $45 + $10, so $25,
    $40 and $55 (by hand);
  * no pool keeps a row;
  * each department's breakdown rows name the pool and its method.

  The shorthand `pool` / `method` still gives one proportional pool.
* **AC-REQ-007-6** Only a department with positive direct cost in the
  month and metric receives shared cost. Given direct costs of $100, $200
  and -$50 (net credits), then:
  * a $90 proportional pool gives $30 and $60;
  * a $30 even pool gives $15 and $15;
  * the department with -$50 receives nothing.

  A pool with no receiving department stays as its own row.
* **AC-REQ-007-7** The check `shared_pools_distributed` (error) fails when
  a pool's cost, per month, currency and metric, differs by 0.01 or more
  from what was spread plus what stayed unspread. The `observed` value
  names the pool.
* **AC-REQ-007-8** `RuleError` is raised for:
  * an unknown method;
  * a pool named twice;
  * a pool named like a department or the unallocated label;
  * `pool` used together with `pools`;
  * an empty `pools` list.

  Rules may assign lines to any declared pool.

### REQ-009 Variance Analysis

* **AC-REQ-009-1** Given actual $1,150 and budget $1,000, then variance is
  $150.00 and 15.0%, matching the hand calculation, and the facts and report
  name the cost metric used (effective or billed cost).
* **AC-REQ-009-2** Given this month $1,200 and last month $1,000, then the
  month-over-month change is $200.00 and 20.0%. Given a department with cost
  in 2026-09 and 2026-11 but none in 2026-10, then the 2026-11 prior-month
  cost is $0.00 (2026-10), not the 2026-09 amount. Given no earlier month in
  the data, the comparison is reported as unavailable with the reason.
* **AC-REQ-009-3** A department is flagged only when both the percentage and
  the dollar threshold are met (e.g. 10% and $500): 12% / $300 is not
  flagged, 12% / $600 is.
* **AC-REQ-009-4** Given a period length (e.g. quarter) and two periods,
  then period-over-period absolute and percentage change and the top cost
  drivers (largest absolute change by service) equal the hand-calculated
  values.

### REQ-012 LLM-assisted Variance Summary

* **AC-REQ-012-1** The facts JSON sent to the model contains only aggregates
  and names: no account IDs, resource IDs, raw billing lines or tags.
* **AC-REQ-012-2** Given commentary with a number that is not within 0.5% of
  a number in the facts, then verification fails, the model is retried once
  with feedback, and if it fails again the data-only report is produced and
  an alert is sent.
* **AC-REQ-012-3** The summary has separate fields for observed drivers
  (each must name a driver present in the facts) and hypotheses (each
  labelled as needing confirmation by the budget owner); a driver that is not
  in the facts fails verification, and hypotheses are rendered under a
  distinct heading in the report.
* **AC-REQ-012-4** With the offline model, every case in `evals/` passes
  (numbers matched, flagged findings covered, causes only from SQL drivers).

## NFR: apply to every REQ

### NFR-001 Testing

* **AC-NFR-001-1** `make test` passes with no BigQuery credentials, no
  network and no API keys.
* **AC-NFR-001-2** Every AC of a Done REQ is cited by at least one test.
* **AC-NFR-001-3** `make lint` (ruff) passes on `src/variancelens`,
  `tests/unit` and `tests/integration` (the last added 2026-12-16).
* **AC-NFR-001-4** (ENG-03, written 2026-12-16) The `Dockerfile` and
  `docker-compose.yml` run the demo with no `.env` and no credentials.
  * `docker compose run --rm variancelens` rebuilds every table from
    `data/sample/` into a throwaway DuckDB file, then writes the 2026-11
    report (offline model, verified commentary) and showback to the
    mounted `outputs/`, and exits 0. Its commands are the `make demo`
    commands.
  * The image is `python:3.11-slim-bookworm` with a pinned uv, installs
    from `uv.lock` without the dev group, copies named folders only, and
    runs as a non-root user.
  * The image is built and run only in CI (`container` job of `ci.yml`);
    local work and `make test` never need Docker.
* **AC-NFR-001-5** *(integration, manual; written 2026-12-16)* `make
  integration` checks the BigQuery sandbox against DuckDB on the committed
  sample.
  * Both engines load the same data with the same load time and LLM usage
    log.
  * Every raw table, model and `rpt_*` view has the same columns, rows and
    values. Money may differ by at most 0.000001; every other value must be
    equal.
  * The checks give the same results, and none blocks.
  * The variance facts (both metrics, period over period), showback,
    forecast (every sample month), AI spend and source status are identical.
  * The offline 2026-11 report built on BigQuery is verified and identical to
    DuckDB's.
  * Without `VARIANCELENS_INTEGRATION=1`, these tests are skipped and need
    no credentials; `make test` and CI never run them. The comparison itself
    is tested offline.
* **AC-NFR-001-6** *(written 2026-12-17)* Every action used by a workflow
  (`ci.yml`, `variancelens.yml`, `monthly_report.yml`) is a reviewed
  version that runs on Node 24, listed in one place (`ACTIONS` in
  `tests/unit/test_workflows.py`); the test fails for an action or version
  not listed there. An action without major tags is pinned to a commit.

### NFR-002 Access Control & Security

* **AC-NFR-002-1** `git ls-files` lists no `.env`, `.agent/` file or
  service-account key.
* **AC-NFR-002-2** The service account has only BigQuery Job User on the
  project and Data Editor on the VarianceLens datasets (documented in the
  architecture overview).
* **AC-NFR-002-3** Secrets reach CI only through GitHub Secrets; `.env.example`
  holds names with empty secret values.

Redaction of secrets from logs and alerts (G-18, written 2026-12-15):

* **AC-NFR-002-4** `redact` replaces each of the following with `[redacted]`:
  * Slack webhook URLs;
  * the values of the secret settings (webhook URLs, SMTP password);
  * the value, 8 characters or more, of every variable in the environment
    or `.env` whose name ends in `_KEY`, `_TOKEN`, `_SECRET`, `PASSWORD` or
    `_WEBHOOK_URL`;
  * credentials in a URL (`user:password@`);
  * `Bearer` tokens;
  * the value in `api_key=`, `token:`, `password=` or `secret=`;
  * key formats `sk-…`, `AIza…`, `xox?-…` and `gh?_…`.

  Ordinary lines are unchanged: amounts, "1914+820 tokens", model names,
  months and check results.
* **AC-NFR-002-5** Every log record a `variancelens` command emits is
  redacted before any handler sees it: the console, the step record and a
  test capture. This covers records from other libraries (LiteLLM, httpx)
  and exception tracebacks. An uncaught exception's traceback is printed
  redacted.
* **AC-NFR-002-6** Alerts contain no environment secret. Given
  `GEMINI_API_KEY` in the environment and an error that quotes it, these
  hold none of it: the alert log line, the Slack alert text, the GitHub
  Actions annotation and the step record.
* **AC-NFR-002-7** (ENG-03) The image holds no secret or local state.
  * `.dockerignore` leaves out `.env` (except `.env.example`), `.agent/`,
    `.ai/`, `.git/`, `outputs/`, `runs/`, `data/raw/` and `*.duckdb`.
  * `scripts/check_container_image.py`, run in CI on the exported image,
    fails on an environment file, a key or credentials file, agent notes,
    git metadata, a DuckDB file or a generated output under `/app`; on a
    project file containing a webhook URL, an API key or a private key;
    and on a secret-named variable in the image environment (except
    `GPG_KEY`, set by the official python image to the public fingerprint
    of the Python release key). A finding names the file and never prints
    any part of the secret.

### NFR-003 Responsible AI

* **AC-NFR-003-1** No report figure is produced by the LLM: every number in
  sent commentary matches a SQL or Python figure (AC-REQ-012-2).
* **AC-NFR-003-2** Each LLM call logs model, prompt version, input hash,
  tokens and USD cost.
* **AC-NFR-003-3** Causes in the commentary come only from SQL drivers; an
  unexplained variance says it needs the budget owner's confirmation.
* **AC-NFR-003-4** Given a run whose token or USD cap would be exceeded,
  then no call is made, the refusal is logged, and the data-only report is
  produced.

### NFR-004 Documentation & Runbooks

* **AC-NFR-004-1** Each REQ marked Done has its behaviour in the docs and,
  if it adds a failure mode, a runbook entry with symptom, cause, fix.
* **AC-NFR-004-2** The README quick start runs as written on a fresh clone.

## P1: Milestone 2 (stubs)

### REQ-008 Recurring Showback Reporting

Written 2026-12-13, before Milestone 2 work started. Scheduling the report
is REQ-014; here "recurring" means one command that can be rerun for any
month with the same result.

* **AC-REQ-008-1** Given a month with a shared pool of $90 and direct costs
  of $100, $200 and $300, then the showback lists each department's direct,
  shared and total cost ($115, $230, $345) and share of the month, for
  BilledCost and EffectiveCost as separate tables, each naming its metric;
  where the two metrics differ, each is spread on its own direct costs (by
  hand).
* **AC-REQ-008-2** Given a shared pool made of two services ($60 and $30),
  then each receiving department sees the amount it received from each
  service ($10 and $5, $20 and $10, $30 and $15), and these sum to its
  shared cost within 0.01; a breakdown row that no longer sums fails the
  `shared_breakdown_reconciles` check (`error`).
* **AC-REQ-008-3** Unallocated cost is its own row with its share of the
  month and no shared cost; a pool nobody can receive stays as its own row;
  the showback grand total equals the staged total within 0.01 for each
  metric, otherwise no file is written and the command exits 2.
* **AC-REQ-008-4** `python -m variancelens showback --month YYYY-MM` writes
  `showback_<month>.md` and `.json`; running it twice gives byte-identical
  files; the files name the month, currency, metric and rules version, label
  synthetic data, and contain no account, resource or line IDs or tags.

### REQ-010 Cost Anomaly Detection

Written 2026-12-14, before the work started. Daily spikes per department;
the rules and thresholds live in `config/variance_thresholds.yaml`.

* **AC-REQ-010-1** (first-draft VAR-05) Given a department with cost on day
  1, nothing for 40 days, then a spike, then the spike's baseline covers only
  the 28 calendar days before it, every one of them 0.00 (not day 1): days
  without usage are rows of 0.00, not missing rows.
* **AC-REQ-010-2** A department-day is flagged only when it has at least 7
  baseline days, is $40 or more above the baseline mean, and has a z-score of
  4 or more (a flat baseline counts as infinite). By hand: after 28 days of
  9 and 11, a day of 60 is flagged (excess 50.00, z-score 49.10) and a day of
  45 is not (excess 35); after 28 days of 0 and 100, a day of 150 is not
  (z-score 1.96); a day of 100 after 5 days of 10 is not; a month where no
  day has 7 baseline days reports the analysis as unavailable, with the reason.
* **AC-REQ-010-3** Only daily usage counts: a purchase, a usage line covering
  the whole month and a correction for an earlier period, each placed on a
  day, add nothing to that day's cost and raise no spike. BilledCost and
  EffectiveCost are evaluated separately, each named.
* **AC-REQ-010-4** On the sample, the injected SRE spike on 2026-11-18 is the
  only daily spike in 2026-08..2026-11 (day $57.00, baseline mean $9.96,
  excess $47.04, z-score 48.92); it is a finding of kind `daily_spike` with
  its date, rendered in the report, and the offline commentary for it passes
  verification and the eval cases.

### REQ-011 Cloud and AI/LLM Spend Analysis

Written 2026-12-14, before the work started. Two sources, never added
together: AI services in the bill (ServiceCategory `AI and Machine
Learning`) and VarianceLens's own LLM calls (the usage log).

* **AC-REQ-011-1** Given AI lines of $4.00 (Gemini API) and $25.00 (Vertex
  AI) in a month whose total is $105.00, and $2.00 of AI the month before,
  then AI spend is $29.00, 27.6% of the month, $27.00 more than the prior
  month, with per-service and per-department totals (by hand), for the named
  cost metric; a month with billing but no AI line reports the analysis as
  unavailable, with the reason.
* **AC-REQ-011-2** Tokens are reported only when reliable: a service whose
  every line is measured in tokens (2,000,000 tokens for $4.00) shows the
  token count and $2.00 per million tokens; a service with one line in hours
  and one in a scaled unit (`1K Tokens`) shows no token figure and says why.
* **AC-REQ-011-3** Given a usage log with calls in two months, the month's
  own LLM spend per model and prompt version (calls, ok / error / refused,
  tokens, USD to six decimals) equals the hand totals; refused calls count
  with zero tokens; no log file, or no call in the month, is reported
  unavailable; a malformed log line loads nothing and names the line.
* **AC-REQ-011-4** `python -m variancelens ai-spend --month YYYY-MM` runs the
  checks, loads the log with a load job (no DML) and prints the JSON; the
  output names the cost metric, labels synthetic data and the estimated
  nature of own LLM cost, and contains no account, resource, line, run or
  call IDs or tags.

### REQ-013 Stakeholder Notifications (written 2026-12-14)

Scope:
* In scope:
  * the monthly report's notification to Slack and email, with an owner per
    finding (RPT-02);
  * a dry run when nothing is configured;
  * no repeat sends across runs (G-16);
  * delivery of the `report` command's alerts;
  * the optional approval gate with expiry (RPT-03, G-19, added
    2026-12-15: AC-REQ-013-6..7).
* Out of scope:
  * retries on transient errors (G-15, REQ-016);
  * tickets and direct messages (RPT-05);
  * showback and AI-spend notifications.

* **AC-REQ-013-1** `config/owners.yaml` (versioned) maps every department in
  `config/allocation_rules.yaml`, plus the unallocated label and the shared
  pool, to an owner with a name, a Slack handle and an email address.
  Values are synthetic (`example.com`).
  * A missing department, an unknown department or a malformed address raises
    `OwnerError`, which names the entry.
  * Every finding in a notification names the owner of its department.
* **AC-REQ-013-2** `python -m variancelens notify --month YYYY-MM` reads
  `outputs/variancelens/report_<month>.json`. It refuses a file whose
  `schema` is not `report` or whose major version is not 1. The message
  names:
  * the month, cost metric and currency;
  * the total and the budget variance;
  * each finding with its owner;
  * the report status;
  * the report file name, never a local path.

  Every figure in the message equals a figure in the report's facts (checked
  with the verifier's figure extraction). The AI headline appears only when
  the report is `verified`. A `fallback` report is sent as data only and
  says so. The message contains no account, resource or line ID and no tag.
* **AC-REQ-013-3** With no Slack webhook and no SMTP host configured,
  nothing leaves the machine. The command writes what it would send to
  `outputs/variancelens/outbox_<month>.json` (byte-identical on rerun) and
  exits 0.
  * With a webhook, it posts `{"text": ...}` once.
  * With SMTP, it sends one email over STARTTLS, logging in only when both
    user and password are set.
  * If one channel fails, the other is still tried, the command exits 1 and
    only the delivered channel is recorded.
  * No error message, log line or output file contains the webhook URL or
    the SMTP password, and the settings' repr hides them.
* **AC-REQ-013-4** Each delivered message is appended to
  `runs/variancelens/notifications.jsonl`, keyed by month, kind, channel,
  report status and the SHA-256 of the facts.
  * Running `notify` again for the same report sends nothing and reports the
    skip (exit 0); `--force-send` sends again.
  * A report whose status or facts changed is sent.
  * A dry run records nothing, so a later configured run still sends.
* **AC-REQ-013-5** The alerts of a `report` run (fallback, token or cost cap,
  blocked checks, error) go to the alert webhook (`ALERT_SLACK_WEBHOOK_URL`,
  else `SLACK_WEBHOOK_URL`).
  * In GitHub Actions they are also printed as `::error::` annotations, on
    stderr, so the command's JSON on stdout stays parseable.
  * A failed alert delivery is logged without secrets and never changes the
    run's exit code.
  * With nothing configured, the alert is only logged.
* **AC-REQ-013-6** (G-19) `notify --prepared-at TIME --max-age-hours H`
  refuses a report prepared more than `H` hours earlier.
  * `TIME` is UTC (`2026-12-03T15:20:00Z`); a time without a time zone, a
    time more than 5 minutes in the future, `H` <= 0, or one option without
    the other is refused.
  * A refused report sends nothing to any channel, writes no outbox and no
    sent record; the command exits 1 and sends the alert "<month> report
    not sent: approval window passed".
  * Within the window, delivery is unchanged; without the options, `notify`
    behaves as before.
  * A report file whose status is neither `verified` nor `fallback` is
    never sent.
* **AC-REQ-013-7** (G-19) In `.github/workflows/variancelens.yml`,
  `notify` runs only in a `deliver` job that:
  * needs the `prepare` job (rebuild, report, showback, status) and runs in
    the GitHub environment `variancelens-delivery`, so required reviewers
    on that environment hold it until approved (none = runs at once);
  * runs only when the report and showback were made, and never in a
    cancelled run;
  * passes the time `prepare` finished the report and the window
    (repository variable `VARIANCELENS_APPROVAL_MAX_AGE_HOURS`, default
    72) to `notify`;
  * takes the report files from `prepare`'s artifact, without the
    warehouse or an LLM key, and saves the delivery log for the next run.

### REQ-014 Workflow Automation and Scheduling (written 2026-12-14)

Scope: a GitHub Actions workflow for the `variancelens` package.

Owner decisions (2026-12-14):
* The old `monthly_report.yml` keeps manual runs only. It failed daily at
  sign-in, and two schedules would send two reports for one month.
* The backend comes from the repository variable `VARIANCELENS_BACKEND`.
  Until it is set to `bigquery`, runs use a throwaway DuckDB file.

Out of scope:
* the first BigQuery sandbox run (the owner, at the gate);
* delivery to real channels;
* Docker.

* **AC-REQ-014-1** `.github/workflows/variancelens.yml` runs on schedule.
  Each cron maps to exactly one mode:
  * daily 13:00 UTC: `status`;
  * Mondays 14:00 UTC: `weekly` (month to date);
  * the 3rd at 15:00 UTC: `close` (the previous month).

  Manual dispatch takes `mode` (`status`, `weekly`, `close`), an optional
  `month` and an optional `model`. One run at a time: queued, never
  cancelled. Timeout 30 minutes.
* **AC-REQ-014-2** Each run does these steps in order:
  1. Install the locked dependencies (no dev group).
  2. Sign in with Workload Identity Federation, only when the backend is
     `bigquery`. Restore the delivery log and step log of the previous run
     from the Actions cache, so a report already sent is not sent again and
     `status` sees earlier runs. They are saved again at the end of every
     run.
  3. Rebuild every table from `data/sample/`.
  4. Choose the month: the input, else `month --pick previous` for `close`
     and `month --pick latest` otherwise. It is validated as `YYYY-MM`.
  5. For `weekly` and `close`: run `report`, `showback` and `notify`.
  6. Run `status`, also after a failed step. Its JSON goes to
     `outputs/variancelens/status_<month>.json` and its problems, warnings
     and next action to the job summary.
  7. Upload `outputs/variancelens/` and `runs/variancelens/` (with the step
     log) for 90 days.
  8. On failure, alert the alert webhook (else the report webhook), if one
     is set.

  Every `variancelens` command in the workflow parses with the package's
  command line, and a failing command fails its step (`pipefail`).
* **AC-REQ-014-3** Safe configuration:
  * permissions are `contents: read` and `id-token: write` only;
  * secrets and dispatch inputs reach scripts only through `env`, never
    written into a script;
  * no key file and no `credentials_json`;
  * the backend defaults to `duckdb` and the model to `offline`, so a run
    needs no secret;
  * the old workflow has no schedule left.
* **AC-REQ-014-4** `python -m variancelens month --pick previous|latest`
  prints only the month and is not recorded in the step log.
  * `previous`: the calendar month before today, in UTC. 2026-12-03 gives
    2026-11, and 2027-01-15 gives 2026-12.
  * `latest`: the latest billing month in `stg_billing`; on the sample,
    2026-11.
  * Without tables it exits 1, naming `make rebuild`.
* **AC-REQ-014-5** The `weekly` and `close` command sequences, taken from
  the workflow file, run locally on DuckDB with the offline model: every
  command exits 0 and `status` is healthy.

  A scheduled or dispatched run on GitHub is recorded as evidence after the
  merge, since schedules run only from the default branch.
### REQ-015 Workflow Monitoring (written 2026-12-14)

Scope: the `variancelens` commands. Covers a run record per step (OPS-03,
gap G-14) and each source's status and coverage window (G-13).

Out of scope:
* **`--resume-from <step>`.** The commands are already separate steps that
  each read the warehouse, so "resume" means rerunning the step that
  failed. `status` names that step and its command.
* **Scheduling the daily status run:** REQ-014.
* **A warehouse table for the step log:** it is a JSONL file, like the other
  logs (C-07).
* **The old `finops_reporter` pipeline.**

* **AC-REQ-015-1** Every run of `rebuild`, `variance`, `report`, `showback`,
  `ai-spend`, `notify` and `evals` appends exactly one record to the step log
  (`runs/variancelens/steps.jsonl`, or `VARIANCELENS_STEP_LOG`), schema
  `step_record` 1.0. Fields:
  * step, month (`null` for `rebuild` and `evals`);
  * start and end time in UTC, and the duration;
  * outcome: `ok` for exit 0, `blocked` for 2, `error` for 1, plus the exit
    code;
  * the first error logged: the command's own line when it has one, secrets
    redacted, at most 500 characters, `null` on success;
  * the backend.

  A run is recorded even when the settings are invalid (backend `null`) or
  an unexpected exception escapes (recorded as `error`, then raised). A
  step log that cannot be written never changes the exit code. `status` is
  not recorded. No other output changes.
* **AC-REQ-015-2** `status --month` lists every table in the load manifest
  with its file, rows loaded, load time and, for the month, lines, first and
  last charge date and a status, computed in SQL:
  * `ok`: billing charges cover the whole billing period, by the rule of
    the report's full-month check;
  * `partial`: they do not;
  * `missing_data`: no line for the month.

  The budget counts its rows for the month. On the sample for 2026-11 all
  three sources are `ok`. Charges removed after 2026-11-19 make the FOCUS
  source `partial`, ending 2026-11-19, which is a warning. A month with no
  billing line in any source is a problem (exit 2).
* **AC-REQ-015-3** `status` reads the step log and shows each step's last
  outcome for the month (the last run for `rebuild` and `evals`; `not_run`
  if none). It also reruns the checks. It prints `healthy`, `problems`,
  `warnings` and `next_action`, and exits:
  * **0** when nothing is wrong. A monthly step not run yet (`rebuild`,
    `report`, `showback`, `notify`) only sets `next_action` to run it.
  * **1** when tables are missing (next action `make rebuild`, runbook
    section 1), or when a step's last run failed or was blocked. Next
    action: its command, runbook section 14. A later successful run of that
    step clears it.
  * **2** when a blocking check fails (next action: runbook section 2) or no
    billing line exists for the month.

  An unreadable line of the step log is counted as a warning, not a crash.
  `status` changes nothing: the step log and tables are the same before and
  after. Its output validates against `workflow_status` 1.0 and holds no
  local path.
* **AC-REQ-015-4** `docs/runbook.md` explains how to read `status` and the
  step log, with one row per problem; `docs/data_dictionary.md` documents
  both schemas.

### REQ-016 Error Handling and Recovery (written 2026-12-14)

Scope: the `variancelens` commands. Already covered elsewhere:
* exit codes and alerts (OPS-02, REQ-012 and REQ-013);
* duplicate ingestion (REQ-005, check `duplicate_line_ids`);
* duplicate notifications (REQ-013).

Out of scope: resuming from a step (OPS-03, REQ-015) and the old
`finops_reporter` pipeline.

* **AC-REQ-016-1** The delivery retry policy is declared in
  `config/delivery.yaml` (versioned): `max_attempts` 3,
  `base_delay_seconds` 1, `max_delay_seconds` 30.
  * **Transient errors are retried.** For Slack: a timeout, a connection
    error, HTTP 429 or 5xx. For email: a refused or dropped connection, a
    timeout, or a 4xx SMTP reply.
  * **Delay:** exponential backoff (1 s, then 2 s). A `Retry-After` header is
    honoured up to the cap.
  * **Permanent errors are never retried:** any other HTTP 4xx, invalid
    request settings, SMTP authentication failure or a 5xx SMTP reply.
  * A policy with a missing key or an invalid value (`max_attempts` < 1, a
    negative delay, a cap below the base) raises `ValueError` naming the key.
* **AC-REQ-016-2** `notify` and the alerts of `report` use the policy and
  report the attempts made per channel (`notify_summary` 1.1: `attempts`,
  0 when skipped). Cases:
  * Slack 503 then 200: sent after 2 attempts, recorded once.
  * HTTP 400: failed after 1 attempt.
  * Three timeouts: failed after 3 attempts, with waits of 1 s and 2 s,
    exit 1.
  * Recovery: once Slack is back, rerunning `notify` sends only the channel
    that failed; email, already delivered, is skipped. Each channel ends with
    exactly one record.
  * A failed alert after its retries still never changes the exit code.
* **AC-REQ-016-3** No half-written outputs. The report (`.md` and `.json`),
  showback (`.md` and `.json`), outbox and run record are written to a
  temporary file in the same folder and then moved into place. If writing
  fails, the previous files stay byte-identical and no temporary file
  remains. A rerun then writes the complete set.
* **AC-REQ-016-4** Every command fails cleanly. On a warehouse without
  tables, `variance`, `report`, `showback` and `ai-spend` exit 1 and write
  no output file. Each logs one error line naming the month and `make
  rebuild`, with no traceback. `report` also sends an alert naming the
  month and runbook section 1. The exit codes 0 / 1 / 2 are unchanged.
  `docs/runbook.md` describes how to recover a failed monthly run step by
  step.
### REQ-018 Looker Studio Integration (written 2026-12-14)

Scope: reporting-ready BigQuery views for a Looker Studio dashboard, and the
build sheet that recreates it.

Out of scope:
* **Building the dashboard.** It is made in the Looker Studio web UI by the
  owner, on the sandbox, once BigQuery is set up.
* **AI commentary and own LLM usage in the warehouse.** They live in JSON
  files (C-07).

* **AC-REQ-018-1** `make rebuild` creates six read-only views (`CREATE OR
  REPLACE VIEW`, no DML) in the dataset, registered after the marts:
  `rpt_department_month`, `rpt_service_month`, `rpt_daily_cost`,
  `rpt_shared_breakdown`, `rpt_ai_spend`, `rpt_data_freshness`. Each
  renders and parses as BigQuery SQL. A second rebuild gives the same rows
  and totals.
* **AC-REQ-018-2** Every view keeps a fixed, documented column list:
  * a `DATE` column for Looker's date controls (`month_start`, or
    `charge_date` too);
  * money as exact decimals;
  * a `cost_metric` column wherever there is money, one row per metric;
  * no account, resource, line or commitment ids and no tags.
* **AC-REQ-018-3** The views repeat the marts' figures and add none. On the
  sample:
  * **Marketing, 2026-11, EffectiveCost:** actual 627.26, budget 410.00,
    variance 217.26, `over budget`; direct plus shared equals total for
    every row.
  * **`rpt_service_month`:** per month and metric, the sum equals the staged
    total of `mart_reconciliation`.
  * **`rpt_shared_breakdown`:** sums to `shared_allocated` within 0.01.
  * **`rpt_daily_cost.is_spike`:** flags exactly the days the report's
    `daily_spike` findings name, for every month and both metrics, because
    both use one rule (`spike_condition`). On the sample that is SRE on
    2026-11-18 only.
  * **`rpt_data_freshness`:** FOCUS 646 rows, 2026-08 to 2026-11; GCP 17;
    budget 20.
* **AC-REQ-018-4** `docs/looker_studio.md` is a build sheet for the
  `variancelens` dataset. It covers:
  * the data sources and their field types;
  * a single-select `cost_metric` control, defaulting to EffectiveCost, so
    the two metrics are never added together;
  * one page specification per view;
  * least-privilege sharing;
  * the sandbox's 60-day expiry, covered by the scheduled rebuild (REQ-014).

  Every `rpt_` view is in the sheet, and every `view.column` it names
  exists.

### REQ-020 API and JSON Integration (written 2026-12-14)

Scope: the JSON documents of the `variancelens` package get documented,
versioned contracts. An HTTP API is out of scope (files and stdout only).

* **AC-REQ-020-1** Every JSON document a `variancelens` command writes or
  prints names its contract in two leading fields, `schema` and
  `schema_version`. This covers the variance facts, the report file, the run
  record (file and `report` stdout), the showback file, `ai-spend`, the rebuild
  summary, the evals summary and each usage-log line. For each one a JSON
  Schema (Draft 2020-12) lives in `schemas/variancelens/<schema>.schema.json`,
  with shared definitions in `common.schema.json`. Each schema is itself
  valid and declares its version as the `const` of `schema_version`.
* **AC-REQ-020-2** The real outputs on the sample validate against their
  schema. These include the fallback report (status `fallback`, commentary
  null), a period comparison that is and one that is not available, the
  first month (no month-over-month), and AI spend with no AI lines and no
  usage log. Breaking the contract fails validation:
  * money as a JSON number or with three decimal places;
  * a missing required field;
  * an unknown field in SQL-produced facts (such as an account or resource ID);
  * a metric other than BilledCost or EffectiveCost;
  * a finding without its id in the facts sent to the model;
  * a verified report without commentary;
  * an unlabelled hypothesis;
  * a wrong version or a missing stamp.

  The commentary schema promises only what `explain/verify.py` enforces, so
  every verified commentary validates.
* **AC-REQ-020-3** Versions are kept honest:
  * The code stamps the version read from the schema file, never a literal.
  * A test records each schema file's version and SHA-256, so a schema change
    without a version change fails.
  * Policy: a new optional field is a minor bump; a removed, renamed or
    retyped field is a major bump.
  * Usage-log lines written before REQ-020 (no stamp) still validate as 1.0.
    A line with only one of the two stamp fields does not validate.
* **AC-REQ-020-4** Stamping does not change what the model sees. The facts
  and messages sent to the model carry no schema fields, and the eval cases
  are unchanged. The report's facts equal the printed variance facts plus
  the data source and finding ids. A showback rerun is still byte-identical.

## P2: Milestone 3

### REQ-017 Cost Forecasting

A month-end forecast of a month still in progress, computed in SQL
(`mart_forecast`) as a baseline: no model and no LLM. Tests:
`tests/unit/test_forecast.py`.

* **AC-REQ-017-1** Run-rate forecast against the budget.
  * Forecast = cost to date + projected direct cost + projected shared cost.
  * Projected direct cost = mean daily usage over the last `run_rate_days`
    days (7 in `config/variance_thresholds.yaml`) × the days left in the
    billing period. Fewer days are used when fewer have passed.
  * Given 10 of 30 days at $100/day plus a $50 purchase, a $105 pool share to
    date, a $210 projected pool share and a $3,000 budget: the forecast is
    $3,365, +$365 (12.2%).
  * The department is flagged as forecast over budget only when both
    `budget_variance.over_budget` thresholds hold (10% and $100). A
    department at −3.0% is not flagged.
  * The run rate uses the last 7 days: 50/day, where the month-to-date mean
    would give 35/day.
* **AC-REQ-017-2** Shared pools and one-off charges.
  * A spread pool's projected usage is split with this month's allocation
    weights (3 : 1 gives $210 and $70). The pool has no row of its own.
  * The month's forecast total equals the cost to date plus every allocated
    department's run rate × the days left ($1,540 + 20 × $164 = $4,820).
  * Purchases, monthly fees, credits and corrections for earlier periods are
    never extrapolated. A correction is not counted in the cost to date.
* **AC-REQ-017-3** Trailing mean.
  * Each row gives the mean current-period cost of up to `trailing_months` (3)
    previous months, and how many months that is.
  * 900, 1,200 and 1,500 give 1,200 (3 months). The second month gives 900
    (1 month). The first month gives none (0 months).
* **AC-REQ-017-4** Availability, contract and exit codes.
  * No forecast for a complete month (charges cover the billing period: actuals
    are final) or for a month without daily usage. The JSON says which, and
    its sections are empty. The sample's 2026-11 is complete.
  * `forecast --month [--metric]` prints the JSON (schema `forecast` 1.0). It
    names the metric and the currency, carries the thresholds version and has
    no account, resource or line IDs.
  * The month's cost to date reconciles with the staged bill within 0.01.
  * Exit codes: 0 forecast or no forecast; 1 no data for the month or
    missing tables; 2 a blocking check or reconciliation failure.
  * The step is recorded as `forecast` (`step_record` and `workflow_status`
    1.1).

### REQ-019 Cloudability-format Data Import

A Cloudability cost report exported as CSV becomes an optional third billing
source. **Mocked format:** the column names are an assumed export shape, not
checked against a real Cloudability export. There is no live API. Tests:
`tests/unit/test_cloudability.py`; example
`data/examples/cloudability/cloudability_costs.csv` (12 synthetic rows,
1..3 November 2026).

* **AC-REQ-019-1** Read through a configurable mapping, checked first.
  * `config/cloudability_import.yaml` maps the export's headers onto fixed
    fields. Required: date, vendor, service, unblended and amortized cost.
    Optional: account id and name, region, currency (`default_currency` when
    absent).
  * The example gives 12 rows, Cost (Unblended) $735.00 and Cost (Amortized)
    $705.00. Its unmapped `Usage Family` column is listed in the log and not
    loaded. A leading byte-order mark is ignored.
  * A bad date, a non-number, an empty required value or a short row names its
    line and column, and no table is written.
  * A missing required column names the mapping file and says the format is
    mocked. A header-only file is refused.
  * A broken mapping (no version, a required field without a header, an
    unknown field, a bad default currency) names the key.
* **AC-REQ-019-2** Staged, allocated and reconciled like the other sources.
  * Lines are staged as `source_system = 'CLOUDABILITY'`. Vendors are mapped to
    provider names (`Amazon` to `Amazon Web Services`) and services to FOCUS
    categories (else `Other`).
  * Each row is one day of usage in its calendar month: unblended cost is
    BilledCost, amortized cost is EffectiveCost (labelled assumptions).
  * By the committed rules the example allocates Engineering $390.00 billed
    ($360.00 effective), Data $240.00, SRE $75.00 and the shared pool $30.00.
  * The raw layer of `mart_reconciliation` has the export's totals (12 lines,
    $735.00 / $705.00). Every blocking check passes. The Azure OpenAI lines
    appear in the AI spend analysis.
* **AC-REQ-019-3** No double counting, and nothing changes without a file.
  * Error check `cloudability_overlap` fails when a provider and billing month
    is in the export and in another source. The example plus one Google row
    for November fails with "first: 2026-11 Google Cloud".
  * Without `cloudability_costs.csv`, `raw_cloudability_costs` is empty with
    the same columns, the manifest has no row for it, and every check's
    result is unchanged. So is every sample figure: the existing tests pass
    unchanged.
* **AC-REQ-019-4** End to end, labelled as mocked.
  * `rebuild --sample-dir` on a directory with the example exits 0 and loads
    12 rows. `variance` exits 0. `status` lists the source and warns that it
    covers 1 to 3 November only.
  * The mapping file, the example's README and the module say the format is
    mocked.

---

## Superseded: first-draft criteria (2026-12-12)

Organised by the first-draft milestones and IDs (see the PRD mapping). Kept
as input for the P1 and P2 stubs above; Docker criteria (ENG-03) move to
Milestone 3.

## Acceptance criteria

Step G of the development workflow, with the
[implementation plan](IMPLEMENTATION_PLAN.md). A requirement is accepted
when every criterion below passes and is covered by the named automated
check. Requirements already Met keep their existing tests as criteria.

### Definition of done (every milestone)

1. `pytest -q` passes; skipped tests are listed in the PR with the reason
   (a green run without generated data is not a full run).
2. `make lint` is clean (from M0 on).
3. End-to-end on DuckDB: `--no-notify`, then `--skip-load --no-notify
   --model offline-flaky`, both exit 0; the generated report is read.
4. `tests/integration/test_known_anomalies.py`: 5 of 5 detected, 0 false
   alerts in 2026-08.
5. FOCUS validator passes when staging or export columns changed.
6. Changed config and prompt files have a bumped `version`.
7. `CHANGELOG.md` has a line; docs updated for user-visible changes.
8. No invariant in `AGENTS.md` is broken; the PR lists the ones it touches.

Format: **Given** a state, **when** an action, **then** an observable result.
"Check" names the automated test or command that proves it.

---

### M0. Restructure

**ENG-01 package layout**
* Given the repo after M0, when `grep -rn finops_reporter --include=*.py
  --include=*.yml --include=*.toml --include=*.md .` runs, then the only
  hits are in `CHANGELOG.md`.
* When `python -m variancelens --data-source synthetic-demo --month 2026-11
  --no-notify` runs, then it exits 0 and `outputs/report_2026-11.md` equals
  the pre-move report byte for byte, except for run IDs and timestamps.
* Check: CI pipeline step; a diff of both reports, recorded in the PR.

**ENG-05 test split**
* Given the pre-move pass/skip counts, when `pytest -q` runs after the
  move, then the counts are identical.
* When `pytest tests/unit` runs on a clone with no generated data, then
  nothing is skipped and no file under `data/` is read.
* Check: CI; `pytest tests/unit -q` in the PR description.

**ENG-02 Makefile**
* When `make setup`, `make test`, `make lint`, `make run`, `make demo` run on
  a fresh clone (after `make setup`), then each exits 0 (`make run` needs the
  GCP extract and says so if it is missing).

**ENG-03 container**
* Given no `.env` and no credentials, when `docker compose run --rm
  variancelens` runs, then it exits 0 and writes a report to the mounted
  `outputs/`.
* When the image is inspected, then it contains no `.env`, key file or
  webhook URL.

**ENG-04 lint**
* When CI runs, then `ruff check` and `ruff format --check` pass; a
  deliberately unused import makes CI fail.

**ENG-06 docs**
* Then `docs/architecture/OVERVIEW.md`, four ADRs in
  `docs/architecture/adr/` (status, context, decision, consequences) and
  `docs/runbooks/` exist; `docs/architecture.md` and `docs/runbook.md` are
  gone; no Markdown link points to a missing file.
* Check: a link checker script in `scripts/` run in CI.

### M1. Committed sample data

**ING-05 sample**
* Given a fresh clone with no downloads, when `make demo` runs, then it
  exits 0 and the report says `[sample demo data]` and flags the one injected
  anomaly.
* Then `data/sample/` is under 1 MB and regenerating it with the script and
  seed produces identical files.
* Check: `tests/integration/test_sample_source.py`, `tests/unit/test_sample_size.py`.

**ENG-07 README**
* Then the README's first paragraph is one sentence of positioning, it shows
  a screenshot of a report produced from `data/sample/`, and the quick start
  is at most three commands.

### M2. Correct numbers on real FOCUS data

**ING-03 FOCUS 1.1 to 1.5**
* Given fixtures for FOCUS 1.0, 1.3 and 1.5 (1.5 without ProviderName), when
  each is loaded, then staging succeeds, `provider_name` is filled from
  ServiceProviderName where ProviderName is absent, and a `provider` rule
  matches the same lines in all three.
* Check: `tests/unit/test_focus_versions.py`.

**ING-04 version recorded**
* When a fixture is loaded, then `load_manifest.focus_version`, the facts
  `data_source.focus_version` and the report header all show the detected
  version.
* Check: same file.
* Revised 2026-12-17 for `variancelens` (ADR 0001): `raw_load_manifest`
  records the version or its range; the report JSON carries it as top-level
  `focus_version` (schema `report` 1.1), not in the facts, because the facts
  are what the model sees and it has no use for the version; the Markdown
  header names the version or range and whether it was declared or read from
  the columns. Check: `tests/unit/test_focus_versions.py` (tests named
  `..._ing_04`).

**VAR-04 corrections**
* Given `tiny_wh` with a Correction row of -$400 for department Data in the
  report month, when the marts run, then Data's actual cost for variance
  excludes it, `mart_corrections` shows -$400 for Data, the report has a
  corrections section showing -$400.00 (as `report.py` formats negatives),
  and check 05 still reconciles to the cent including the row.
* Check: `tests/unit/test_corrections.py` (expected values by hand).

**VAR-03 cost metric**
* Given `cost_metric: billed_cost`, when the `focus-gcp` month runs, then the
  headline total is $3.11 and names "billed cost"; with `effective_cost` it
  is $0.00 and names "effective cost".
* Given a value outside the whitelist, then config loading raises a
  `ValueError` naming the allowed values, before any SQL runs.
* Check: `tests/unit/test_cost_metric.py`, `tests/integration/test_focus_gcp_source.py`.

**VAR-05 calendar window**
* Given a department with cost on day 1, nothing for 40 days, then a spike,
  when anomalies are computed, then the spike's baseline covers only the 28
  calendar days before it (all zero-filled), not day 1.
* Check: `tests/unit/test_daily_anomalies.py`; `test_bigquery_dialect_macros`
  covers `date_spine`.

**Prompt and verification**
* The prompt version is bumped; `--model offline-faulty` still produces the
  data-only report plus an alert; `--model offline` verifies N/N numbers.

### M3. Commentary evals

**AI-05**
* When `make eval MODEL=offline` runs, then it scores every case in
  `evals/cases/`, writes `evals/results/<run>.json`, and exits non-zero if
  any metric is below `evals/thresholds.yaml`.
* Given a case whose expected findings include one the commentary omits
  (via `offline-faulty`), then the coverage metric drops and the run fails.
* No eval sends account IDs, resource IDs or tags to a model (reuses the
  identifier test on every case).
* A real-model run respects the token and USD caps and records model,
  prompt version and cost in the results file.
* Check: CI step `make eval MODEL=offline`; `tests/unit/test_evals.py`.

### M4. focus-validator 2.x

**OPS-05**
* When CI runs the validator, then focus-validator 2.3.0 reports no failures
  on the exported synthetic data and on each M2 fixture it supports.
* Every remaining entry in `config/focus_validator_overrides.yaml` has a
  reason that names the 2.x rule ID.

### M5. Allocation fidelity

**ALC-03 pools**
* Given `tiny_wh` with a $90 pool and three departments with direct cost
  $100 / $200 / $300, then `even` gives $30 each, `proportional` gives $15 /
  $30 / $45, and `fixed` 50/30/20 gives $45 / $27 / $18 (by hand).
* In every case the month total equals the source total to the cent.
* Given weights summing to 99, then `allocate.py` raises `RuleError` naming
  the pool.
* Check: `tests/unit/test_allocate.py`, check 05, new pool check.

**ALC-04 before and after**
* The report and facts show each pool's total before distribution, each
  department's direct, shared-received and total cost, and the unallocated
  line; the shared-received column sums to the pool totals.

**ALC-05 provider allocation**
* Given rows with AllocatedMethodId set, then they are excluded from our
  pools, allocated on their Allocated* tags, and a warn check reports their
  count; the total still reconciles.
* An ADR records the FOCUS 1.3 rule this follows.

### M6. Follow-up and run log

**RPT-02 owners**
* Given `config/owners.yaml`, when Data is flagged, then the report and
  Slack text name Data's owner; the facts JSON holds the owner name but no
  email or Slack ID.
* Given a flagged department without an owner, then a warn check fails and
  the report says "owner not set".

**RPT-04 findings ledger**
* Given Data was flagged in 2026-10 and not resolved, when 2026-11 runs, then
  the report lists it under "Still open from earlier months".
* When `findings set ... --status explained --note "planned migration"` runs,
  then a new row is appended (no row is updated) and the next report shows it
  as explained with the note.
* Given a finding snoozed until 2027-01-01, then 2026-12 does not re-alert it.
* Running the same month twice does not create a second `open` event.
* Check: `tests/unit/test_findings_ledger.py` on DuckDB; no DML in pipeline SQL.

**RPT-03 approval gate**
* Given `REPORT_APPROVAL=true`, when the monthly workflow runs, then nothing
  is sent until a required reviewer approves the `report-approval`
  environment, and the delivered report is the drafted one (facts hash
  matches).
* Given a report whose status is not `verified` or `data_only`, then
  `deliver` refuses with exit 1 and an alert.
* Given `REPORT_APPROVAL` unset, then behaviour is unchanged.

**OPS-03 run log**
* Then `runs/run_<id>.json` has a `steps` list with name, status, start and
  duration for each executed step; all pre-existing keys are unchanged.
* When `--resume-from commentary` runs after a successful run, then load,
  staging, marts and checks are not re-executed and the report is
  regenerated.

### M7. Analysis depth

**VAR-07 forecast**
* Given `tiny_wh` with 10 days of a 30-day month at $100/day and a $2,500
  budget, then the run-rate forecast is $3,000 and the department is flagged
  as forecast over budget by $500 (20.0%).
* Given a complete month, then no forecast is produced and the facts say so.

**VAR-06 subcategory drivers**
* Given `drivers.group_by: subcategory` and rows with ServiceSubcategory,
  then drivers are named by subcategory; rows without it fall back to the
  service name.
