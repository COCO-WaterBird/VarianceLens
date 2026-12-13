"""Render the monthly report (Markdown for files/Slack, HTML for email).

The data tables always come straight from the facts (SQL). The AI commentary
is included only when it passed verification; otherwise the report says so.
Every report names its data source and the dates it covers, and lists the
analyses the data could not support instead of leaving them out silently.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

from .summarize import unavailable
from .verify import SummaryOutcome


@dataclass
class Report:
    month: str
    status: str            # verified | fallback | skipped
    subject: str
    markdown: str
    html: str
    slack_text: str


def _money(v: Any) -> str:
    if v is None:
        return "n/a"
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _pct(v: Any) -> str:
    return "n/a" if v is None else f"{v:+.1f}%"


HEADERS = ["Department", "Actual", "Budget", "Variance", "Variance %", "MoM %"]
DIRECT_HEADERS = ["Department", "Billed cost", "Effective cost", "Lines"]
SERVICE_HEADERS = ["Provider", "Service", "Category", "Billed cost", "Effective cost", "List cost"]


def _table_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows = []
    for d in facts["departments"]:
        rows.append([d["department"], _money(d["actual_cost"]), _money(d["budget"]),
                     _money(d["variance_amount"]), _pct(d["variance_pct"]), _pct(d.get("mom_change_pct"))])
    u = facts["unallocated"]
    rows.append(["Unallocated", _money(u["unallocated_cost"]), "-", "-",
                 f"{u['unallocated_pct']:.1f}% of total" if u.get("unallocated_pct") is not None else "n/a", "-"])
    return rows


def _direct_rows(facts: dict[str, Any]) -> list[list[str]]:
    return [[d["department"], _money(d["billed_cost"]), _money(d["effective_cost"]), f"{int(d['line_count']):,}"]
            for d in facts.get("direct_costs_by_department") or []]


def _service_rows(facts: dict[str, Any]) -> list[list[str]]:
    return [[s["provider"], s["service"], s["category"], _money(s["billed_cost"]), _money(s["effective_cost"]),
             _money(s["list_cost"])] for s in facts.get("top_services") or []]


def _source_line(facts: dict[str, Any]) -> str:
    ds = facts.get("data_source") or {}
    return ds.get("label") or ds.get("id") or "unknown"


def _coverage_line(facts: dict[str, Any]) -> str:
    c = facts.get("coverage") or {}
    if not c:
        return ""
    s = (f"charges dated {c['first_charge_date']} to {c['last_charge_date']} ({c['line_count']:,} lines on "
         f"{c['charge_days']} day(s)); billing period {c['billing_period_start']} to "
         f"{c['billing_period_end']} (end exclusive)")
    return s + ("" if c.get("month_complete") else " -- partial month")


def _totals_lines(facts: dict[str, Any]) -> list[str]:
    t = facts["totals"]
    lines = [f"Effective cost (amortized, after credits): {_money(t['total_cost'])} · "
             f"Billed cost (invoiced): {_money(t.get('total_billed_cost'))} · "
             f"List cost: {_money(t.get('total_list_cost'))}"]
    if t.get("total_variance_amount") is not None:
        lines.append(f"Department actual vs budget: {_money(t['departments_actual'])} vs "
                     f"{_money(t['total_budget'])} ({_money(t['total_variance_amount'])}, "
                     f"{_pct(t['total_variance_pct'])})")
    else:
        lines.append(f"Department actual (effective cost): {_money(t['departments_actual'])} · "
                     "Budget comparison: not available")
    return lines


def _md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    return out + ["| " + " | ".join(r) + " |" for r in rows] + [""]


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    h = ["<table cellpadding=\"6\" style=\"border-collapse:collapse\">",
         "<tr>" + "".join(f"<th style=\"text-align:left;border-bottom:1px solid #ccc\">{html.escape(c)}</th>"
                          for c in headers) + "</tr>"]
    for r in rows:
        h.append("<tr>" + "".join(f"<td style=\"border-bottom:1px solid #eee\">{html.escape(c)}</td>"
                                  for c in r) + "</tr>")
    h.append("</table>")
    return "".join(h)


def render(facts: dict[str, Any], outcome: SummaryOutcome, model: str, prompt_tag: str,
           run_id: str) -> Report:
    month = facts["report_month"]
    t = facts["totals"]
    s = outcome.summary if outcome.status == "verified" else None
    synthetic = bool((facts.get("data_source") or {}).get("synthetic"))
    subject = f"Cloud cost variance report {month}"
    if synthetic:
        subject += " [synthetic demo data]"
    if outcome.status != "verified":
        subject += " (data only)"
    missing = unavailable(facts)
    coverage = _coverage_line(facts)

    md: list[str] = [f"# {subject}", "", f"**Data source:** {_source_line(facts)}  "]
    if coverage:
        md.append(f"**Coverage:** {coverage}")
    md.append("")
    if s:
        md += [f"**{s['headline']}**", "", s["overview"], ""]
    else:
        md += [f"> AI commentary withheld: {outcome.reason}", ""]
    md += [line + "  " for line in _totals_lines(facts)] + [""]

    if s:
        md += ["## What needs attention", ""]
        if not s["items"]:
            md += ["No item crossed the alert thresholds.", ""]
        for item in s["items"]:
            md += [f"### {item.get('title') or item['department']}", "",
                   item["explanation"], "", f"*Next step:* {item.get('recommended_action', '')}", ""]
    else:
        md += ["## Flagged items (from SQL, no commentary)", ""]
        if not facts["findings"]:
            md.append("* None")
        for f in facts["findings"]:
            nums = ", ".join(f"{k}={v}" for k, v in f.items()
                             if isinstance(v, (int, float)) and not isinstance(v, bool))
            md.append(f"* **{f['id']} {f['kind']} · {f['department']}**: {nums}")
        md.append("")
    if missing:
        md += ["## Not available for this data", ""] + [f"* **{n}**: {r}" for n, r in missing] + [""]

    md += ["## Department table (effective cost, after shared-cost redistribution)", ""]
    md += _md_table(HEADERS, _table_rows(facts))
    if facts.get("direct_costs_by_department"):
        md += ["## Direct cost by department (before shared-cost redistribution)", ""]
        md += _md_table(DIRECT_HEADERS, _direct_rows(facts))
    if facts.get("top_services"):
        md += ["## Top services by billed cost", ""]
        md += _md_table(SERVICE_HEADERS, _service_rows(facts))
    if s and s.get("data_caveats"):
        md += ["## Data notes", ""] + [f"* {c}" for c in s["data_caveats"]] + [""]
    v = outcome.verification
    check = (f"{v.numbers_matched}/{v.numbers_checked} numbers matched SQL" if v else "not run")
    md += ["---", f"Numbers computed in SQL; commentary written by `{model}` (prompt `{prompt_tag}`) and "
                  f"checked by code: {check}. Status: **{outcome.status}**, attempts: {outcome.attempts}. "
                  f"Run `{run_id}`.", ""]
    markdown = "\n".join(md)

    # HTML (email)
    h = ["<html><body style=\"font-family:Arial,Helvetica,sans-serif;color:#1f2933;max-width:760px\">",
         f"<h2>{html.escape(subject)}</h2>",
         f"<p style=\"color:#52606d\"><b>Data source:</b> {html.escape(_source_line(facts))}"
         + (f"<br><b>Coverage:</b> {html.escape(coverage)}" if coverage else "") + "</p>"]
    if s:
        h += [f"<p><b>{html.escape(s['headline'])}</b></p>", f"<p>{html.escape(s['overview'])}</p>"]
    else:
        h.append(f"<p style=\"background:#fff4e5;padding:8px\">AI commentary withheld: "
                 f"{html.escape(outcome.reason or '')}</p>")
    h.append("<p>" + "<br>".join(html.escape(x) for x in _totals_lines(facts)) + "</p>")
    if s:
        h.append("<h3>What needs attention</h3>")
        if not s["items"]:
            h.append("<p>No item crossed the alert thresholds.</p>")
        for item in s["items"]:
            h += [f"<p><b>{html.escape(item.get('title') or item['department'])}</b><br>"
                  f"{html.escape(item['explanation'])}<br><i>Next step:</i> "
                  f"{html.escape(item.get('recommended_action', ''))}</p>"]
    if missing:
        h.append("<h3>Not available for this data</h3><ul>"
                 + "".join(f"<li><b>{html.escape(n)}</b>: {html.escape(r)}</li>" for n, r in missing) + "</ul>")
    h.append("<h3>Department table</h3>" + _html_table(HEADERS, _table_rows(facts)))
    if facts.get("direct_costs_by_department"):
        h.append("<h3>Direct cost by department</h3>" + _html_table(DIRECT_HEADERS, _direct_rows(facts)))
    if facts.get("top_services"):
        h.append("<h3>Top services by billed cost</h3>" + _html_table(SERVICE_HEADERS, _service_rows(facts)))
    if s and s.get("data_caveats"):
        h.append("<h3>Data notes</h3><ul>" + "".join(f"<li>{html.escape(c)}</li>" for c in s["data_caveats"])
                 + "</ul>")
    h.append(f"<p style=\"color:#7b8794;font-size:12px\">Numbers computed in SQL; commentary by "
             f"{html.escape(model)} ({html.escape(prompt_tag)}), verified by code: {html.escape(check)}. "
             f"Run {html.escape(run_id)}.</p></body></html>")

    # Slack (mrkdwn, short)
    sl = [f"*{subject}*", f"_Data source: {_source_line(facts)}_"]
    if coverage:
        sl.append(f"_Coverage: {coverage}_")
    sl.append(f"_{s['headline']}_" if s else f":warning: AI commentary withheld: {outcome.reason}")
    for item in (s["items"] if s else []):
        sl.append(f"• *{item.get('title') or item['department']}*: {item['explanation']}")
    if not s:
        for f in facts["findings"]:
            sl.append(f"• {f['id']} {f['kind']} · {f['department']}")
    if missing:
        sl.append("Not available: " + "; ".join(f"{n} ({r})" for n, r in missing))
    budget = (f"depts {_money(t['departments_actual'])} vs budget {_money(t['total_budget'])}"
              if t.get("total_variance_amount") is not None else "no budget comparison")
    sl.append(f"Effective {_money(t['total_cost'])} · billed {_money(t.get('total_billed_cost'))} · "
              f"{budget} · verification: {check}")
    return Report(month, outcome.status, subject, markdown, "\n".join(h), "\n".join(sl))
