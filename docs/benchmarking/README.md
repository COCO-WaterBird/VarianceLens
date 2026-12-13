# Open-source benchmarking

Baseline: [CURRENT_STATE.md](CURRENT_STATE.md) (what the code does today
and where it conflicts with the platform decisions). VarianceLens is then
compared with three open-source references, each for a different layer:

| Reference | Layer | Page |
|---|---|---|
| FOCUS specification | data standard: columns, cost metrics, use cases, conformance | [FOCUS_ANALYSIS.md](FOCUS_ANALYSIS.md) |
| OpenCost | cost calculation and allocation | [OPENCOST_ANALYSIS.md](OPENCOST_ANALYSIS.md) |
| OpenOps | workflow automation: triggers, approvals, follow-up, run history | [OPENOPS_ANALYSIS.md](OPENOPS_ANALYSIS.md) |

The analyses were read online only (GitHub API and web, no clone), pinned to
a release or commit, with file and line citations; each page marks what
could not be verified. The VarianceLens side describes branch
`feat/real-gcp-focus-data` (commit `0d19c33` plus the uncommitted
scaffolding).

Next: [gap analysis](GAP_ANALYSIS.md), then the
[PRD](../requirements/PRD.md),
[requirements matrix](../requirements/REQUIREMENTS_MATRIX.md) and
[implementation plan](../requirements/IMPLEMENTATION_PLAN.md).

## Summary (first pass, 2026-12-12)

Detailed, cited findings are in the analysis pages; where they differ, the
analysis pages win.


| Area | Best reference practice | VarianceLens today |
|---|---|---|
| Input standard | FOCUS 1.5 is current (Dec 2026); ProviderName removed in 1.4 | FOCUS 1.0 columns only |
| Corrections | FOCUS ChargeClass = Correction for prior-period fixes | treated as current spend |
| Cost metric | FOCUS: BilledCost for invoices, EffectiveCost amortized; OpenCost keeps 5 metrics per line | variance on EffectiveCost only, both printed |
| Conformance | focus-validator 2.3.0 | focus-validator 1.0.0 with 5 overrides |
| Shared cost | OpenCost: even / weighted, idle and fixed overhead as named rows | one pool, proportional only |
| Provider-side allocation | FOCUS 1.3 Allocated* columns | ignored |
| Reconcile to the bill | not in OpenCost (Kubecost only) | blocking check to the cent (ahead) |
| Budgets, variance, drivers | not in OpenCost or OpenOps core | yes (ahead) |
| Forecast | FOCUS use case "forecast amortized cost" | none |
| Approval before sending | OpenOps human-in-the-loop | none |
| Finding follow-up | OpenOps Opportunities table with status and owner | none |
| Owner routing | OpenOps tag-owner mapping | none |
| Retry policy | OpenOps per step, configurable | hard-coded |
| AI output control | OpenOps: human review; OpenCost MCP: none | every number verified, caps, fallback (ahead) |

**Where VarianceLens leads:** deterministic verification of LLM text
against SQL, blocking data-quality checks with reconciliation to the cent,
per-run LLM token and USD caps, and budget variance itself. None of the three
references offers these in its open-source edition.

**Where it trails:** FOCUS versions after 1.0, corrections, choice of cost
metric, sharing methods, and everything that happens after a report is sent
(approval, owners, follow-up).
