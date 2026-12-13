"""Prompt management, output format and data minimization."""
from __future__ import annotations

import json
import re

import pytest

from finops_reporter.summarize import build_messages, load_prompt, offline_summary, parse_json
from finops_reporter.variance import find_variances


def test_prompt_has_version_and_sections():
    p = load_prompt()
    assert p.name == "variance_summary"
    assert re.fullmatch(r"\d+\.\d+\.\d+", p.version)
    assert "Use ONLY numbers" in p.system
    assert "FACTS.availability" in p.system                    # unavailable analyses are stated, not guessed
    assert "total_billed_cost" in p.system                     # billed and effective cost are kept apart
    assert "{{ facts_json }}" in p.user_template


def test_messages_embed_facts_and_feedback():
    p = load_prompt()
    facts = {"report_month": "2026-11", "findings": []}
    msgs = build_messages(p, facts)
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert '"report_month": "2026-11"' in msgs[1]["content"]
    assert "rejected" not in msgs[1]["content"]
    retry = build_messages(p, facts, feedback="- F1: wrong number")
    assert "F1: wrong number" in retry[1]["content"]


@pytest.mark.parametrize("raw", [
    '{"headline": "x", "items": []}',
    '```json\n{"headline": "x", "items": []}\n```',
    'Here you go:\n{"headline": "x", "items": []}\nThanks',
])
def test_parse_json_tolerates_wrappers(raw):
    assert parse_json(raw)["headline"] == "x"


def test_parse_json_rejects_non_json():
    with pytest.raises(ValueError):
        parse_json("I cannot help with that.")


def test_offline_output_shape():
    facts = {"report_month": "2026-11",
             "totals": {"total_cost": 100.0, "departments_actual": 90.0, "total_budget": 80.0,
                        "total_variance_amount": 10.0, "total_variance_pct": 12.5},
             "findings": [{"id": "F1", "kind": "over_budget", "department": "AI", "severity": "alert",
                           "actual_cost": 90.0, "budget": 80.0, "variance_amount": 10.0, "variance_pct": 12.5,
                           "prior_month_cost": 85.0, "mom_change_amount": 5.0, "mom_change_pct": 5.9,
                           "drivers": []}],
             "unallocated": {}}
    s = offline_summary(facts)
    assert set(s) == {"headline", "overview", "items", "data_caveats"}
    item = s["items"][0]
    assert set(item) == {"finding_id", "department", "kind", "title", "explanation", "recommended_action", "numbers"}
    assert item["numbers"]["variance_amount"] == 10.0


def test_no_identifiers_sent_to_llm(tiny_wh):
    """Data minimization: no account IDs, resource IDs, billing accounts or raw tags in the prompt."""
    res = find_variances(tiny_wh, "2026-11")
    msgs = build_messages(load_prompt(), res.facts())
    text = json.dumps(msgs)
    for forbidden in ("id-Acct A", "res-", "BA1", "GCP-BA", "business_unit", "TempeAI", "sub_account_id",
                      "resource_id", "billing_account"):
        assert forbidden not in text, forbidden
