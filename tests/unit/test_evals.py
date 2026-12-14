"""REQ-012 evaluation cases (AC-REQ-012-4): cases are current, the offline model passes all, the scorer works."""

from __future__ import annotations

import copy
import importlib.util
import json

from variancelens.config import EVALS_DIR, ROOT, Settings
from variancelens.explain.commentary import facts_for_llm, offline_commentary
from variancelens.explain.evals import load_cases, run_evals, score


def _generator():
    spec = importlib.util.spec_from_file_location("make_eval_cases", ROOT / "scripts" / "make_eval_cases.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_cases_match_the_generator() -> None:
    """The cases are SQL output on the sample, not hand-typed: regenerating gives the committed files."""
    built = {c["name"]: json.dumps(c, indent=2) + "\n" for c in _generator().build_cases()}
    committed = {p.stem: p.read_text(encoding="utf-8") for p in EVALS_DIR.glob("*.json")}
    assert built == committed


def test_cases_cover_the_situations() -> None:
    cases = {c["name"]: c["facts"] for c in load_cases()}
    kinds = {f["kind"] for facts in cases.values() for f in facts["findings"]}
    assert kinds == {"over_budget", "under_budget", "mom_swing", "unallocated", "daily_spike"}
    assert cases["sample-2026-11-billed"]["cost_metric"] == "BilledCost"
    assert cases["sample-2026-08-first-month"]["availability"]["month_over_month"]["available"] is False
    assert cases["sample-2026-10-correction-sensitive"]["corrections"] == [
        {"department": "Engineering", "amount": "-40.00"}
    ]
    assert all(not f["drivers"] for f in cases["sample-2026-11-unexplained"]["findings"])


def test_offline_model_passes_every_case_ac_req_012_4() -> None:
    """AC-REQ-012-4: numbers matched, findings covered, causes only from SQL drivers, for every case."""
    summary = run_evals("offline", Settings(llm_model="offline"))
    failed = [(r["case"], r["problems"]) for r in summary["results"] if not r["passed"]]
    assert failed == []
    assert summary["cases"] == summary["passed"] == summary["first_attempt"] == 5
    assert all(r["numbers"] == 1.0 and r["coverage"] and r["grounding"] for r in summary["results"])


def test_scorer_catches_what_it_scores() -> None:
    """The scores do not trust the verifier: an invented figure, a skipped finding and an invented driver count."""
    facts = facts_for_llm(load_cases()[3]["facts"])  # sample-2026-11-effective
    good = offline_commentary(facts)
    assert score(good, facts) == {"numbers": 1.0, "coverage": True, "grounding": True, "hypotheses_labelled": True}
    bad = copy.deepcopy(good)
    bad["headline"] += " Spend may reach $9,999.00."
    bad["items"] = bad["items"][1:]
    bad["items"][0]["observed_drivers"].append({"provider": "Google Cloud", "service": "BigQuery"})
    bad["items"][0]["hypotheses"][0]["status"] = "confirmed"
    scores = score(bad, facts)
    assert scores["numbers"] < 1.0
    assert (scores["coverage"], scores["grounding"], scores["hypotheses_labelled"]) == (False, False, False)
    assert score(None, facts)["coverage"] is False
