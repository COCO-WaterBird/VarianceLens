"""Cloud and AI/LLM spend for one month (REQ-011, FinOps for AI).

Two sources, never added together:

* ``cloud_ai``: AI services in the bill (``mart_ai_spend``: ServiceCategory
  'AI and Machine Learning'), in the named cost metric and the billing
  currency: total, share of the month, change against the previous month,
  per service and per department. Tokens and cost per million tokens are
  given for a service only when every one of its lines is measured in tokens;
  otherwise they are reported unavailable with the reason.
* ``own_llm_usage``: what VarianceLens's own commentary calls used
  (``raw_llm_usage``, the usage log), per model and prompt version. The USD
  amounts are LiteLLM price-map estimates logged at call time, not billed
  cost, and the month is the UTC month of the call.

Every figure comes from SQL; this module selects and formats. Names only: no
account, resource or line IDs.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from ..ingest.llm_usage import TABLE as USAGE_TABLE
from ..warehouse import Warehouse
from .analysis import _available, _check_metric, _select, money, month_currency, pct, shift_month

_MICRO = Decimal("0.000001")
USAGE_NOTE = "USD estimated from LiteLLM's price map when each call was made; not billed cost"
AI_CATEGORY = "AI and Machine Learning"


def _cloud_ai(wh: Warehouse, month: str, metric: str, currency: str) -> dict[str, Any]:
    lit = wh.dialect.literal
    prior = shift_month(month, -1)
    table = wh.table("mart_ai_spend")
    scope = f"cost_metric = {lit(metric)} AND billing_currency = {lit(currency)}"
    cur, pri = f"billing_month = {lit(month)}", f"billing_month = {lit(prior)}"
    month_total = f"(SELECT SUM(total_cost) FROM {wh.table('mart_department_monthly')} WHERE {cur} AND {scope})"
    current_sum = f"SUM(CASE WHEN {cur} THEN cost ELSE 0 END)"
    prior_sum = f"SUM(CASE WHEN {pri} THEN cost ELSE 0 END)"
    total = _select(
        wh,
        {
            "lines": f"COALESCE(SUM(CASE WHEN {cur} THEN line_count END), 0)",
            "cost": f"ROUND({current_sum}, 2)",
            "prior_cost": f"ROUND({prior_sum}, 2)",
            "change_amount": f"ROUND({current_sum} - {prior_sum}, 2)",
            "share_pct": f"ROUND(100 * {current_sum} / NULLIF({month_total}, 0), 1)",
        },
        f"FROM {table} WHERE {scope} AND billing_month IN ({lit(month)}, {lit(prior)})",
    )[0]
    if not total["lines"]:
        return _available(False, f"no line with ServiceCategory '{AI_CATEGORY}' in {month}")
    prior_billed = wh.query(
        f"SELECT COUNT(*) FROM {wh.table('stg_billing')} WHERE {pri} AND billing_currency = {lit(currency)}"
    )[0][0]
    cost_expr = f"SUM(CASE WHEN {cur} THEN cost ELSE 0 END)"
    prior_expr = f"SUM(CASE WHEN {pri} THEN cost ELSE 0 END)"
    lines_expr = f"SUM(CASE WHEN {cur} THEN line_count ELSE 0 END)"
    tokens_expr = f"SUM(CASE WHEN {cur} THEN token_quantity ELSE 0 END)"
    token_lines_expr = f"SUM(CASE WHEN {cur} THEN token_lines ELSE 0 END)"
    services = _select(
        wh,
        {
            "provider": "provider_name",
            "service": "service_name",
            "lines": lines_expr,
            "cost": cost_expr,
            "prior_cost": prior_expr,
            "change_amount": f"{cost_expr} - {prior_expr}",
            "change_pct": f"ROUND(100 * ({cost_expr} - {prior_expr}) / NULLIF({prior_expr}, 0), 1)",
            "token_lines": token_lines_expr,
            "token_quantity": tokens_expr,
            "cost_per_million_tokens": f"CASE WHEN {token_lines_expr} = {lines_expr} AND {tokens_expr} > 0 "
            f"THEN ROUND({cost_expr} * 1000000 / {tokens_expr}, 2) END",
        },
        f"FROM {table} WHERE {scope} AND billing_month IN ({lit(month)}, {lit(prior)}) "
        f"GROUP BY provider_name, service_name HAVING {lines_expr} > 0 OR {prior_expr} <> 0 "
        f"ORDER BY {cost_expr} DESC, provider_name, service_name",
    )
    departments = _select(
        wh,
        {"department": "department", "cost": "SUM(cost)", "lines": "SUM(line_count)"},
        f"FROM {table} WHERE {scope} AND {cur} GROUP BY department ORDER BY SUM(cost) DESC, department",
    )
    has_prior = bool(prior_billed)
    return {
        "available": True,
        "reason": None,
        "lines": int(total["lines"]),
        "total_cost": money(total["cost"]),
        "share_of_month_pct": pct(total["share_pct"]),
        "prior_month": prior,
        "prior_month_cost": money(total["prior_cost"]) if has_prior else None,
        "change_amount": money(total["change_amount"]) if has_prior else None,
        "month_over_month": _available(has_prior, f"no billing data for {prior}"),
        "services": [_service(s, has_prior) for s in services],
        "departments": [
            {"department": d["department"], "lines": int(d["lines"]), "cost": money(d["cost"])} for d in departments
        ],
    }


def _service(s: dict[str, Any], has_prior: bool) -> dict[str, Any]:
    lines, token_lines = int(s["lines"]), int(s["token_lines"])
    if lines and token_lines == lines and s["cost_per_million_tokens"] is not None:
        tokens = {
            "available": True,
            "reason": None,
            "token_quantity": format(Decimal(s["token_quantity"]).normalize(), "f"),
            "cost_per_million_tokens": money(s["cost_per_million_tokens"]),
        }
    else:
        why = (
            "no line this month"
            if not lines
            else f"{token_lines} of {lines} lines are measured in tokens; token figures would not cover the cost"
        )
        tokens = {"available": False, "reason": why, "token_quantity": None, "cost_per_million_tokens": None}
    return {
        "provider": s["provider"],
        "service": s["service"],
        "lines": lines,
        "cost": money(s["cost"]),
        "prior_cost": money(s["prior_cost"]) if has_prior else None,
        "change_amount": money(s["change_amount"]) if has_prior else None,
        "change_pct": pct(s["change_pct"]) if has_prior else None,
        "tokens": tokens,
    }


def _own_usage(wh: Warehouse, month: str, log_rows: int | None, log_path: Path | None) -> dict[str, Any]:
    if log_rows is None:
        where = f" at {log_path}" if log_path else ""
        return _available(False, f"no LLM usage log{where}; run a report first")
    rows = wh.query(wh.render("variancelens/analysis/llm_usage_monthly.sql", month=month))
    if not rows:
        return _available(False, f"no LLM calls logged in {month} (months are the UTC date of the call)")
    names = ["model", "prompt_name", "prompt_version", "calls", "ok_calls", "error_calls", "refused_calls",
             "prompt_tokens", "completion_tokens", "total_tokens", "cost_usd"]  # fmt: skip
    models = [dict(zip(names, r, strict=True)) for r in rows]
    totals = _select(
        wh,
        {
            "calls": "COUNT(*)",
            "total_tokens": "SUM(total_tokens)",
            "cost_usd": "SUM(cost_usd)",
        },
        f"FROM {wh.table(USAGE_TABLE)} WHERE {wh.dialect.month_str('called_at')} = {wh.dialect.literal(month)}",
    )[0]
    return {
        "available": True,
        "reason": None,
        "note": USAGE_NOTE,
        "calls": int(totals["calls"]),
        "total_tokens": int(totals["total_tokens"]),
        "cost_usd": str(totals["cost_usd"].quantize(_MICRO)),
        "models": [
            {
                **{k: m[k] for k in ("model", "prompt_name", "prompt_version")},
                **{k: int(m[k]) for k in names[3:10]},
                "cost_usd": str(m["cost_usd"].quantize(_MICRO)),
            }
            for m in models
        ],
    }


def ai_spend(
    wh: Warehouse,
    month: str,
    cost_metric: str,
    log_rows: int | None = None,
    log_path: Path | None = None,
    synthetic: bool = True,
) -> dict[str, Any]:
    """Cloud AI spend in the bill and VarianceLens's own LLM spend for ``month`` (JSON-ready)."""
    metric = _check_metric(cost_metric)
    currency = month_currency(wh, month)
    return {
        "report": "ai_spend",
        "report_month": month,
        "cost_metric": metric,
        "currency": currency,
        "data_source": {"name": "data/sample" if synthetic else "billing export", "synthetic": synthetic},
        "cloud_ai": _cloud_ai(wh, month, metric, currency),
        "own_llm_usage": _own_usage(wh, month, log_rows, log_path),
    }
