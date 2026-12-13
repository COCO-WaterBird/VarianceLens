"""Data-quality checks catch the failures they exist for."""
from __future__ import annotations

import pandas as pd

from finops_reporter.models import build_models
from finops_reporter.quality import blocking_failures, run_checks


def names(results, passed):
    return {r.check_name for r in results if r.passed is passed}


def test_all_checks_pass_on_clean_data(tiny_wh):
    results = run_checks(tiny_wh, "2026-11")
    failed = [r for r in results if not r.passed and r.check_name != "report_month_complete"]
    assert failed == []      # tiny data only has one day per month, so "complete" is expected to fail


def test_incomplete_month_blocks(tiny_wh):
    results = run_checks(tiny_wh, "2026-11")
    assert "report_month_complete" in {r.check_name for r in blocking_failures(results)}


def test_missing_month_blocks(tiny_wh):
    assert "report_month_complete" in names(run_checks(tiny_wh, "2027-01"), False)


def test_charge_outside_period_detected(tiny_wh):
    tiny_wh.execute("UPDATE finops_raw.focus_billing SET ChargePeriodStart = TIMESTAMP '2026-12-03 00:00:00' "
                    "WHERE ServiceName = 'Amazon Simple Storage Service' AND BillingPeriodStart = TIMESTAMP '2026-11-01'")
    build_models(tiny_wh)
    assert "charge_date_in_billing_period" in names(run_checks(tiny_wh, "2026-11"), False)


def test_null_key_field_detected(tiny_wh):
    tiny_wh.execute("UPDATE finops_raw.focus_billing SET EffectiveCost = NULL WHERE ProviderName = 'Microsoft'")
    build_models(tiny_wh)
    assert "staging_key_fields_not_null" in names(run_checks(tiny_wh, "2026-11"), False)


def test_bad_charge_category_and_second_currency_detected(tiny_wh):
    tiny_wh.execute("UPDATE finops_raw.focus_billing SET BillingCurrency = 'EUR' WHERE ProviderName = 'Microsoft'")
    build_models(tiny_wh)
    assert "focus_conformance" in names(run_checks(tiny_wh, "2026-11"), False)


def test_exact_duplicates_are_removed_in_staging(tiny_wh):
    raw = tiny_wh.query_df("SELECT * FROM finops_raw.focus_billing")
    tiny_wh.load_df(pd.concat([raw, raw.head(3)]), "finops_raw.focus_billing")
    build_models(tiny_wh)
    n = tiny_wh.query_df("SELECT COUNT(*) AS n FROM finops_mart.stg_billing").n[0]
    assert n == 12
    assert "allocation_reconciles_to_source" in names(run_checks(tiny_wh, "2026-11"), True)


def test_raw_counts_must_match_the_load_manifest(tiny_wh):
    assert "raw_row_counts" in names(run_checks(tiny_wh, "2026-11"), True)
    raw = tiny_wh.query_df("SELECT * FROM finops_raw.budget")
    tiny_wh.load_df(raw.head(2), "finops_raw.budget")          # a partial reload
    assert "raw_row_counts" in names(run_checks(tiny_wh, "2026-11"), False)


def test_demo_source_requires_every_raw_table(tiny_wh):
    tiny_wh.execute("DELETE FROM finops_raw.budget")
    tiny_wh.execute("UPDATE finops_raw.load_manifest SET row_count = 0 WHERE table_name = 'budget'")
    assert "raw_row_counts" in {r.check_name for r in blocking_failures(run_checks(tiny_wh, "2026-11"))}


def test_dropped_lines_are_reported(tiny_wh):
    assert "duplicates_removed" in names(run_checks(tiny_wh, "2026-11"), True)
    raw = tiny_wh.query_df("SELECT * FROM finops_raw.focus_billing")
    tiny_wh.load_df(pd.concat([raw, raw.head(3)]), "finops_raw.focus_billing")
    build_models(tiny_wh)
    dup = next(r for r in run_checks(tiny_wh, "2026-11") if r.check_name == "duplicates_removed")
    assert (dup.passed, dup.severity) == (False, "warn")
    assert dup.observed.startswith("3 of 15 raw lines dropped")      # 13 FOCUS + 2 GCP native lines


def test_dropped_table_makes_check_fail_not_crash(tiny_wh):
    tiny_wh.execute("DROP TABLE finops_raw.budget")
    results = run_checks(tiny_wh, "2026-11")
    assert any(not r.passed and "could not run" in r.observed for r in results)
