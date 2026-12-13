"""Default data source: the Google Cloud rows of the official FOCUS 1.0 sample.

Most tests use a small CSV written here that has the same shape and quirks as
the real extract (hourly lines, lowercase 'usage', ServiceCategory 'GCP',
empty SubAccountName, EffectiveCost 0, two lines that differ only in Id). The
last test checks the real extract when scripts/download_sample.py has run.
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest

import finops_reporter.load as load_mod
from finops_reporter.config import DATA_DIR, FOCUS_GCP_CSV, ROOT, Settings
from finops_reporter.load import load_all, loaded_source
from finops_reporter.models import build_models
from finops_reporter.pipeline import EXIT_ERROR, EXIT_OK, run
from finops_reporter.quality import blocking_failures, run_checks
from finops_reporter.report import render
from finops_reporter.summarize import offline_summary
from finops_reporter.variance import find_variances
from finops_reporter.verify import SummaryOutcome, verify_summary
from finops_reporter.warehouse import DuckDBWarehouse

HEADER = ["BilledCost", "BillingAccountId", "BillingCurrency", "BillingPeriodEnd", "BillingPeriodStart",
          "ChargeCategory", "ChargePeriodEnd", "ChargePeriodStart", "EffectiveCost", "ListCost", "ProviderName",
          "RegionId", "ResourceId", "ServiceCategory", "Id", "ServiceName", "SkuId", "SubAccountId",
          "SubAccountName", "Tags"]
PROCUREMENT = '{"application": "App", "environment": "prod", "business_unit": "SomewhereProcurement"}'


def _row(i, start, billed, service="Networking", sku="SKU-1", tags=""):
    end = start[:11] + f"{int(start[11:13]) + 1:02d}" + start[13:]
    return [billed, "BA-TEST", "USD", "2024-03-31 07:00:00", "2024-03-01 08:00:00", "usage", end, start,
            "0.00000000000", billed, "Google Cloud", "us-central1", "", "GCP", str(1000 + i), service, sku,
            "SA-TEST", "", tags]


ROWS = [
    _row(1, "2024-03-20 15:00:00", "0.02500000000"),
    _row(2, "2024-03-20 15:00:00", "0.02500000000"),          # same as row 1 except Id: not a duplicate
    _row(3, "2024-03-20 16:00:00", "0.02500000000"),          # same day, next hour: not a duplicate
    _row(4, "2024-03-21 02:00:00", "0.00008000000", "Cloud Key Management Service (KMS)", "SKU-2", PROCUREMENT),
    _row(5, "2024-03-21 03:00:00", "1.10000000000", "Cloud SQL", "SKU-3", PROCUREMENT),
]
BILLED = sum(Decimal(r[0]) for r in ROWS)


def _write_csv(path: Path, rows=ROWS) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(HEADER)
        w.writerows(rows)
    return path


@pytest.fixture()
def gcp_csv(tmp_path):
    return _write_csv(tmp_path / "focus_gcp_billing.csv")


@pytest.fixture()
def gcp_wh(gcp_csv):
    wh = DuckDBWarehouse(":memory:")
    load_all(wh, "focus-gcp", focus_csv=gcp_csv)
    build_models(wh)
    yield wh
    wh.close()


def _check(results, name):
    return next(r for r in results if r.check_name == name)


def test_loads_billing_only_and_records_the_source(gcp_wh):
    assert loaded_source(gcp_wh) == "focus-gcp"
    m = gcp_wh.query_df("SELECT table_name, row_count, required_nonempty FROM finops_raw.load_manifest "
                        "ORDER BY table_name")
    assert dict(zip(m.table_name, m.row_count)) == {"budget": 0, "focus_billing": 5, "gcp_billing_export": 0}
    # Nothing synthetic is mixed in, although data/budget.csv exists in the repository.
    assert gcp_wh.query_df("SELECT COUNT(*) AS n FROM finops_raw.budget").n[0] == 0
    assert list(gcp_wh.query_df("SELECT DISTINCT billing_month FROM finops_mart.stg_billing").billing_month) == \
        ["2024-03"]


def test_values_and_dates_are_kept(gcp_wh):
    raw = gcp_wh.query_df("SELECT * FROM finops_raw.focus_billing ORDER BY Id")
    assert list(raw.ChargeCategory.unique()) == ["usage"]                      # raw value untouched
    assert str(raw.BillingPeriodStart.iloc[0]) == "2024-03-01 08:00:00"
    assert str(raw.BillingPeriodEnd.iloc[0]) == "2024-03-31 07:00:00"
    assert Decimal(str(round(raw.BilledCost.sum(), 8))) == BILLED
    assert raw.EffectiveCost.sum() == 0
    stg = gcp_wh.query_df("SELECT COUNT(*) AS n, SUM(billed_cost) AS billed, SUM(effective_cost) AS eff "
                          "FROM finops_mart.stg_billing")
    assert stg.n[0] == len(ROWS)                                               # hourly + Id-only lines kept
    assert round(stg.billed[0], 8) == float(BILLED)
    assert stg.eff[0] == 0                                                     # BilledCost is not used as EffectiveCost


def test_checks_warn_but_do_not_block(gcp_wh):
    results = run_checks(gcp_wh, "2024-03")
    assert blocking_failures(results) == []
    month = _check(results, "report_month_complete")
    assert (month.passed, month.severity) == (False, "warn")
    assert "2024-03-20 to 2024-03-21" in month.observed
    conf = _check(results, "focus_value_conformance")
    assert not conf.passed and conf.observed.startswith("5 rows with a non-FOCUS ChargeCategory")
    assert _check(results, "duplicates_removed").passed
    assert _check(results, "raw_row_counts").passed
    assert _check(results, "focus_conformance").passed                         # 'usage' matched case-insensitively


def test_incomplete_month_blocks_once_a_budget_is_given(tmp_path, gcp_csv):
    budget = tmp_path / "budget.csv"
    budget.write_text("department,month,budget_usd\nProcurement,2024-03,10\n")
    wh = DuckDBWarehouse(":memory:")
    load_all(wh, "focus-gcp", focus_csv=gcp_csv, budget_path=budget)
    build_models(wh)
    results = run_checks(wh, "2024-03")
    assert "report_month_complete" in {r.check_name for r in blocking_failures(results)}
    wh.close()


def test_facts_say_what_is_unavailable(gcp_wh):
    res = find_variances(gcp_wh, "2024-03")
    facts = res.facts()
    assert facts["data_source"]["id"] == "focus-gcp" and facts["data_source"]["synthetic"] is False
    a = facts["availability"]
    for name in ("budget_variance", "month_over_month", "variance_drivers", "daily_anomalies",
                 "unallocated_share", "full_month"):
        assert a[name]["available"] is False and a[name]["reason"], name
    t = facts["totals"]
    assert t["total_cost"] == 0
    assert t["total_billed_cost"] == round(float(BILLED), 2)
    assert t["total_budget"] is None and t["total_variance_amount"] is None
    assert facts["coverage"]["first_charge_date"] == "2024-03-20"
    assert facts["coverage"]["last_charge_date"] == "2024-03-21"
    assert facts["coverage"]["line_count"] == len(ROWS)
    assert {d["department"] for d in facts["direct_costs_by_department"]} == {"Procurement", "Unallocated"}
    assert all(d["budget"] is None for d in facts["departments"])
    assert res.findings == []


def test_offline_commentary_verifies_and_report_labels_source(gcp_wh):
    facts = find_variances(gcp_wh, "2024-03").facts()
    summary = offline_summary(facts)
    vr = verify_summary(summary, facts)
    assert vr.passed, vr.problems
    assert any("Not available for this data" in c for c in summary["data_caveats"])
    report = render(facts, SummaryOutcome("verified", summary, vr, 1), "offline", "p@1", "run-1")
    assert "**Data source:** FinOps Foundation FOCUS 1.0 sample data, Google Cloud rows" in report.markdown
    assert "partial month" in report.markdown
    assert "## Not available for this data" in report.markdown
    assert "Budget comparison: not available" in report.markdown
    assert "synthetic" not in report.subject
    assert "Data source:" in report.html and "Data source:" in report.slack_text


def test_pipeline_default_entry_uses_real_extract(tmp_path, gcp_csv, monkeypatch):
    for var in ("SLACK_WEBHOOK_URL", "ALERT_SLACK_WEBHOOK_URL", "SMTP_HOST"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(load_mod, "FOCUS_GCP_CSV", gcp_csv)
    settings = Settings(backend="duckdb", duckdb_path=tmp_path / "wh.duckdb")
    assert settings.data_source == "focus-gcp"
    out = tmp_path / "out"
    assert run(None, settings, notify=False, output_dir=out, runs_dir=tmp_path / "runs") == EXIT_OK
    report = json.loads((out / "report_2024-03.json").read_text())
    assert report["facts"]["data_source"]["id"] == "focus-gcp"
    assert report["status"] == "verified"

    # --skip-load never silently reports another source than the one loaded.
    demo = Settings(data_source="synthetic-demo", backend="duckdb", duckdb_path=tmp_path / "wh.duckdb")
    assert run("2024-03", demo, skip_load=True, notify=False, output_dir=out, runs_dir=tmp_path / "runs",
               source_explicit=True) == EXIT_ERROR
    demo = Settings(data_source="synthetic-demo", backend="duckdb", duckdb_path=tmp_path / "wh.duckdb")
    assert run("2024-03", demo, skip_load=True, notify=False, output_dir=out,
               runs_dir=tmp_path / "runs") == EXIT_OK
    assert demo.data_source == "focus-gcp"


def test_missing_extract_names_the_command(tmp_path):
    wh = DuckDBWarehouse(":memory:")
    with pytest.raises(load_mod.SourceMissing, match="scripts/download_sample.py"):
        load_all(wh, "focus-gcp", focus_csv=tmp_path / "nope.csv")
    wh.close()


# --------------------------------------------------------------------------- #
# scripts/download_sample.py (no network)
# --------------------------------------------------------------------------- #
def _download_module():
    spec = importlib.util.spec_from_file_location("download_sample", ROOT / "scripts" / "download_sample.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_extract_streams_one_provider_unchanged(tmp_path):
    dl = _download_module()
    other = list(ROWS[0])
    other[HEADER.index("ProviderName")] = "Microsoft"
    multiline = list(ROWS[4])
    multiline[HEADER.index("Tags")] = '{"note": "line one\nline two"}'
    src = tmp_path / "table.csv.gz"
    with gzip.open(src, "wt", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows([ROWS[0], other, multiline, ROWS[1]])
    stats = dl.extract_provider(src, tmp_path / "out.csv")
    assert stats["rows_scanned"] == 4 and stats["rows"] == 3
    assert stats["billing_months"] == ["2024-03"] and stats["billing_currency"] == ["USD"]
    assert Decimal(stats["billed_cost_sum"]) == Decimal("0.025") * 2 + Decimal("1.1")
    assert stats["effective_cost_sum"] == "0"
    with (tmp_path / "out.csv").open(newline="", encoding="utf-8") as fh:
        out = list(csv.reader(fh))
    assert out[0] == HEADER
    assert out[1:] == [ROWS[0], multiline, ROWS[1]]                            # every value as delivered


def test_extract_expectations_catch_a_changed_file():
    dl = _download_module()
    good = {"rows": 115, "billing_currency": ["USD"], "billing_months": ["2024-03"],
            "charge_period_start_min": "2024-03-20T15:00", "charge_period_start_max": "2024-03-21T14:00",
            "billed_cost_sum": "3.10852600", "effective_cost_sum": "0.000"}
    assert dl.check_expected(good) == []
    assert dl.check_expected({**good, "rows": 114}) == ["rows: expected 115, got 114"]


# --------------------------------------------------------------------------- #
# The real extract (only when downloaded)
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(not FOCUS_GCP_CSV.exists(), reason="run python scripts/download_sample.py first")
def test_real_extract_matches_the_published_sample():
    wh = DuckDBWarehouse(":memory:")
    counts = load_all(wh, "focus-gcp", focus_csv=FOCUS_GCP_CSV, budget_path=None)
    build_models(wh)
    assert counts["finops_raw.focus_billing"] == 115
    raw = wh.query_df("SELECT COUNT(*) AS n, SUM(BilledCost) AS billed, SUM(EffectiveCost) AS eff, "
                      "MIN(ChargePeriodStart) AS first, MAX(ChargePeriodStart) AS last, "
                      "COUNT(DISTINCT BillingCurrency) AS currencies FROM finops_raw.focus_billing "
                      "WHERE ProviderName = 'Google Cloud'")
    assert raw.n[0] == 115 and raw.currencies[0] == 1
    assert round(raw.billed[0], 6) == 3.108526 and raw.eff[0] == 0
    assert str(raw["first"][0]) == "2024-03-20 15:00:00" and str(raw["last"][0]) == "2024-03-21 14:00:00"
    stg = wh.query_df("SELECT COUNT(*) AS n, ROUND(SUM(billed_cost), 6) AS billed, "
                      "MIN(billing_month) AS m0, MAX(billing_month) AS m1 FROM finops_mart.stg_billing")
    assert (stg.n[0], stg.billed[0], stg.m0[0], stg.m1[0]) == (115, 3.108526, "2024-03", "2024-03")
    assert blocking_failures(run_checks(wh, "2024-03")) == []
    assert (DATA_DIR / "budget.csv").exists()                                  # present, and still not loaded
    assert wh.query_df("SELECT COUNT(*) AS n FROM finops_raw.budget").n[0] == 0
    wh.close()
