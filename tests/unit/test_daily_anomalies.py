"""REQ-010 Cost Anomaly Detection: mart_daily_anomalies and the daily_spike findings.

A fixture placed by the committed config/allocation_rules.yaml (tag
business_unit suffix -> department, cost_department -> Marketing), with
default thresholds from config/variance_thresholds.yaml: 28 baseline days, at
least 7, $40 and a z-score of 4. Every expected value is worked out by hand.
"""

from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from variancelens.explain.commentary import facts_for_llm, offline_commentary
from variancelens.explain.verify import verify_commentary
from variancelens.ingest.load import load_sample
from variancelens.report.markdown import render_markdown
from variancelens.transform.models import build_models
from variancelens.variance.analysis import find_variances
from variancelens.warehouse import BigQueryDialect, DuckDBWarehouse

FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory", "ChargeClass",
    "ChargeFrequency", "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName",
    "SubAccountName", "Tags", "BilledCost", "EffectiveCost",
]  # fmt: skip
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
# GCP native usage covering all of September (no ChargeFrequency): not daily usage, never in the daily cost.
GCP = [["BA-G", "202609", "regular", "BigQuery", "2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z", "900.00", "0", "USD"]]


def ts(day: date) -> str:
    return f"{day.isoformat()}T00:00:00Z"


def month_period(day: date) -> list[str]:
    start = day.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    return [ts(start), ts(end)]


class Lines:
    def __init__(self) -> None:
        self.rows: list[list[str]] = []

    def add(
        self,
        day: date,
        tags: dict[str, str],
        billed: str,
        effective: str | None = None,
        category: str = "Usage",
        frequency: str = "Usage-Based",
        charge_class: str = "",
        whole_month: bool = False,
    ) -> None:
        period = month_period(day)
        start, end = period if whole_month else [ts(day), ts(day + timedelta(days=1))]
        self.rows.append(
            [f"L{len(self.rows) + 1:04d}", "USD", *period, category, charge_class, frequency, start, end,
             "Google Cloud", "Compute", "Compute Engine", "Sub X", json.dumps(tags), billed, effective or billed]
        )  # fmt: skip


AI = {"business_unit": "TempeAI"}
DATA = {"business_unit": "PeoriaData"}
SRE = {"business_unit": "PhoenixSRE"}
ENG = {"business_unit": "MesaEngineering"}
MKT = {"cost_department": "Marketing"}
SEP_3, OCT_1 = date(2026, 9, 3), date(2026, 10, 1)


def fixture_lines() -> Lines:
    lines = Lines()
    # AC-REQ-010-1: AI has cost on 09-01, nothing for 40 days, then a spike on 10-12 (80 billed, 60 effective).
    lines.add(date(2026, 9, 1), AI, "100.00")
    lines.add(date(2026, 10, 12), AI, "80.00", "60.00")
    # AC-REQ-010-2: Data and SRE get 28 days of 9 and 11 (09-03..09-30: mean 10.00, stddev sqrt(28/27) = 1.0184),
    # then Data 60 (excess 50.00, z = 50 / 1.018350154 = 49.10) and SRE 45 (excess 35.00 < 40) on 10-01.
    for i in range(28):
        amount = "9.00" if i % 2 == 0 else "11.00"
        lines.add(SEP_3 + timedelta(days=i), DATA, amount)
        lines.add(SEP_3 + timedelta(days=i), SRE, amount)
    lines.add(OCT_1, DATA, "60.00")
    lines.add(OCT_1, SRE, "45.00")
    # Engineering: 100 on every other day from 09-03, nothing in between (14 x 100, 14 x 0: mean 50.00,
    # stddev sqrt(28 x 2500 / 27) = 50.92), then 150 on 10-01: excess 100.00 but z = 1.96 < 4.
    for i in range(0, 28, 2):
        lines.add(SEP_3 + timedelta(days=i), ENG, "100.00")
    lines.add(OCT_1, ENG, "150.00")
    # Marketing: 10 a day on 09-26..09-30 (5 baseline days < 7), then 100 on 10-01: not flagged.
    for i in range(5):
        lines.add(date(2026, 9, 26) + timedelta(days=i), MKT, "10.00")
    lines.add(OCT_1, MKT, "100.00")
    # AC-REQ-010-3: on 10-20 Data gets a purchase, a usage line covering the whole month and a correction:
    # none is daily usage, so Data's 10-20 cost stays 0.00 and no spike is raised.
    lines.add(date(2026, 10, 20), DATA, "500.00", category="Purchase", frequency="Recurring")
    lines.add(date(2026, 10, 20), DATA, "500.00", whole_month=True)
    lines.add(date(2026, 10, 20), DATA, "500.00", frequency="One-Time", charge_class="Correction")
    return lines


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def build(tmp_path: Path, lines: Lines) -> DuckDBWarehouse:
    write_csv(tmp_path / "focus_billing.csv", FOCUS_HEADER, lines.rows)
    write_csv(tmp_path / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(tmp_path / "budget.csv", ["department", "month", "budget_usd"], [["AI", "2026-08", "1.00"]])
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, tmp_path)
    build_models(wh)
    return wh


