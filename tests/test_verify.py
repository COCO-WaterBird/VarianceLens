"""verify.py: the gate between the LLM and the reader."""
from __future__ import annotations

import copy

import pytest

from finops_reporter.summarize import offline_summary
from finops_reporter.verify import extract_numbers, verify_summary

FACTS = {
    "report_month": "2026-11",
    "currency": "USD",
    "totals": {"total_cost": 291525.68, "departments_actual": 269720.19, "total_budget": 255700.0,
               "total_variance_amount": 14020.19, "total_variance_pct": 5.5},
    "departments": [],
    "findings": [
        {"id": "F1", "kind": "over_budget", "department": "AI", "severity": "alert",
         "actual_cost": 41502.36, "budget": 30800.0, "variance_amount": 10702.36, "variance_pct": 34.7,
         "prior_month_cost": 29388.84, "mom_change_amount": 12113.52, "mom_change_pct": 41.2,
         "drivers": [{"provider": "Google Cloud", "service": "Vertex AI", "category": "AI and Machine Learning",
                      "cost": 15968.83, "prior_cost": 7085.61, "change_amount": 8883.22, "change_pct": 125.4}]},
        {"id": "F2", "kind": "under_budget", "department": "Engineering", "severity": "notable",
         "actual_cost": 52298.68, "budget": 66700.0, "variance_amount": -14401.32, "variance_pct": -21.6,
         "prior_month_cost": 64011.31, "mom_change_amount": -11712.63, "mom_change_pct": -18.3,
         "drivers": [{"provider": "Google Cloud", "service": "Cloud SQL", "category": "Databases",
                      "cost": 1229.0, "prior_cost": 12072.36, "change_amount": -10843.36, "change_pct": -89.8}]},
        {"id": "F3", "kind": "daily_spike", "department": "IT", "severity": "alert",
         "day_cost": 10747.59, "trailing_mean": 473.71, "excess_cost": 10273.88, "z_score": 202.94,
         "drivers": [], "context": {"date": "2026-11-17"}},
    ],
    "unallocated": {"unallocated_cost": 21805.48, "unallocated_pct": 7.5, "top_sources": []},
}


@pytest.fixture()
def good():
    return offline_summary(FACTS)


def test_offline_summary_passes(good):
    res = verify_summary(good, FACTS)
    assert res.passed, res.problems
    assert res.numbers_checked > 20
    assert res.numbers_matched == res.numbers_checked


def test_changed_structured_number_fails(good):
    good["items"][0]["numbers"]["variance_amount"] = 11000.00
    res = verify_summary(good, FACTS)
    assert not res.passed
    assert any("numbers.variance_amount" in p for p in res.problems)


def test_invented_number_in_text_fails(good):
    good["items"][0]["explanation"] += " About $3,000.00 of this was a one-off."
    res = verify_summary(good, FACTS)
    assert not res.passed
    assert any("$3,000.00" in p for p in res.problems)


def test_computed_number_fails(good):
    # 41502.36 - 29388.84 = 12113.52 is in FACTS, but the AI+Engineering sum is not
    good["overview"] = "AI and Engineering together spent $93,801.04."
    assert not verify_summary(good, FACTS).passed


def test_number_from_another_finding_in_structured_field_fails(good):
    good["items"][0]["numbers"]["actual_cost"] = 52298.68     # Engineering's actual, not AI's
    assert not verify_summary(good, FACTS).passed


def test_missing_finding_fails(good):
    good["items"] = good["items"][:-1]
    res = verify_summary(good, FACTS)
    assert not res.passed
    assert any("F3" in p and "not covered" in p for p in res.problems)


def test_duplicate_or_unknown_finding_fails(good):
    dup = copy.deepcopy(good)
    dup["items"].append(copy.deepcopy(dup["items"][0]))
    assert not verify_summary(dup, FACTS).passed
    unknown = copy.deepcopy(good)
    unknown["items"][0]["finding_id"] = "F9"
    assert not verify_summary(unknown, FACTS).passed


def test_wrong_department_fails(good):
    good["items"][0]["department"] = "Data"
    assert not verify_summary(good, FACTS).passed


def test_missing_fields_fail():
    assert not verify_summary({"items": []}, FACTS).passed
    assert not verify_summary("not a dict", FACTS).passed


def test_tolerance_half_percent(good):
    # 0.4% off -> accepted; 0.6% off -> rejected
    good["items"][0]["numbers"]["variance_amount"] = round(10702.36 * 1.004, 2)
    assert verify_summary(good, FACTS).passed
    good["items"][0]["numbers"]["variance_amount"] = round(10702.36 * 1.006, 2)
    assert not verify_summary(good, FACTS).passed


def test_sign_insensitive_and_k_suffix(good):
    good["overview"] = "Engineering came in $14,401.32 under budget; AI was about $10.7k over."
    assert verify_summary(good, FACTS).passed


def test_percentage_rounding(good):
    good["overview"] = "AI was 34.7% over budget."
    assert verify_summary(good, FACTS).passed
    good["overview"] = "AI was 35% over budget."     # rounded to integer: not allowed
    assert not verify_summary(good, FACTS).passed


@pytest.mark.parametrize("text, expected", [
    ("On 2026-11-17 IT spent $10,747.59.", [10747.59]),
    ("In November 2026 spend rose 12.5%.", [12.5]),
    ("Nov 17, 2026: the A100 and L4 GPUs ran for 3 days.", []),
    ("F1 and F2 are covered.", []),
    ("Spend was $1.2M, up 300 from 2025.", [1_200_000.0, 300.0]),
    ("A drop of -$500.00", [-500.0]),
])
def test_extract_numbers(text, expected):
    assert [n.value for n in extract_numbers(text)] == pytest.approx(expected)
