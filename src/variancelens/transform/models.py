"""The model registry: every staging and mart table and reporting view, in build order (REQ-004, REQ-018).

Each model is one SQL file under ``sql/variancelens/`` that creates or replaces
exactly one table (or view) named like the file. ``depends_on`` lists the
tables it reads; a model may only depend on raw tables or on models listed
before it, and ``tests/unit/test_models.py`` checks both the order and that
the list matches the ``{{ ds }}.<table>`` references in the file.

Adding a model: write ``sql/variancelens/marts/mart_<name>.sql``, append it
here after the models it reads, document its grain and columns in
``docs/data_dictionary.md``, and add a hand-calculated test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..variance.analysis import anomaly_context, forecast_context, spike_context
from ..warehouse import Warehouse
from .allocate import allocation_context
from .staging import staging_context

RAW_TABLES = (
    "raw_focus_billing",
    "raw_gcp_billing_export",
    "raw_cloudability_costs",
    "raw_budget",
    "raw_load_manifest",
)


def _no_context(wh: Warehouse) -> dict[str, Any]:
    return {}


@dataclass(frozen=True)
class Model:
    name: str
    path: str
    depends_on: tuple[str, ...]
    context: Callable[[Warehouse], dict[str, Any]] = field(default=_no_context, compare=False)


MODELS: tuple[Model, ...] = (
    Model(
        "stg_billing",
        "variancelens/staging/stg_billing.sql",
        ("raw_focus_billing", "raw_gcp_billing_export", "raw_cloudability_costs"),
        staging_context,
    ),
    Model("mart_cost_monthly", "variancelens/marts/mart_cost_monthly.sql", ("stg_billing",)),
    Model("mart_cost_allocated", "variancelens/marts/mart_cost_allocated.sql", ("stg_billing",), allocation_context),
    Model(
        "mart_department_monthly",
        "variancelens/marts/mart_department_monthly.sql",
        ("mart_cost_allocated",),
        allocation_context,
    ),
    Model(
        "mart_shared_pools",
        "variancelens/marts/mart_shared_pools.sql",
        ("mart_cost_allocated", "mart_department_monthly"),
        allocation_context,
    ),
    Model(
        "mart_shared_breakdown",
        "variancelens/marts/mart_shared_breakdown.sql",
        ("mart_cost_allocated", "mart_department_monthly", "mart_shared_pools"),
        allocation_context,
    ),
    Model(
        "mart_budget_variance",
        "variancelens/marts/mart_budget_variance.sql",
        ("mart_department_monthly", "raw_budget"),
        allocation_context,
    ),
    Model("mart_variance_drivers", "variancelens/marts/mart_variance_drivers.sql", ("mart_cost_allocated",)),
    Model("mart_ai_spend", "variancelens/marts/mart_ai_spend.sql", ("mart_cost_allocated",)),
    Model(
        "mart_daily_anomalies",
        "variancelens/marts/mart_daily_anomalies.sql",
        ("mart_cost_allocated",),
        anomaly_context,
    ),
    Model(
        "mart_forecast",
        "variancelens/marts/mart_forecast.sql",
        (
            "stg_billing",
            "mart_shared_pools",
            "mart_shared_breakdown",
            "mart_budget_variance",
            "mart_daily_anomalies",
        ),
        forecast_context,
    ),
    # Last: it totals every layer above (REQ-006); later layers are added to it.
    Model(
        "mart_reconciliation",
        "variancelens/marts/mart_reconciliation.sql",
        (
            "raw_focus_billing",
            "raw_gcp_billing_export",
            "raw_cloudability_costs",
            "stg_billing",
            "mart_cost_monthly",
            "mart_cost_allocated",
            "mart_department_monthly",
        ),
    ),
    # Reporting views for Looker Studio (REQ-018): read-only views over the marts, no new figures.
    Model(
        "rpt_department_month",
        "variancelens/reporting/rpt_department_month.sql",
        ("mart_budget_variance", "mart_department_monthly"),
    ),
    Model("rpt_service_month", "variancelens/reporting/rpt_service_month.sql", ("mart_cost_monthly",)),
    Model("rpt_daily_cost", "variancelens/reporting/rpt_daily_cost.sql", ("mart_daily_anomalies",), spike_context),
    Model("rpt_shared_breakdown", "variancelens/reporting/rpt_shared_breakdown.sql", ("mart_shared_breakdown",)),
    Model("rpt_ai_spend", "variancelens/reporting/rpt_ai_spend.sql", ("mart_ai_spend",)),
    Model(
        "rpt_data_freshness",
        "variancelens/reporting/rpt_data_freshness.sql",
        ("raw_load_manifest", "stg_billing"),
    ),
)


def render_model(wh: Warehouse, model: Model) -> str:
    return wh.render(model.path, **model.context(wh))


def require_tables(wh: Warehouse, models: tuple[Model, ...] = MODELS) -> None:
    """Fail fast, with one actionable error, when the raw or model tables are missing (REQ-016).

    Without this, an empty or expired warehouse (BigQuery sandbox tables last
    60 days) makes every check fail to run and reads as a data-quality block,
    which points the on-call person at the data instead of at ``make rebuild``.
    """
    present = set(wh.table_names())
    missing = [name for name in (*RAW_TABLES, *(m.name for m in models)) if name not in present]
    if missing:
        shown = ", ".join(missing[:3]) + (f" and {len(missing) - 3} more" if len(missing) > 3 else "")
        raise LookupError(f"{len(missing)} warehouse table(s) missing in dataset {wh.dataset}: {shown}")


def build_models(wh: Warehouse, models: tuple[Model, ...] = MODELS) -> list[str]:
    """Create or replace every model in order; returns the table names built."""
    for model in models:
        wh.execute(render_model(wh, model))
    return [m.name for m in models]
