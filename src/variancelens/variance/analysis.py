"""Budget, month-over-month and period-over-period variance (REQ-009).

Every figure comes from SQL (``mart_budget_variance``, ``mart_variance_drivers``,
``sql/variancelens/analysis/``). This module applies the thresholds in
``config/variance_thresholds.yaml``, ranks findings and packages the facts:
the only input the commentary (REQ-012) will see. Facts hold aggregates and
names only: no account, resource or line identifiers, no tags.

One cost metric at a time (``EffectiveCost`` by default, ``BilledCost`` on
request), named in the facts; one currency; one month or period.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from ..config import COST_METRICS, DEFAULT_COST_METRIC, RECONCILIATION_TOLERANCE, VARIANCE_THRESHOLDS_FILE
from ..transform.allocate import load_rules
from ..warehouse import Warehouse

METRIC_COLUMN = {"EffectiveCost": "effective_cost", "BilledCost": "billed_cost"}
CENT = Decimal("0.01")
TENTH = Decimal("0.1")


class ReconciliationError(ValueError):
    """The facts' grand total does not match the staged total: nothing may be reported."""


@dataclass(frozen=True)
class Thresholds:
    version: str
    over_pct: Decimal
    over_amount: Decimal
    under_pct: Decimal
    under_amount: Decimal
    mom_pct: Decimal
    mom_amount: Decimal
    unallocated_max_pct: Decimal
    drivers_per_department: int
    # Daily spikes (REQ-010); defaults equal config/variance_thresholds.yaml version 2.
    spike_baseline_days: int = 28
    spike_min_baseline_days: int = 7
    spike_min_z: Decimal = Decimal("4.0")
    spike_min_amount: Decimal = Decimal("40")
    # Month-end forecast (REQ-017); defaults equal config/variance_thresholds.yaml version 3.
    forecast_run_rate_days: int = 7
    forecast_trailing_months: int = 3


def load_thresholds(path: Path = VARIANCE_THRESHOLDS_FILE) -> Thresholds:
    with path.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    if cfg.get("version") is None:
        raise ValueError(f"{path} has no top-level version")
    bv, mom, spike = cfg["budget_variance"], cfg["month_over_month"], cfg["daily_anomaly"]

    def d(value: Any) -> Decimal:
        return Decimal(str(value))

    baseline_days, min_baseline_days = int(spike["baseline_days"]), int(spike["min_baseline_days"])
    if not 1 <= min_baseline_days <= baseline_days:
        raise ValueError(f"{path}: daily_anomaly needs 1 <= min_baseline_days <= baseline_days")
    forecast = cfg.get("forecast") or {}
    run_rate_days, trailing_months = int(forecast.get("run_rate_days", 7)), int(forecast.get("trailing_months", 3))
    if run_rate_days < 1 or trailing_months < 1:
        raise ValueError(f"{path}: forecast needs run_rate_days >= 1 and trailing_months >= 1")

    return Thresholds(
        version=str(cfg["version"]),
        over_pct=d(bv["over_budget"]["min_pct"]),
        over_amount=d(bv["over_budget"]["min_amount"]),
        under_pct=d(bv["under_budget"]["min_pct"]),
        under_amount=d(bv["under_budget"]["min_amount"]),
        mom_pct=d(mom["min_pct"]),
        mom_amount=d(mom["min_amount"]),
        unallocated_max_pct=d(cfg["unallocated"]["max_pct_of_total"]),
        drivers_per_department=int(cfg.get("drivers_per_department", 3)),
        spike_baseline_days=baseline_days,
        spike_min_baseline_days=min_baseline_days,
        spike_min_z=d(spike["min_z_score"]),
        spike_min_amount=d(spike["min_amount"]),
        forecast_run_rate_days=run_rate_days,
        forecast_trailing_months=trailing_months,
    )


def anomaly_context(wh: Warehouse) -> dict[str, Any]:
    """Template context of ``mart_daily_anomalies``: the baseline window from the thresholds file."""
    return {"baseline_days": load_thresholds().spike_baseline_days}


def forecast_context(wh: Warehouse) -> dict[str, Any]:
    """Template context of ``mart_forecast`` (REQ-017): run-rate window and trailing months."""
    th = load_thresholds()
    return {"run_rate_days": th.forecast_run_rate_days, "trailing_months": th.forecast_trailing_months}


