"""Every SQL file renders and parses as BigQuery Standard SQL.

DuckDB executes the same templates in the other tests; this one catches
BigQuery-only syntax errors without needing GCP credentials.
"""
from __future__ import annotations

import pytest

sqlglot = pytest.importorskip("sqlglot")

from finops_reporter.config import SQL_DIR, allocation_rules  # noqa: E402
from finops_reporter.models import MARTS, STAGING, model_context  # noqa: E402
from finops_reporter.quality import check_files  # noqa: E402
from finops_reporter.warehouse import BigQueryDialect, render_sql  # noqa: E402

ALL_FILES = ["raw/create_log_tables.sql"] + STAGING + MARTS + check_files()


class _FakeBQ:
    dialect = BigQueryDialect()


@pytest.mark.parametrize("path", ALL_FILES)
def test_renders_and_parses_as_bigquery(path):
    ctx = model_context(_FakeBQ(), allocation_rules())
    sql = render_sql(path, BigQueryDialect(), "finops_raw", "finops_mart", month="2026-11", **ctx)
    assert "{{" not in sql and "{%" not in sql
    statements = [s for s in sqlglot.parse(sql, read="bigquery") if s is not None]
    assert statements, path


def test_bigquery_dialect_macros():
    d = BigQueryDialect()
    assert d.json_str("tags", " org") == "JSON_VALUE(tags, '$.\" org\"')"
    assert d.month_str("x") == "FORMAT_DATE('%Y-%m', CAST(x AS DATE))"
    assert d.add_days("d", -1) == "DATE_ADD(CAST(d AS DATE), INTERVAL -1 DAY)"


def test_every_sql_file_is_covered():
    # sql/variancelens/ belongs to the new package and is covered by tests/unit/test_sql_bigquery.py.
    on_disk = {str(p.relative_to(SQL_DIR)) for p in SQL_DIR.rglob("*.sql") if p.relative_to(SQL_DIR).parts[0] != "variancelens"}
    assert on_disk == set(ALL_FILES)
