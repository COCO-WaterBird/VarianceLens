"""Evaluation cases for the commentary (REQ-012, AC-REQ-012-4).

Each file in ``evals/cases/`` holds the facts of one situation (written by
``scripts/make_eval_cases.py`` from the synthetic sample) and a description.
For each case the runner asks the model for a commentary through the same
path as a report (caps, verification, one retry) and scores it on its own,
without trusting the verifier:

* ``numbers``: share of figures in the commentary that match the facts;
* ``coverage``: every finding covered exactly once;
* ``grounding``: every observed driver is one of that finding's SQL drivers,
  and a finding without drivers names none;
* ``hypotheses_labelled``: every hypothesis carries the unverified status.

A case passes when the commentary verified and all four are complete. The
offline model must pass every case; a real model is measured the same way
(``python -m variancelens evals --model <name>``; needs its API key).
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..config import EVALS_DIR, Settings
from .commentary import HYPOTHESIS_STATUS, facts_for_llm, load_prompt, make_offline_writer
from .llm import LLMClient, UsageTracker, is_offline
from .verify import extract_figures, fact_numbers, matches_any, produce_verified_commentary


def load_cases(cases_dir: Path = EVALS_DIR) -> list[dict[str, Any]]:
    cases = []
    for path in sorted(cases_dir.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        for key in ("name", "description", "facts"):
            if key not in case:
                raise ValueError(f"{path}: eval case needs '{key}'")
        cases.append(case)
    if not cases:
        raise LookupError(f"no eval cases in {cases_dir}; create them with: uv run python scripts/make_eval_cases.py")
    return cases


def score(commentary: dict[str, Any] | None, facts: dict[str, Any]) -> dict[str, Any]:
    """Independent scores of one commentary against the facts the model saw."""
    if commentary is None:
        return {"numbers": 0.0, "coverage": False, "grounding": False, "hypotheses_labelled": False}
    pool = fact_numbers(facts)
    texts = [str(commentary.get("headline", "")), str(commentary.get("overview", ""))]
    texts += [str(c) for c in commentary.get("data_caveats") or []]
    covered: dict[str, int] = {}
    grounded = labelled = True
    findings = {f["id"]: f for f in facts["findings"]}
    for item in commentary.get("items") or []:
        covered[item.get("finding_id")] = covered.get(item.get("finding_id"), 0) + 1
        texts += [str(item.get(k) or "") for k in ("title", "explanation", "recommended_action")]
        texts += [str(h.get("statement") or "") for h in item.get("hypotheses") or []]
        drivers = {(d["provider"], d["service"]) for d in findings.get(item.get("finding_id"), {}).get("drivers", [])}
        if any((d.get("provider"), d.get("service")) not in drivers for d in item.get("observed_drivers") or []):
            grounded = False
        if any(h.get("status") != HYPOTHESIS_STATUS for h in item.get("hypotheses") or []):
            labelled = False
    figures = [f for t in texts for f in extract_figures(t)]
    matched = sum(1 for f in figures if matches_any(f.value, pool, f.is_pct))
    return {
        "numbers": 1.0 if not figures else matched / len(figures),
        "coverage": set(covered) == set(findings) and all(n == 1 for n in covered.values()),
        "grounding": grounded,
        "hypotheses_labelled": labelled,
    }


def run_case(case: dict[str, Any], model: str, settings: Settings) -> dict[str, Any]:
    facts = facts_for_llm(case["facts"], synthetic=case.get("synthetic", True))
    prompt = load_prompt()
    tracker = UsageTracker(
        run_id=f"eval-{case['name']}",
        report_month=facts["report_month"],
        prompt_name=prompt.name,
        prompt_version=prompt.version,
        max_tokens=settings.llm_max_tokens_per_run,
        max_cost_usd=settings.llm_max_cost_usd_per_run,
    )
    client = LLMClient(
        model,
        tracker,
        max_output_tokens=settings.llm_max_output_tokens,
        offline_writer=make_offline_writer(facts, model) if is_offline(model) else None,
    )
    outcome = produce_verified_commentary(client, prompt, facts)
    scores = score(outcome.commentary, facts)
    passed = (
        outcome.status == "verified"
        and scores["numbers"] == 1.0
        and scores["coverage"]
        and scores["grounding"]
        and scores["hypotheses_labelled"]
    )
    return {
        "case": case["name"],
        "passed": passed,
        "status": outcome.status,
        "attempts": outcome.attempts,
        "findings": len(facts["findings"]),
        **scores,
        "tokens": tracker.tokens_used,
        "cost_usd": str(tracker.cost_used),
        "problems": outcome.verification.problems if outcome.verification else [outcome.reason],
    }


def run_evals(model: str, settings: Settings, cases_dir: Path = EVALS_DIR) -> dict[str, Any]:
    results = [run_case(case, model, settings) for case in load_cases(cases_dir)]
    passed = sum(r["passed"] for r in results)
    return {
        "model": model,
        "prompt_version": load_prompt().version,
        "cases": len(results),
        "passed": passed,
        "first_attempt": sum(r["status"] == "verified" and r["attempts"] == 1 for r in results),
        "cost_usd": str(sum((Decimal(r["cost_usd"]) for r in results), Decimal("0"))),
        "results": results,
    }