def spike_condition(th: Thresholds) -> str:
    """The SQL condition of a daily spike on ``mart_daily_anomalies`` columns (REQ-010).

    The one definition: the report's findings (``_daily_spikes``) and the dashboard's ``is_spike``
    (``rpt_daily_cost``, REQ-018) both use it, so the two always flag the same days. A flat baseline
    (standard deviation 0) has no z-score and counts as infinite.
    """
    return (
        f"baseline_days >= {th.spike_min_baseline_days} AND excess_cost >= {th.spike_min_amount} "
        f"AND (trailing_stddev = 0 OR z_score >= {th.spike_min_z})"
    )


def spike_context(wh: Warehouse) -> dict[str, Any]:
    """Template context of ``rpt_daily_cost``: the spike condition with the committed thresholds."""
    return {"spike_condition": spike_condition(load_thresholds())}


def classify(row: dict[str, Any], th: Thresholds) -> list[tuple[str, str]]:
    """``[(kind, severity)]`` for one department-month. Both the percentage and the amount must be met."""
    pct, amount = row.get("variance_pct"), row.get("variance_amount")
    if pct is not None and amount is not None:
        if pct >= th.over_pct and amount >= th.over_amount:
            return [("over_budget", "alert")]
        if pct <= -th.under_pct and -amount >= th.under_amount:
            return [("under_budget", "notable")]
    mpct, mamount = row.get("mom_change_pct"), row.get("mom_change_amount")
    if mpct is not None and mamount is not None and abs(mpct) >= th.mom_pct and abs(mamount) >= th.mom_amount:
        return [("mom_swing", "notable")]
    return []


def money(value: Decimal | None) -> str | None:
    return None if value is None else str(Decimal(value).quantize(CENT))


def pct(value: Decimal | None) -> str | None:
    return None if value is None else str(Decimal(value).quantize(TENTH))


def _select(wh: Warehouse, columns: list[str] | dict[str, str], rest: str) -> list[dict[str, Any]]:
    """``SELECT <columns> <rest>`` as dicts. ``columns``: names, or alias -> SQL expression."""
    exprs = columns if isinstance(columns, dict) else {c: c for c in columns}
    sql = "SELECT " + ", ".join(e if e == a else f"{e} AS {a}" for a, e in exprs.items()) + " " + rest
    return [dict(zip(exprs, row, strict=True)) for row in wh.query(sql)]


def _check_metric(cost_metric: str) -> str:
    if cost_metric not in COST_METRICS:
        raise ValueError(f"cost metric {cost_metric!r} is not one of {', '.join(COST_METRICS)}")
    return cost_metric


def month_currency(wh: Warehouse, month: str) -> str:
    rows = wh.query(
        f"SELECT DISTINCT billing_currency FROM {wh.table('stg_billing')} "
        f"WHERE billing_month = {wh.dialect.literal(month)} ORDER BY billing_currency"
    )
    if not rows:
        raise LookupError(f"no billing lines for {month}; run `make rebuild` or choose another month")
    if len(rows) > 1:
        raise ValueError(f"{month} has {len(rows)} billing currencies; amounts in different currencies are never added")
    return rows[0][0]


