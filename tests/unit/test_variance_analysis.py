"""REQ-009 Variance Analysis: mart_budget_variance, mart_variance_drivers, period queries and the facts.

The hand fixture (department A and B, 2026-09..11) is small enough that every
expected value below is worked out by hand in the comments; the sample tests
check the injected anomalies of data/sample/known_anomalies.json.
"""

from __future__ import annotations

import csv
import dataclasses
import json
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.ingest.load import load_sample
from variancelens.transform.allocate import allocation_context, parse_rules
from variancelens.transform.models import MODELS, build_models
from variancelens.variance.analysis import (
    ReconciliationError,
    Thresholds,
    classify,
    find_variances,
    load_thresholds,
    period_over_period,
    shift_month,
)
from variancelens.warehouse import DuckDBWarehouse

RULES = parse_rules(
    {
        "version": "t1",
        "departments": ["A", "B"],
        "rules": [
            {"name": "sub-a", "department": "A", "when": {"sub_account_name": {"equals": "Sub A"}}},
            {"name": "sub-b", "department": "B", "when": {"sub_account_name": {"equals": "Sub B"}}},
        ],
    }
)
FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory", "ChargeClass",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName", "SubAccountName",
    "BilledCost", "EffectiveCost",
]  # fmt: skip
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip


def period(month: str) -> list[str]:
    nxt = shift_month(month, 1)
    return [f"{month}-01T00:00:00Z", f"{nxt}-01T00:00:00Z"]


def line(line_id, month, sub, service, billed, effective, charge_class="", charge_day=None) -> list[str]:
    day = charge_day or f"{month}-02"
    return [line_id, "USD", *period(month), "Usage", charge_class, f"{day}T00:00:00Z", f"{day}T01:00:00Z",
            "Google Cloud", "Compute", service, sub, billed, effective]  # fmt: skip


# A: EffectiveCost Sep 1000, Oct 1000, Nov 1150 (+ a -20 correction for an October charge);
#    BilledCost Sep 1000, Oct 1000, Nov 1200 (+ the same -20 correction). Budget Nov 1000.
# B: 300 in Sep, nothing in Oct, 500 in Nov (both metrics); no budget.
HAND = [
    line("A1", "2026-09", "Sub A", "Compute Engine", "1000.00", "1000.00"),
    line("A2", "2026-10", "Sub A", "Compute Engine", "1000.00", "1000.00"),
    line("A3", "2026-11", "Sub A", "Compute Engine", "1200.00", "1150.00"),
    line("A4", "2026-11", "Sub A", "Compute Engine", "-20.00", "-20.00", "Correction", "2026-10-15"),
    line("B1", "2026-09", "Sub B", "Cloud Run", "300.00", "300.00"),
    line("B2", "2026-11", "Sub B", "Cloud Run", "500.00", "500.00"),
]
HAND_GCP = [["BA-G", "202609", "regular", "BigQuery", *period("2026-09"), "10.00", "0", "USD"]]  # Unallocated


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def build(directory: Path, focus: list[list[str]], budget: list[list[str]]) -> DuckDBWarehouse:
    write_csv(directory / "focus_billing.csv", FOCUS_HEADER, focus)
    write_csv(directory / "gcp_billing_export.csv", GCP_HEADER, HAND_GCP)
    write_csv(directory / "budget.csv", ["department", "month", "budget_usd"], budget)
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, directory)
    models = tuple(
        dataclasses.replace(m, context=lambda w: allocation_context(w, RULES)) if m.context is allocation_context else m
        for m in MODELS
    )
    build_models(wh, models)
    return wh


@pytest.fixture()
def hand_wh(tmp_path: Path):
    wh = build(tmp_path, HAND, [["A", "2026-11", "1000.00"]])
    yield wh
    wh.close()


@pytest.fixture(scope="module")
def sample_wh():
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    yield wh
    wh.close()


def department(facts: dict, name: str) -> dict:
    (found,) = [d for d in facts["departments"] if d["department"] == name]
    return found


def test_budget_variance_by_hand_and_metric_named_ac_req_009_1(hand_wh: DuckDBWarehouse) -> None:
    """AC-REQ-009-1: actual $1,150 vs budget $1,000 -> $150.00 and 15.0%; the facts name the cost metric."""
    facts = find_variances(hand_wh, "2026-11", "EffectiveCost")
    assert facts["cost_metric"] == "EffectiveCost"
    a = department(facts, "A")
    assert (a["actual_cost"], a["budget"], a["variance_amount"], a["variance_pct"]) == (
        "1150.00", "1000.00", "150.00", "15.0"
    )  # fmt: skip


