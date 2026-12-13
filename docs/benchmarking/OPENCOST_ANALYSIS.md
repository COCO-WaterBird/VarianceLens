# OpenCost analysis

Phase 4 of the benchmarking: how OpenCost calculates, allocates and shares
cost, read at source level, and what that means for VarianceLens. Read on
2026-12-12 through the GitHub API only (no clone, no download).

| | |
|---|---|
| Repository | https://github.com/opencost/opencost (default branch `develop`) |
| Commit read | `d14ddb5c52e48ff9b7cde35ba60e5aa30a5b4853` (develop, 2026-12-10) |
| Latest release | `v1.121.5` (2026-11-25), commit `32dbf049c84c66db1efeb9fc9a98e5042f076cf1` |
| Licence | Apache-2.0 |
| Line references | at the commit above; `B` = `https://github.com/opencost/opencost/blob/d14ddb5c52e48ff9b7cde35ba60e5aa30a5b4853` |

Only one line was checked against the release tag (section 4). Everything
else refers to the develop commit.

## 1. Kubernetes model versus cloud-bill model

OpenCost's core problem is Kubernetes: it prices nodes, disks and load
balancers (assets) and splits them over containers by requested or used CPU,
RAM and GPU (allocations); **idle** is asset cost no workload requested.
VarianceLens's problem is a cloud bill: every FOCUS line already has a cost
and needs an owner. The two share the *sharing* and *unallocated* problems,
not the asset-pricing one.

| Mechanism | Kubernetes-specific (do not copy) | Generalises to a cloud bill |
|---|---|---|
| Idle = asset - requested resources, per node or cluster | yes | no |
| Per-resource idle coefficients, filtration coefficients | yes | no |
| `__unmounted__` volumes and load balancers | yes | no |
| `KubernetesPercent` on cloud lines | yes | no |
| Remove shared rows before aggregating, redistribute | | yes |
| Even or weighted split, weight = direct cost | | yes |
| Fixed overhead as a synthetic shared pool | | yes |
| Explicit `__unallocated__` bucket when a key is missing | | yes |
| Give back amounts that cannot be distributed | | yes |
| Per-receiver breakdown of shared cost | | yes |
| Several cost bases per line | | yes |
| Ingestion status enum and coverage window | | yes |

## 2. Cost calculation and cost bases

