"""REQ-019 Cloudability-format CSV import (MOCKED FORMAT, no live API): AC-REQ-019-1..4.

The fixture is the committed sample plus the mocked example
data/examples/cloudability/cloudability_costs.csv: 12 rows, 1..3 November 2026.
Expected values by hand from that file:

* Cost (Unblended) 120 + 80 + 10 + 25 on 1 and 2 Nov, 150 + 80 + 10 + 25 on 3 Nov:
  235 + 235 + 265 = 735.00 (BilledCost). Cost (Amortized): EC2 110, 110, 140, the
  rest equal: 225 + 225 + 255 = 705.00 (EffectiveCost).
* By the committed rules: Atlas Orion -> Engineering (EC2 120 + 120 + 150 = 390
  billed, 360 effective); Horizon Eclipse -> Data (Redshift 240); the VPC lines are
  Networking -> Shared (30); Orion Zenith -> SRE (Azure OpenAI 75).
"""

from __future__ import annotations

import logging
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.config import CLOUDABILITY_IMPORT_FILE, ROOT, SAMPLE_DIR
from variancelens.ingest import cloudability
from variancelens.ingest.cloudability import ImportConfigError, load_config, read_export
from variancelens.ingest.load import load_sample
from variancelens.transform.models import build_models
from variancelens.transform.quality import run_checks
from variancelens.warehouse import DuckDBWarehouse

EXAMPLE = ROOT / "data" / "examples" / "cloudability" / "cloudability_costs.csv"
HEADER = (
    "Date,Vendor,Account Identifier,Account Name,Service Name,Region,Usage Family,Cost (Unblended),Cost (Amortized)"
)


def data_dir(tmp_path: Path, export: str | None = None) -> Path:
    """The committed sample plus a Cloudability export (the mocked example unless ``export`` is given)."""
    target = tmp_path / "data"
    target.mkdir()
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copy(path, target / path.name)
    if export is None:
        shutil.copy(EXAMPLE, target / cloudability.FILE_NAME)
    else:
        (target / cloudability.FILE_NAME).write_text(export, encoding="utf-8")
    return target


def built(directory: Path) -> DuckDBWarehouse:
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, directory)
    build_models(wh)
    return wh


@pytest.fixture()
def wh(tmp_path: Path):
    warehouse = built(data_dir(tmp_path))
    yield warehouse
    warehouse.close()


def checks(wh: DuckDBWarehouse) -> dict[str, tuple[bool, str]]:
    return {r.check_name: (r.passed, r.observed) for r in run_checks(wh)}


# --------------------------------------------------------------------------- AC-REQ-019-1
def test_example_is_read_through_the_column_mapping_ac_req_019_1(caplog: pytest.LogCaptureFixture) -> None:
    """AC-REQ-019-1: 12 rows renamed to the fields, typed, default currency; the unmapped column is logged."""
    with caplog.at_level(logging.INFO, logger="variancelens.ingest.cloudability"):
        table = read_export(EXAMPLE, load_config())
    assert table.column_names == list(cloudability.FIELDS)
    assert table.num_rows == 12
    assert sum(table.column("unblended_cost").to_pylist(), Decimal(0)) == Decimal("735.00")
    assert sum(table.column("amortized_cost").to_pylist(), Decimal(0)) == Decimal("705.00")
    assert set(table.column("currency").to_pylist()) == {"USD"}  # no Currency column: default_currency
    assert str(table.column("usage_date")[0]) == "2026-11-01"
    assert "['Usage Family']" in caplog.text


def test_byte_order_mark_and_mapped_currency_ac_req_019_1(tmp_path: Path) -> None:
    """AC-REQ-019-1: a leading byte-order mark is not part of the first header; a Currency column is used."""
    path = tmp_path / "export.csv"
    text = (
        "Date,Vendor,Service Name,Currency,Cost (Unblended),Cost (Amortized)\n"
        "2026-11-01,Amazon,AWS Lambda,EUR,1.50,1.25\n"
    )
    path.write_text("﻿" + text, encoding="utf-8")
    table = read_export(path, load_config())
    assert table.column("currency").to_pylist() == ["EUR"]
    assert table.column("account_name").to_pylist() == [None]


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("2026-11-31,Amazon,a,A,AWS Lambda,r,f,1.00,1.00", "line 2, column Date: '2026-11-31' is not a calendar date"),
        ("11/01/2026,Amazon,a,A,AWS Lambda,r,f,1.00,1.00", "column Date: '11/01/2026' is not a date YYYY-MM-DD"),
        ("2026-11-01,Amazon,a,A,AWS Lambda,r,f,1.0O,1.00", "column Cost (Unblended): '1.0O' is not a number"),
        ("2026-11-01,,a,A,AWS Lambda,r,f,1.00,1.00", "column Vendor: empty, but required"),
        ("2026-11-01,Amazon,a,A,AWS Lambda,r,f,1.00", "line 2: 8 fields, header has 9"),
    ],
)
def test_bad_values_load_nothing_ac_req_019_1(tmp_path: Path, row: str, message: str) -> None:
    """AC-REQ-019-1: a bad row names its line and column, and no table is written."""
    directory = data_dir(tmp_path, f"{HEADER}\n{row}\n")
    wh = DuckDBWarehouse(":memory:")
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        load_sample(wh, directory)
    assert wh.table_names() == []
    wh.close()