def find_variances(
    wh: Warehouse, month: str, cost_metric: str = DEFAULT_COST_METRIC, thresholds: Thresholds | None = None
) -> dict[str, Any]:
    """The facts for one month and one cost metric (JSON-ready: money as ``"123.45"``, percent as ``"12.3"``)."""
    th = thresholds or load_thresholds()
    metric = _check_metric(cost_metric)
    currency = month_currency(wh, month)
    lit = wh.dialect.literal
    where = f"billing_month = {lit(month)} AND cost_metric = {lit(metric)} AND billing_currency = {lit(currency)}"

    departments = _select(
        wh,
        [
            "department",
            "is_unallocated",
            "actual_cost",
            "correction_cost",
            "total_cost",
            "budget",
            "variance_amount",
            "variance_pct",
            "prior_month",
            "prior_month_cost",
            "mom_change_amount",
            "mom_change_pct",
        ],
        f"FROM {wh.table('mart_budget_variance')} WHERE {where} "
        "ORDER BY ABS(COALESCE(variance_amount, 0)) DESC, actual_cost DESC, department",
    )
    # Month totals from the unrounded department totals, rounded once: summing the department rows (each
    # rounded to cents) could drift a few cents from the source. Reconciled with stg_billing below.
    month_total = _select(
        wh,
        {
            "total_cost": "ROUND(SUM(total_cost), 2)",
            "correction_cost": "ROUND(SUM(correction_cost), 2)",
            "actual_cost": "ROUND(SUM(total_cost) - SUM(correction_cost), 2)",
        },
        f"FROM {wh.table('mart_department_monthly')} WHERE {where}",
    )[0]
    reconcile_report_total(wh, month, metric, currency, month_total["total_cost"])
    budgeted_actual = "SUM(CASE WHEN budget IS NOT NULL THEN actual_cost END)"
    unallocated = "SUM(CASE WHEN is_unallocated THEN total_cost ELSE 0 END)"
    totals = _select(
        wh,
        {
            "budgeted_actual_cost": budgeted_actual,
            "budget": "SUM(budget)",
            "variance_amount": f"{budgeted_actual} - SUM(budget)",
            "variance_pct": f"ROUND(100 * ({budgeted_actual} - SUM(budget)) / NULLIF(SUM(budget), 0), 1)",
            "unallocated_cost": unallocated,
            "unallocated_pct": f"ROUND(100 * {unallocated} / NULLIF(SUM(total_cost), 0), 1)",
        },
        f"FROM {wh.table('mart_budget_variance')} WHERE {where}",
    )[0]

    flagged = [d for d in departments if not d["is_unallocated"] and classify(d, th)]
    drivers = _drivers(wh, where, [d["department"] for d in flagged], th.drivers_per_department)
    findings = []
    for d in flagged:
        for kind, severity in classify(d, th):
            impact = d["mom_change_amount"] if kind == "mom_swing" else d["variance_amount"]
            findings.append(
                (
                    severity != "alert",
                    -abs(impact),
                    d["department"],
                    {
                        "kind": kind,
                        "department": d["department"],
                        "severity": severity,
                        **_department_numbers(d),
                        "drivers": drivers.get(d["department"], []),
                    },
                )
            )
    if totals["unallocated_pct"] is not None and totals["unallocated_pct"] > th.unallocated_max_pct:
        findings.append(
            (
                False,
                -abs(totals["unallocated_cost"]),
                "Unallocated",
                {
                    "kind": "unallocated",
                    "department": "Unallocated",
                    "severity": "alert",
                    "unallocated_cost": money(totals["unallocated_cost"]),
                    "unallocated_pct": pct(totals["unallocated_pct"]),
                    "threshold_pct": pct(th.unallocated_max_pct),
                    "drivers": [],
                },
            )
        )
    spikes, spike_availability = _daily_spikes(wh, month, metric, currency, th)
    findings += [(False, -Decimal(s["excess_cost"]), s["department"], s) for s in spikes]
    findings.sort(key=lambda f: f[:3])

    coverage = _coverage(wh, month)
    has_budget = totals["budget"] is not None
    has_prior = any(d["prior_month"] is not None for d in departments)
    return {
        "report_month": month,
        "cost_metric": metric,
        "currency": currency,
        "rules_version": load_rules().version,
        "thresholds_version": th.version,
        "coverage": coverage,
        "availability": {
            "budget_variance": _available(has_budget, f"no budget rows for {month}"),
            "month_over_month": _available(has_prior, f"no billing data before {month}"),
            "variance_drivers": _available(has_prior, f"no month before {month} to compare services with"),
            "full_month": _available(
                coverage["month_complete"],
                f"charges cover {coverage['first_charge_date']} to {coverage['last_charge_date']} only, "
                "not the whole billing period",
            ),
            "daily_anomalies": spike_availability,
        },
        "totals": {
            "total_cost": money(month_total["total_cost"]),
            "corrections": money(month_total["correction_cost"]),
            "current_period_cost": money(month_total["actual_cost"]),
            "budgeted_departments_cost": money(totals["budgeted_actual_cost"]),
            "budget": money(totals["budget"]),
            "variance_amount": money(totals["variance_amount"]),
            "variance_pct": pct(totals["variance_pct"]),
            "note": "department figures are rounded to cents one by one, so they can differ from the totals by "
            "a few cents",
        },
        "departments": [
            {"department": d["department"], **_department_numbers(d)} for d in departments if not d["is_unallocated"]
        ],
        "corrections": [
            {"department": d["department"], "amount": money(d["correction_cost"])}
            for d in departments
            if d["correction_cost"] != 0
        ],
        "unallocated": {"cost": money(totals["unallocated_cost"]), "share_pct": pct(totals["unallocated_pct"])},
        "findings": [f[3] for f in findings],
    }


