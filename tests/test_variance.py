"""Variance: SQL numbers equal a hand calculation; thresholds classify correctly."""
from __future__ import annotations

import copy

import pytest

from finops_reporter.config import thresholds
from finops_reporter.variance import classify, find_variances

from conftest import EXPECTED


def row(wh, month, dept):
    df = wh.query_df(f"SELECT * FROM finops_mart.mart_budget_variance "
                     f"WHERE billing_month = '{month}' AND department = '{dept}'")
    assert len(df) == 1
    return df.iloc[0]


def test_budget_variance_by_hand(tiny_wh):
    r = row(tiny_wh, "2026-11", "AI")
    actual = EXPECTED["2026-11"]["AI"]
    assert r.actual_cost == pytest.approx(round(actual, 2))
    assert r.budget == 180.0
    assert r.variance_amount == pytest.approx(round(actual - 180.0, 2))
    assert r.variance_pct == pytest.approx(round(100 * (actual - 180.0) / 180.0, 1))


def test_month_over_month_by_hand(tiny_wh):
    r = row(tiny_wh, "2026-11", "AI")
    prior = EXPECTED["2026-10"]["AI"]
    now = EXPECTED["2026-11"]["AI"]
    assert r.prior_month_cost == pytest.approx(round(prior, 2))
    assert r.mom_change_amount == pytest.approx(round(now - prior, 2), abs=0.01)
    assert r.mom_change_pct == pytest.approx(round(100 * (now - prior) / prior, 1), abs=0.05)


def test_department_with_budget_but_no_spend_is_listed(tiny_wh):
    r = row(tiny_wh, "2026-11", "SRE")
    assert r.actual_cost == 0
    assert r.variance_amount == -10.0
    assert r.variance_pct == -100.0


def test_unallocated_not_in_budget_table(tiny_wh):
    df = tiny_wh.query_df("SELECT department FROM finops_mart.mart_budget_variance")
    assert "Unallocated" not in set(df.department)


def test_drivers_rank_largest_change_first(tiny_wh):
    df = tiny_wh.query_df("SELECT * FROM finops_mart.mart_variance_drivers "
                          "WHERE billing_month = '2026-11' AND department = 'AI' ORDER BY change_rank")
    # EC2 +50 beats Vertex AI +10 (60 - 10 credits = 50 vs 40 last month)
    assert df.service_name.tolist() == ["Amazon Elastic Compute Cloud", "Vertex AI"]
    assert df.change_amount.tolist() == [50.0, 10.0]


# --------------------------------------------------------------------------- #
# Threshold logic (pure function)
# --------------------------------------------------------------------------- #
TH = thresholds()


@pytest.mark.parametrize("pct, amount, expected", [
    (10.0, 500.0, [("over_budget", "alert")]),     # exactly on both thresholds
    (9.9, 5000.0, []),                              # % too small
    (50.0, 499.0, []),                              # $ too small
    (-15.0, -500.0, [("under_budget", "notable")]),
    (-14.9, -5000.0, []),
])
def test_classify_budget_thresholds(pct, amount, expected):
    dept = {"variance_pct": pct, "variance_amount": amount, "mom_change_pct": 0.0, "mom_change_amount": 0.0}
    assert classify(dept, TH) == expected


def test_classify_mom_swing_only_when_inside_budget():
    dept = {"variance_pct": 2.0, "variance_amount": 300.0, "mom_change_pct": 30.0, "mom_change_amount": 2000.0}
    assert classify(dept, TH) == [("mom_swing", "notable")]
    dept.update(variance_pct=20.0, variance_amount=3000.0)
    assert classify(dept, TH) == [("over_budget", "alert")]


def test_classify_missing_budget():
    assert classify({"variance_pct": None, "variance_amount": None,
                     "mom_change_pct": None, "mom_change_amount": None}, TH) == []


def test_find_variances_on_tiny_data(tiny_wh):
    th = copy.deepcopy(TH)
    th["budget_variance"]["over_budget"]["min_amount"] = 10      # tiny dataset, tiny dollars
    th["budget_variance"]["under_budget"]["min_amount"] = 5
    th["unallocated"]["max_pct_of_total"] = 3.0
    res = find_variances(tiny_wh, "2026-11", th)
    kinds = {(f.kind, f.department) for f in res.findings}
    assert ("over_budget", "AI") in kinds          # 215.91 vs 180 = +19.9%
    assert ("under_budget", "Engineering") in kinds  # 43.18 vs 60 = -28.0%
    assert ("under_budget", "SRE") in kinds
    assert ("unallocated", "Unallocated") in kinds   # 20 / 495 = 4.0%
    assert [f.id for f in res.findings] == [f"F{i}" for i in range(1, len(res.findings) + 1)]
    assert res.findings[0].severity == "alert"
