"""REQ-005 Data Quality Validation: the checks in sql/variancelens/checks/.

Each test copies the committed sample, breaks one thing in the source file and
rebuilds on in-memory DuckDB, so a check is exercised through the same load and
staging path the real data takes.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.config import SAMPLE_DIR
from variancelens.transform.quality import CheckResult, check_files, run_checks
from variancelens.warehouse import DuckDBWarehouse

Row = dict[str, str]


def copy_sample(tmp_path: Path, change: Callable[[list[Row]], list[Row]] | None = None) -> Path:
    """Copy data/sample/ to tmp_path, passing the FOCUS rows through ``change``."""
    sample = tmp_path / "sample"
    sample.mkdir()
    for path in SAMPLE_DIR.glob("*.csv"):
        (sample / path.name).write_bytes(path.read_bytes())
    if change is not None:
        with (SAMPLE_DIR / "focus_billing.csv").open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            header = list(reader.fieldnames or [])
            rows = change(list(reader))
        with (sample / "focus_billing.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=header, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return sample


def rebuild(sample: Path) -> tuple[pipeline.RebuildSummary, DuckDBWarehouse]:
    wh = DuckDBWarehouse(":memory:", "variancelens")
    return pipeline.rebuild(wh, sample), wh


def result(summary: pipeline.RebuildSummary, name: str) -> CheckResult:
    (found,) = [c for c in summary.checks if c.check_name == name]
    return found


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory) -> pipeline.RebuildSummary:
    summary, wh = rebuild(copy_sample(tmp_path_factory.mktemp("clean")))
    wh.close()
    return summary


def test_every_check_returns_one_row_with_the_contract_columns_ac_req_005_1(clean: pipeline.RebuildSummary) -> None:
    """AC-REQ-005-1: one row per check file, with name, severity, passed, observed, expected, detail."""
    files = check_files()
    assert len(files) == 15
    assert len(clean.checks) == len(files)
    assert len({c.check_name for c in clean.checks}) == len(files)
    for check in clean.checks:
        assert check.severity in ("error", "warn"), check
        assert isinstance(check.passed, bool), check
        assert check.observed and check.expected and check.detail, check


def test_clean_sample_passes_every_check(clean: pipeline.RebuildSummary) -> None:
    assert [c.check_name for c in clean.checks if not c.passed] == []
    assert result(clean, "raw_row_counts").observed == (
        "raw_budget=20/20 raw_focus_billing=646/646 raw_gcp_billing_export=17/17"
    )
    assert result(clean, "single_billing_currency").observed == "1 currencies: USD"


def blank_service_name(rows: list[Row]) -> list[Row]:
    rows[0]["ServiceName"] = ""
    return rows


def test_null_key_field_fails_as_error_ac_req_005_2(tmp_path: Path) -> None:
    """AC-REQ-005-2: a blank ServiceName fails the not-null check with severity error."""
    summary, wh = rebuild(copy_sample(tmp_path, blank_service_name))
    wh.close()
    check = result(summary, "staging_key_fields_not_null")
    assert (check.passed, check.severity) == (False, "error")
    assert check.observed == "1 lines with a NULL key field"
    assert summary.blocked


def test_null_key_field_makes_the_command_exit_2_ac_req_005_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path
) -> None:
    """AC-REQ-005-2: the pipeline exits 2 (data-quality block); nothing past the checks runs."""
    sample = copy_sample(tmp_path, blank_service_name)
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    code = pipeline.main(["rebuild", "--sample-dir", str(sample)])
    summary = json.loads(capsys.readouterr().out)
    assert code == pipeline.EXIT_DQ
    assert summary["blocked"] is True
    assert not list(tmp_path.glob("**/report_*"))


def move_two_charges_out_of_period(rows: list[Row]) -> list[Row]:
    moved = 0
    for row in rows:
        if row["ChargeClass"] == "" and row["BillingPeriodStart"].startswith("2026-09") and moved < 2:
            row["ChargePeriodStart"] = "2026-10-03T00:00:00Z"  # after the September billing period ends
            row["ChargePeriodEnd"] = "2026-10-04T00:00:00Z"
            moved += 1
    return rows


def test_charge_outside_billing_period_fails_with_row_count_ac_req_005_3(tmp_path: Path) -> None:
    """AC-REQ-005-3: charges outside their billing period fail the date check; observed gives the count."""
    summary, wh = rebuild(copy_sample(tmp_path, move_two_charges_out_of_period))
    wh.close()
    check = result(summary, "charge_period_in_billing_period")
    assert (check.passed, check.severity) == (False, "error")
    assert check.observed == "2 lines outside their billing period"


def test_correction_for_an_earlier_period_is_not_a_date_failure(clean: pipeline.RebuildSummary) -> None:
    """The sample's ChargeClass=Correction line charges 2026-10 inside a later billing period, by design."""
    with (SAMPLE_DIR / "focus_billing.csv").open(newline="", encoding="utf-8") as f:
        corrections = [r for r in csv.DictReader(f) if r["ChargeClass"] == "Correction"]
    assert corrections, "the sample should contain a correction line"
    assert all(r["ChargePeriodStart"] < r["BillingPeriodStart"] for r in corrections)
    assert result(clean, "charge_period_in_billing_period").passed