def test_missing_column_and_empty_file_say_what_to_do_ac_req_019_1(tmp_path: Path) -> None:
    """AC-REQ-019-1: a missing required column points at the mapping and says the format is mocked."""
    path = tmp_path / "export.csv"
    path.write_text("Date,Vendor,Service Name,Cost\n2026-11-01,Amazon,AWS Lambda,1.00\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"missing required columns.*MOCKED FORMAT.*cloudability_import\.yaml"):
        read_export(path, load_config())
    path.write_text(HEADER + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="has no data rows; remove the file to import nothing"):
        read_export(path, load_config())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("version: 1", "has no top-level version"),
        ('  usage_date: "Date"', r"columns needs a CSV header for \['usage_date'\]"),
        ('  region: "Region"', None),  # an optional field may be left out
        ("default_currency: USD", "default_currency '' is not a 3-letter"),
    ],
)
def test_import_config_is_validated_ac_req_019_1(tmp_path: Path, change: str, message: str | None) -> None:
    """AC-REQ-019-1: the committed mapping loads; a broken one names the key."""
    text = CLOUDABILITY_IMPORT_FILE.read_text(encoding="utf-8")
    assert change in text
    path = tmp_path / "import.yaml"
    path.write_text(text.replace(change, ""), encoding="utf-8")
    if message is None:
        assert "region" not in load_config(path).columns
    else:
        with pytest.raises(ImportConfigError, match=message):
            load_config(path)
    path.write_text(text.replace('  vendor: "Vendor"', '  vendor: "Vendor"\n  sku: "SKU"'), encoding="utf-8")
    with pytest.raises(ImportConfigError, match=r"unknown fields under columns: \['sku'\]"):
        load_config(path)


# --------------------------------------------------------------------------- AC-REQ-019-2
def test_staged_as_its_own_source_ac_req_019_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-019-2: CLOUDABILITY lines with mapped providers and categories, daily usage, November billing period."""
    rows = wh.query(
        f"SELECT provider_name, service_name, service_category, COUNT(*), SUM(billed_cost), SUM(effective_cost) "
        f"FROM {wh.table('stg_billing')} WHERE source_system = 'CLOUDABILITY' "
        f"GROUP BY provider_name, service_name, service_category ORDER BY service_name"
    )
    assert rows == [
        ("Amazon Web Services", "Amazon Elastic Compute Cloud", "Compute", 3, Decimal("390"), Decimal("360")),
        ("Amazon Web Services", "Amazon Redshift", "Analytics", 3, Decimal("240"), Decimal("240")),
        ("Amazon Web Services", "Amazon Virtual Private Cloud", "Networking", 3, Decimal("30"), Decimal("30")),
        ("Microsoft Azure", "Azure OpenAI Service", "AI and Machine Learning", 3, Decimal("75"), Decimal("75")),
    ]
    shape = wh.query(
        f"SELECT DISTINCT billing_month, charge_category, charge_frequency, billing_currency, "
        f"CAST(billing_period_start AS VARCHAR), CAST(billing_period_end AS VARCHAR), "
        f"date_diff('second', charge_period_start, charge_period_end) "
        f"FROM {wh.table('stg_billing')} WHERE source_system = 'CLOUDABILITY'"
    )
    assert shape == [
        ("2026-11", "Usage", "Usage-Based", "USD", "2026-11-01 00:00:00+00", "2026-12-01 00:00:00+00", 86400)
    ]


def test_allocated_reconciled_and_checked_ac_req_019_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-019-2: the committed rules allocate the lines; raw = staged; every blocking check passes."""
    allocated = wh.query(
        f"SELECT department, SUM(billed_cost), SUM(effective_cost) FROM {wh.table('mart_cost_allocated')} "
        f"WHERE source_system = 'CLOUDABILITY' GROUP BY department ORDER BY department"
    )
    assert allocated == [
        ("Data", Decimal("240"), Decimal("240")),
        ("Engineering", Decimal("390"), Decimal("360")),
        ("SRE", Decimal("75"), Decimal("75")),
        ("Shared", Decimal("30"), Decimal("30")),
    ]
    raw = wh.query(
        f"SELECT line_count, amount FROM {wh.table('mart_reconciliation')} WHERE layer = 'raw' "
        f"AND source_system = 'CLOUDABILITY' AND billing_month = '2026-11' ORDER BY cost_metric"
    )
    assert raw == [(12, Decimal("735")), (12, Decimal("705"))]  # BilledCost, EffectiveCost
    results = checks(wh)
    failed = {name for name, (passed, _) in results.items() if not passed}
    assert failed <= {"budget_coverage", "charge_category_values"}  # warnings only
    assert results["raw_row_counts"] == (
        True,
        "raw_budget=20/20 raw_cloudability_costs=12/12 raw_focus_billing=646/646 raw_gcp_billing_export=17/17",
    )
    ai = wh.query(
        f"SELECT department, SUM(cost) FROM {wh.table('mart_ai_spend')} WHERE service_name = 'Azure OpenAI Service' "
        f"AND cost_metric = 'BilledCost' GROUP BY department"
    )
    assert ai == [("SRE", Decimal("75"))]


