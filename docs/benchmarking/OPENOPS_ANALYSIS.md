# OpenOps analysis

Phase 5 of the benchmarking: how OpenOps runs, retries, gates and monitors
FinOps workflows, verified in source code, and what a small Python batch
tool like VarianceLens should take from it. Read on 2026-12-12 through the
GitHub API only (no clone, no download).

| | |
|---|---|
| Repository | https://github.com/openops-cloud/openops (default branch `main`) |
| Commit read | `7e74a9a7c397125619699d0f0ad60062bbf8abfc` (2026-12-09) |
| Latest release | `0.7.1` (2026-09-24), commit `6f85a06d305446733234067ed82a68b427d12354` (HEAD is newer) |
| Licence | Apache 2.0, "Copyright (c) 2026 OpenOps" (B/LICENSE#L1-L17); GitHub reports `NOASSERTION` because of the non-standard header; no separate enterprise licence directory found |
| Line references | `B` = `https://github.com/openops-cloud/openops/blob/7e74a9a7c397125619699d0f0ad60062bbf8abfc` |

All claims come from source; the documentation site was not used for this
read.

## 1. Workflow architecture and triggers

* TypeScript monorepo: API server, worker, engine, "blocks" (integrations),
  Redis/BullMQ queues.
* **Schedule:** the cron trigger is `TriggerStrategy.SCHEDULED`, calls
  `ctx.setSchedule({cronExpression, timezone})` (UTC default) and validates
  the expression (B/packages/blocks/schedule/src/lib/triggers/cron-expression.trigger.ts#L10-L58).
  The server registers a `REPEATING` queue job keyed by flow version
  (B/packages/server/api/src/app/flows/trigger/hooks/enable-trigger-hook.ts#L149-L198;
  BullMQ repeat at B/packages/server/api/src/app/workers/redis/redis-queue.ts#L218-L236).
* **Webhook:** none / Basic / Header auth; failed verification starts no run;
  header compared with plain `===`
  (B/packages/blocks/webhook/src/lib/triggers/catch-hook.ts#L111-L175);
  async and sync routes under a public route policy
  (B/packages/server/api/src/app/webhooks/webhook-controller.ts#L7-L80).

## 2. Retry, continue-on-failure and recovery

* Step retry only when: verdict FAILED, `retryOnFailure` on, attempts below
  `maxAttempts`, not a single-step test, and not a permanent client error
  (B/packages/engine/src/lib/helper/error-handling.ts#L31-L73).
* Defaults `maxAttempts: 4`, base 2000 ms, factor 2
  (B/packages/engine/src/lib/handler/context/engine-constants.ts#L24-L34):
  about 4 s, 8 s, 16 s. HTTP 429 honours `Retry-After` (fallback 60 s, cap
  10 min, jitter for Cloudability); 4xx other than 408/429 are never retried
  (error-handling.ts#L195-L253).
* Continue-on-failure keeps the run going but records the step as FAILED
  (error-handling.ts#L75-L98); wiring and a structured per-step log line at
  B/packages/engine/src/lib/handler/block-executor.ts#L69-L99.
* Queue-level retry is off (`attempts: 0`, redis-queue.ts#L15-L19). Manual
  "retry run" restarts the whole run on the latest version with the original
  trigger payload
  (B/packages/server/api/src/app/flows/flow-run/flow-run-service.ts#L335-L373).
* Resuming skips steps already completed (block-executor.ts#L70-L72).

## 3. Run status and execution monitoring

* Run statuses: FAILED, IGNORED, SCHEDULED, INTERNAL_ERROR,
  INFRASTRUCTURE_ERROR, PAUSED, RUNNING, STOPPED, SUCCEEDED, TIMEOUT, with
  terminal-state helpers
  (B/packages/shared/src/lib/flow-run/execution/flow-execution.ts#L4-L98).
* Each step records status, input, output, duration, error message and retry
  metadata (B/packages/shared/src/lib/flow-run/execution/step-output.ts#L5-L49).
* A run in a final state is never overwritten (flow-run-service.ts#L437-L532);
  stuck runs can be queried (#L685-L692); logs saved as a gzip file
  (#L695-L718).
* Flow timeout 600 s, trigger timeout 120 s
  (B/packages/server/shared/src/lib/job/index.ts#L123-L142), checked before
  every step (B/packages/engine/src/lib/handler/flow-executor.ts#L86-L132).
* Logging: pino JSON (B/packages/server/shared/src/lib/logger/index.ts#L1-L35);
  telemetry off, Prometheus remote-write or Logz.io
  (B/packages/server/api/src/app/telemetry/telemetry.ts#L18-L68).

## 4. Idempotency and duplicate prevention

* Trigger payloads with `_dedupe_key` are counted in Redis per flow version
  and **expire after 30 s**
  (B/packages/server/api/src/app/flows/trigger/dedupe/index.ts#L10-L94),
  applied before runs are created
  (B/packages/server/api/src/app/workers/worker-controller.ts#L166-L208).
* Jobs are locked and skipped if their id already exists
  (redis-queue.ts#L168-L204); polling triggers keep a last-poll time or last
  item id (B/packages/blocks/common/src/lib/polling/index.ts#L35-L117).
* "Add or Update Record" upserts on the table primary key
  (B/packages/blocks/openops-tables/src/actions/update-record-action.ts#L19-L167).
* There is **no cross-run dedupe of notifications**: the 30 s key does not
  protect a monthly report from being sent twice.

## 5. Human approval

* "Wait for Approval" pauses the run and resumes on a link click; **no
  timeout** (B/packages/blocks/approval/src/lib/actions/wait-for-approval.ts#L4-L35).
  The resume endpoint is public and relies on the run and correlation ids
  (B/packages/server/api/src/app/flows/flow-run/flow-run-controller.ts#L63-L80,
  #L186-L198); late resumes of finished runs are refused (`FLOW_RUN_ENDED`,
  flow-run-service.ts#L720-L745).
* Slack "Request Action" waits with an expiry (`resumeDateTime = now +
  timeoutInDays`) and marks the message expired on timeout
  (B/packages/blocks/slack/src/lib/common/wait-for-interaction.ts#L40-L160),
  implemented as a delayed job
  (B/packages/server/api/src/app/flows/flow-run/flow-run-side-effects.ts#L35-L130).

## 6. Notifications and API integrations

* Slack: `chat.postMessage`; throws on `ok:false` with a clear message for
  `not_in_channel` (B/packages/blocks/slack/src/lib/common/utils.ts#L14-L133).
* The shared HTTP client has **no timeout by default**, retries only when the
  caller configures it, and sets `NODE_TLS_REJECT_UNAUTHORIZED='0'`
  process-wide (B/packages/blocks/common/src/lib/http/axios/axios-http-client.ts#L31-L85).
* SMTP: nodemailer with a 10 s connection timeout and required TLS
  (B/packages/blocks/smtp/src/lib/common/index.ts#L4-L21); send errors go to
  step retry (B/packages/blocks/smtp/src/lib/actions/send-email.ts#L101-L115).

## 7. AI integration

* AI step: `generateObject` with a schema of one string field, `maxRetries:
  0`; **on any error it falls back to unvalidated `generateText`**
  (B/packages/blocks/ai/src/lib/actions/ai-step.ts#L105-L129; schema at
  B/packages/shared/src/lib/ai/chat/code-output-structure.ts#L31-L35).
* No `maxTokens` / `maxOutputTokens` anywhere in the repository (code search).
* MCP tool approval wrapper is a stub that returns tools unchanged
  (B/packages/server/api/src/app/ai/mcp/tool-approval-wrapper.ts#L1-L5).

## 8. Credentials and access control

* Connections encrypted with AES-256-CBC, random IV, no MAC
  (B/packages/server/shared/src/lib/security/encryption.ts#L5-L92), on save
  and decrypted on read.
* Secrets redacted from step input logs (B/packages/engine/src/lib/variables/props-resolver.ts#L310-L318)
  and by a log cleaner (B/packages/server/shared/src/lib/logger/log-cleaner.ts#L7-L43).
* Routes declare permissions, but in this repository nothing enforces them:
  the authorization chain checks principal type and project only, guards are
  no-ops, and the project permission service returns `true`
  (B/packages/server/api/src/app/core/security/authz/simple-authorization-handler.ts#L6-L17,
  B/packages/server/api/src/app/user/project-permissions-service.ts#L15-L25).

## 9. Workflow testing

Jest tests call executors directly with mocked engine constants; they cover
continue-on-failure (B/packages/engine/test/handler/flow-error-handling.test.ts#L11-L76,
one case calls a real external URL), pause and resume
(B/packages/engine/test/handler/flow-with-pause.test.ts#L96-L160), retry with
fake timers (`packages/engine/test/helper/error-handling.test.ts`) and the
AI-step fallback (`packages/blocks/ai/test/ai-step-action.test.ts`).

## 10. Comparison with VarianceLens

| Question | OpenOps | VarianceLens (CURRENT_STATE.md) |
|---|---|---|
| Manual steps left to automate? | n/a | budget file upload; owner follow-up; approval is not possible at all |
| Reliable workflow? | per-step retry, timeouts, terminal-state guards | one process, single exception handler, exit codes; no per-step status |
| Recurring reports via GitHub Actions? | own scheduler | yes: daily checks, monthly report (`monthly_report.yml`); no weekly run |
| Automatic anomaly notifications? | via templates | anomalies appear in the monthly report only; no separate alert when a daily spike is found |
| Failure monitoring? | run statuses, stuck-run query, telemetry | Slack alert on every failure path, Actions failure alert, `runs/*.json`, artifacts 90 days |
| API timeouts and network errors? | 429-aware backoff; HTTP client without default timeout | Slack 20 s, SMTP 30 s, LLM 120 s timeouts; no retry for Slack or email |
| Duplicate notifications avoided? | 30 s dedupe only | no: a rerun sends again |
| Errors recorded and recoverable? | step records, retry run, resume skips completed steps | alerts, run log, `--skip-load` rerun; no resume from a step |
| AI output validated? | shape only, falls back to unvalidated text, no caps | every number checked against SQL, retry once, data-only fallback, token and USD caps |
| Security and access control? | encrypted connections, log redaction; RBAC declared but not enforced here | WIF, least-privilege roles, no key files; no application-level users |

## 11. Recommendations

Detailed rows are in [GAP_ANALYSIS.md](GAP_ANALYSIS.md).

| # | Recommendation | Class | REQ |
|---|---|---|---|
| OO-1 | Per-step run record: status, duration, error, retry count; never overwrite a final run log | Adapt | REQ-015 |
| OO-2 | Retry transient delivery errors (timeouts, 5xx, 429 with Retry-After, capped) with exponential backoff; never retry other 4xx | Adapt | REQ-016 |
| OO-3 | Persistent notification dedupe key (period, report hash, channel) checked before sending | Adapt | REQ-013, REQ-016 |
| OO-4 | Optional approval gate with an explicit expiry; expiry means "not approved" | Adapt (GitHub environment reviewers) | REQ-013 |
| OO-5 | Weekly cron and manual dispatch in GitHub Actions | Adopt Directly (pattern) | REQ-014 |
| OO-6 | Redact secrets from logged inputs | Adopt Directly (pattern) | NFR-002 |
| OO-7 | Polling "last processed" marker for data freshness | Reference Only | REQ-015 |
| OO-8 | Visual workflow builder, block catalogue, Tables, multi-tenant workspaces | Skip | none |
| OO-9 | Unvalidated LLM fallback, no HTTP timeout, TLS checks disabled, unenforced RBAC | Skip (anti-patterns) | none |

---

## Superseded: first OpenOps summary (2026-12-12)

The first benchmark page, written from documentation before the source-level
read. Kept for its documentation links (templates, pricing tiers, MCP server).

## Benchmark: OpenOps

OpenOps is an open-source, no-code FinOps *workflow automation* platform.
VarianceLens is a batch pipeline run by GitHub Actions, so this page
benchmarks how OpenOps runs, gates and follows up on FinOps work. Checked
2026-12-12. Items marked **[unverified]** could not be confirmed on a primary
source.

### 1. Profile

| | |
|---|---|
| What | "No-code FinOps automation platform" for allocation, unit economics, anomaly management and safe de-provisioning (https://github.com/openops-cloud/openops) |
| License | Apache 2.0 |
| Latest release | 0.7.1, 2026-09-24 |
| Built on | Activepieces (workflows), Baserow (tables), Superset (analytics); not a GitHub fork |
| Deployment | Docker Compose (app, worker, tables, analytics, Postgres, Redis, optional MCP); VM guides for AWS, Azure, GCP. Community edition self-hosted and free; paid managed editions |

### 2. Workflow model

Source: https://docs.openops.com/workflow-management/building-workflows.md

* One trigger per workflow: schedule (cron), webhook, ticket or email events.
* 120+ actions; condition, split, loop, delay, stop; JavaScript code steps.
* Per-step **Retry on Failure** (max 4) and **Continue on Failure**.
* Step-level testing; "action limits" cap write actions in test runs
  (default 10); changes go live only on Publish; version history.
* **Human-in-the-loop**: Slack or Teams buttons, or email approval links, and
  the workflow waits for the answer
  (https://docs.openops.com/workflow-management/human-in-the-loop.md).
  Timeout behaviour **[unverified]**.
* **Run history**: per-step inputs and outputs, statuses succeeded / failed /
  paused / timeout, stop a stuck run; MCP tools can retry runs.

### 3. Tables as state

Source: https://docs.openops.com/reporting-analytics/tables.md

* **Opportunities**: one row per finding with Status (Created, Under review,
  Dismissed, Snoozed), Owner, Estimated savings, Snoozed until.
* **Tag-owner mapping**: tag value -> owner email -> business unit.
* "Add or Update Record" upserts on a key, so reruns do not duplicate rows.

### 4. Integrations and templates

* Clouds (AWS, Azure, GCP incl. BigQuery), cost tools (Cloudability,
  CloudHealth, Vantage, Ternary, Flexera, CloudZero, Finout...), ticketing
  (Jira, ServiceNow, Linear, Monday, GitHub), messaging (Slack, Teams, SMTP,
  Outlook), data (Snowflake, Databricks, Athena), IaC (Terraform,
  CloudFormation). Destructive actions carry a high-risk icon.
* About 116 templates: idle resource cleanup, tagging enforcement, cost
  anomaly follow-up, budget policy enforcement, RI recommendations with Jira
  tickets, daily recommendation emails
  (https://docs.openops.com/workflow-management/workflow-templates.md).
  No chargeback or unit-cost report template found by name **[unverified]**.

### 5. AI features

* Assistant chat that shows the tools it used and the raw data retrieved.
* AI Step inside workflows; "Generate with AI" writes SQL, CLI or code that
  the user must explicitly inject, then test.
* MCP server (OAuth, off by default, scoped to the user's projects).
* No documented validation of AI Step output, no token or cost caps
  **[unverified]**. Control relies on human approval and review.

### 6. Governance

RBAC, SSO and customer workspaces are paid (Enterprise). Least-privilege
cloud roles. Audit logs not documented **[unverified]**. Connections are
encrypted with a shared key (inferred from compose) **[unverified]**.

### 7. Comparison with VarianceLens

| Capability | OpenOps | VarianceLens |
|---|---|---|
| Orchestration | visual workflows, any trigger | fixed 9-step pipeline, GitHub Actions cron |
| Retry / error policy | per step, configurable | hard-coded: LLM retry once, then fallback |
| Approval before action | yes (Slack, Teams, email) | none: report is sent automatically |
| Finding lifecycle | Opportunities table with status and owner | none: each month starts fresh |
| Owner routing | tag-owner mapping table | none: "confirm with the budget owner" text only |
| Ticketing | Jira, ServiceNow, Linear... | none |
| Run history | per step, retry from UI | `runs/run_<id>.json`, whole-run status |
| Data-quality gate | not built in | blocking SQL checks |
| AI output control | human review | code verifies every number; caps; fallback |
| Templates | ~116 | one report recipe |

### 8. Ideas to borrow

1. **Approval gate**: send the draft to a reviewer, deliver only on approve
   (GitHub Actions environment with required reviewers is the simplest wait).
2. **Findings ledger**: append-only `finding_events` table keyed by month,
   department and finding type, with status (open, acknowledged, explained,
   dismissed, snoozed) and owner; next month's report shows what is still open.
3. **Owner directory**: `config/owners.yaml` mapping department to owner,
   Slack handle and email; the "confirm with the budget owner" line names them.
4. **Idempotent follow-up**: create at most one ticket or message per finding
   key; skip if one already exists.
5. **Outbound action cap and dry-run default** for every new delivery target.
6. **Declared retry policy** per step (LLM, Slack, email) instead of code.
7. **Per-step run log** (status, duration, outcome) and `--resume-from`.
8. **Report recipes**: named bundles of thresholds, prompt and recipients
   (monthly variance, daily anomaly, tag hygiene).