def deliver_file_twice(rows: list[Row]) -> list[Row]:
    return rows + [dict(r) for r in rows]


def test_same_file_loaded_twice_is_detected_by_line_identity_ac_req_005_4(tmp_path: Path) -> None:
    """AC-REQ-005-4: the same FOCUS file delivered twice in one run is reported by line id, and nothing is dropped."""
    summary, wh = rebuild(copy_sample(tmp_path, deliver_file_twice))
    try:
        check = result(summary, "duplicate_line_ids")
        assert (check.passed, check.severity) == (False, "error")
        assert check.observed == "646 repeated lines (646 line ids); 17 lines without a line id not checked"
        # reported, not silently removed: the checks never change the data
        assert summary.tables["stg_billing"] == 2 * 646 + 17
    finally:
        wh.close()


def drop_resource_id_of_equal_amount_pair(rows: list[Row]) -> list[Row]:
    # The sample's equal-amount pair shares a ResourceId; FOCUS allows it to be absent, so test that case.
    for row in rows:
        if row["x_LineId"] in ("L000645", "L000646"):
            row["ResourceId"] = ""
    return rows


def test_equal_amounts_without_resource_id_are_both_kept_ac_req_005_4(tmp_path: Path) -> None:
    """AC-REQ-005-4: two different lines with equal amounts and no ResourceId are kept and not flagged."""
    summary, wh = rebuild(copy_sample(tmp_path, drop_resource_id_of_equal_amount_pair))
    try:
        rows = wh.query(
            f"SELECT line_id, resource_id, billed_cost, effective_cost FROM {wh.table('stg_billing')} "
            f"WHERE line_id IN ('L000645', 'L000646') ORDER BY line_id"
        )
        assert [r[0] for r in rows] == ["L000645", "L000646"]
        assert rows[0][1] is None and rows[1][1] is None
        assert rows[0][2:] == rows[1][2:]
        assert result(summary, "duplicate_line_ids").passed
    finally:
        wh.close()


def test_short_raw_table_fails_row_count_check(tmp_path: Path) -> None:
    """A raw table that lost rows after loading (e.g. partial reload) no longer matches the manifest."""
    wh = DuckDBWarehouse(":memory:", "variancelens")
    try:
        pipeline.rebuild(wh, copy_sample(tmp_path))
        wh.execute(f"DELETE FROM {wh.table('raw_budget')} WHERE department = 'SRE'")

        check = [c for c in run_checks(wh) if c.check_name == "raw_row_counts"][0]
        assert not check.passed
        assert "raw_budget=16/20" in check.observed
    finally:
        wh.close()


def test_second_currency_fails_single_currency_check(tmp_path: Path) -> None:
    def one_line_in_eur(rows: list[Row]) -> list[Row]:
        rows[0]["BillingCurrency"] = "EUR"
        return rows

    summary, wh = rebuild(copy_sample(tmp_path, one_line_in_eur))
    wh.close()
    check = result(summary, "single_billing_currency")
    assert not check.passed
    assert check.observed == "2 currencies: EUR, USD"
