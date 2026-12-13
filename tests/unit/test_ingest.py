"""REQ-001 Cloud Billing Ingestion: load data/sample/ into the raw layer.

Expected values are computed from the CSV files with the csv module and
Decimal, independently of the loader.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.config import SAMPLE_COMMAND, SAMPLE_DIR
from variancelens.ingest.load import MANIFEST_TABLE, SourceMissing, load_sample
from variancelens.warehouse import DuckDBWarehouse

FOCUS_CSV = SAMPLE_DIR / "focus_billing.csv"
BUDGET_CSV = SAMPLE_DIR / "budget.csv"
GCP_CSV = SAMPLE_DIR / "gcp_billing_export.csv"
LOADED_AT = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)


def csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def csv_sum(path: Path, column: str) -> Decimal:
    return sum((Decimal(r[column]) for r in csv_rows(path) if r[column] != ""), Decimal(0))


@pytest.fixture()
def wh():
    warehouse = DuckDBWarehouse(":memory:")
    yield warehouse
    warehouse.close()


@pytest.fixture()
def sample_copy(tmp_path: Path) -> Path:
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copy(path, tmp_path / path.name)
    return tmp_path


def test_rows_and_cost_sums_match_files_ac_req_001_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-001-1: same row count as the files; BilledCost and EffectiveCost sums equal exactly."""
    load_sample(wh, loaded_at=LOADED_AT)

    rows, billed, effective = wh.query(
        "SELECT COUNT(*), SUM(BilledCost), SUM(EffectiveCost) FROM variancelens.raw_focus_billing"
    )[0]
    assert rows == len(csv_rows(FOCUS_CSV)) == 646
    assert billed == csv_sum(FOCUS_CSV, "BilledCost")
    assert effective == csv_sum(FOCUS_CSV, "EffectiveCost")
    # Totals agree (FOCUS coverage rule), but the metrics differ line by line, so each is reconciled on its own.
    assert wh.query("SELECT COUNT(*) FROM variancelens.raw_focus_billing WHERE BilledCost <> EffectiveCost")[0][0] == 12

    budget_rows, budget_total = wh.query("SELECT COUNT(*), SUM(budget_usd) FROM variancelens.raw_budget")[0]
    assert budget_rows == len(csv_rows(BUDGET_CSV)) == 20
    assert budget_total == csv_sum(BUDGET_CSV, "budget_usd")


def test_values_are_typed_not_changed_ac_req_001_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-001-1: text unchanged, empty fields NULL, money exact decimal, timestamps UTC."""
    load_sample(wh, loaded_at=LOADED_AT)
    first = csv_rows(FOCUS_CSV)[1]  # the Data negotiated-rate line, three decimal places
    tags, list_cost, charge_class, start, money_type = wh.query(
        "SELECT Tags, ListCost, ChargeClass, ChargePeriodStart, typeof(BilledCost) "
        f"FROM variancelens.raw_focus_billing WHERE x_LineId = '{first['x_LineId']}'"
    )[0]
    assert tags == first["Tags"] == '{"business_unit":"NorthData"}'
    assert list_cost == Decimal(first["ListCost"]) == Decimal("21.275")
    assert charge_class is None
    assert start == datetime(2026, 8, 1, tzinfo=UTC)
    assert money_type == "DECIMAL(38,9)"


def test_equal_lines_are_all_loaded_ac_req_001_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-001-1: two lines equal in every column but x_LineId are both kept (no de-duplication on load)."""
    load_sample(wh, loaded_at=LOADED_AT)
    assert wh.query(
        "SELECT COUNT(*), COUNT(DISTINCT x_LineId) FROM variancelens.raw_focus_billing "
        "WHERE x_RecordType = 'usage_equal_amount'"
    )[0] == (2, 2)


