# Commentary evaluation cases (REQ-012)

Each file in `cases/` is one situation the AI commentary must handle: the
facts JSON that SQL produced for it (`variance.find_variances` on the
synthetic sample in `data/sample/`), a name and a description. Nothing in the
facts is typed by hand; `sample-2026-11-unexplained` removes the drivers on
purpose, as its description says.

| Case | What it tests |
|---|---|
| `sample-2026-11-effective` | the injected Marketing overrun with its driver (Cloud Run) and the unallocated share |
| `sample-2026-11-billed` | the same month in BilledCost: the metric is named and the figures change |
| `sample-2026-08-first-month` | no earlier month: month-over-month and drivers are unavailable and must be said so |
| `sample-2026-10-correction-sensitive` | a correction for an earlier period, and low thresholds: under-budget and month-over-month findings |
| `sample-2026-11-unexplained` | no drivers: no observed driver may be named, and the cause needs the budget owner's confirmation |

Scores per case (`src/variancelens/explain/evals.py`), computed without
trusting the verifier: `numbers` (share of figures that match the facts),
`coverage` (every finding exactly once), `grounding` (observed drivers only
from the finding's SQL drivers), `hypotheses_labelled`. A case passes when the
commentary verified and all four are complete.

```bash
uv run python scripts/make_eval_cases.py          # rewrite cases/ (deterministic; a test checks it)
uv run python -m variancelens evals                # LLM_MODEL, offline by default; exit 1 if a case fails
uv run python -m variancelens evals --model gemini/gemini-2.5-flash   # a real model: needs its API key, costs money
```

The offline model passes every case (`tests/unit/test_evals.py`). No real
model has been measured yet.