def test_metric_switch_changes_figures_and_label_ac_req_009_1(hand_wh: DuckDBWarehouse) -> None:
    """AC-REQ-009-1: BilledCost gives A 1,200 vs 1,000 -> $200.00 and 20.0%, labelled BilledCost."""
    facts = find_variances(hand_wh, "2026-11", "BilledCost")
    assert facts["cost_metric"] == "BilledCost"
    a = department(facts, "A")
    assert (a["actual_cost"], a["variance_amount"], a["variance_pct"]) == ("1200.00", "200.00", "20.0")
    with pytest.raises(ValueError, match="not one of"):
        find_variances(hand_wh, "2026-11", "ListCost")


def test_month_over_month_by_hand_ac_req_009_2(hand_wh: DuckDBWarehouse) -> None:
    """AC-REQ-009-2: this month $1,200 and last month $1,000 -> $200.00 and 20.0% (A, BilledCost)."""
    a = department(find_variances(hand_wh, "2026-11", "BilledCost"), "A")
    assert (a["prior_month_cost"], a["mom_change_amount"], a["mom_change_pct"]) == ("1000.00", "200.00", "20.0")


def test_missing_month_gives_zero_prior_not_an_older_month_ac_req_009_2(hand_wh: DuckDBWarehouse) -> None:
    """AC-REQ-009-2: B has cost in 2026-09 and 2026-11, none in 2026-10: the 2026-11 prior cost is 0.00."""
    b = department(find_variances(hand_wh, "2026-11"), "B")
    assert (b["actual_cost"], b["prior_month_cost"], b["mom_change_amount"], b["mom_change_pct"]) == (
        "500.00", "0.00", "500.00", None  # no percentage of a zero base
    )  # fmt: skip
    october = department(find_variances(hand_wh, "2026-10"), "B")
    assert (october["actual_cost"], october["prior_month_cost"]) == ("0.00", "300.00")


def test_no_earlier_month_is_unavailable_with_reason_ac_req_009_2(hand_wh: DuckDBWarehouse) -> None:
    """AC-REQ-009-2: the first month in the data has no comparison; the facts say why."""
    facts = find_variances(hand_wh, "2026-09")
    assert facts["availability"]["month_over_month"] == {
        "available": False,
        "reason": "no billing data before 2026-09",
    }
    assert department(facts, "A")["prior_month_cost"] is None
    assert facts["availability"]["budget_variance"] == {"available": False, "reason": "no budget rows for 2026-09"}


TH = Thresholds(
    version="t",
    over_pct=Decimal("10"),
    over_amount=Decimal("500"),
    under_pct=Decimal("15"),
    under_amount=Decimal("500"),
    mom_pct=Decimal("25"),
    mom_amount=Decimal("1000"),
    unallocated_max_pct=Decimal("5"),
    drivers_per_department=3,
)


@pytest.mark.parametrize(
    ("pct", "amount", "expected"),
    [
        ("12", "300", []),  # percentage met, amount not
        ("12", "600", [("over_budget", "alert")]),
        ("10", "500", [("over_budget", "alert")]),  # exactly on both
        ("9.9", "5000", []),  # amount met, percentage not
        ("-16", "-600", [("under_budget", "notable")]),
        ("-16", "-400", []),
    ],
)
def test_flag_needs_both_percentage_and_amount_ac_req_009_3(pct: str, amount: str, expected: list) -> None:
    """AC-REQ-009-3: with 10% and $500, 12% / $300 is not flagged and 12% / $600 is."""
    row = {"variance_pct": Decimal(pct), "variance_amount": Decimal(amount)}
    assert classify(row, TH) == expected


def test_month_over_month_swing_needs_both_too() -> None:
    row = {"variance_pct": None, "variance_amount": None}
    assert classify({**row, "mom_change_pct": Decimal("30"), "mom_change_amount": Decimal("900")}, TH) == []
    assert classify({**row, "mom_change_pct": Decimal("-30"), "mom_change_amount": Decimal("-1000")}, TH) == [
        ("mom_swing", "notable")
    ]


