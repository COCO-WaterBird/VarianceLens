"""REQ-008 Recurring Showback Reporting: mart_shared_breakdown, check 13, the showback files.

A tiny fixture placed by the committed config/allocation_rules.yaml (tag
business_unit suffix -> department, Networking and Security -> Shared), so
the command line runs exactly as in production. Every expected value is
worked out by hand below.
"""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.config import Settings
from variancelens.ingest.load import load_sample
from variancelens.report.showback import render_showback, showback_facts, write_showback
from variancelens.transform.models import build_models
from variancelens.transform.quality import run_checks
from variancelens.variance.analysis import ReconciliationError
from variancelens.warehouse import DuckDBWarehouse, connect

FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "SubAccountId", "ServiceCategory", "ServiceName",
    "SubAccountName", "Tags", "BilledCost", "EffectiveCost",
]  # fmt: skip
OCT = ["2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"]
NOV = ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"]


def line(
    line_id: str, period: list[str], category: str, service: str, bu: str, billed: str, effective: str
) -> list[str]:
    day = period[0][:10]
    tags = json.dumps({"business_unit": bu}) if bu else ""
    return [line_id, "USD", *period, "Usage", f"{day}T00:00:00Z", f"{day}T01:00:00Z", "Google Cloud",
            "ACCT-SECRET-1", category, service, "Sub X", tags, billed, effective]  # fmt: skip


LINES = [
    # November. Direct: AI 60 + 40 = 100, Data 200, SRE 300 billed / 240 effective (a discount).
    line("N1", NOV, "Compute", "Compute Engine", "TempeAI", "60.00", "60.00"),
    line("N2", NOV, "Compute", "Compute Engine", "MesaAI", "40.00", "40.00"),
    line("N3", NOV, "Compute", "Compute Engine", "PeoriaData", "200.00", "200.00"),
    line("N4", NOV, "Compute", "Compute Engine", "PhoenixSRE", "300.00", "240.00"),
    # Shared pool 90 = two services.
    line("N5", NOV, "Networking", "Cloud VPC", "", "60.00", "60.00"),
    line("N6", NOV, "Security", "Cloud Armor", "", "30.00", "30.00"),
    # No rule matches.
    line("N7", NOV, "Compute", "Compute Engine", "", "50.00", "50.00"),
    # October: a pool with nobody to receive it, and unallocated cost.
    line("O1", OCT, "Networking", "Cloud VPC", "", "30.00", "30.00"),
    line("O2", OCT, "Compute", "Compute Engine", "", "20.00", "20.00"),
]
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
GCP = [["BA-G", "202609", "regular", "BigQuery", "2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z", "10.00", "0", "USD"]]

# By hand, November.
# BilledCost: base 100 + 200 + 300 = 600; pool 90 -> AI 15, Data 30, SRE 45 (AC-REQ-008-1);
#   Cloud VPC 60 -> 10 / 20 / 30, Cloud Armor 30 -> 5 / 10 / 15 (AC-REQ-008-2).
#   Month 740: AI 115 (15.5%), Data 230 (31.1%), SRE 345 (46.6%), Unallocated 50 (6.8%).
# EffectiveCost: base 100 + 200 + 240 = 540; AI 90 x 100 / 540 = 16.67, Data 33.33, SRE 40.00;
#   Cloud VPC 60 -> 11.11 / 22.22 / 26.67, Cloud Armor 30 -> 5.56 / 11.11 / 13.33.
#   Month 680: AI 116.67 (17.2%), Data 233.33 (34.3%), SRE 280.00 (41.2%), Unallocated 50 (7.4%).
# (department, lines, direct, shared, total, share %)
EXPECTED = {
    "BilledCost": [
        ("SRE", 1, "300.00", "45.00", "345.00", "46.6"),
        ("Data", 1, "200.00", "30.00", "230.00", "31.1"),
        ("AI", 2, "100.00", "15.00", "115.00", "15.5"),
    ],
    "EffectiveCost": [
        ("SRE", 1, "240.00", "40.00", "280.00", "41.2"),
        ("Data", 1, "200.00", "33.33", "233.33", "34.3"),
        ("AI", 2, "100.00", "16.67", "116.67", "17.2"),
    ],
}
EXPECTED_BREAKDOWN = {
    "BilledCost": [
        ("AI", "Cloud VPC", "10.00"), ("AI", "Cloud Armor", "5.00"),
        ("Data", "Cloud VPC", "20.00"), ("Data", "Cloud Armor", "10.00"),
        ("SRE", "Cloud VPC", "30.00"), ("SRE", "Cloud Armor", "15.00"),
    ],
    "EffectiveCost": [
        ("AI", "Cloud VPC", "11.11"), ("AI", "Cloud Armor", "5.56"),
        ("Data", "Cloud VPC", "22.22"), ("Data", "Cloud Armor", "11.11"),
        ("SRE", "Cloud VPC", "26.67"), ("SRE", "Cloud Armor", "13.33"),
    ],
}  # fmt: skip


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