@pytest.mark.parametrize("problem", ["missing", "zero_bytes", "header_only"])
@pytest.mark.parametrize("file_name", ["focus_billing.csv", "gcp_billing_export.csv", "budget.csv"])
def test_missing_or_empty_file_names_file_and_command_loads_nothing_ac_req_001_2(
    wh: DuckDBWarehouse, sample_copy: Path, file_name: str, problem: str
) -> None:
    """AC-REQ-001-2: the error names the file and the command that creates it; no table is written."""
    target = sample_copy / file_name
    if problem == "missing":
        target.unlink()
    elif problem == "zero_bytes":
        target.write_text("", encoding="utf-8")
    else:
        target.write_text(target.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")

    with pytest.raises(SourceMissing) as err:
        load_sample(wh, sample_copy, loaded_at=LOADED_AT)

    assert file_name in str(err.value)
    assert SAMPLE_COMMAND in str(err.value)
    assert wh.table_names() == []


def test_malformed_value_loads_nothing_ac_req_001_2(wh: DuckDBWarehouse, sample_copy: Path) -> None:
    """AC-REQ-001-2: a value that cannot be stored exactly is rejected with its location, not rounded."""
    path = sample_copy / "focus_billing.csv"
    text = path.read_text(encoding="utf-8").replace(",36.00,0.80,36.00,36.00,", ",36.00,0.80,36.0000000001,36.00,", 1)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match=r"focus_billing.csv line 2, column BilledCost.*more than 9 decimal places"):
        load_sample(wh, sample_copy, loaded_at=LOADED_AT)
    assert wh.table_names() == []


def test_timestamp_without_time_zone_is_rejected_ac_req_001_2(wh: DuckDBWarehouse, sample_copy: Path) -> None:
    """AC-REQ-001-2: a charge period without a time zone is ambiguous, so the load stops."""
    path = sample_copy / "focus_billing.csv"
    good = ",2026-08-01T00:00:00Z,2026-08-02T00:00:00Z,"
    text = path.read_text(encoding="utf-8").replace(good, good.replace("00Z,2026-08-02", "00,2026-08-02"), 1)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="no time zone"):
        load_sample(wh, sample_copy, loaded_at=LOADED_AT)
    assert wh.table_names() == []


def test_duplicate_budget_rows_are_rejected_ac_req_001_2(wh: DuckDBWarehouse, sample_copy: Path) -> None:
    """AC-REQ-001-2: two budgets for the same department and month would double the plan."""
    path = sample_copy / "budget.csv"
    path.write_text(path.read_text(encoding="utf-8") + "AI,2026-11,1.00\n", encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate department x month"):
        load_sample(wh, sample_copy, loaded_at=LOADED_AT)
    assert wh.table_names() == []


def test_second_load_replaces_tables_ac_req_001_3(wh: DuckDBWarehouse) -> None:
    """AC-REQ-001-3: loading twice gives identical raw tables (replace, not append)."""
    tables = ["raw_focus_billing", "raw_gcp_billing_export", "raw_budget", MANIFEST_TABLE]

    def snapshot() -> dict[str, list[tuple]]:
        return {t: wh.query(f"SELECT * FROM variancelens.{t} ORDER BY ALL") for t in tables}

    load_sample(wh, loaded_at=LOADED_AT)
    first = snapshot()
    load_sample(wh, loaded_at=LOADED_AT)
    second = snapshot()

    assert first == second
    assert len(second["raw_focus_billing"]) == 646
    assert len(second["raw_gcp_billing_export"]) == 17
    assert len(second[MANIFEST_TABLE]) == 3


def test_manifest_records_source_file_rows_hash_and_time_ac_req_001_4(wh: DuckDBWarehouse) -> None:
    """AC-REQ-001-4: one manifest row per raw table with source, file, row count, SHA-256 and load time."""
    loaded = load_sample(wh, loaded_at=LOADED_AT)

    manifest = wh.query(
        "SELECT data_source, table_name, source_file, row_count, file_sha256, loaded_at "
        f"FROM variancelens.{MANIFEST_TABLE} ORDER BY table_name"
    )
    expected = [
        (
            "sample",
            "raw_budget",
            "data/sample/budget.csv",
            20,
            hashlib.sha256(BUDGET_CSV.read_bytes()).hexdigest(),
            LOADED_AT,
        ),
        (
            "sample",
            "raw_focus_billing",
            "data/sample/focus_billing.csv",
            646,
            hashlib.sha256(FOCUS_CSV.read_bytes()).hexdigest(),
            LOADED_AT,
        ),
        (
            "sample",
            "raw_gcp_billing_export",
            "data/sample/gcp_billing_export.csv",
            17,
            hashlib.sha256(GCP_CSV.read_bytes()).hexdigest(),
            LOADED_AT,
        ),
    ]
    assert manifest == expected
    assert sorted((t.table, t.row_count) for t in loaded) == [
        ("raw_budget", 20),
        ("raw_focus_billing", 646),
        ("raw_gcp_billing_export", 17),
    ]
