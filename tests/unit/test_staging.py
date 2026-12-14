"""REQ-002 FOCUS Data Standardization: stg_billing and the FOCUS cost-semantics checks.

Expected amounts are summed from the CSV files with Decimal, independently of
the SQL; single-line values are read off the sample by hand.
"""

from __future__ import annotations

import csv
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.config import SAMPLE_DIR
from variancelens.ingest.load import load_sample
from variancelens.transform.quality import blocking_failures, run_checks
from variancelens.transform.staging import build_staging
from variancelens.warehouse import DuckDBWarehouse

# The documented stg_billing columns (docs/data_dictionary.md), in order.
STG_COLUMNS = [
    "source_system",
    "line_id",
    "billing_account_id",
    "billing_account_name",
    "sub_account_id",
    "sub_account_name",
    "provider_name",
    "publisher_name",
    "invoice_issuer_name",
    "service_name",
    "service_category",
    "service_subcategory",
    "sku_id",
    "resource_id",
    "resource_name",
    "region_id",
    "charge_category",
    "charge_class",
    "charge_frequency",
    "charge_description",
    "commitment_discount_id",
    "commitment_discount_status",
    "charge_period_start",
    "charge_period_end",
    "billing_period_start",
    "billing_period_end",
    "billing_month",
    "billing_currency",
    "billed_cost",
    "effective_cost",
    "list_cost",
    "contracted_cost",
    "list_unit_price",
    "contracted_unit_price",
    "pricing_quantity",
    "pricing_unit",
    "consumed_quantity",
    "consumed_unit",
    "tags",
]
MONEY_COLUMNS = [
    "billed_cost",
    "effective_cost",
    "list_cost",
    "contracted_cost",
    "list_unit_price",
    "contracted_unit_price",
    "pricing_quantity",
    "consumed_quantity",
]
TIMESTAMP_COLUMNS = ["charge_period_start", "charge_period_end", "billing_period_start", "billing_period_end"]
CHECK_NAMES = [
    "charge_category_values",
    "effective_equals_billed_credit_tax",
    "commitment_purchase_effective_zero",
    "contracted_equals_list_without_negotiated_rate",
    "commitment_cost_coverage",
]


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def write_csv(path: Path, header: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def csv_sum(rows: list[dict[str, str]], *columns: str) -> Decimal:
    return sum((Decimal(r[c]) for r in rows for c in columns if r[c] != ""), Decimal(0))


def staged(sample_dir: Path = SAMPLE_DIR) -> DuckDBWarehouse:
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, sample_dir)
    build_staging(wh)
    return wh


def results_by_name(wh: DuckDBWarehouse) -> dict[str, bool]:
    return {r.check_name: r.passed for r in run_checks(wh)}


@pytest.fixture()
def wh():
    warehouse = staged()
    yield warehouse
    warehouse.close()


@pytest.fixture()
def sample_copy(tmp_path: Path) -> Path:
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copy(path, tmp_path / path.name)
    return tmp_path


def edit_first(sample_dir: Path, record_type: str, **changes: str) -> None:
    """Change columns of the first FOCUS line of a record type."""
    path = sample_dir / "focus_billing.csv"
    header, rows = read_csv(path)
    row = next(r for r in rows if r["x_RecordType"] == record_type)
    row.update(changes)
    write_csv(path, header, rows)


def test_one_table_with_documented_columns_and_types_ac_req_002_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-002-1: both sources in one table with the documented FOCUS 1.2-shaped columns and types."""
    assert wh.columns("stg_billing") == STG_COLUMNS
    types = dict(
        wh.query(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'variancelens' AND table_name = 'stg_billing'"
        )
    )
    assert {types[c] for c in MONEY_COLUMNS} == {"DECIMAL(38,9)"}
    assert {types[c] for c in TIMESTAMP_COLUMNS} == {"TIMESTAMP WITH TIME ZONE"}
    # Every line is staged: none is dropped, including the two equal-amount lines.
    assert wh.query("SELECT source_system, COUNT(*) FROM variancelens.stg_billing GROUP BY 1 ORDER BY 1") == [
        ("FOCUS", 646),
        ("GCP_NATIVE", 17),
    ]
    assert wh.query("SELECT COUNT(*) FROM variancelens.stg_billing WHERE line_id IN ('L000645', 'L000646')")[0][0] == 2


def test_costs_reconcile_per_source_ac_req_002_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-002-1: staged billed and effective cost equal the raw files, per source and per metric."""
    _, focus = read_csv(SAMPLE_DIR / "focus_billing.csv")
    _, gcp = read_csv(SAMPLE_DIR / "gcp_billing_export.csv")
    sums = {
        source: (billed, effective)
        for source, billed, effective in wh.query(
            "SELECT source_system, SUM(billed_cost), SUM(effective_cost) FROM variancelens.stg_billing GROUP BY 1"
        )
    }
    assert sums["FOCUS"] == (csv_sum(focus, "BilledCost"), csv_sum(focus, "EffectiveCost"))
    gcp_net = csv_sum(gcp, "cost", "credits_amount")  # credits are negative
    assert sums["GCP_NATIVE"] == (gcp_net, gcp_net)
    # By hand, per month (cost incl. tax and adjustment) + credits:
    # (459.57 - 48.60) + (417.73 - 45.45) + (458.52 - 48.70) + (457.68 - 49.40)
    assert gcp_net == Decimal("1601.35")


