"""Month-end cost forecast for a month in progress (REQ-017): a baseline, not a model.

``mart_forecast`` computes every figure in SQL: per department, the cost to
date, the projection of its daily usage at the trailing run rate over the days
left in the billing period, its share of each shared pool's projection, the
forecast against the budget, and the mean of the previous months. This module
selects the month, totals the rows in SQL, applies the over-budget thresholds
of ``config/variance_thresholds.yaml`` and formats the facts. Names only: no
account, resource or line IDs.

A month whose charges already cover its billing period has final actuals: no
forecast, and the facts say why (use ``variance`` for it). So does a month
without any daily usage line, which has no run rate.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..warehouse import Warehouse
from .analysis import (
    _available,
    _check_metric,
    _select,
    load_thresholds,
    money,
    month_currency,
    pct,
    reconcile_report_total,
)

METHOD = (
    "run rate: cost to date plus mean daily usage over the last {run_rate_days} days with data times the days "
    "left in the billing period; shared pools projected the same way and split by this month's allocation "
    "weights; monthly fees, purchases, credits and corrections are not extrapolated"
)
REASONS = {
    "complete": "{month} is complete: its charges cover the billing period, so the actuals are final (see variance)",
    "no_daily_usage": "{month} has no daily usage line, so there is no run rate to project",
}
DEPARTMENT_COLUMNS = [
    "department",
    "is_unallocated",
    "cost_to_date",
    "daily_run_rate",
    "projected_direct_cost",
    "projected_shared_cost",
    "forecast_cost",
    "budget",
    "forecast_variance_amount",
    "forecast_variance_pct",
    "trailing_mean_cost",
    "trailing_months",
]


def _numbers(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "cost_to_date": money(d["cost_to_date"]),
        "daily_run_rate": money(d["daily_run_rate"]),
        "projected_direct_cost": money(d["projected_direct_cost"]),
        "projected_shared_cost": money(d["projected_shared_cost"]),
        "forecast_cost": money(d["forecast_cost"]),
        "budget": money(d["budget"]),
        "forecast_variance_amount": money(d["forecast_variance_amount"]),
        "forecast_variance_pct": pct(d["forecast_variance_pct"]),
        "trailing_mean_cost": money(d["trailing_mean_cost"]),
        "trailing_months": int(d["trailing_months"]),
    }


def _over_budget(d: dict[str, Any], over_pct: Decimal, over_amount: Decimal) -> bool:
    """Both conditions of ``budget_variance.over_budget``, as for actuals (REQ-009)."""
    amount, share = d["forecast_variance_amount"], d["forecast_variance_pct"]
    return amount is not None and share is not None and share >= over_pct and amount >= over_amount


def forecast(wh: Warehouse, month: str, cost_metric: str, synthetic: bool = True) -> dict[str, Any]:
    """The forecast facts of one month, metric and billing currency (raises ``LookupError`` without data)."""
    metric = _check_metric(cost_metric)
    currency = month_currency(wh, month)
    th = load_thresholds()
    lit = wh.dialect.literal
    table = wh.table("mart_forecast")
    scope = (
        f"FROM {table} WHERE billing_month = {lit(month)} AND cost_metric = {lit(metric)} "
        f"AND billing_currency = {lit(currency)}"
    )
    budgeted = "SUM(CASE WHEN budget IS NOT NULL THEN forecast_cost END)"
    # The month's totals as the variance report states them (unrounded department figures, rounded once).
    monthly = (
        f"FROM {wh.table('mart_department_monthly')} WHERE billing_month = {lit(month)} "
        f"AND cost_metric = {lit(metric)} AND billing_currency = {lit(currency)}"
    )
    to_date = f"(SELECT ROUND(SUM(total_cost) - SUM(correction_cost), 2) {monthly})"
    head = _select(
        wh,
        {
            "forecast_status": "MAX(forecast_status)",
            "statuses": "COUNT(DISTINCT forecast_status)",
            "as_of_date": f"CAST(MAX(as_of_date) AS {wh.dialect.STRING})",
            "days_in_month": "MAX(days_in_month)",
            "days_elapsed": "MAX(days_elapsed)",
            "run_rate_days": "MAX(run_rate_days)",
            "remaining_days": "MAX(remaining_days)",
            "month_total": f"(SELECT ROUND(SUM(total_cost), 2) {monthly})",
            "cost_to_date": to_date,
            "forecast_cost": f"{to_date} + SUM(projected_direct_cost) + SUM(projected_shared_cost)",
            "budgeted_forecast": budgeted,
            "budget": "SUM(budget)",
            "forecast_variance_amount": f"ROUND({budgeted} - SUM(budget), 2)",
            "forecast_variance_pct": f"ROUND(100 * ({budgeted} - SUM(budget)) / NULLIF(SUM(budget), 0), 1)",
        },
        scope,
    )[0]
    if head["forecast_status"] is None:
        raise LookupError(f"no rows in mart_forecast for {month} {metric} {currency}; run `make rebuild` first")
    if int(head["statuses"]) != 1:  # one status per month by construction; anything else is a bug upstream
        raise ValueError(f"mart_forecast has mixed forecast_status values for {month} {metric}")
    # The figures the forecast starts from must reconcile with the bill (AC-REQ-006-3).
    reconcile_report_total(wh, month, metric, currency, head["month_total"])

    status = head["forecast_status"]
    ok = status == "forecast"
    facts: dict[str, Any] = {
        "report": "forecast",
        "report_month": month,
        "cost_metric": metric,
        "currency": currency,
        "data_source": {"name": "data/sample" if synthetic else "billing export", "synthetic": synthetic},
        "thresholds_version": th.version,
        "forecast": _available(ok, REASONS.get(status, status).format(month=month)),
        "method": METHOD.format(run_rate_days=th.forecast_run_rate_days) if ok else None,
        "calendar": None,
        "total": None,
        "departments": [],
        "unallocated": None,
        "flagged": [],
    }
    if not ok:
        return facts

    rows = _select(wh, DEPARTMENT_COLUMNS, f"{scope} ORDER BY forecast_cost DESC, department")
    facts["calendar"] = {
        "as_of_date": head["as_of_date"],
        "days_in_month": int(head["days_in_month"]),
        "days_elapsed": int(head["days_elapsed"]),
        "remaining_days": int(head["remaining_days"]),
        "run_rate_days": int(head["run_rate_days"]),
    }
    facts["total"] = {
        "cost_to_date": money(head["cost_to_date"]),
        "forecast_cost": money(head["forecast_cost"]),
        # budgets cover only departments that have one; compared with their forecasts only
        "budget": money(head["budget"]),
        "budgeted_forecast_cost": money(head["budgeted_forecast"]),
        "forecast_variance_amount": money(head["forecast_variance_amount"]),
        "forecast_variance_pct": pct(head["forecast_variance_pct"]),
    }
    for d in rows:
        if d["is_unallocated"]:
            facts["unallocated"] = _numbers(d)
            continue
        flagged = _over_budget(d, th.over_pct, th.over_amount)
        facts["departments"].append({"department": d["department"], **_numbers(d), "forecast_over_budget": flagged})
        if flagged:
            facts["flagged"].append(d["department"])
    return facts