@pytest.fixture()
def wh(tmp_path: Path):
    warehouse = build(tmp_path, fixture_lines())
    yield warehouse
    warehouse.close()


def day_row(wh: DuckDBWarehouse, department: str, day: str, metric: str = "EffectiveCost") -> tuple:
    (row,) = wh.query(
        f"SELECT line_count, cost, baseline_days, trailing_mean, excess_cost, z_score "
        f"FROM {wh.table('mart_daily_anomalies')} WHERE department = '{department}' "
        f"AND charge_date = DATE '{day}' AND cost_metric = '{metric}'"
    )
    return tuple(str(v) if v is not None else None for v in row)


def spikes(facts: dict) -> list[tuple]:
    return [
        (
            f["date"],
            f["department"],
            f["day_cost"],
            f["baseline_mean"],
            f["baseline_days"],
            f["excess_cost"],
            f["z_score"],
        )
        for f in facts["findings"]
        if f["kind"] == "daily_spike"
    ]


def test_baseline_is_the_28_calendar_days_before_zero_filled_ac_req_010_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-010-1: the 10-12 spike's baseline is 09-14..10-11, all 0.00; the 09-01 cost is outside it."""
    count, first, last, total = wh.query(
        f"SELECT COUNT(*), MIN(charge_date), MAX(charge_date), SUM(cost) FROM {wh.table('mart_daily_anomalies')} "
        "WHERE department = 'AI' AND cost_metric = 'EffectiveCost' AND charge_date < DATE '2026-10-12'"
    )[0]
    assert (count, str(first), str(last), str(total)) == (41, "2026-09-01", "2026-10-11", "100.000000000")
    line_count, cost, baseline_days, mean, excess, z = day_row(wh, "AI", "2026-10-12")
    assert (line_count, baseline_days) == ("1", "28")
    assert (cost, mean, excess, z) == ("60.000000000", "0E-9", "60.000000000", None)  # flat: no z-score