def _department_numbers(d: dict[str, Any]) -> dict[str, str | None]:
    return {
        "actual_cost": money(d["actual_cost"]),
        "budget": money(d["budget"]),
        "variance_amount": money(d["variance_amount"]),
        "variance_pct": pct(d["variance_pct"]),
        "prior_month_cost": money(d["prior_month_cost"]),
        "mom_change_amount": money(d["mom_change_amount"]),
        "mom_change_pct": pct(d["mom_change_pct"]),
        "correction_cost": money(d["correction_cost"]),
    }


def _available(ok: bool, reason: str) -> dict[str, Any]:
    return {"available": ok, "reason": None if ok else reason}


def _drivers(wh: Warehouse, where: str, departments: list[str], top_n: int) -> dict[str, list[dict[str, Any]]]:
    if not departments:
        return {}
    names = ", ".join(wh.dialect.literal(d) for d in departments)
    rows = _select(
        wh,
        ["department", "provider_name", "service_name", "cost", "prior_cost", "change_amount", "change_pct"],
        f"FROM {wh.table('mart_variance_drivers')} WHERE {where} AND department IN ({names}) "
        f"AND change_rank <= {int(top_n)} AND change_amount <> 0 ORDER BY department, change_rank",
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r["department"], []).append(
            {
                "provider": r["provider_name"],
                "service": r["service_name"],
                "cost": money(r["cost"]),
                "prior_cost": money(r["prior_cost"]),
                "change_amount": money(r["change_amount"]),
                "change_pct": pct(r["change_pct"]),
            }
        )
    return out