@pytest.fixture()
def sample_dir(tmp_path: Path) -> Path:
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "focus_billing.csv", FOCUS_HEADER, LINES)
    write_csv(sample / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(sample / "budget.csv", ["department", "month", "budget_usd"], [["AI", "2026-11", "100.00"]])
    return sample


@pytest.fixture()
def wh(sample_dir: Path):
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse, sample_dir)
    build_models(warehouse)
    yield warehouse
    warehouse.close()


def section(facts: dict, metric: str) -> dict:
    (found,) = [s for s in facts["metrics"] if s["cost_metric"] == metric]
    return found


def check(wh: DuckDBWarehouse, name: str):
    (found,) = [c for c in run_checks(wh) if c.check_name == name]
    return found


@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_direct_shared_and_total_per_department_per_metric_ac_req_008_1(wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-008-1: pool 90 over 100 / 200 / 300 gives 115 / 230 / 345; each metric spread on its own direct cost."""
    s = section(showback_facts(wh, "2026-11"), metric)
    got = [
        (d["department"], d["lines"], d["direct_cost"], d["shared_cost"], d["total_cost"], d["share_pct"])
        for d in s["departments"]
    ]
    assert got == EXPECTED[metric]
    assert s["totals"]["shared_cost"] == "90.00"
    assert s["totals"]["total_cost"] == {"BilledCost": "740.00", "EffectiveCost": "680.00"}[metric]
    assert s["totals"]["lines"] == 7  # the two pool lines included
    markdown = render_showback(showback_facts(wh, "2026-11"))
    assert f"## {metric}: " in markdown
    assert f"| Department | Lines | Direct {metric} | Shared {metric} | Total {metric} | Share of month |" in markdown


@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_shared_cost_is_broken_down_by_pool_service_ac_req_008_2(wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-008-2: pool services 60 and 30 give each department its part of each; parts sum to its shared cost."""
    s = section(showback_facts(wh, "2026-11"), metric)
    assert [(b["department"], b["service"], b["amount"]) for b in s["shared_breakdown"]] == EXPECTED_BREAKDOWN[metric]
    assert [(p["service"], p["cost"], p["lines"]) for p in s["shared_pool_services"]] == [
        ("Cloud VPC", "60.00", 1),
        ("Cloud Armor", "30.00", 1),
    ]
    for d in s["departments"]:
        parts = sum(Decimal(b["amount"]) for b in s["shared_breakdown"] if b["department"] == d["department"])
        assert abs(parts - Decimal(d["shared_cost"])) < Decimal("0.01"), d


def test_breakdown_that_no_longer_sums_fails_the_check_ac_req_008_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-008-2: the check passes on the fixture; a breakdown row moved by 0.01 fails it as an error."""
    passed = check(wh, "shared_breakdown_reconciles")
    assert passed.passed, passed
    assert passed.observed == "0 of 6 department shares differ from their breakdown"
    wh.execute(
        f"UPDATE {wh.table('mart_shared_breakdown')} SET shared_amount = shared_amount + 0.01 "
        "WHERE department = 'Data' AND pool_service_name = 'Cloud Armor' AND cost_metric = 'BilledCost'"
    )
    failed = check(wh, "shared_breakdown_reconciles")
    assert (failed.passed, failed.severity) == (False, "error")
    assert failed.observed == (
        "1 of 6 department shares differ from their breakdown; largest: Data 2026-11 BilledCost difference 0.01"
    )


def test_unallocated_and_unspread_pool_are_their_own_rows_ac_req_008_3(wh: DuckDBWarehouse) -> None:
    """AC-REQ-008-3: Unallocated keeps its share and gets no shared cost; October's pool has nobody to receive it."""
    nov = section(showback_facts(wh, "2026-11"), "EffectiveCost")
    assert nov["unallocated"] == {
        "department": "Unallocated",
        "lines": 1,
        "direct_cost": "50.00",
        "shared_cost": "0.00",
        "total_cost": "50.00",
        "share_pct": "7.4",
    }
    assert nov["unspread_shared_pool"] is None
    octo = section(showback_facts(wh, "2026-10"), "BilledCost")
    assert octo["departments"] == []
    assert (octo["unspread_shared_pool"]["department"], octo["unspread_shared_pool"]["total_cost"]) == (
        "Shared",
        "30.00",
    )
    assert octo["unallocated"]["total_cost"] == "20.00"
    assert octo["shared_breakdown"] == []
    assert octo["totals"]["total_cost"] == "50.00"
    assert "Shared (not spread: no department to receive it)" in render_showback(showback_facts(wh, "2026-10"))


def test_total_that_does_not_reconcile_writes_nothing_ac_req_008_3(wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-REQ-008-3: a department total 0.01 off the staged total raises; no file is written."""
    wh.execute(
        f"UPDATE {wh.table('mart_department_monthly')} SET total_cost = total_cost + 0.01 "
        "WHERE department = 'AI' AND billing_month = '2026-11' AND cost_metric = 'BilledCost'"
    )
    out = tmp_path / "out"
    with pytest.raises(ReconciliationError, match="reported total 740.01 USD != staged total 740.00 USD"):
        write_showback(wh, "2026-11", out)
    assert not out.exists()


@pytest.fixture()
def duckdb_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    return tmp_path


def test_command_writes_identical_files_on_every_run_ac_req_008_4(
    sample_dir: Path, duckdb_env: Path, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-008-4: one command writes .md and .json; a rerun is byte-identical; labelled; no ids or tags."""
    assert pipeline.main(["rebuild", "--sample-dir", str(sample_dir)]) == pipeline.EXIT_OK
    out = duckdb_env / "out"
    assert pipeline.main(["showback", "--month", "2026-11", "--out-dir", str(out)]) == pipeline.EXIT_OK
    first = {p.name: p.read_bytes() for p in sorted(out.iterdir())}
    assert sorted(first) == ["showback_2026-11.json", "showback_2026-11.md"]
    assert pipeline.main(["showback", "--month", "2026-11", "--out-dir", str(out)]) == pipeline.EXIT_OK
    assert {p.name: p.read_bytes() for p in sorted(out.iterdir())} == first
    capsys.readouterr()

    facts = json.loads(first["showback_2026-11.json"])
    assert (facts["report_month"], facts["currency"], facts["data_source"]["synthetic"]) == ("2026-11", "USD", True)
    assert facts["rules_version"] == "4"
    assert [s["cost_metric"] for s in facts["metrics"]] == ["EffectiveCost", "BilledCost"]
    markdown = first["showback_2026-11.md"].decode()
    assert "Allocation rules version 4" in markdown
    assert "synthetic sample" in markdown
    for text in (first["showback_2026-11.json"].decode(), markdown):
        for secret in ("ACCT-SECRET-1", "Sub X", "business_unit", "TempeAI", "PeoriaData", "N1", "N7", "BA-G"):
            assert secret not in text, secret


def test_command_exits_2_and_writes_nothing_when_a_blocking_check_fails_ac_req_008_3(
    sample_dir: Path, duckdb_env: Path, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-008-3: a staged line changed by 0.01 fails cost_reconciliation; showback exits 2, no file."""
    assert pipeline.main(["rebuild", "--sample-dir", str(sample_dir)]) == pipeline.EXIT_OK
    wh = connect(Settings.from_env())
    wh.execute(f"UPDATE {wh.table('stg_billing')} SET billed_cost = billed_cost + 0.01 WHERE line_id = 'N3'")
    wh.close()
    out = duckdb_env / "out"
    assert pipeline.main(["showback", "--month", "2026-11", "--out-dir", str(out)]) == pipeline.EXIT_DQ
    assert not out.exists()
    capsys.readouterr()
