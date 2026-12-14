"""REQ-006 Cost Reconciliation: mart_reconciliation and checks/11_cost_reconciliation.sql.

Layers so far: raw, staged, mart_cost_monthly, allocated (per source and
'ALL'), department ('ALL' only, no line count). The report total arrives with
REQ-009 (AC-REQ-006-3).
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.ingest.load import load_sample
from variancelens.transform.models import MODELS, build_models, render_model
from variancelens.transform.quality import CheckResult, run_checks
from variancelens.warehouse import BigQueryDialect, DuckDBWarehouse, render_sql

SOURCE_LAYERS = {"raw", "staged", "mart_cost_monthly", "allocated"}
ALL_LAYERS = SOURCE_LAYERS | {"department"}
METRICS = {"BilledCost", "EffectiveCost"}
CENT = Decimal("0.01")


def rebuild_from(wh: DuckDBWarehouse, *names: str) -> None:
    """Rebuild the named models (in registry order) after a test has changed a table below them."""
    for model in MODELS:
        if model.name in names:
            wh.execute(render_model(wh, model))


def reconciliation(wh: DuckDBWarehouse) -> CheckResult:
    (check,) = [c for c in run_checks(wh) if c.check_name == "cost_reconciliation"]
    return check


@pytest.fixture()
def sample_wh():
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    yield wh
    wh.close()


def test_every_layer_equals_raw_per_month_metric_and_currency_ac_req_006_1(sample_wh: DuckDBWarehouse) -> None:
    """AC-REQ-006-1: per month, per metric (never summed together), one currency: same lines and totals."""
    rows = sample_wh.query(
        f"SELECT layer, source_system, billing_month, billing_currency, cost_metric, line_count, amount "
        f"FROM {sample_wh.table('mart_reconciliation')}"
    )
    by_key: dict[tuple, dict[str, tuple[int, Decimal]]] = {}
    for layer, source, month, currency, metric, lines, amount in rows:
        by_key.setdefault((source, month, currency, metric), {})[layer] = (lines, amount)
    # (2 sources + ALL) x 4 months (2026-08..11) x 2 metrics
    assert len(by_key) == 24
    assert {k[3] for k in by_key} == METRICS
    for key, layers in by_key.items():
        assert set(layers) == (ALL_LAYERS if key[0] == "ALL" else SOURCE_LAYERS), key
        assert layers["staged"] == layers["raw"] == layers["mart_cost_monthly"] == layers["allocated"], key
        if key[0] == "ALL":  # shared pool spread in 9-decimal shares: equal within the tolerance
            lines, amount = layers["department"]
            assert lines is None and abs(amount - layers["raw"][1]) < CENT, key

    def raw_total(source: str, metric: str) -> tuple[int, Decimal]:
        found = [v["raw"] for k, v in by_key.items() if k[0] == source and k[3] == metric]
        return sum(n for n, _ in found), sum(a for _, a in found)

    # Totals over the four months, known from the sample (REQ-001/REQ-002 evidence).
    assert raw_total("FOCUS", "BilledCost") == (646, Decimal("15433.83"))
    assert raw_total("FOCUS", "EffectiveCost") == (646, Decimal("15433.83"))
    assert raw_total("GCP_NATIVE", "BilledCost") == (17, Decimal("1601.35"))
    assert raw_total("GCP_NATIVE", "EffectiveCost") == (17, Decimal("1601.35"))

    check = reconciliation(sample_wh)
    assert (check.passed, check.severity) == (True, "error")
    # per source: 8 source-months x 2 metrics x 3 layers = 48; ALL: 4 months x 2 metrics x 4 layers = 32
    assert check.observed == "0 of 80 totals differ from raw"


FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName",
    "BilledCost", "EffectiveCost",
]  # fmt: skip
OCT = ["2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"]
NOV = ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"]


def focus(line_id: str, period: list[str], category: str, day: str, billed: str, effective: str) -> list[str]:
    return [line_id, "USD", *period, category, f"{day}T00:00:00Z", f"{day}T01:00:00Z", "Google Cloud",
            "Compute", "Compute Engine", billed, effective]  # fmt: skip


def test_hand_calculated_reconciliation_rows_ac_req_006_1(tmp_path: Path) -> None:
    """AC-REQ-006-1 by hand: BilledCost and EffectiveCost are separate rows; a covered line differs per metric."""
    with (tmp_path / "focus_billing.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(FOCUS_HEADER)
        writer.writerow(focus("R1", OCT, "Usage", "2026-10-05", "100.00", "100.00"))
        writer.writerow(focus("R2", NOV, "Usage", "2026-11-03", "0", "30.00"))  # commitment-covered
        writer.writerow(focus("R3", NOV, "Credit", "2026-11-30", "-10.00", "-10.00"))
    with (tmp_path / "gcp_billing_export.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["billing_account_id", "invoice_month", "cost_type", "service_description",
                         "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"])  # fmt: skip
        writer.writerow(["BA-G", "202611", "regular", "BigQuery", *NOV, "50.00", "-5.00", "USD"])
    (tmp_path / "budget.csv").write_text("department,month,budget_usd\nAI,2026-11,100.00\n", encoding="utf-8")

    wh = DuckDBWarehouse(":memory:")
    try:
        load_sample(wh, tmp_path)
        build_models(wh)
        rows = wh.query(
            f"SELECT source_system, billing_month, cost_metric, line_count, amount "
            f"FROM {wh.table('mart_reconciliation')} WHERE layer = 'raw' AND source_system <> 'ALL' "
            f"ORDER BY source_system, billing_month, cost_metric"
        )
        # Oct: R1. Nov billed: 0 - 10; Nov effective: 30 - 10. GCP: 50 - 5 for both metrics.
        assert rows == [
            ("FOCUS", "2026-10", "BilledCost", 1, Decimal("100.00")),
            ("FOCUS", "2026-10", "EffectiveCost", 1, Decimal("100.00")),
            ("FOCUS", "2026-11", "BilledCost", 2, Decimal("-10.00")),
            ("FOCUS", "2026-11", "EffectiveCost", 2, Decimal("20.00")),
            ("GCP_NATIVE", "2026-11", "BilledCost", 1, Decimal("45.00")),
            ("GCP_NATIVE", "2026-11", "EffectiveCost", 1, Decimal("45.00")),
        ]
        # per source: 3 source-months x 2 metrics x 3 layers = 18; ALL: 2 months x 2 metrics x 4 layers = 16
        assert reconciliation(wh).observed == "0 of 34 totals differ from raw"
    finally:
        wh.close()


def test_line_dropped_from_allocation_fails_with_the_difference_ac_req_006_2(sample_wh: DuckDBWarehouse) -> None:
    """AC-REQ-006-2: one line deliberately dropped from allocation fails the check (error); observed shows it."""
    allocated = sample_wh.table("mart_cost_allocated")
    assert sample_wh.query(f"SELECT billed_cost, effective_cost FROM {allocated} WHERE line_id = 'L000001'") == [
        (Decimal("36.000000000"), Decimal("36.000000000"))
    ]
    sample_wh.execute(f"DELETE FROM {allocated} WHERE line_id = 'L000001'")
    rebuild_from(sample_wh, "mart_department_monthly", "mart_reconciliation")

    check = reconciliation(sample_wh)
    assert (check.passed, check.severity) == (False, "error")
    # allocated (FOCUS and ALL) and department (ALL), each for both metrics: 6 totals 36.00 short
    assert check.observed == (
        "6 of 80 totals differ from raw; largest: allocated ALL 2026-08 USD BilledCost difference -36.00, lines -1"
    )


def test_line_dropped_from_staging_fails_in_every_later_layer(sample_wh: DuckDBWarehouse) -> None:
    sample_wh.execute(f"DELETE FROM {sample_wh.table('stg_billing')} WHERE line_id = 'L000001'")
    rebuild_from(
        sample_wh, "mart_cost_monthly", "mart_cost_allocated", "mart_department_monthly", "mart_reconciliation"
    )
    check = reconciliation(sample_wh)
    # per source: staged, mart_cost_monthly, allocated x 2 metrics = 6; ALL: those 3 + department x 2 = 8
    assert check.observed == (
        "14 of 80 totals differ from raw; largest: staged ALL 2026-08 USD BilledCost difference -36.00, lines -1"
    )


def test_one_cent_fails_and_less_than_a_cent_passes(sample_wh: DuckDBWarehouse) -> None:
    """Tolerance 0.01: a difference of a cent fails, 0.009 passes (the line count is unchanged in both)."""
    mart = sample_wh.table("mart_cost_monthly")
    one_group = "billing_month = '2026-11' AND source_system = 'GCP_NATIVE' AND charge_category = 'Tax'"
    sample_wh.execute(f"UPDATE {mart} SET effective_cost = effective_cost - 0.009 WHERE {one_group}")
    rebuild_from(sample_wh, "mart_reconciliation")
    assert reconciliation(sample_wh).passed

    sample_wh.execute(f"UPDATE {mart} SET effective_cost = effective_cost - 0.001 WHERE {one_group}")
    rebuild_from(sample_wh, "mart_reconciliation")
    check = reconciliation(sample_wh)
    assert not check.passed
    # the GCP_NATIVE row and the ALL row of mart_cost_monthly
    assert check.observed == (
        "2 of 80 totals differ from raw; largest: mart_cost_monthly ALL 2026-11 USD EffectiveCost "
        "difference -0.01, lines 0"
    )


def test_month_missing_from_a_layer_fails(sample_wh: DuckDBWarehouse) -> None:
    """A whole source-month absent from a layer counts as 0 there, not as nothing to compare."""
    sample_wh.execute(
        f"DELETE FROM {sample_wh.table('mart_cost_monthly')} "
        f"WHERE source_system = 'GCP_NATIVE' AND billing_month = '2026-08'"
    )
    rebuild_from(sample_wh, "mart_reconciliation")
    check = reconciliation(sample_wh)
    assert not check.passed
    assert check.observed.startswith("4 of 80 totals differ from raw; largest: mart_cost_monthly ALL 2026-08")


def test_money_str_renders_two_decimals() -> None:
    wh = DuckDBWarehouse(":memory:")
    try:
        sql = render_sql("variancelens/checks/11_cost_reconciliation.sql", wh.dialect, "variancelens")
        assert "difference < 0.01" in sql
        values = wh.query(
            "SELECT "
            + ", ".join(
                wh.dialect.money_str(f"CAST({v} AS {wh.dialect.MONEY})") for v in ("-36", "1601.35", "0", "-0.005")
            )
        )
        assert values == [("-36.00", "1601.35", "0.00", "-0.01")]
    finally:
        wh.close()
    assert BigQueryDialect().money_str("x") == "FORMAT('%.2f', ROUND(x, 2))"
