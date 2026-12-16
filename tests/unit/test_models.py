"""REQ-004 SQL Data Transformation: the model registry and mart_cost_monthly.

The tiny fixture is small enough to check by hand; it uses only a subset of
the FOCUS columns, so it also exercises the typed-NULL path for missing ones.
"""

from __future__ import annotations

import csv
import re
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.config import SQL_DIR
from variancelens.ingest.load import load_sample
from variancelens.transform.models import MODELS, RAW_TABLES, build_models, render_model
from variancelens.warehouse import DuckDBWarehouse

FOCUS_HEADER = [
    "x_LineId",
    "BillingAccountId",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargeCategory",
    "ChargeClass",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ProviderName",
    "ServiceCategory",
    "ServiceName",
    "SubAccountId",
    "SubAccountName",
    "BilledCost",
    "EffectiveCost",
    "ListCost",
    "ContractedCost",
]
GCP_HEADER = [
    "billing_account_id",
    "invoice_month",
    "cost_type",
    "service_description",
    "usage_start_time",
    "usage_end_time",
    "project_id",
    "cost",
    "cost_at_list",
    "credits_amount",
    "currency",
]
OCT = ("2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z")
NOV = ("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")


def focus_line(line_id, period, category, charge_class, charge_day, service, sub, billed, effective, list_, contracted):
    category_of = {"Compute Engine": "Compute", "Cloud Storage": "Storage"}
    return [line_id, "BA-T", "USD", *period, category, charge_class, f"{charge_day}T00:00:00Z",
            f"{charge_day}T01:00:00Z", "Google Cloud", category_of[service], service, sub, f"Sub {sub}",
            billed, effective, list_, contracted]  # fmt: skip


TINY_FOCUS = [
    focus_line("T1", OCT, "Usage", "", "2026-10-05", "Compute Engine", "a", "100.00", "100.00", "120.00", "100.00"),
    focus_line("T2", OCT, "Credit", "", "2026-10-31", "Compute Engine", "a", "-10.00", "-10.00", "-10.00", "-10.00"),
    # covered by a commitment: billed 0, effective 30
    focus_line("T3", NOV, "Usage", "", "2026-11-03", "Compute Engine", "a", "0", "30.00", "30.00", "30.00"),
    # billed in November, corrects an October charge
    focus_line(
        "T4", NOV, "Usage", "Correction", "2026-10-20", "Compute Engine", "a", "-5.00", "-5.00", "-5.00", "-5.00"
    ),  # fmt: skip
    # two distinct lines with equal amounts
    focus_line("T5", NOV, "Usage", "", "2026-11-07", "Cloud Storage", "b", "12.34", "12.34", "12.34", "12.34"),
    focus_line("T6", NOV, "Usage", "", "2026-11-07", "Cloud Storage", "b", "12.34", "12.34", "12.34", "12.34"),
]
TINY_GCP = [
    ["BA-G", "202611", "regular", "BigQuery", *NOV, "proj-g", "50.00", "50.00", "-5.00", "USD"],
    ["BA-G", "202611", "tax", "Tax", *NOV, "", "2.25", "2.25", "0", "USD"],
]

# Worked by hand from the lines above:
# (month, source, service, category, class): (lines, billed, effective, list, contracted)
EXPECTED_MART = {
    ("2026-10", "FOCUS", "Compute Engine", "Credit", None): (1, "-10.00", "-10.00", "-10.00", "-10.00"),
    ("2026-10", "FOCUS", "Compute Engine", "Usage", None): (1, "100.00", "100.00", "120.00", "100.00"),
    ("2026-11", "FOCUS", "Cloud Storage", "Usage", None): (2, "24.68", "24.68", "24.68", "24.68"),
    ("2026-11", "FOCUS", "Compute Engine", "Usage", "Correction"): (1, "-5.00", "-5.00", "-5.00", "-5.00"),
    ("2026-11", "FOCUS", "Compute Engine", "Usage", None): (1, "0", "30.00", "30.00", "30.00"),
    ("2026-11", "GCP_NATIVE", "BigQuery", "Usage", None): (1, "45.00", "45.00", "50.00", "50.00"),
    ("2026-11", "GCP_NATIVE", "Tax", "Tax", None): (1, "2.25", "2.25", "2.25", "2.25"),
}
# Per month, each metric on its own: Oct 100 - 10; Nov billed 24.68 - 5 + 0 + 45 + 2.25, effective with 30 instead of 0.
EXPECTED_MONTH_TOTALS = [
    ("2026-10", Decimal("90.00"), Decimal("90.00")),
    ("2026-11", Decimal("66.93"), Decimal("96.93")),
]


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def write_fixture(directory: Path, focus_rows: list[list[str]], gcp_rows: list[list[str]] = TINY_GCP) -> Path:
    write_csv(directory / "focus_billing.csv", FOCUS_HEADER, focus_rows)
    write_csv(directory / "gcp_billing_export.csv", GCP_HEADER, gcp_rows)
    write_csv(directory / "budget.csv", ["department", "month", "budget_usd"], [["AI", "2026-11", "100.00"]])
    return directory


