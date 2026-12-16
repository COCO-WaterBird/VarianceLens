"""REQ-017 Cost Forecasting: mart_forecast and the forecast command, AC-REQ-017-1..4.

A fixture with its own rules: departments A and B, one shared pool Platform
(proportional to direct cost), and Unallocated. August to October are complete
months (one line covering the whole month per department); November is in
progress (billing period 30 days, charges up to 10 November); December has only
a purchase, so no daily usage. Every expected value is worked out by hand:

November, both metrics the same:
* A: 100/day on 1..10 Nov (daily usage) and a 50.00 purchase on 1 Nov.
  Direct to date 1,050. Run rate over the last 7 days (4..10 Nov) 100/day.
* B: 50/day on 4..10 Nov. Direct to date 350. Run rate 350 / 7 = 50/day (its
  month-to-date mean would be 35/day: the window matters).
* Platform: 14/day on 1..10 Nov. 140 to date, spread 1,050 : 350 = 3 : 1, so
  A 105 and B 35. Its projection 14 x 20 = 280 splits A 210, B 70.
* Unallocated: a -20.00 correction for an earlier period: not current-period
  cost, not extrapolated. Cost to date 0.
* 20 days remain. A: 1,155 + 2,000 + 210 = 3,365 against a 3,000 budget:
  +365 (12.2%), flagged (both 10% and $100 met). B: 385 + 1,000 + 70 = 1,455
  against 1,500: -45 (-3.0%), not flagged.
* Total 4,820 = cost to date 1,540 + 20 x (100 + 50 + 14) run rate.
Trailing mean of November: A (900 + 1,200 + 1,500) / 3 = 1,200; B 300;
Unallocated (10 + 0 + 0) / 3 = 3.33.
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
from variancelens.schemas import stamp, validator
from variancelens.transform.allocate import allocation_context, parse_rules
from variancelens.transform.models import MODELS, build_models
from variancelens.variance.analysis import forecast_context
from variancelens.variance.forecast import forecast
from variancelens.warehouse import DuckDBWarehouse

RULES = {
    "version": "f1",
    "departments": ["A", "B"],
    "shared_costs": {"pool": "Platform", "method": "proportional_to_direct"},
    "unallocated_label": "Unallocated",
    "rules": [
        {"name": "platform-network", "department": "Platform", "when": {"service_category": {"equals": "Networking"}}},
        {"name": "sub-a", "department": "A", "when": {"sub_account_name": {"equals": "Sub A"}}},
        {"name": "sub-b", "department": "B", "when": {"sub_account_name": {"equals": "Sub B"}}},
    ],
}
FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory", "ChargeClass",
    "ChargeFrequency", "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName",
    "SubAccountName", "BilledCost", "EffectiveCost",
]  # fmt: skip
PERIODS = {
    "2026-08": ("2026-08-01T00:00:00Z", "2026-09-01T00:00:00Z"),
    "2026-09": ("2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z"),
    "2026-10": ("2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"),
    "2026-11": ("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"),
    "2026-12": ("2026-12-01T00:00:00Z", "2027-01-01T00:00:00Z"),
}


def row(line_id, month, category, frequency, start, end, service_category, sub, cost, charge_class=""):
    service = "Compute Engine" if service_category == "Compute" else "Cloud VPC"
    return [line_id, "USD", *PERIODS[month], category, charge_class, frequency, start, end, "Google Cloud",
            service_category, service, sub, cost, cost]  # fmt: skip


def whole_month(line_id: str, month: str, sub: str, cost: str) -> list[str]:
    return row(line_id, month, "Usage", "Recurring", *PERIODS[month], "Compute", sub, cost)


def daily(line_id: str, day: int, service_category: str, sub: str, cost: str) -> list[str]:
    start = f"2026-11-{day:02d}T00:00:00Z"
    end = f"2026-11-{day + 1:02d}T00:00:00Z"
    return row(line_id, "2026-11", "Usage", "Usage-Based", start, end, service_category, sub, cost)


LINES = [
    whole_month("A8", "2026-08", "Sub A", "900.00"),
    whole_month("A9", "2026-09", "Sub A", "1200.00"),
    whole_month("A10", "2026-10", "Sub A", "1500.00"),
    whole_month("B8", "2026-08", "Sub B", "300.00"),
    whole_month("B9", "2026-09", "Sub B", "300.00"),
    whole_month("B10", "2026-10", "Sub B", "300.00"),
    *[daily(f"AN{d}", d, "Compute", "Sub A", "100.00") for d in range(1, 11)],
    *[daily(f"BN{d}", d, "Compute", "Sub B", "50.00") for d in range(4, 11)],
    *[daily(f"PN{d}", d, "Networking", "Sub P", "14.00") for d in range(1, 11)],
    row("AFEE", "2026-11", "Purchase", "One-Time", "2026-11-01T00:00:00Z", "2026-11-01T01:00:00Z", "Compute",
        "Sub A", "50.00"),
    row("XCOR", "2026-11", "Usage", "Usage-Based", "2026-10-20T00:00:00Z", "2026-10-21T00:00:00Z", "Compute",
        "Sub X", "-20.00", "Correction"),
    row("ADEC", "2026-12", "Purchase", "One-Time", "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z", "Compute",
        "Sub A", "40.00"),
]  # fmt: skip
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
GCP = [["BA-G", "202608", "regular", "BigQuery", "2026-08-01T00:00:00Z", "2026-09-01T00:00:00Z", "10.00", "0", "USD"]]
BUDGET = [["A", "2026-11", "3000.00"], ["B", "2026-11", "1500.00"]]

COLUMNS = [
    "department", "forecast_status", "cost_to_date", "daily_run_rate", "projected_direct_cost",
    "projected_shared_cost", "forecast_cost", "budget", "forecast_variance_amount", "forecast_variance_pct",
    "trailing_mean_cost", "trailing_months",
]  # fmt: skip


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def build(tmp_path: Path, run_rate_days: int | None = None) -> DuckDBWarehouse:
    write_csv(tmp_path / "focus_billing.csv", FOCUS_HEADER, LINES)
    write_csv(tmp_path / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(tmp_path / "budget.csv", ["department", "month", "budget_usd"], BUDGET)
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse, tmp_path)
    rules = parse_rules(RULES)

    def context(model):
        if model.context is allocation_context:
            return dataclasses.replace(model, context=lambda w, r=rules: allocation_context(w, r))
        if model.context is forecast_context and run_rate_days is not None:
            return dataclasses.replace(model, context=lambda w: {**forecast_context(w), "run_rate_days": run_rate_days})
        return model

    build_models(warehouse, tuple(context(m) for m in MODELS))
    return warehouse


@pytest.fixture()
def wh(tmp_path: Path):
    warehouse = build(tmp_path)
    yield warehouse
    warehouse.close()


def mart(wh: DuckDBWarehouse, month: str, metric: str = "BilledCost") -> dict[str, dict]:
    rows = wh.query(
        f"SELECT {', '.join(COLUMNS)} FROM {wh.table('mart_forecast')} "
        f"WHERE billing_month = '{month}' AND cost_metric = '{metric}' ORDER BY department"
    )
    return {r[0]: dict(zip(COLUMNS[1:], r[1:], strict=True)) for r in rows}


def d(value: str) -> Decimal:
    return Decimal(value)


# --------------------------------------------------------------------------- AC-REQ-017-1
@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_run_rate_forecast_by_hand_ac_req_017_1(wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-017-1: cost to date + trailing-7-day run rate x 20 days left, against the budget."""
    rows = mart(wh, "2026-11", metric)
    assert rows["A"] == {
        "forecast_status": "forecast",
        "cost_to_date": d("1155"),
        "daily_run_rate": d("100"),
        "projected_direct_cost": d("2000"),
        "projected_shared_cost": d("210"),
        "forecast_cost": d("3365"),
        "budget": d("3000"),
        "forecast_variance_amount": d("365"),
        "forecast_variance_pct": d("12.2"),
        "trailing_mean_cost": d("1200"),
        "trailing_months": 3,
    }
    assert rows["B"]["daily_run_rate"] == d("50")  # last 7 days, not the month-to-date mean of 35
    assert rows["B"]["forecast_cost"] == d("1455")
    assert rows["B"]["forecast_variance_pct"] == d("-3.0")
    calendar = wh.query(
        f"SELECT DISTINCT CAST(as_of_date AS VARCHAR), days_in_month, days_elapsed, run_rate_days, remaining_days "
        f"FROM {wh.table('mart_forecast')} WHERE billing_month = '2026-11' AND cost_metric = '{metric}'"
    )
    assert calendar == [("2026-11-10", 30, 10, 7, 20)]


