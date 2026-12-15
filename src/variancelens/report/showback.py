"""The monthly showback report: what each department's cloud cost was, and why (REQ-008).

Showback shows each department the cost it caused; nothing is charged. For one
month, for BilledCost and EffectiveCost separately (never added together):
every department's direct, shared and total cost and its share of the month;
the Unallocated row and every shared pool nobody could receive (unspread)
on their own rows; and, per department, which pool and shared service its shared
cost came from (``mart_shared_breakdown``, G-10).

Every figure comes from SQL (``mart_department_monthly``,
``mart_shared_breakdown``); this module only selects, rounds and formats. The
grand total of each metric is reconciled with the staged total first
(``reconcile_report_total``): if it does not match, nothing is written.

The files carry no run id or timestamp, so rerunning the command for the same
month and data gives byte-identical files; scheduling it is REQ-014.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import COST_METRICS, OUTPUTS_DIR
from ..explain.commentary import METRIC_MEANING
from ..files import write_files_atomic
from ..schemas import stamp
from ..variance.analysis import money, month_currency, pct, reconcile_report_total
from ..warehouse import Warehouse
from .markdown import _escape as esc
from .markdown import money as fmt_money
from .markdown import percent as fmt_percent

SHOWBACK_NOTE = "Showback: each department's cloud cost, shown to it for information; no charge is made."
SPREAD_NOTE = (
    "Each shared pool is spread over the departments with positive direct cost, as its method says (below); "
    "Unallocated receives none."
)
METHOD_TEXT = {"proportional_to_direct": "in proportion to direct cost", "even": "evenly"}


@dataclass(frozen=True)
class ShowbackFiles:
    markdown_path: Path
    json_path: Path


def _rows(wh: Warehouse, sql: str, names: list[str]) -> list[dict[str, Any]]:
    return [dict(zip(names, row, strict=True)) for row in wh.query(sql)]


def _metric_section(wh: Warehouse, month: str, metric: str, currency: str) -> dict[str, Any]:
    lit = wh.dialect.literal
    where = f"billing_month = {lit(month)} AND cost_metric = {lit(metric)} AND billing_currency = {lit(currency)}"
    departments = _rows(
        wh,
        f"SELECT department, line_count, direct_cost, shared_allocated, total_cost, "
        f"ROUND(100 * share_of_month_total, 1), is_unallocated, is_unspread_pool "
        f"FROM {wh.table('mart_department_monthly')} WHERE {where} "
        f"ORDER BY is_unallocated, is_unspread_pool, total_cost DESC, department",
        ["department", "lines", "direct", "shared", "total", "share_pct", "is_unallocated", "is_unspread_pool"],
    )
    # Totals from the unrounded rows, rounded once (as in variance.find_variances).
    totals = _rows(
        wh,
        f"SELECT ROUND(SUM(direct_cost), 2), ROUND(SUM(shared_allocated), 2), ROUND(SUM(total_cost), 2) "
        f"FROM {wh.table('mart_department_monthly')} WHERE {where}",
        ["direct", "shared", "total"],
    )[0]
    # Every allocated line once, the spread pool's included (its row leaves mart_department_monthly once spread).
    totals["lines"] = wh.query(
        f"SELECT COUNT(*) FROM {wh.table('mart_cost_allocated')} "
        f"WHERE billing_month = {lit(month)} AND billing_currency = {lit(currency)}"
    )[0][0]
    reconcile_report_total(wh, month, metric, currency, totals["total"])
    breakdown = _rows(
        wh,
        f"SELECT department, pool, pool_provider_name, pool_service_name, shared_amount "
        f"FROM {wh.table('mart_shared_breakdown')} WHERE {where} "
        f"ORDER BY department, shared_amount DESC, pool, pool_provider_name, pool_service_name",
        ["department", "pool", "provider", "service", "amount"],
    )
    pool = _rows(
        wh,
        f"SELECT pool, pool_method, pool_provider_name, pool_service_name, MAX(pool_line_count), "
        f"MAX(pool_service_cost) "
        f"FROM {wh.table('mart_shared_breakdown')} WHERE {where} "
        f"GROUP BY pool, pool_method, pool_provider_name, pool_service_name "
        f"ORDER BY MAX(pool_service_cost) DESC, pool, pool_provider_name, pool_service_name",
        ["pool", "method", "provider", "service", "lines", "cost"],
    )

    def department(d: dict[str, Any]) -> dict[str, Any]:
        return {
            "department": d["department"],
            "lines": int(d["lines"]),
            "direct_cost": money(d["direct"]),
            "shared_cost": money(d["shared"]),
            "total_cost": money(d["total"]),
            "share_pct": pct(d["share_pct"]),
        }

    receivers = [d for d in departments if not d["is_unallocated"] and not d["is_unspread_pool"]]
    unallocated = [d for d in departments if d["is_unallocated"]]
    unspread = [d for d in departments if d["is_unspread_pool"]]
    return {
        "cost_metric": metric,
        "metric_meaning": METRIC_MEANING.get(metric, metric),
        "totals": {
            "direct_cost": money(totals["direct"]),
            "shared_cost": money(totals["shared"]),
            "total_cost": money(totals["total"]),
            "lines": int(totals["lines"] or 0),
        },
        "departments": [department(d) for d in receivers],
        "unallocated": department(unallocated[0]) if unallocated else None,
        # The first unspread pool, as in schema 1.0; every one of them in unspread_shared_pools (1.1, G-09).
        "unspread_shared_pool": department(unspread[0]) if unspread else None,
        "unspread_shared_pools": [department(d) for d in unspread],
        "shared_pool_services": [
            {
                "pool": p["pool"],
                "method": p["method"],
                "provider": p["provider"],
                "service": p["service"],
                "lines": int(p["lines"]),
                "cost": money(p["cost"]),
            }
            for p in pool
        ],
        "shared_breakdown": [
            {
                "department": b["department"],
                "pool": b["pool"],
                "provider": b["provider"],
                "service": b["service"],
                "amount": money(b["amount"]),
            }
            for b in breakdown
        ],
    }


def showback_facts(wh: Warehouse, month: str, synthetic: bool = True) -> dict[str, Any]:
    """Showback for one month, every cost metric; raises ``ReconciliationError`` if a total does not reconcile."""
    currency = month_currency(wh, month)
    versions = wh.query(
        f"SELECT DISTINCT rules_version FROM {wh.table('mart_department_monthly')} "
        f"WHERE billing_month = {wh.dialect.literal(month)} ORDER BY rules_version"
    )
    return {
        "report": "showback",
        "report_month": month,
        "currency": currency,
        "rules_version": ", ".join(str(v) for (v,) in versions),
        "data_source": {"name": "data/sample" if synthetic else "billing export", "synthetic": synthetic},
        "metrics": [_metric_section(wh, month, metric, currency) for metric in COST_METRICS],
    }


def render_showback(facts: dict[str, Any]) -> str:
    lines = [
        f"# Cloud cost showback: {facts['report_month']}",
        "",
        f"{SHOWBACK_NOTE} Currency: {facts['currency']}. Allocation rules version {facts['rules_version']}.",
    ]
    if facts["data_source"]["synthetic"]:
        lines.append("Data: synthetic sample (`data/sample/`), not real billing data.")
    lines += ["", f"_{SPREAD_NOTE}_", ""]
    for section in facts["metrics"]:
        lines += _render_metric(section)
    return "\n".join(lines).rstrip() + "\n"


def _render_metric(s: dict[str, Any]) -> list[str]:
    metric = s["cost_metric"]
    out = [
        f"## {metric}: {s['metric_meaning']}",
        "",
        f"| Department | Lines | Direct {metric} | Shared {metric} | Total {metric} | Share of month |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    rows = list(s["departments"])
    if s["unallocated"]:
        rows.append({**s["unallocated"], "department": f"{s['unallocated']['department']} (no rule matched)"})
    for pool in s["unspread_shared_pools"]:
        rows.append({**pool, "department": f"{pool['department']} (not spread: no department to receive it)"})
    out += [
        f"| {esc(d['department'])} | {d['lines']} | {fmt_money(d['direct_cost'])} | {fmt_money(d['shared_cost'])} | "
        f"{fmt_money(d['total_cost'])} | {fmt_percent(d['share_pct'])} |"
        for d in rows
    ]
    t = s["totals"]
    out += [
        f"| **Total** | {t['lines']} | {fmt_money(t['direct_cost'])} | {fmt_money(t['shared_cost'])} | "
        f"**{fmt_money(t['total_cost'])}** | |",
        "",
        "_Department figures are rounded to cents one by one, so they can differ from the totals by a few cents; "
        "the line total includes the shared pool's own lines._",
        "",
    ]
    if s["shared_pool_services"]:
        out += [f"### Where each department's shared {metric} came from", ""]
        pools: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for p in s["shared_pool_services"]:
            pools.setdefault((p["pool"], p["method"]), []).append(p)
        for (name, method), services in sorted(pools.items()):
            parts = ", ".join(f"{p['service']} ({p['provider']}) {fmt_money(p['cost'])}" for p in services)
            out.append(f"Shared pool {esc(name)}, spread {METHOD_TEXT.get(method, method)}: {parts}.")
        out += [
            "",
            f"| Department | Pool | Provider | Shared service | {metric} received |",
            "|---|---|---|---|---:|",
        ]
        out += [
            f"| {esc(b['department'])} | {esc(b['pool'])} | {esc(b['provider'])} | {esc(b['service'])} | "
            f"{fmt_money(b['amount'])} |"
            for b in s["shared_breakdown"]
        ]
        out.append("")
    else:
        out += ["No shared cost was spread this month.", ""]
    return out


def write_showback(wh: Warehouse, month: str, out_dir: Path = OUTPUTS_DIR, synthetic: bool = True) -> ShowbackFiles:
    """Build the showback (reconciled first) and write ``showback_<month>.md`` and ``.json``."""
    facts = showback_facts(wh, month, synthetic=synthetic)
    markdown_path = out_dir / f"showback_{month}.md"
    json_path = out_dir / f"showback_{month}.json"
    write_files_atomic(  # both files or neither (REQ-016)
        {markdown_path: render_showback(facts), json_path: json.dumps(stamp("showback", facts), indent=2) + "\n"}
    )
    return ShowbackFiles(markdown_path, json_path)