def test_gcp_line_is_mapped_by_hand_ac_req_002_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-002-1: the 2026-08 BigQuery line (cost 168.00, credits -16.80) is mapped as worked out by hand."""
    row = wh.query(
        "SELECT provider_name, sub_account_id, service_category, charge_category, billing_month, "
        "billing_period_start, billing_period_end, billed_cost, effective_cost, list_cost, contracted_cost, tags "
        "FROM variancelens.stg_billing WHERE source_system = 'GCP_NATIVE' AND service_name = 'BigQuery' "
        "AND billing_month = '2026-08' AND charge_category = 'Usage'"
    )
    assert row == [
        (
            "Google Cloud",
            "proj-sample-analytics",
            "Analytics",
            "Usage",
            "2026-08",
            datetime(2026, 8, 1, tzinfo=UTC),
            datetime(2026, 9, 1, tzinfo=UTC),
            Decimal("151.20"),
            Decimal("151.20"),
            Decimal("168.00"),
            Decimal("168.00"),
            '{"business_unit":"NorthData"}',
        )
    ]


def test_charge_category_case_and_unknown_values_ac_req_002_2(sample_copy: Path) -> None:
    """AC-REQ-002-2: any letter case maps to the FOCUS value, raw stays unchanged, unknown values warn."""
    edit_first(sample_copy, "usage_on_demand", ChargeCategory="usage")
    edit_first(sample_copy, "tax", ChargeCategory="Refund")
    wh = staged(sample_copy)
    try:
        assert wh.query("SELECT ChargeCategory FROM variancelens.raw_focus_billing WHERE x_LineId = 'L000001'") == [
            ("usage",)
        ]
        assert wh.query("SELECT charge_category FROM variancelens.stg_billing WHERE line_id = 'L000001'") == [
            ("Usage",)
        ]
        (check,) = [r for r in run_checks(wh) if r.check_name == "charge_category_values"]
        assert (check.severity, check.passed, check.observed) == ("warn", False, "1 lines")
        assert wh.query("SELECT COUNT(*) FROM variancelens.stg_billing WHERE charge_category = 'Refund'")[0][0] == 1
    finally:
        wh.close()


def test_provider_from_service_provider_name_ac_req_002_3(sample_copy: Path) -> None:
    """AC-REQ-002-3: a FOCUS 1.4+ file without ProviderName stages; provider comes from ServiceProviderName."""
    path = sample_copy / "focus_billing.csv"
    header, rows = read_csv(path)
    header = ["ServiceProviderName" if c == "ProviderName" else c for c in header]
    for row in rows:
        row["ServiceProviderName"] = row.pop("ProviderName")
    write_csv(path, header, rows)

    wh = staged(sample_copy)
    try:
        assert "ProviderName" not in wh.columns("raw_focus_billing")
        assert wh.query(
            "SELECT provider_name, COUNT(*) FROM variancelens.stg_billing WHERE source_system = 'FOCUS' GROUP BY 1"
        ) == [("Google Cloud", 646)]
    finally:
        wh.close()


def test_service_provider_name_wins_over_provider_name_ac_req_002_3(sample_copy: Path) -> None:
    """AC-REQ-002-3: in a 1.3 file with both columns, ServiceProviderName (the newer column) is used."""
    path = sample_copy / "focus_billing.csv"
    header, rows = read_csv(path)
    for row in rows:
        row["ServiceProviderName"] = "Sample Reseller"
    write_csv(path, header + ["ServiceProviderName"], rows)

    wh = staged(sample_copy)
    try:
        assert wh.query(
            "SELECT DISTINCT provider_name FROM variancelens.stg_billing WHERE source_system = 'FOCUS'"
        ) == [("Sample Reseller",)]
    finally:
        wh.close()


def test_sample_passes_every_cost_semantics_check_ac_req_002_4(wh: DuckDBWarehouse) -> None:
    """AC-REQ-002-4: the data/sample/ record types pass every cost-semantics check.

    Only staging is built here; checks that read marts (REQ-005, REQ-006) are tested with them.
    """
    results = run_checks(wh)[: len(CHECK_NAMES)]
    assert [r.check_name for r in results] == CHECK_NAMES
    assert all(r.passed for r in results), [r for r in results if not r.passed]
    assert blocking_failures(results) == []


@pytest.mark.parametrize(
    ("record_type", "changes", "check_name"),
    [
        ("credit", {"EffectiveCost": "-20.00"}, "effective_equals_billed_credit_tax"),
        ("tax", {"EffectiveCost": "0"}, "effective_equals_billed_credit_tax"),
        ("commitment_purchase", {"EffectiveCost": "300.00"}, "commitment_purchase_effective_zero"),
        ("usage_on_demand", {"ContractedCost": "1.00"}, "contracted_equals_list_without_negotiated_rate"),
        ("commitment_unused", {"EffectiveCost": "49.00"}, "commitment_cost_coverage"),
    ],
)
def test_broken_row_fails_the_named_check_ac_req_002_4(
    sample_copy: Path, record_type: str, changes: dict[str, str], check_name: str
) -> None:
    """AC-REQ-002-4: one line that breaks a rule makes the named check fail, and it blocks (severity error)."""
    edit_first(sample_copy, record_type, **changes)
    wh = staged(sample_copy)
    try:
        results = run_checks(wh)
        (named,) = [r for r in results if r.check_name == check_name]
        assert not named.passed
        assert named.severity == "error"
        assert named in blocking_failures(results)
    finally:
        wh.close()


def test_staging_needs_loaded_raw_tables() -> None:
    """REQ-002: staging before ingestion says what to run instead of failing in SQL."""
    wh = DuckDBWarehouse(":memory:")
    try:
        with pytest.raises(LookupError, match="Run ingestion first"):
            build_staging(wh)
    finally:
        wh.close()