# --------------------------------------------------------------------------- AC-REQ-019-3
def test_a_cloud_month_in_two_sources_is_blocked_ac_req_019_3(tmp_path: Path) -> None:
    """AC-REQ-019-3: Google in the export and Google Cloud in the sample's November: error check fails, named."""
    rows = EXAMPLE.read_text(encoding="utf-8") + "2026-11-04,Google,p-1,Atlas Orion,BigQuery,us,Query,5.00,5.00\n"
    wh = built(data_dir(tmp_path, rows))
    try:
        assert checks(wh)["cloudability_overlap"] == (
            False,
            "1 provider-months in both the Cloudability export and another source; first: 2026-11 Google Cloud",
        )
    finally:
        wh.close()


def test_without_an_export_nothing_changes_ac_req_019_3(tmp_path: Path) -> None:
    """AC-REQ-019-3: no file -> an empty table, no manifest row, the checks as before."""
    target = tmp_path / "data"
    shutil.copytree(SAMPLE_DIR, target)
    wh = built(target)
    try:
        assert wh.query(f"SELECT COUNT(*) FROM {wh.table(cloudability.TABLE)}") == [(0,)]
        assert wh.columns(cloudability.TABLE) == list(cloudability.FIELDS)
        assert wh.query(f"SELECT table_name FROM {wh.table('raw_load_manifest')} ORDER BY table_name") == [
            ("raw_budget",),
            ("raw_focus_billing",),
            ("raw_gcp_billing_export",),
        ]
        results = checks(wh)
        assert results["raw_row_counts"] == (
            True,
            "raw_budget=20/20 raw_focus_billing=646/646 raw_gcp_billing_export=17/17",
        )
        assert results["cloudability_overlap"] == (
            True,
            "0 provider-months in both the Cloudability export and another source",
        )
    finally:
        wh.close()


# --------------------------------------------------------------------------- AC-REQ-019-4
def test_end_to_end_with_the_mocked_example_ac_req_019_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-019-4: rebuild from a directory with the export, then variance and status read it."""
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    assert pipeline.main(["rebuild", "--sample-dir", str(data_dir(tmp_path))]) == pipeline.EXIT_OK
    assert '"raw_cloudability_costs": 12' in capsys.readouterr().out
    assert pipeline.main(["variance", "--month", "2026-11"]) == pipeline.EXIT_OK
    capsys.readouterr()
    pipeline.main(["status", "--month", "2026-11"])
    out = capsys.readouterr().out
    assert '"table_name": "raw_cloudability_costs"' in out
    assert "raw_cloudability_costs: charges for 2026-11 cover 2026-11-01 to 2026-11-03 only" in out


def test_the_format_is_labelled_mocked_ac_req_019_4() -> None:
    """AC-REQ-019-4: the mapping, the example and the module say the format is mocked."""
    assert "MOCKED FORMAT" in CLOUDABILITY_IMPORT_FILE.read_text(encoding="utf-8")
    assert "**mocked**" in (EXAMPLE.parent / "README.md").read_text(encoding="utf-8")
    assert "MOCKED FORMAT, no live API" in (cloudability.__doc__ or "")