def test_run_rate_window_is_shorter_early_in_the_month_ac_req_017_1(tmp_path: Path) -> None:
    """AC-REQ-017-1: a window longer than the days elapsed uses the days elapsed (B: 350 / 10 = 35/day)."""
    warehouse = build(tmp_path, run_rate_days=14)
    try:
        rows = mart(warehouse, "2026-11")
        assert rows["B"]["daily_run_rate"] == d("35")
        assert rows["B"]["projected_direct_cost"] == d("700")
        assert rows["A"]["projected_direct_cost"] == d("2000")
    finally:
        warehouse.close()


# --------------------------------------------------------------------------- AC-REQ-017-2
def test_shared_pool_projection_and_conservation_ac_req_017_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-017-2: the pool's projection splits 3:1; the total is cost to date + every run rate x 20."""
    rows = mart(wh, "2026-11")
    assert (rows["A"]["projected_shared_cost"], rows["B"]["projected_shared_cost"]) == (d("210"), d("70"))
    assert "Platform" not in rows  # a spread pool has no row of its own
    total = wh.query(
        f"SELECT SUM(cost_to_date), SUM(forecast_cost) FROM {wh.table('mart_forecast')} "
        f"WHERE billing_month = '2026-11' AND cost_metric = 'EffectiveCost'"
    )
    assert total == [(d("1540"), d("4820"))]