# Quarterly fixture, 2026-01..06. A: Compute Engine 100 a month in Q1, 120 in Q2; Cloud Run 50 then 40.
# Q1 450 -> Q2 480: +30.00, 6.7%. Drivers: Compute Engine +60.00 (20.0%), Cloud Run -30.00 (-20.0%).
# B: Cloud Storage 200 a month throughout -> no change, so no driver.
QUARTERS = [
    line(f"{s}{m}", f"2026-0{m}", sub, service, cost, cost)
    for m in range(1, 7)
    for s, sub, service, cost in (
        ("C", "Sub A", "Compute Engine", "100.00" if m <= 3 else "120.00"),
        ("R", "Sub A", "Cloud Run", "50.00" if m <= 3 else "40.00"),
        ("S", "Sub B", "Cloud Storage", "200.00"),
    )
]


def test_period_over_period_quarters_by_hand_ac_req_009_4(tmp_path: Path) -> None:
    """AC-REQ-009-4: two quarters: change per department and top drivers by service equal the hand values."""
    wh = build(tmp_path, QUARTERS, [["A", "2026-06", "160.00"]])
    try:
        result = period_over_period(wh, "2026-06", months=3)
    finally:
        wh.close()
    assert result["current_period"] == {"first_month": "2026-04", "last_month": "2026-06"}
    assert result["prior_period"] == {"first_month": "2026-01", "last_month": "2026-03"}
    assert result["cost_metric"] == "EffectiveCost"
    rows = {d["department"]: (d["current_cost"], d["prior_cost"], d["change_amount"], d["change_pct"])
            for d in result["departments"]}  # fmt: skip
    # the GCP line (10.00, 2026-09) is outside both quarters
    assert rows == {
        "A": ("480.00", "450.00", "30.00", "6.7"),
        "B": ("600.00", "600.00", "0.00", "0.0"),
        "(all departments)": ("1080.00", "1050.00", "30.00", "2.9"),
    }
    assert [(d["service"], d["change_amount"], d["change_pct"]) for d in result["drivers"]["A"]] == [
        ("Compute Engine", "60.00", "20.0"),
        ("Cloud Run", "-30.00", "-20.0"),
    ]
    assert "B" not in result["drivers"]


def test_period_before_the_data_is_unavailable(tmp_path: Path) -> None:
    wh = build(tmp_path, QUARTERS, [["A", "2026-06", "160.00"]])
    try:
        result = period_over_period(wh, "2026-04", months=3)  # prior window would start 2025-11
    finally:
        wh.close()
    assert result["available"] is False
    assert result["reason"].startswith("the data starts in 2026-01")


def test_correction_excluded_from_variance_and_shown_separately(hand_wh: DuckDBWarehouse) -> None:
    """G-11: A's -20 correction (an October charge billed in November) is not a November variance."""
    facts = find_variances(hand_wh, "2026-11")
    assert department(facts, "A")["actual_cost"] == "1150.00"
    assert department(facts, "A")["correction_cost"] == "-20.00"
    assert facts["corrections"] == [{"department": "A", "amount": "-20.00"}]
    # Reconciled: total 1630.00 = current period 1650.00 (A 1150 + B 500) + corrections -20.00
    assert (facts["totals"]["total_cost"], facts["totals"]["current_period_cost"], facts["totals"]["corrections"]) == (
        "1630.00", "1650.00", "-20.00"
    )  # fmt: skip


