"""Pick the variances worth a finance leader's attention.

All numbers come from the marts (SQL). This module only applies the thresholds
in config/thresholds.yaml, ranks the results and packages them as "facts": the
only input the LLM ever sees.

Usage: python -m finops_reporter.variance --month 2026-11
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .config import Settings, thresholds as load_thresholds
from .warehouse import Warehouse, connect


@dataclass
class Finding:
    id: str
    kind: str                     # over_budget | under_budget | mom_swing | unallocated | daily_spike
    department: str
    severity: str                 # alert | notable
    impact_usd: float             # absolute dollar size, for ranking
    numbers: dict[str, float | None]
    drivers: list[dict[str, Any]] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class VarianceResult:
    month: str
    currency: str
    totals: dict[str, float]
    departments: list[dict[str, Any]]      # full table, every department
    findings: list[Finding]
    unallocated: dict[str, Any]
    data_source: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    availability: dict[str, dict[str, Any]] = field(default_factory=dict)
    services: list[dict[str, Any]] = field(default_factory=list)
    direct_costs: list[dict[str, Any]] = field(default_factory=list)

    def facts(self) -> dict[str, Any]:
        """The aggregated, ID-free payload handed to the LLM (data minimization)."""
        return {
            "report_month": self.month,
            "currency": self.currency,
            "data_source": self.data_source,
            "coverage": self.coverage,
            "availability": self.availability,
            "totals": self.totals,
            "departments": [
                {k: d[k] for k in ("department", "actual_cost", "budget", "variance_amount",
                                   "variance_pct", "mom_change_pct")}
                for d in self.departments
            ],
            "findings": [
                {"id": f.id, "kind": f.kind, "department": f.department, "severity": f.severity,
                 **f.numbers, "drivers": f.drivers, **({"context": f.context} if f.context else {})}
                for f in self.findings
            ],
            "unallocated": self.unallocated,
            "direct_costs_by_department": self.direct_costs,
            "top_services": self.services,
        }

    def to_json(self) -> str:
        return json.dumps(self.facts(), indent=2, default=str)


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    out = []
    for rec in df.to_dict("records"):
        out.append({k: (_num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                    for k, v in rec.items()})
    return out


def classify(dept: dict[str, Any], th: dict[str, Any]) -> list[tuple[str, str]]:
    """Return [(kind, severity)] for one department row."""
    out = []
    pct, amt = dept.get("variance_pct"), dept.get("variance_amount")
    bv = th["budget_variance"]
    if pct is not None and amt is not None:
        if pct >= bv["over_budget"]["min_pct"] and amt >= bv["over_budget"]["min_amount"]:
            out.append(("over_budget", "alert"))
        elif pct <= -bv["under_budget"]["min_pct"] and -amt >= bv["under_budget"]["min_amount"]:
            out.append(("under_budget", "notable"))
    if not out:
        mom = th["month_over_month"]
        mpct, mamt = dept.get("mom_change_pct"), dept.get("mom_change_amount")
        if (mpct is not None and mamt is not None and abs(mpct) >= mom["min_pct"]
                and abs(mamt) >= mom["min_amount"]):
            out.append(("mom_swing", "notable"))
    return out


def _data_source(wh: Warehouse) -> dict[str, Any]:
    if not wh.table_exists(f"{wh.raw}.load_manifest"):
        return {"id": "unknown", "label": "unknown (raw tables were not loaded by this version)",
                "synthetic": None}
    r = _records(wh.query_df(
        f"SELECT data_source, MAX(data_label) AS data_label, "
        f"MIN(CASE WHEN is_synthetic THEN 1 ELSE 0 END) = 1 AS is_synthetic "
        f"FROM {wh.raw}.load_manifest GROUP BY data_source"))
    if len(r) != 1:
        raise ValueError(f"load_manifest names {len(r)} data sources; reload the raw tables")
    return {"id": r[0]["data_source"], "label": r[0]["data_label"], "synthetic": bool(r[0]["is_synthetic"])}


def _coverage(wh: Warehouse, m: str) -> dict[str, Any]:
    """Dates and line counts actually present for the month (SQL)."""
    d, s = wh.dialect, wh.dialect.string_type
    r = _records(wh.query_df(
        f"SELECT CAST(MIN(charge_date) AS {s}) AS first_charge_date, "
        f"CAST(MAX(charge_date) AS {s}) AS last_charge_date, "
        f"CAST(MIN(billing_period_start) AS {s}) AS billing_period_start, "
        f"CAST(MIN(billing_period_end) AS {s}) AS billing_period_end, "
        f"COUNT(DISTINCT charge_date) AS charge_days, COUNT(*) AS line_count, "
        f"COALESCE(MAX(charge_date) >= {d.add_days('MIN(billing_period_end)', -1)}, FALSE) AS month_complete "
        f"FROM {wh.mart}.stg_billing WHERE billing_month = {m}"))[0]
    r["month_complete"] = bool(r["month_complete"])
    for k in ("charge_days", "line_count"):
        r[k] = int(r[k] or 0)
    return r


def _availability(wh: Warehouse, month: str, m: str, th: dict[str, Any], total_cost: float | None,
                  coverage: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Which analyses this month's data can support, and why not (counts from SQL)."""
    min_days = int(th["daily_anomaly"].get("min_baseline_days", 7))
    r = _records(wh.query_df(
        f"SELECT (SELECT COUNT(*) FROM {wh.raw}.budget WHERE month = {m}) AS budget_rows, "
        f"(SELECT COUNT(*) FROM {wh.mart}.stg_billing WHERE billing_month < {m}) AS earlier_lines, "
        f"(SELECT MAX(trailing_days) FROM {wh.mart}.mart_daily_anomalies WHERE billing_month = {m}) "
        f"AS max_baseline_days"))[0]
    has_budget = (r["budget_rows"] or 0) > 0
    has_history = (r["earlier_lines"] or 0) > 0
    has_baseline = (r["max_baseline_days"] or 0) >= min_days

    def entry(ok: bool, reason: str) -> dict[str, Any]:
        return {"available": ok, "reason": None if ok else reason}

    out = {
        "budget_variance": entry(has_budget, f"no budget rows for {month} in this data source"),
        "month_over_month": entry(has_history, f"no billing data before {month} in this data source"),
        "variance_drivers": entry(has_history, "no earlier month to compare services with"),
        "daily_anomalies": entry(has_baseline, f"fewer than {min_days} earlier days of cost to use as a baseline"),
        "unallocated_share": entry(bool(total_cost), "total effective cost for the month is zero"),
        "full_month": entry(coverage["month_complete"],
                            f"charges cover {coverage['first_charge_date']} to {coverage['last_charge_date']} "
                            f"only, not the whole billing period"),
    }
    return out