def test_corrections_and_fees_are_not_extrapolated_ac_req_017_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-017-2: the -20 correction stays out; A's 50 purchase is counted once, never projected."""
    rows = mart(wh, "2026-11")
    assert rows["Unallocated"]["cost_to_date"] == d("0")
    assert rows["Unallocated"]["projected_direct_cost"] == d("0")
    assert rows["Unallocated"]["forecast_cost"] == d("0")
    assert rows["A"]["daily_run_rate"] == d("100")


# --------------------------------------------------------------------------- AC-REQ-017-3
def test_trailing_mean_ac_req_017_3(wh: DuckDBWarehouse) -> None:
    """AC-REQ-017-3: mean of up to 3 previous months; the first month has none."""
    november = mart(wh, "2026-11")
    assert (november["B"]["trailing_mean_cost"], november["B"]["trailing_months"]) == (d("300"), 3)
    assert november["Unallocated"]["trailing_mean_cost"] == d("3.33")
    september = mart(wh, "2026-09")
    assert (september["A"]["trailing_mean_cost"], september["A"]["trailing_months"]) == (d("900"), 1)
    august = mart(wh, "2026-08")
    assert (august["A"]["trailing_mean_cost"], august["A"]["trailing_months"]) == (None, 0)


# --------------------------------------------------------------------------- AC-REQ-017-4
def test_complete_and_no_usage_months_have_no_forecast_ac_req_017_4(wh: DuckDBWarehouse) -> None:
    """AC-REQ-017-4: October is complete, December has no daily usage: no forecast, with the reason."""
    october = mart(wh, "2026-10")
    assert {r["forecast_status"] for r in october.values()} == {"complete"}
    assert {r["forecast_cost"] for r in october.values()} == {None}
    december = mart(wh, "2026-12")
    assert {r["forecast_status"] for r in december.values()} == {"no_daily_usage"}
    facts = forecast(wh, "2026-10", "BilledCost")
    assert facts["forecast"] == {
        "available": False,
        "reason": "2026-10 is complete: its charges cover the billing period, so the actuals are final (see variance)",
    }
    assert (facts["total"], facts["departments"], facts["flagged"]) == (None, [], [])
    assert forecast(wh, "2026-12", "BilledCost")["forecast"]["reason"].startswith("2026-12 has no daily usage")


def test_forecast_facts_flag_and_name_the_metric_ac_req_017_1_ac_req_017_4(wh: DuckDBWarehouse) -> None:
    """AC-REQ-017-1/4: A flagged (12.2%, $365), B not; totals from SQL; metric named; schema valid."""
    facts = forecast(wh, "2026-11", "EffectiveCost")
    assert facts["cost_metric"] == "EffectiveCost"
    assert facts["calendar"] == {
        "as_of_date": "2026-11-10",
        "days_in_month": 30,
        "days_elapsed": 10,
        "remaining_days": 20,
        "run_rate_days": 7,
    }
    assert facts["total"] == {
        "cost_to_date": "1540.00",
        "forecast_cost": "4820.00",
        "budget": "4500.00",
        "budgeted_forecast_cost": "4820.00",
        "forecast_variance_amount": "320.00",
        "forecast_variance_pct": "7.1",
    }
    assert facts["flagged"] == ["A"]
    assert [(x["department"], x["forecast_over_budget"]) for x in facts["departments"]] == [("A", True), ("B", False)]
    assert facts["unallocated"]["forecast_cost"] == "0.00"
    validator("forecast").validate(stamp("forecast", facts))


def test_forecast_command_ac_req_017_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-017-4: rebuild then forecast on the committed sample: exit 0, schema valid, no ids; bad month exit 1."""
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    capsys.readouterr()
    assert pipeline.main(["forecast", "--month", "2026-11", "--metric", "BilledCost"]) == 0
    out = capsys.readouterr().out
    facts = json.loads(out)
    validator("forecast").validate(facts)
    assert facts["forecast"]["available"] is False  # the sample's November is complete
    for word in ("account", "resource", "line_id", "tag"):
        assert word not in out.lower()
    assert pipeline.main(["forecast", "--month", "1999-01"]) == 1