* `CloudCost` "represents a CUR line item" and carries `ListCost`,
  `NetCost`, `AmortizedNetCost`, `InvoicedCost` and `AmortizedCost`
  (B/core/pkg/opencost/cloudcost.go#L12-L22). Each is a `CostMetric{Cost
  float64; KubernetesPercent float64}` (B/core/pkg/opencost/costmetric.go#L38-L69).
* The meanings exist only in the GCP mapping
  (B/pkg/cloud/gcp/bigqueryintegration_types.go#L226-L256):
  * list = `cost_at_list`, or `cost` when that is 0;
  * net = cost + all credits;
  * amortized = cost + CUD credits + amortized flexible-CUD payment;
  * `invoicedCost := netCost`, marked as a placeholder;
  * commitment rows are zeroed to avoid double counting.
* **For VarianceLens:** OpenCost treats GCP credits as part of the net
  (invoiced) amount. That supports the suspected mapping error in
  CURRENT_STATE.md (our GCP native `BilledCost = cost` excludes credits).
  Keeping several named cost bases per line, as OpenCost does, matches FOCUS
  BilledCost / EffectiveCost / ListCost / ContractedCost.
* No FOCUS ingestion or export exists in the Go source. FOCUS appears only as
  field comments in the custom-cost plugin proto, with amounts declared as
  32-bit `float` (B/protos/customcost/messages.proto#L44-L149, #L82-L85).

## 3. Cost allocation and shared cost

* **Mode names:** `ShareWeighted="__weighted__"`, `ShareEven="__even__"`,
  `ShareNone="__none__"` (B/core/pkg/opencost/allocation.go#L39-L47).
  Options include `Share` (filter for shared rows), `ShareSplit`,
  `SharedHourlyCosts`, `ShareIdle`, `SplitIdle`, `MergeUnallocated`
  (#L1531-L1556). The 11-step algorithm is documented at #L1566-L1611.
* **Shared rows leave the working set first:** rows matching the share filter
  move to `shareSet` (#L1738-L1746), which is never added to the output
  (#L2224). Shared cost reappears only as `SharedCost` on receivers.
* **Weights** (`computeShareCoeffs`, #L2229-L2304): even = 1 per key;
  weighted = `TotalCost() - SharedCost - UnmountedPVCost` (#L2280-L2290).
  Filtered-out rows go to a `__filtered__` bin so visible shares stay stable
  (#L2270-L2278). `__unallocated__` is not skipped, so it *receives* shared
  cost.
* **Normalisation flaw:** a key with zero or negative weight gets
  coefficient 0 with only a warning (#L2293-L2301). With negative weights
  (credits) the coefficients no longer sum to 1 and the pool is not
  conserved (our reading; no test covers it).
* **Distribution:** `SharedCost += sharedAlloc.TotalCost() * coefficient`,
  optional `SharedCostBreakdown` per source pool (#L2048-L2088).
* **Fixed overhead:** `SharedHourlyCosts` becomes a `<name>/__shared__`
  allocation worth cost x hours (#L1842-L1865).
* **The HTTP API does not reach most of this:** `ComputeAllocationHandler`
  parses `shareIdle` (bool) but not `shareSplit`, `shareNamespaces`,
  `shareLabels` or `shareCost` (B/pkg/costmodel/aggregation.go#L336-L419);
  `QueryAllocation` builds options without them
  (B/pkg/costmodel/costmodel.go#L1757-L1771). Inside `AggregateBy`, anything
  but weighted is forced to none for idle (allocation.go#L1624-L1627).

## 4. Unallocated and idle cost

* Suffixes `__idle__`, `__shared__`, `__unallocated__`, `__unmounted__`
  (allocation.go#L23-L37), recognised by substring match (#L1180-L1201).
* Missing label or annotation for `label:<k>` gives the key part
  `__unallocated__` (B/core/pkg/opencost/allocationprops.go#L429-L452).
  Derived properties (department, team, owner...) try each configured label,
  then annotation, and append a part for **every** configured name rather
  than first match (#L453-L471). `MergeUnallocated` folds them into one row
  (allocation.go#L1944-L1950).
* Idle (Kubernetes): per resource, asset total - allocated total; **negative
  idle is clamped to 0** with a warning (B/pkg/costmodel/costmodel.go#L2145-L2175),
  so allocated + idle can exceed the bill without any check.
* Undistributable idle is returned as `<id>/__idle__` instead of dropped
  (allocation.go#L2105-L2164).

## 5. Do totals reconcile?

* **No run-time guarantee.** `AggregateBy` never compares totals before and
  after.
* Tests compare set totals at 2 decimals (`assertAllocationSetTotals`,
  B/core/pkg/opencost/allocation_test.go#L571-L616) against hand-worked
  values (e.g. 4d: `28.00 + (7.0*24.0)*(28.00/82.00)`, #L1362-L1382).
* **Weaknesses found:** the test loop skips every case except `4a`
  (`if name != "4a" { continue }`, #L1931-L1934; also line 1932 in tag
  v1.121.5); case 6e asserts a value the authors mark as wrong ("should be
  74.7708, but I'm punting", #L1523-L1540); the 4a comment disagrees with its
  assertion (#L1252-L1271).
* Good patterns: `TestAllocation_Share` asserts conservation for one share
  (#L354-L358); `..._Accumulate_Equals_...` checks two paths agree and inputs
  are not mutated (#L3355-L3428).

## 6. Aggregation, ownership and tagging

Aggregation keys: cluster, node, namespace, controller, pod, container,
`label:<k>`, `annotation:<k>`, several at once, joined with `/`; unknown keys
only log a warning (allocationprops.go#L541-L552). Ownership is whatever a
label says; there are no ordered ownership rules like VarianceLens's.

## 7. Cloud billing integration, errors and monitoring

* GCP cloud costs come from the BigQuery billing export.
  `BigQueryQuerier.Query` makes one call without retry and sets a
  `ConnectionStatus` (InvalidConfiguration, FailedConnection, MissingData,
  SuccessfulConnection) (B/pkg/cloud/gcp/bigqueryquerier.go#L33-L63;
  meanings at B/pkg/cloud/connectionstatus.go#L3-L38).
* A failed window is retried on the next scheduled run; every Nth run
  rebuilds month-to-date (B/pkg/cloudcost/ingestor.go#L115-L130, #L266-L335).
  `IngestorStatus` (LastRun, NextRun, Coverage, ConnectionStatus) is served at
  `/cloudCost/status`, with admin `rebuild` and `repair` endpoints
  (B/pkg/costmodel/router.go#L647-L659).
* Generic retry with growing delay and jitter exists
  (B/core/pkg/util/retry/retry.go#L20-L46) but wraps only the Prometheus
  client creation (router.go#L554-L564).
* Self-monitoring: Prometheus `/metrics` with HTTP metrics and panic recovery
  (B/pkg/metrics/httpmetricmiddleware.go#L11-L41).

## 8. Precision

Money is `float64` everywhere (allocation.go#L58-L75), 32-bit `float` in the
plugin proto; rounding happens only at JSON output to 5 decimals although the
comment says 6 (B/core/pkg/opencost/allocation_json.go#L134-L143); NaN is
logged and reset (allocation.go#L124-L135).

## 9. Comparison with VarianceLens

| Question | OpenCost | VarianceLens (CURRENT_STATE.md) |
|---|---|---|
| Is cost calculation accurate? | float64, no rounding policy, invoiced = net placeholder | sums in SQL, rounded to cents in marts; float64 too (C-04); suspected GCP BilledCost mapping error |
| Are allocation rules explicit? | label lists, all appended, no precedence | ordered YAML rules, first match wins, rule name and version stamped on every line |
| Shared cost? | even / weighted in the library, not exposed by the API | one pool, proportional to direct cost |
| Unallocated kept? | `__unallocated__` bucket, but it receives shared cost | `Unallocated` line, receives no shared cost, share of total reported |
| Aggregate by department, team, service? | by any label | by department and service; tag keys normalised; no team or application dimension |
| Totals equal before and after? | not checked at run time; most tests skipped | blocking SQL check within 0.01 every month (check 05) |
| Double counting? | commitment rows zeroed; negative weights break conservation | one department per line by construction; dedupe key may drop legitimate equal-amount rows |
| Financial tests? | hand-worked values, but disabled | hand-worked `tiny_wh` tests run on every CI build |

## 10. Recommendations

Detailed rows, with complexity and acceptance criteria, are in
[GAP_ANALYSIS.md](GAP_ANALYSIS.md).

| # | Recommendation | Class | REQ |
|---|---|---|---|
| OC-1 | Several shared pools, each `proportional` or `even`; remove pool rows before distribution; weight = direct cost, positive weights only, fail when a pool cannot be distributed | Adapt | REQ-007 |
| OC-2 | Per-receiver shared-cost breakdown (which pool, how much) in the allocation mart | Adapt | REQ-007, REQ-008 |
| OC-3 | Give back undistributable shared cost as an explicit line instead of dropping it | Adapt | REQ-006, REQ-007 |
| OC-4 | Keep several named cost bases per line and choose one explicitly per report | Adopt Directly (via FOCUS columns) | REQ-002, REQ-009 |
| OC-5 | Ingestion status (connection, missing data, coverage window) in the run log | Adapt | REQ-015 |
| OC-6 | Hand-worked conservation tests per sharing mode, plus a guard that no test case is skipped | Adapt | NFR-001 |
| OC-7 | Fixed overhead as a synthetic pool | Reference Only | REQ-007 (later) |
| OC-8 | Kubernetes idle, asset pricing, per-resource coefficients | Skip | none |
| OC-9 | Clamp-to-zero and silent zero weights | Skip (anti-pattern) | none |

---

## Superseded: first OpenCost summary (2026-12-12)

The first benchmark page, written from documentation before the source-level
read. Kept for its documentation links and the feature comparison.

## Benchmark: OpenCost

OpenCost is the CNCF reference for *cost calculation and allocation*. It
targets Kubernetes, which VarianceLens does not, so this page benchmarks its
allocation model and data design, not its Kubernetes features. Checked
2026-12-12. Items marked **[unverified]** could not be confirmed on a primary
source.

### 1. Profile

| | |
|---|---|
| What | Vendor-neutral Kubernetes cost monitoring, Apache 2.0, built on Prometheus metrics; open-source core of Kubecost (Kubecost now redirects to IBM/Apptio) |
| Maturity | CNCF Incubating since 2024-10-25 (https://www.cncf.io/projects/opencost/) |
| Latest release | v1.121.5, 2026-11-25 (https://github.com/opencost/opencost/releases) |
| Recent direction | Kubernetes inference cost tracking (v1.121.0, Jul 2026); "KubeModel" data model 2.0 in development |

### 2. Cost model

Source: https://opencost.io/docs/specification unless noted.

* **Assets vs allocations.** Asset cost is what the infrastructure costs
  (allocation-billed: amount x hours x rate; usage-billed: amount x unit
  rate). Allocation cost is what workloads consumed: max(request, usage) for
  CPU, RAM and GPU, request size for storage.
* **Idle** = asset cost - allocated cost. Exposed as an `__idle__` row
  (`includeIdle`), optionally spread in proportion to non-idle cost
  (`shareIdle`), per cluster or per node (`idleByNode`).
* **Other named rows:** `__unallocated__` (no value for the aggregation key),
  `__unmounted__` (unattached volumes and load balancers), and
  `<name>/__shared__` for fixed overhead configured as an hourly amount
  (`SharedHourlyCosts`).
* **Sharing modes:** the spec names three: even, proportional to
  consumption, custom metric. The core library supports `__even__` and
  `__weighted__` splits, but OpenCost's own HTTP API exposes only idle and
  load-balancer sharing; namespace and label sharing is a Kubecost API
  feature (https://raw.githubusercontent.com/opencost/opencost/develop/pkg/costmodel/aggregation.go).
* **Efficiency** = usage / request, cost-weighted across CPU and RAM.

### 3. Cloud costs

* Ingests native exports (AWS CUR, GCP BigQuery billing export, Azure, OCI,
  IBM Cloud), stable since 1.108.0 (https://opencost.io/docs/configuration/).
* Each cloud line carries five metrics: ListCost, NetCost, AmortizedNetCost,
  InvoicedCost, AmortizedCost, each with a KubernetesPercent.
* Committed early to FOCUS terminology (https://opencost.io/blog/focus);
  plugin custom-cost records are FOCUS-style. Whether it ingests or emits
  FOCUS for cloud costs today: **[unverified]**.
* Allocations use on-demand prices and are **not reconciled to the bill**;
  bill reconciliation is advertised as a Kubecost (commercial) feature.

### 4. API and outputs

* `/allocation`: `window`, `aggregate` (cluster, node, namespace, controller,
  pod, container, `label:<k>`, `annotation:<k>`, several at once), `step`,
  `accumulate`, `filter`, idle flags (https://opencost.io/docs/integrations/api).
* `/assets`, `/cloudCost`, `/customCost/total|timeseries`.
* Daily CSV export (append-only, backfills gaps) to file, S3, GCS or Azure
  Blob; Parquet exporter; Prometheus metrics; `kubectl cost`; web UI.

### 5. Plugins

Datadog, MongoDB Atlas and OpenAI plugins (since 1.110.0) implement one
contract: a time window in, FOCUS-style `CustomCost` records out, plus an
extended-attributes escape hatch (https://github.com/opencost/opencost-plugins).
Results are held in memory and re-queried after a restart.

### 6. What OpenCost does not do

No budgets or budget variance, no alerts or notifications, no anomaly
detection, no forecasting, no scheduled reports, no recommendations, no bill
reconciliation. Users build alerts with PromQL and Alertmanager. Kubecost
(commercial) advertises all of these (vendor claims:
https://www.apptio.com/kubernetes-cost-optimization/kubecost-vs-opencost).

### 7. AI features

An MCP server (since v1.118, Oct 2025, on by default, port 8081) exposes
`get_allocation_costs`, `get_asset_costs` and `get_cloud_costs`
(https://opencost.io/docs/integrations/mcp). Numbers come from deterministic
API calls, but nothing checks what the model writes; authentication is not
documented **[unverified]**.

### 8. Comparison with VarianceLens

| Capability | OpenCost | VarianceLens |
|---|---|---|
| Scope | Kubernetes + cloud lines | Cloud bill (FOCUS), no Kubernetes |
| Allocation keys | namespace, label, annotation, controller... | ordered YAML rules on account, service, region, tags |
| Shared cost | even / weighted (core), idle share flags | one pool, proportional only |
| Unallocated | `__unallocated__` row | `Unallocated` line + share of total |
| Fixed overhead not on the bill | `SharedHourlyCosts` | none |
| Several cost metrics per line | 5 metrics | Billed, Effective, List (variance on Effective) |
| Reconcile to the bill | no (Kubecost only) | yes, blocking check to the cent |
| Budgets, variance, MoM, drivers | no | yes |
| Anomalies | no | daily z-score |
| Alerts / delivery | no | Slack, email, alert on failure |
| LLM | MCP passthrough, unverified text | verified commentary, caps, fallback |
| Non-cloud spend | plugins (Datadog, OpenAI...) | only its own LLM usage |

### 9. Ideas to borrow

1. Configurable sharing per pool: `even`, `proportional`, `fixed weights`.
2. Several shared pools, each with its own method and target set.
3. Fixed overhead entries (support contracts, platform team) in YAML,
   shared like any pool.
4. Show shared and unallocated both before and after redistribution.
5. A configurable cost metric (EffectiveCost or BilledCost) for variance.
6. A plugin-style adapter contract (window in, FOCUS rows out) for SaaS and
   LLM spend.
7. Group-by on any declared tag key, not only department.