@pytest.mark.parametrize("metric", ["EffectiveCost", "BilledCost"])
def test_report_total_equals_staged_total_ac_req_006_3(sample_wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-006-3: the grand total in the facts equals the staged total within 0.01, per metric."""
    column = {"EffectiveCost": "effective_cost", "BilledCost": "billed_cost"}[metric]
    for month in ("2026-08", "2026-09", "2026-10", "2026-11"):
        staged = sample_wh.query(
            f"SELECT SUM({column}) FROM {sample_wh.table('stg_billing')} WHERE billing_month = '{month}'"
        )[0][0]
        reported = Decimal(find_variances(sample_wh, month, metric)["totals"]["total_cost"])
        assert abs(reported - staged) < Decimal("0.01"), month


def test_report_total_that_does_not_reconcile_is_refused_ac_req_006_3(hand_wh: DuckDBWarehouse) -> None:
    hand_wh.execute(
        f"UPDATE {hand_wh.table('mart_department_monthly')} SET total_cost = total_cost + 0.01 "
        f"WHERE department = 'A' AND billing_month = '2026-11' AND cost_metric = 'EffectiveCost'"
    )
    with pytest.raises(ReconciliationError, match="reported total 1630.01 USD != staged total 1630.00 USD"):
        find_variances(hand_wh, "2026-11")


def test_sample_detects_the_injected_anomalies_only(sample_wh: DuckDBWarehouse) -> None:
    """known_anomalies.json: Marketing over budget and the SRE daily spike in 2026-11 are the only findings
    besides the unallocated share (AC-REQ-010-4 for the spike)."""
    found = {
        (month, f["department"], f["kind"])
        for month in ("2026-08", "2026-09", "2026-10", "2026-11")
        for f in find_variances(sample_wh, month)["findings"]
        if f["kind"] != "unallocated"
    }
    assert found == {("2026-11", "Marketing", "over_budget"), ("2026-11", "SRE", "daily_spike")}
    facts = find_variances(sample_wh, "2026-11")
    (marketing,) = [f for f in facts["findings"] if f["department"] == "Marketing"]
    assert (marketing["actual_cost"], marketing["budget"], marketing["variance_amount"], marketing["variance_pct"]) == (
        "627.26", "410.00", "217.26", "53.0"
    )  # fmt: skip
    assert [(d["service"], d["change_amount"]) for d in marketing["drivers"]] == [("Cloud Run", "225.20")]


def test_sample_unallocated_share_is_reported_every_month(sample_wh: DuckDBWarehouse) -> None:
    """Unallocated (tax and the untagged sandbox) is above the 5% hygiene threshold in every sample month."""
    for month in ("2026-08", "2026-09", "2026-10", "2026-11"):
        facts = find_variances(sample_wh, month)
        assert Decimal(facts["unallocated"]["share_pct"]) > Decimal("5.0"), month
        assert [f["kind"] for f in facts["findings"]].count("unallocated") == 1


def test_sample_correction_is_not_a_variance(sample_wh: DuckDBWarehouse) -> None:
    """known_anomalies.json not_anomalies: the Engineering correction in 2026-10 is shown, not flagged."""
    facts = find_variances(sample_wh, "2026-10")
    assert facts["corrections"] == [{"department": "Engineering", "amount": "-40.00"}]
    assert not [f for f in facts["findings"] if f["department"] == "Engineering"]


def test_facts_carry_no_identifiers(sample_wh: DuckDBWarehouse) -> None:
    """Invariant: aggregates and names only; no account, project, resource or line ids, no tags."""
    text = json.dumps(find_variances(sample_wh, "2026-11")) + json.dumps(period_over_period(sample_wh, "2026-11", 2))
    for identifier in ("BA-SAMPLE", "proj-sample", "projects/", "L000", "business_unit", "INV-"):
        assert identifier not in text


def test_committed_thresholds_file_loads() -> None:
    th = load_thresholds()
    assert th.version == "3"
    assert (th.over_pct, th.over_amount) == (Decimal("10.0"), Decimal("100"))
    assert (th.forecast_run_rate_days, th.forecast_trailing_months) == (7, 3)


def test_shift_month() -> None:
    assert [shift_month("2026-01", n) for n in (-1, 0, 1, 12)] == ["2025-12", "2026-01", "2026-02", "2027-01"]


def test_cli_variance_prints_facts_and_blocks_on_failed_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("VARIANCELENS_COST_METRIC", "BilledCost")
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    capsys.readouterr()
    assert pipeline.main(["variance", "--month", "2026-11"]) == pipeline.EXIT_OK
    facts = json.loads(capsys.readouterr().out)
    assert facts["cost_metric"] == "BilledCost" and facts["report_month"] == "2026-11"

    wh = DuckDBWarehouse(tmp_path / "local.duckdb")
    # a November line lost from staging after the marts were built: the reported total no longer reconciles
    stg = wh.table("stg_billing")
    wh.execute(f"DELETE FROM {stg} WHERE line_id = (SELECT MIN(line_id) FROM {stg} WHERE billing_month = '2026-11')")
    wh.close()
    assert pipeline.main(["variance", "--month", "2026-11"]) == pipeline.EXIT_DQ
    assert capsys.readouterr().out == ""
