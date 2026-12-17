"""Render the monthly variance report as Markdown (REQ-012).

Every figure is copied from the facts (SQL output) or from a commentary that
passed verification. With a verified commentary the report has the AI
summary, the findings with their observed drivers, and the hypotheses under
their own heading (AC-REQ-012-3). Without one it is the data-only report: the
same tables, no AI text, and a line saying why.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..explain.commentary import HYPOTHESIS_STATUS, METRIC_MEANING, unavailable

HYPOTHESES_HEADING = "Hypotheses (unverified: need confirmation by the budget owner)"
DATA_ONLY_NOTE = "Data-only report: no AI commentary is included."


def money(value: str | None) -> str:
    """``"-1234.5"`` -> ``-$1,234.50``; empty cell for no value."""
    if value is None:
        return ""
    amount = Decimal(value)
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def percent(value: str | None) -> str:
    return "" if value is None else f"{Decimal(value):.1f}%"


def _escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def focus_version_text(focus_version: dict[str, Any] | None) -> str:
    """One sentence naming the FOCUS version of the input and how it is known (ING-04, ADR 0001)."""
    if focus_version is None:
        return "FOCUS version: not recorded."
    if focus_version["source"] == "metadata":
        return f"FOCUS version {focus_version['version']} (declared in `focus_metadata.json`)."
    if focus_version["version"] is not None:
        return f"FOCUS version {focus_version['version']} (from the column names)."
    return (
        f"FOCUS version {focus_version['minimum']} to {focus_version['maximum']} "
        "(from the column names; no metadata file declares it)."
    )


def render_markdown(
    facts: dict[str, Any],
    commentary: dict[str, Any] | None,
    status: str,
    reason: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
    focus_version: dict[str, Any] | None = None,
) -> str:
    metric = facts["cost_metric"]
    currency = facts["currency"]
    lines = [
        f"# Cloud cost variance report: {facts['report_month']}",
        "",
        f"Cost metric: **{metric}**, {METRIC_MEANING.get(metric, metric)}. Currency: {currency}. "
        f"Allocation rules version {facts['rules_version']}, thresholds version {facts['thresholds_version']}.",
    ]
    if (facts.get("data_source") or {}).get("synthetic"):
        lines.append("Data: synthetic sample (`data/sample/`), not real billing data.")
    lines.append(focus_version_text(focus_version))
    lines.append("")
    if status == "verified" and commentary is not None:
        lines += [
            f"AI commentary by `{model}` (prompt version {prompt_version}); every number in it was checked "
            "against the SQL figures.",
            "",
            "## Summary",
            "",
            f"**{commentary['headline']}**",
            "",
            commentary["overview"],
            "",
        ]
    else:
        why = f" {reason.rstrip('.')}." if reason else ""
        lines += [f"**{DATA_ONLY_NOTE}**{why}", ""]

    lines += _totals(facts)
    lines += _findings(facts, commentary if status == "verified" else None)
    if status == "verified" and commentary is not None:
        lines += _hypotheses(commentary)
    lines += _departments(facts)
    if facts.get("corrections"):
        lines += ["## Corrections for earlier periods", "", "Shown apart: not part of this month's variance.", ""]
        lines += ["| Department | Amount |", "|---|---:|"]
        lines += [f"| {_escape(c['department'])} | {money(c['amount'])} |" for c in facts["corrections"]]
        lines.append("")
    missing = unavailable(facts)
    if missing:
        lines += ["## Not available for this data", ""]
        lines += [f"- {name}: {why}" for name, why in missing]
        lines.append("")
    if status == "verified" and commentary is not None and commentary.get("data_caveats"):
        lines += ["## Data caveats", ""]
        lines += [f"- {c}" for c in commentary["data_caveats"]]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _totals(facts: dict[str, Any]) -> list[str]:
    t = facts["totals"]
    rows = [
        ("Total cost", money(t["total_cost"])),
        ("Of which corrections for earlier periods", money(t["corrections"])),
        ("Current-period cost", money(t["current_period_cost"])),
        ("Departments with a budget: cost", money(t["budgeted_departments_cost"])),
        ("Budget", money(t["budget"])),
        ("Variance", f"{money(t['variance_amount'])} ({percent(t['variance_pct'])})" if t["budget"] else ""),
        ("Unallocated", f"{money(facts['unallocated']['cost'])} ({percent(facts['unallocated']['share_pct'])})"),
    ]
    out = ["## Totals", "", f"| {facts['cost_metric']} | {facts['currency']} |", "|---|---:|"]
    out += [f"| {label} | {value} |" for label, value in rows]
    return out + ["", f"_{t['note']}._", ""]


def _findings(facts: dict[str, Any], commentary: dict[str, Any] | None) -> list[str]:
    findings = facts["findings"]
    out = ["## Findings", ""]
    if not findings:
        return out + ["No department crossed the thresholds.", ""]
    items = {i["finding_id"]: i for i in (commentary or {}).get("items", [])}
    for finding in findings:
        item = items.get(finding.get("id"))
        if item:
            title = item["title"]
        elif finding["kind"] == "unallocated":
            title = "Unallocated spend above threshold"
        else:
            title = f"{finding['department']}: {finding['kind'].replace('_', ' ')}"
        out += [f"### {_escape(title)} ({finding['severity']})", ""]
        if item:
            out += [item["explanation"], ""]
        out += finding_numbers(finding)
        drivers = finding.get("drivers") or []
        if drivers:
            out += [
                "Observed drivers (from SQL, change vs prior month):",
                "",
                "| Provider | Service | Prior month | This month | Change | Change % |",
                "|---|---|---:|---:|---:|---:|",
            ]
            out += [
                f"| {_escape(d['provider'])} | {_escape(d['service'])} | {money(d['prior_cost'])} | "
                f"{money(d['cost'])} | {money(d['change_amount'])} | {percent(d['change_pct'])} |"
                for d in drivers
            ]
            out.append("")
        elif finding["kind"] != "unallocated":
            out += ["No observed driver in the data: the cause needs confirmation from the budget owner.", ""]
        if item and item.get("recommended_action"):
            out += [f"Recommended action: {item['recommended_action']}", ""]
    return out


def finding_numbers(finding: dict[str, Any]) -> list[str]:
    if finding["kind"] == "unallocated":
        return [
            f"Unallocated {money(finding['unallocated_cost'])} ({percent(finding['unallocated_pct'])} of the "
            f"month), threshold {percent(finding['threshold_pct'])}.",
            "",
        ]
    if finding["kind"] == "daily_spike":
        z = f", z-score {finding['z_score']}" if finding.get("z_score") is not None else ", flat baseline"
        return [
            f"{finding['date']}: {money(finding['day_cost'])}, {money(finding['excess_cost'])} above the "
            f"{finding['baseline_days']}-day average of {money(finding['baseline_mean'])}{z}.",
            "",
        ]
    parts = [f"Actual {money(finding['actual_cost'])}"]
    if finding.get("budget") is not None:
        parts.append(
            f"budget {money(finding['budget'])}, variance {money(finding['variance_amount'])} "
            f"({percent(finding['variance_pct'])})"
        )
    if finding.get("prior_month_cost") is not None:
        parts.append(
            f"prior month {money(finding['prior_month_cost'])}, change {money(finding['mom_change_amount'])} "
            f"({percent(finding['mom_change_pct'])})"
        )
    return ["; ".join(parts) + ".", ""]


def _hypotheses(commentary: dict[str, Any]) -> list[str]:
    rows = [
        (item["finding_id"], item["department"], h["statement"])
        for item in commentary.get("items", [])
        for h in item.get("hypotheses") or []
    ]
    if not rows:
        return []
    out = [f"## {HYPOTHESES_HEADING}", "", "Not shown by the data; for the budget owner to confirm or reject.", ""]
    out += [f"- {fid} {dept}: {statement} _({HYPOTHESIS_STATUS})_" for fid, dept, statement in rows]
    return out + [""]


def _departments(facts: dict[str, Any]) -> list[str]:
    out = [
        "## Departments",
        "",
        "| Department | Actual | Budget | Variance | Variance % | Prior month | MoM change | MoM % |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    out += [
        f"| {_escape(d['department'])} | {money(d['actual_cost'])} | {money(d['budget'])} | "
        f"{money(d['variance_amount'])} | {percent(d['variance_pct'])} | {money(d['prior_month_cost'])} | "
        f"{money(d['mom_change_amount'])} | {percent(d['mom_change_pct'])} |"
        for d in facts["departments"]
    ]
    return out + [""]