def _daily_spikes(
    wh: Warehouse, month: str, metric: str, currency: str, th: Thresholds
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Department-days of ``month`` (by charge date) above the daily thresholds, and whether the data allows it.

    ``mart_daily_anomalies`` holds every day with its calendar-day baseline; here only the thresholds are
    applied: enough baseline days, the amount, and the z-score (a flat baseline counts as infinite).
    """
    lit = wh.dialect.literal
    where = f"charge_month = {lit(month)} AND cost_metric = {lit(metric)} AND billing_currency = {lit(currency)}"
    table = wh.table("mart_daily_anomalies")
    days, with_baseline = wh.query(
        f"SELECT COUNT(*), COALESCE(SUM(CASE WHEN baseline_days >= {th.spike_min_baseline_days} THEN 1 ELSE 0 END), 0) "
        f"FROM {table} WHERE {where}"
    )[0]
    if not days:
        return [], _available(False, f"no daily usage lines (charge period of one day or less) in {month}")
    if not with_baseline:
        return [], _available(
            False, f"fewer than {th.spike_min_baseline_days} earlier days of daily usage for every day of {month}"
        )
    rows = _select(
        wh,
        {
            "date": f"CAST(charge_date AS {wh.dialect.STRING})",
            "department": "department",
            "cost": "cost",
            "baseline_days": "baseline_days",
            "trailing_mean": "trailing_mean",
            "excess_cost": "excess_cost",
            "z_score": "z_score",
        },
        f"FROM {table} WHERE {where} AND {spike_condition(th)} ORDER BY excess_cost DESC, charge_date, department",
    )
    spikes = [
        {
            "kind": "daily_spike",
            "department": r["department"],
            "severity": "alert",
            "date": r["date"],
            "day_cost": money(r["cost"]),
            "baseline_mean": money(r["trailing_mean"]),
            "baseline_days": int(r["baseline_days"]),
            "excess_cost": money(r["excess_cost"]),
            "z_score": None if r["z_score"] is None else str(Decimal(r["z_score"]).quantize(CENT)),
            "drivers": [],
        }
        for r in rows
    ]
    return spikes, _available(True, "")


def _coverage(wh: Warehouse, month: str) -> dict[str, Any]:
    """Charge dates present for the month (corrections for earlier periods left out)."""
    s = wh.dialect.STRING
    row = _select(
        wh,
        {
            "first_charge_date": f"CAST(CAST(MIN(charge_period_start) AS DATE) AS {s})",
            "last_charge_date": f"CAST(CAST(MAX(charge_period_start) AS DATE) AS {s})",
            "line_count": "COUNT(*)",
            "month_complete": "COALESCE(MIN(charge_period_start) <= MIN(billing_period_start)"
            " AND MAX(charge_period_end) >= MAX(billing_period_end), FALSE)",
        },
        f"FROM {wh.table('stg_billing')} WHERE billing_month = {wh.dialect.literal(month)} "
        "AND (charge_class IS NULL OR charge_class <> 'Correction')",
    )[0]
    return {**row, "line_count": int(row["line_count"]), "month_complete": bool(row["month_complete"])}


def reconcile_report_total(wh: Warehouse, month: str, metric: str, currency: str, reported: Decimal | None) -> None:
    """AC-REQ-006-3: the grand total to be reported equals the staged total within the tolerance."""
    lit = wh.dialect.literal
    staged = wh.query(
        f"SELECT SUM({METRIC_COLUMN[metric]}) FROM {wh.table('stg_billing')} "
        f"WHERE billing_month = {lit(month)} AND billing_currency = {lit(currency)}"
    )[0][0]
    if reported is None or staged is None or abs(reported - staged) >= Decimal(RECONCILIATION_TOLERANCE):
        raise ReconciliationError(
            f"{month} {metric}: reported total {money(reported)} {currency} != staged total {money(staged)} "
            f"{currency} (tolerance {RECONCILIATION_TOLERANCE}); see the cost_reconciliation check"
        )


def shift_month(month: str, months: int) -> str:
    year, mon = (int(p) for p in month.split("-"))
    index = year * 12 + (mon - 1) + months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def period_over_period(
    wh: Warehouse, end_month: str, months: int = 3, cost_metric: str = DEFAULT_COST_METRIC, top_n: int = 3
) -> dict[str, Any]:
    """Two adjacent windows of ``months`` whole months ending at ``end_month``: department change and drivers."""
    if months < 1:
        raise ValueError("a period is at least one month")
    metric = _check_metric(cost_metric)
    currency = month_currency(wh, end_month)
    current = (shift_month(end_month, 1 - months), end_month)
    prior = (shift_month(end_month, 1 - 2 * months), shift_month(end_month, -months))
    first_month = wh.query(f"SELECT MIN(billing_month) FROM {wh.table('mart_budget_variance')}")[0][0]
    result: dict[str, Any] = {
        "cost_metric": metric,
        "currency": currency,
        "period_months": months,
        "current_period": {"first_month": current[0], "last_month": current[1]},
        "prior_period": {"first_month": prior[0], "last_month": prior[1]},
    }
    if first_month is None or first_month > prior[0]:
        result["available"] = False
        result["reason"] = f"the data starts in {first_month}, after the prior period starts ({prior[0]})"
        return result
    params = {
        "current_first": current[0],
        "current_last": current[1],
        "prior_first": prior[0],
        "prior_last": prior[1],
        "cost_metric": metric,
        "currency": currency,
        "top_n": int(top_n),
    }
    departments = wh.query(wh.render("variancelens/analysis/period_departments.sql", **params))
    drivers = wh.query(wh.render("variancelens/analysis/period_drivers.sql", **params))
    result["available"] = True
    result["departments"] = [
        {
            "department": dept,
            "current_cost": money(cur),
            "prior_cost": money(pri),
            "change_amount": money(chg),
            "change_pct": pct(chp),
        }
        for dept, cur, pri, chg, chp in departments
    ]
    by_department: dict[str, list[dict[str, Any]]] = {}
    for dept, provider, service, cur, pri, chg, chp, _rank in drivers:
        by_department.setdefault(dept, []).append(
            {
                "provider": provider,
                "service": service,
                "current_cost": money(cur),
                "prior_cost": money(pri),
                "change_amount": money(chg),
                "change_pct": pct(chp),
            }
        )
    result["drivers"] = by_department
    return result


def to_json(facts: dict[str, Any]) -> str:
    return json.dumps(facts, indent=2, sort_keys=False)
