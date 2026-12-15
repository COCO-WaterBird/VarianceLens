"""REQ-018 Looker Studio integration: the rpt_ views over the marts, and the build sheet that uses them.

The views are built from the committed sample on DuckDB; the same SQL parses as
BigQuery (tests/unit/test_sql_bigquery.py). Expected figures come from the
sample and the report's own facts (Marketing over budget, the SRE spike), not
from the views.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest

from variancelens.config import ROOT, SQL_DIR
from variancelens.ingest.load import load_sample
from variancelens.transform.models import MODELS, build_models
from variancelens.variance.analysis import find_variances
from variancelens.warehouse import DuckDBWarehouse

BUILD_SHEET = ROOT / "docs" / "looker_studio.md"
MONEY = "DECIMAL(38,9)"
VIEWS = {
    "rpt_department_month": [
        "month_start", "billing_month", "billing_currency", "cost_metric", "department", "is_unallocated",
        "direct_cost", "shared_allocated", "total_cost", "correction_cost", "actual_cost", "budget",
        "variance_amount", "variance_pct", "budget_status", "prior_month_cost", "mom_change_amount",
        "mom_change_pct", "share_of_month_total",
    ],
    "rpt_service_month": [
        "month_start", "billing_month", "billing_currency", "cost_metric", "provider_name", "service_category",
        "service_name", "charge_category", "charge_class", "line_count", "cost",
    ],
    "rpt_daily_cost": [
        "charge_date", "month_start", "charge_month", "billing_currency", "cost_metric", "department",
        "line_count", "cost", "baseline_days", "trailing_mean", "excess_cost", "z_score", "is_spike",
    ],
    "rpt_shared_breakdown": [
        "month_start", "billing_month", "billing_currency", "cost_metric", "department", "pool", "pool_method",
        "pool_provider_name", "pool_service_name", "pool_line_count", "pool_service_cost", "department_direct_cost",
        "allocation_weight", "allocation_base", "shared_amount",
    ],
    "rpt_ai_spend": [
        "month_start", "billing_month", "billing_currency", "cost_metric", "provider_name", "service_name",
        "department", "line_count", "cost", "token_lines", "token_quantity",
    ],
    "rpt_data_freshness": [
        "table_name", "source_file", "data_source", "row_count", "loaded_at", "first_billing_month",
        "last_billing_month", "staged_lines",
    ],
}  # fmt: skip
MONEY_COLUMNS = {
    "direct_cost", "shared_allocated", "total_cost", "correction_cost", "actual_cost", "budget", "variance_amount",
    "prior_month_cost", "mom_change_amount", "cost", "trailing_mean", "excess_cost", "pool_service_cost",
    "department_direct_cost", "allocation_weight", "allocation_base", "shared_amount",
}  # fmt: skip


@pytest.fixture(scope="module")
def wh():
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse)
    build_models(warehouse)
    yield warehouse
    warehouse.close()


def column_types(wh: DuckDBWarehouse, view: str) -> dict[str, str]:
    rows = wh.con.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ? "
        "ORDER BY ordinal_position",
        [wh.dataset, view],
    ).fetchall()
    return dict(rows)


def rows(wh: DuckDBWarehouse, sql: str) -> list[dict[str, Any]]:
    cursor = wh.con.execute(sql)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, r, strict=True)) for r in cursor.fetchall()]


# --------------------------------------------------------------------------- AC-REQ-018-1
def test_six_views_registered_after_the_marts_ac_req_018_1(wh: DuckDBWarehouse) -> None:
    names = [m.name for m in MODELS]
    reporting = [n for n in names if n.startswith("rpt_")]
    assert reporting == list(VIEWS)
    assert names.index(reporting[0]) == len(names) - len(VIEWS)  # last in the build order
    kinds = dict(
        wh.con.execute(
            "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema = ?", [wh.dataset]
        ).fetchall()
    )
    assert {v: kinds[v] for v in VIEWS} == dict.fromkeys(VIEWS, "VIEW")
    for view in VIEWS:
        body = (SQL_DIR / "variancelens" / "reporting" / f"{view}.sql").read_text(encoding="utf-8")
        assert f"CREATE OR REPLACE VIEW {{{{ ds }}}}.{view} AS" in body
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE)\b", body)


def test_rebuild_is_idempotent_ac_req_018_1(wh: DuckDBWarehouse) -> None:
    def snapshot() -> dict[str, list[tuple]]:
        return {v: sorted(wh.query(f"SELECT * FROM variancelens.{v}"), key=repr) for v in VIEWS}

    before = snapshot()
    build_models(wh)
    assert snapshot() == before
    assert len(before["rpt_department_month"]) == 48


# --------------------------------------------------------------------------- AC-REQ-018-2
@pytest.mark.parametrize("view", list(VIEWS))
def test_fixed_columns_and_types_ac_req_018_2(wh: DuckDBWarehouse, view: str) -> None:
    """AC-REQ-018-2: the documented columns in order; dates as DATE, money exact; no ids or tags."""
    types = column_types(wh, view)
    assert list(types) == VIEWS[view]
    for column, data_type in types.items():
        parts = column.split("_")
        assert parts[-1] not in ("id", "ids") and not {"tag", "tags", "sub"} & set(parts), column
        if column in ("month_start", "charge_date"):
            assert data_type == "DATE", column
        if column in MONEY_COLUMNS:
            assert data_type == MONEY, (column, data_type)
    if MONEY_COLUMNS & set(types):
        assert "cost_metric" in types


# --------------------------------------------------------------------------- AC-REQ-018-3
def test_department_month_matches_the_report_ac_req_018_3(wh: DuckDBWarehouse) -> None:
    """AC-REQ-018-3: Marketing 2026-11 as in the report (627.26 vs 410.00); direct + shared = total everywhere."""
    (marketing,) = rows(
        wh,
        "SELECT * FROM variancelens.rpt_department_month "
        "WHERE billing_month = '2026-11' AND cost_metric = 'EffectiveCost' AND department = 'Marketing'",
    )
    assert (marketing["actual_cost"], marketing["budget"], marketing["variance_amount"]) == (
        Decimal("627.26"),
        Decimal("410.00"),
        Decimal("217.26"),
    )
    assert marketing["budget_status"] == "over budget"
    assert str(marketing["month_start"]) == "2026-11-01"
    off = wh.query(
        "SELECT COUNT(*) FROM variancelens.rpt_department_month "
        "WHERE ABS(direct_cost + shared_allocated - total_cost) >= 0.01"
    )[0][0]
    assert off == 0
    statuses = {r[0] for r in wh.query("SELECT DISTINCT budget_status FROM variancelens.rpt_department_month")}
    assert statuses <= {"over budget", "under budget", "on budget", "no budget"}
    unallocated = wh.query(
        "SELECT DISTINCT budget_status FROM variancelens.rpt_department_month WHERE department = 'Unallocated'"
    )
    assert unallocated == [("no budget",)]


def test_service_month_sums_to_the_staged_total_ac_req_018_3(wh: DuckDBWarehouse) -> None:
    differences = wh.query(
        """
        SELECT s.billing_month, s.cost_metric, s.total, r.amount
        FROM (
          SELECT billing_month, cost_metric, SUM(cost) AS total
          FROM variancelens.rpt_service_month GROUP BY billing_month, cost_metric
        ) AS s
        JOIN variancelens.mart_reconciliation AS r
          ON r.billing_month = s.billing_month AND r.cost_metric = s.cost_metric
          AND r.layer = 'staged' AND r.source_system = 'ALL'
        WHERE ABS(s.total - r.amount) >= 0.01
        """
    )
    assert differences == []
    months_x_metrics = "SELECT COUNT(DISTINCT billing_month || cost_metric) FROM variancelens.rpt_service_month"
    assert wh.query(months_x_metrics)[0][0] == 8


def test_shared_breakdown_sums_to_shared_allocated_ac_req_018_3(wh: DuckDBWarehouse) -> None:
    off = wh.query(
        """
        SELECT COUNT(*) FROM variancelens.rpt_department_month AS d
        JOIN (
          SELECT billing_month, cost_metric, department, SUM(shared_amount) AS shared
          FROM variancelens.rpt_shared_breakdown GROUP BY billing_month, cost_metric, department
        ) AS b USING (billing_month, cost_metric, department)
        WHERE ABS(b.shared - d.shared_allocated) >= 0.01
        """
    )[0][0]
    assert off == 0


@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_is_spike_flags_the_reports_daily_spikes_ac_req_018_3(wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-018-3: one rule (spike_condition): the dashboard flags exactly the days the report names."""
    for month in ("2026-08", "2026-09", "2026-10", "2026-11"):
        facts = find_variances(wh, month, metric)
        reported = {(f["date"], f["department"]) for f in facts["findings"] if f["kind"] == "daily_spike"}
        flagged = set(
            wh.query(
                f"SELECT CAST(charge_date AS VARCHAR), department FROM variancelens.rpt_daily_cost "
                f"WHERE is_spike AND charge_month = '{month}' AND cost_metric = '{metric}'"
            )
        )
        assert flagged == reported, month
    all_spikes = "SELECT CAST(charge_date AS VARCHAR), department FROM variancelens.rpt_daily_cost WHERE is_spike"
    assert wh.query(all_spikes) == [("2026-11-18", "SRE"), ("2026-11-18", "SRE")]  # one row per metric
    assert wh.query("SELECT COUNT(*) FROM variancelens.rpt_daily_cost WHERE is_spike IS NULL")[0][0] == 0


def test_data_freshness_ac_req_018_3(wh: DuckDBWarehouse) -> None:
    got = {
        r["table_name"]: (r["row_count"], r["first_billing_month"], r["last_billing_month"], r["staged_lines"])
        for r in rows(wh, "SELECT * FROM variancelens.rpt_data_freshness")
    }
    assert got == {
        "raw_focus_billing": (646, "2026-08", "2026-11", 646),
        "raw_gcp_billing_export": (17, "2026-08", "2026-11", 17),
        "raw_budget": (20, None, None, None),
    }


# --------------------------------------------------------------------------- AC-REQ-018-4
def test_build_sheet_names_every_view_and_only_real_columns_ac_req_018_4() -> None:
    """AC-REQ-018-4: the build sheet covers every view; each `rpt_x.column` it names exists."""
    text = BUILD_SHEET.read_text(encoding="utf-8")
    for view in VIEWS:
        assert f"`{view}`" in text, view
    references = re.findall(r"`(rpt_\w+)\.(\w+)`", text)
    assert len(references) >= 20
    for view, column in references:
        assert column in VIEWS.get(view, []), f"{view}.{column}"
    assert "single select" in text.lower() and "EffectiveCost" in text
