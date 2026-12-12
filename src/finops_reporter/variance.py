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

    def facts(self) -> dict[str, Any]:
        """The aggregated, ID-free payload handed to the LLM (data minimization)."""
        return {
            "report_month": self.month,
            "currency": self.currency,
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


def find_variances(wh: Warehouse, month: str, th: dict[str, Any] | None = None) -> VarianceResult:
    th = th or load_thresholds()
    m = wh.dialect.literal(month)
    depts = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_budget_variance WHERE billing_month = {m} "
        f"ORDER BY ABS(COALESCE(variance_amount, 0)) DESC, department"))
    if not depts:
        raise LookupError(f"no rows in mart_budget_variance for {month}")
    unalloc_rows = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_unallocated WHERE billing_month = {m} ORDER BY account_rank"))
    drivers = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_variance_drivers WHERE billing_month = {m} "
        f"AND change_rank <= {int(th.get('drivers_per_department', 3))} ORDER BY department, change_rank"))
    daily = _records(wh.query_df(
        f"SELECT * FROM {wh.mart}.mart_daily_anomalies WHERE billing_month = {m} "
        f"AND z_score >= {float(th['daily_anomaly']['min_z_score'])} "
        f"AND excess_cost >= {float(th['daily_anomaly']['min_amount'])} ORDER BY excess_cost DESC"))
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
    totals = {"total_cost": u0.get("total_cost"), **totals_df}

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

    return VarianceResult(month=month, currency="USD", totals=totals, departments=depts,
                          findings=findings, unallocated=unallocated)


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