def test_flagged_only_when_days_amount_and_z_score_all_hold_ac_req_010_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-010-2: Data 60 after 9 / 11 flagged; SRE 45 (amount), Engineering 150 (z), Marketing (days) not."""
    assert day_row(wh, "Data", "2026-10-01")[1:] == (
        "60.000000000",
        "28",
        "10.000000000",
        "50.000000000",
        "49.100000000",
    )
    assert day_row(wh, "SRE", "2026-10-01")[4] == "35.000000000"
    assert day_row(wh, "Engineering", "2026-10-01")[4:] == ("100.000000000", "1.960000000")
    assert day_row(wh, "Marketing", "2026-10-01")[2] == "5"
    facts = find_variances(wh, "2026-10", "EffectiveCost")
    assert spikes(facts) == [
        ("2026-10-12", "AI", "60.00", "0.00", 28, "60.00", None),
        ("2026-10-01", "Data", "60.00", "10.00", 28, "50.00", "49.10"),
    ]
    assert facts["availability"]["daily_anomalies"] == {"available": True, "reason": None}


def test_too_little_history_is_reported_unavailable_ac_req_010_2(tmp_path: Path) -> None:
    """AC-REQ-010-2: three days of data: no day has 7 baseline days, so the analysis is unavailable."""
    lines = Lines()
    for i, amount in enumerate(("10.00", "10.00", "500.00")):
        lines.add(date(2026, 9, 1) + timedelta(days=i), DATA, amount)
    wh = build(tmp_path, lines)
    try:
        facts = find_variances(wh, "2026-09", "EffectiveCost")
    finally:
        wh.close()
    assert spikes(facts) == []
    assert facts["availability"]["daily_anomalies"] == {
        "available": False,
        "reason": "fewer than 7 earlier days of daily usage for every day of 2026-09",
    }


def test_only_daily_usage_counts_and_metrics_are_separate_ac_req_010_3(wh: DuckDBWarehouse) -> None:
    """AC-REQ-010-3: purchase, month-long usage and correction on 10-20 add nothing; each metric on its own."""
    # The 1,500.00 of non-daily lines adds nothing: October daily cost is the 60.00 of 10-01, and the spine ends
    # at 10-12, the last day with daily usage (the excluded lines on 10-20 do not extend it).
    rows = wh.query(
        f"SELECT SUM(cost), MAX(charge_date) FROM {wh.table('mart_daily_anomalies')} "
        "WHERE department = 'Data' AND cost_metric = 'EffectiveCost' AND charge_month = '2026-10'"
    )
    assert [(str(total), str(last)) for total, last in rows] == [("60.000000000", "2026-10-12")]
    assert all(
        f["date"] != "2026-10-20" for f in find_variances(wh, "2026-10", "EffectiveCost")["findings"] if "date" in f
    )
    billed = find_variances(wh, "2026-10", "BilledCost")
    assert billed["cost_metric"] == "BilledCost"
    assert spikes(billed)[0] == ("2026-10-12", "AI", "80.00", "0.00", 28, "80.00", None)


@pytest.fixture(scope="module")
def sample_wh():
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse)
    build_models(warehouse)
    yield warehouse
    warehouse.close()


def test_sample_spike_is_detected_reported_and_verified_ac_req_010_4(sample_wh: DuckDBWarehouse) -> None:
    """AC-REQ-010-4: the injected SRE spike is the only daily spike; it renders and its commentary verifies."""
    found = [
        s for month in ("2026-08", "2026-09", "2026-10", "2026-11") for s in spikes(find_variances(sample_wh, month))
    ]
    assert found == [("2026-11-18", "SRE", "57.00", "9.96", 28, "47.04", "48.92")]
    # Data's two equal-amount lines on 2026-11-05 are real cost, but $36.53 above its baseline: under $40.
    assert day_row(sample_wh, "Data", "2026-11-05")[4] == "36.526428571"

    facts = facts_for_llm(find_variances(sample_wh, "2026-11"))
    commentary = offline_commentary(facts)
    result = verify_commentary(commentary, facts)
    assert result.passed, result.problems
    (item,) = [i for i in commentary["items"] if i["kind"] == "daily_spike"]
    assert item["observed_drivers"] == []
    assert "confirmation from the budget owner" in item["explanation"]
    markdown = render_markdown(facts, commentary, "verified", model="offline", prompt_version="1.1.0")
    assert "2026-11-18: $57.00, $47.04 above the 28-day average of $9.96, z-score 48.92." in markdown


def test_day_spine_and_seconds_between_helpers() -> None:
    """Dialect helpers: every calendar day between two dates (DuckDB runs it; BigQuery text checked)."""
    wh = DuckDBWarehouse(":memory:")
    try:
        bounds = "(SELECT DATE '2026-02-27' AS a, DATE '2026-03-02' AS b) AS bounds"
        days = [str(d) for (d,) in wh.query(wh.dialect.day_spine(bounds, "a", "b") + " ORDER BY charge_date")]
        assert days == ["2026-02-27", "2026-02-28", "2026-03-01", "2026-03-02"]
        seconds = wh.dialect.seconds_between("TIMESTAMP '2026-03-01 00:00:00'", "TIMESTAMP '2026-03-02 00:00:00'")
        assert wh.query(f"SELECT {seconds}") == [(86400,)]
    finally:
        wh.close()
    bq = BigQueryDialect()
    assert bq.day_spine("bounds", "a", "b") == (
        "SELECT charge_date FROM bounds, UNNEST(GENERATE_DATE_ARRAY(a, b, INTERVAL 1 DAY)) AS charge_date"
    )
    assert bq.seconds_between("s", "e") == "TIMESTAMP_DIFF(e, s, SECOND)"