def find_variances(wh: Warehouse, month: str, th: dict[str, Any] | None = None) -> VarianceResult:
    th = th or load_thresholds()
    m = wh.dialect.literal(month)
    coverage = _coverage(wh, m)
    if coverage["line_count"] == 0:
        raise LookupError(f"no billing lines for {month}")
    depts = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_budget_variance WHERE billing_month = {m} "
        f"ORDER BY ABS(COALESCE(variance_amount, 0)) DESC, actual_cost DESC, department"))
    unalloc_rows = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_unallocated WHERE billing_month = {m} ORDER BY account_rank"))
    drivers = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_variance_drivers WHERE billing_month = {m} "
        f"AND change_rank <= {int(th.get('drivers_per_department', 3))} ORDER BY department, change_rank"))
    daily = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_daily_anomalies WHERE billing_month = {m} "
        f"AND z_score >= {float(th['daily_anomaly']['min_z_score'])} "
        f"AND excess_cost >= {float(th['daily_anomaly']['min_amount'])} "
        f"AND trailing_days >= {int(th['daily_anomaly'].get('min_baseline_days', 7))} ORDER BY excess_cost DESC"))
    totals_df = _records(wh.query_df(
        f"SELECT ROUND(SUM(actual_cost), 2) AS departments_actual, ROUND(SUM(budget), 2) AS total_budget, "
        f"ROUND(SUM(actual_cost) - SUM(budget), 2) AS total_variance_amount, "
        f"ROUND(100 * (SUM(actual_cost) - SUM(budget)) / SUM(budget), 1) AS total_variance_pct "
        f"FROM {wh.mart}.mart_budget_variance WHERE billing_month = {m}"))[0]

    u0 = unalloc_rows[0] if unalloc_rows else {}
    unallocated = {
        "unallocated_cost": u0.get("unallocated_cost"),
        "unallocated_pct": u0.get("unallocated_pct"),
        "shared_pool_cost": u0.get("shared_pool_cost"),
        "top_sources": [
            {"provider": r["top_provider"], "sub_account_name": r["top_sub_account"],
             "cost": r["top_sub_account_cost"]}
            for r in unalloc_rows if r.get("top_sub_account") is not None
        ][:3],
    }
    money = _records(wh.query_df(
        f"SELECT ROUND(SUM(billed_cost), 2) AS total_billed_cost, ROUND(SUM(list_cost), 2) AS total_list_cost "
        f"FROM {wh.mart}.stg_billing WHERE billing_month = {m}"))[0]
    totals = {"total_cost": u0.get("total_cost"), **money, **totals_df}
    services = [
        {"provider": r["provider_name"], "service": r["service_name"], "category": r["service_category"],
         "billed_cost": r["billed_cost"], "effective_cost": r["effective_cost"], "list_cost": r["list_cost"]}
        for r in _records(wh.query_df(
            f"SELECT * FROM {wh.mart}.mart_service_monthly WHERE billing_month = {m} "
            f"ORDER BY billed_cost DESC, effective_cost DESC, service_name LIMIT 10"))]
    direct_costs = _records(wh.query_df(
        f"SELECT department, ROUND(SUM(billed_cost), 2) AS billed_cost, "
        f"ROUND(SUM(effective_cost), 2) AS effective_cost, SUM(line_count) AS line_count "
        f"FROM {wh.mart}.mart_cost_allocated WHERE billing_month = {m} "
        f"GROUP BY department ORDER BY billed_cost DESC, department"))
    availability = _availability(wh, month, m, th, u0.get("total_cost"), coverage)

    by_dept: dict[str, list[dict[str, Any]]] = {}
    for d in drivers:
        by_dept.setdefault(d["department"], []).append(
            {"provider": d["provider_name"], "service": d["service_name"],
             "category": d["service_category"], "cost": d["cost"], "prior_cost": d["prior_cost"],
             "change_amount": d["change_amount"], "change_pct": d["change_pct"]})

    findings: list[Finding] = []
    for dept in depts:
        for kind, severity in classify(dept, th):
            findings.append(Finding(
                id="", kind=kind, department=dept["department"], severity=severity,
                impact_usd=abs(dept["variance_amount"] if kind != "mom_swing" else dept["mom_change_amount"]),
                numbers={k: dept.get(k) for k in ("actual_cost", "budget", "variance_amount", "variance_pct",
                                                    "prior_month_cost", "mom_change_amount", "mom_change_pct")},
                drivers=by_dept.get(dept["department"], []),
            ))
    if unallocated["unallocated_pct"] is not None and \
            unallocated["unallocated_pct"] > th["unallocated"]["max_pct_of_total"]:
        findings.append(Finding(
            id="", kind="unallocated", department="Unallocated", severity="alert",
            impact_usd=unallocated["unallocated_cost"] or 0.0,
            numbers={"unallocated_cost": unallocated["unallocated_cost"],
                     "unallocated_pct": unallocated["unallocated_pct"],
                     "threshold_pct": float(th["unallocated"]["max_pct_of_total"])},
            drivers=[{"provider": s["provider"], "sub_account_name": s["sub_account_name"], "cost": s["cost"]}
                     for s in unallocated["top_sources"]],
        ))
    for d in daily:
        day = str(d["charge_date"])[:10]
        day_drivers = _records(wh.query_df(
            f"SELECT provider_name, service_name, ROUND(SUM(effective_cost), 2) AS cost "
            f"FROM {wh.mart}.mart_cost_allocated "
            f"WHERE department = {wh.dialect.literal(d['department'])} "
            f"AND CAST(charge_date AS {wh.dialect.string_type}) = {wh.dialect.literal(day)} "
            f"GROUP BY provider_name, service_name ORDER BY cost DESC LIMIT 2"))
        findings.append(Finding(
            id="", kind="daily_spike", department=d["department"], severity="alert",
            impact_usd=d["excess_cost"],
            numbers={"day_cost": d["cost"], "trailing_mean": d["trailing_mean"],
                     "excess_cost": d["excess_cost"], "z_score": d["z_score"]},
            drivers=[{"provider": r["provider_name"], "service": r["service_name"], "cost_that_day": r["cost"]}
                     for r in day_drivers],
            context={"date": day},
        ))

    findings.sort(key=lambda f: (0 if f.severity == "alert" else 1, -f.impact_usd))
    for i, f in enumerate(findings, 1):
        f.id = f"F{i}"

    currency = _records(wh.query_df(
        f"SELECT MIN(billing_currency) AS c FROM {wh.mart}.stg_billing WHERE billing_month = {m}"))[0]["c"]
    return VarianceResult(month=month, currency=currency or "USD", totals=totals, departments=depts,
                          findings=findings, unallocated=unallocated, data_source=_data_source(wh),
                          coverage=coverage, availability=availability, services=services,
                          direct_costs=direct_costs)


def latest_month(wh: Warehouse, preferred: str | None = None) -> str | None:
    """``preferred`` if the data has it, else the latest billing month in the data (None if empty)."""
    months = wh.query_df(f"SELECT DISTINCT billing_month FROM {wh.mart}.stg_billing ORDER BY billing_month")
    present = [str(x) for x in months.billing_month]
    if preferred and preferred in present:
        return preferred
    return present[-1] if present else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print the variance facts for a month as JSON.")
    ap.add_argument("--month", required=True)
    ap.add_argument("--backend", choices=["duckdb", "bigquery"])
    args = ap.parse_args(argv)
    settings = Settings.from_env()
    if args.backend:
        settings.backend = args.backend
    wh = connect(settings)
    try:
        print(find_variances(wh, args.month).to_json())
    finally:
        wh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
