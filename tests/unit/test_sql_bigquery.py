"""AC-REQ-003-1: every variancelens SQL file renders and parses as BigQuery SQL.

No credentials needed: sqlglot parses the rendered text. Catches syntax that
only DuckDB accepts and any DML the BigQuery sandbox would reject.
"""

from __future__ import annotations

import csv

import pytest
import sqlglot
from sqlglot import exp

from variancelens.config import SAMPLE_DIR, SQL_DIR
from variancelens.ingest import cloudability
from variancelens.transform.allocate import load_rules, template_vars
from variancelens.transform.models import MODELS
from variancelens.transform.quality import check_files
from variancelens.variance.analysis import forecast_context, load_thresholds, spike_condition
from variancelens.warehouse import BigQueryDialect, optional_column, render_sql


def header(file_name: str) -> list[str]:
    with (SAMPLE_DIR / file_name).open(newline="", encoding="utf-8") as fh:
        return next(csv.reader(fh))


def render_bigquery(template: str, focus_columns: list[str]) -> str:
    dialect = BigQueryDialect()
    return render_sql(
        template,
        dialect,
        "variancelens",
        col=optional_column(focus_columns),
        gcp_col=optional_column(header("gcp_billing_export.csv")),
        **template_vars(load_rules(), dialect),  # the committed allocation rules
        **PERIOD_PARAMS,  # the parameters of the analysis queries
        baseline_days=28,  # mart_daily_anomalies window (config/variance_thresholds.yaml)
        month="2026-11",  # analysis/llm_usage_monthly.sql
        spike_condition=spike_condition(load_thresholds()),  # reporting/rpt_daily_cost.sql
        **forecast_context(None),  # marts/mart_forecast.sql (reads only the thresholds file)
        **cloudability.staging_context(cloudability.load_config(), dialect.literal),  # staging/stg_billing.sql
    )


PERIOD_PARAMS = {
    "current_first": "2026-10",
    "current_last": "2026-11",
    "prior_first": "2026-08",
    "prior_last": "2026-09",
    "cost_metric": "BilledCost",
    "currency": "USD",
    "top_n": 3,
}
ANALYSIS_FILES = sorted(str(p.relative_to(SQL_DIR)) for p in (SQL_DIR / "variancelens" / "analysis").glob("*.sql"))
ALL_FILES = [*(m.path for m in MODELS), *check_files(), *ANALYSIS_FILES]


def test_every_variancelens_sql_file_is_tested() -> None:
    on_disk = sorted(str(p.relative_to(SQL_DIR)) for p in (SQL_DIR / "variancelens").rglob("*.sql"))
    assert on_disk == sorted(ALL_FILES)


@pytest.mark.parametrize("template", ALL_FILES)
@pytest.mark.parametrize("without", [None, "ProviderName"])
def test_renders_and_parses_as_bigquery_without_dml_ac_req_003_1(template: str, without: str | None) -> None:
    focus_columns = [c for c in header("focus_billing.csv") if c != without]
    sql = render_bigquery(template, focus_columns)
    tree = sqlglot.parse_one(sql, read="bigquery")
    assert not list(tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Merge))
    assert "DECIMAL(38, 9)" not in sql and "TIMESTAMPTZ" not in sql  # DuckDB type names must not leak