def built(sample_dir: Path | None = None) -> DuckDBWarehouse:
    wh = DuckDBWarehouse(":memory:")
    if sample_dir is None:
        load_sample(wh)
    else:
        load_sample(wh, sample_dir)
    build_models(wh)
    return wh


@pytest.fixture()
def tiny_wh(tmp_path: Path):
    wh = built(write_fixture(tmp_path, TINY_FOCUS))
    yield wh
    wh.close()


def sql_body(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--")).strip()


def test_registry_covers_every_model_file_ac_req_004_1() -> None:
    """AC-REQ-004-1: every staging and mart file is in the registry, and only those."""
    on_disk = sorted(
        str(p.relative_to(SQL_DIR))
        for folder in ("staging", "marts", "reporting")
        for p in (SQL_DIR / "variancelens" / folder).glob("*.sql")
    )
    assert on_disk == sorted(m.path for m in MODELS)
    assert len({m.name for m in MODELS}) == len(MODELS)


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
def test_each_model_creates_or_replaces_its_own_table_ac_req_004_1(model) -> None:
    """AC-REQ-004-1: one CREATE OR REPLACE TABLE/VIEW named like the file; no other statement."""
    text = (SQL_DIR / model.path).read_text(encoding="utf-8")
    assert Path(model.path).stem == model.name
    body = sql_body(text)
    assert re.match(rf"CREATE OR REPLACE (TABLE|VIEW) {{{{ ds }}}}\.{model.name} AS\b", body), body[:80]
    assert body.count("CREATE ") == 1 and ";" not in body


def test_registry_is_in_dependency_order_and_matches_the_sql_ac_req_004_1() -> None:
    """AC-REQ-004-1: each model reads only raw tables or earlier models, exactly the ones it declares."""
    available = set(RAW_TABLES)
    for model in MODELS:
        text = sql_body((SQL_DIR / model.path).read_text(encoding="utf-8"))
        referenced = set(re.findall(r"\{\{ ds \}\}\.(\w+)", text)) - {model.name}
        assert referenced == set(model.depends_on), model.name
        assert set(model.depends_on) <= available, f"{model.name} reads a table built after it"
        available.add(model.name)


def test_mart_cost_monthly_by_hand(tiny_wh: DuckDBWarehouse) -> None:
    """REQ-004: the mart's rows equal the values worked out by hand from the tiny fixture.

    AC-REQ-004-2 (department-month totals) needs allocation and is proved with REQ-007.
    """
    rows = tiny_wh.query(
        "SELECT billing_month, source_system, service_name, charge_category, charge_class, line_count, "
        "billed_cost, effective_cost, list_cost, contracted_cost FROM variancelens.mart_cost_monthly"
    )
    actual = {tuple(r[:5]): (r[5], *r[6:]) for r in rows}
    expected = {key: (n, *(Decimal(v) for v in money)) for key, (n, *money) in EXPECTED_MART.items()}
    assert actual == expected


def test_month_totals_by_hand_per_metric(tiny_wh: DuckDBWarehouse) -> None:
    """REQ-004: month totals per metric; billed and effective differ where a commitment covered usage."""
    assert (
        tiny_wh.query(
            "SELECT billing_month, SUM(billed_cost), SUM(effective_cost) FROM variancelens.mart_cost_monthly "
            "GROUP BY billing_month ORDER BY billing_month"
        )
        == EXPECTED_MONTH_TOTALS
    )


def test_many_small_amounts_sum_exactly(tmp_path: Path) -> None:
    """REQ-004 (G-07): 1,000 lines of 0.001 and lines of 0.1 + 0.2 sum exactly (binary floats would not)."""
    rows = [
        focus_line(f"S{i}", NOV, "Usage", "", "2026-11-02", "Cloud Storage", "s", "0.001", "0.001", "0.001", "0.001")
        for i in range(1000)
    ]
    rows += [
        focus_line("P1", NOV, "Usage", "", "2026-11-02", "Compute Engine", "p", "0.1", "0.1", "0.1", "0.1"),
        focus_line("P2", NOV, "Usage", "", "2026-11-02", "Compute Engine", "p", "0.2", "0.2", "0.2", "0.2"),
    ]
    wh = built(write_fixture(tmp_path, rows))
    try:
        totals = dict(
            wh.query(
                "SELECT service_name, billed_cost FROM variancelens.mart_cost_monthly "
                "WHERE source_system = 'FOCUS' AND billing_month = '2026-11'"
            )
        )
        assert totals == {"Cloud Storage": Decimal("1.000"), "Compute Engine": Decimal("0.3")}
        assert str(totals["Compute Engine"]) == "0.300000000"
    finally:
        wh.close()


def table_fingerprint(wh: DuckDBWarehouse) -> dict[str, tuple]:
    def metrics(name: str) -> str:
        # long format: one row per cost metric
        amount = {
            "mart_reconciliation": "amount",
            "mart_department_monthly": "total_cost",
            "mart_budget_variance": "total_cost",
            "mart_variance_drivers": "cost",
            "mart_shared_breakdown": "shared_amount",
            "mart_shared_pools": "pool_cost",
            "mart_daily_anomalies": "cost",
            "mart_ai_spend": "cost",
            "mart_forecast": "cost_to_date",
            "rpt_department_month": "total_cost",
            "rpt_service_month": "cost",
            "rpt_daily_cost": "cost",
            "rpt_shared_breakdown": "shared_amount",
            "rpt_ai_spend": "cost",
        }.get(name)
        if amount:
            return (
                f"SUM(CASE WHEN cost_metric = 'BilledCost' THEN {amount} END), "
                f"SUM(CASE WHEN cost_metric = 'EffectiveCost' THEN {amount} END)"
            )
        if name == "rpt_data_freshness":  # no money: the staged line count of the billing sources
            return "SUM(staged_lines), SUM(row_count)"
        return "SUM(billed_cost), SUM(effective_cost)"

    return {m.name: tuple(wh.query(f"SELECT COUNT(*), {metrics(m.name)} FROM {wh.table(m.name)}")[0]) for m in MODELS}


def test_models_run_twice_give_same_counts_and_totals_ac_req_004_3() -> None:
    """AC-REQ-004-3: building the models twice leaves every table with the same row count and totals."""
    wh = built()
    try:
        first = table_fingerprint(wh)
        build_models(wh)
        second = table_fingerprint(wh)
    finally:
        wh.close()
    assert first == second
    assert first["stg_billing"] == (663, Decimal("17035.18"), Decimal("17035.18"))
    assert first["mart_cost_monthly"][1:] == first["stg_billing"][1:]
    assert first["mart_cost_allocated"] == first["stg_billing"]
    # The shared pool is spread in 9-decimal shares, so department totals match to within the 0.01 tolerance.
    staged_total = first["stg_billing"][1]
    assert all(abs(t - staged_total) < Decimal("0.01") for t in first["mart_department_monthly"][1:])
    # Layers raw, staged, mart_cost_monthly, allocated: once per source and once as 'ALL' (8 x the total);
    # department: 'ALL' only (1 x). 104 rows = (2 sources + ALL) x 4 months x 4 layers x 2 metrics + 4 x 2.
    assert first["mart_reconciliation"][0] == 104
    # Reporting views (REQ-018) repeat their marts' figures: same rows, same totals per metric.
    assert first["rpt_department_month"] == first["mart_budget_variance"]
    assert first["rpt_service_month"][1:] == first["stg_billing"][1:]
    assert first["rpt_daily_cost"] == first["mart_daily_anomalies"]
    assert first["rpt_shared_breakdown"] == first["mart_shared_breakdown"]
    # The pool is spread every month of the sample: what was spread equals what the pool cost (G-09).
    pools, spread = first["mart_shared_pools"][1:], first["mart_shared_breakdown"][1:]
    assert all(abs(pool - shared) < Decimal("0.01") for pool, shared in zip(pools, spread, strict=True))
    assert first["rpt_ai_spend"] == first["mart_ai_spend"]
    assert first["rpt_data_freshness"] == (3, 663, 683)  # 646 + 17 staged lines; 646 + 17 + 20 rows loaded
    assert all(abs(t - 9 * staged_total) < Decimal("0.01") for t in first["mart_reconciliation"][1:])


def test_render_model_uses_raw_columns() -> None:
    """REQ-004: the staging model is rendered with the raw tables' columns (typed NULLs for missing ones)."""
    wh = DuckDBWarehouse(":memory:")
    try:
        load_sample(wh)
        sql = render_model(wh, MODELS[0])
        assert "x_LineId AS line_id" in sql  # present in the sample
        assert "NULLIF(TRIM(CAST(NULL AS VARCHAR)), '')" in sql  # ServiceProviderName is not
    finally:
        wh.close()
