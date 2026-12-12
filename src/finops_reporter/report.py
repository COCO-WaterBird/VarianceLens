"""Render the monthly report (Markdown for files/Slack, HTML for email).

The data table always comes straight from the facts (SQL). The AI commentary
is included only when it passed verification; otherwise the report says so.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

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


def _table_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows = []
    for d in facts["departments"]:
        rows.append([d["department"], _money(d["actual_cost"]), _money(d["budget"]),
                     _money(d["variance_amount"]), _pct(d["variance_pct"]), _pct(d.get("mom_change_pct"))])
    u = facts["unallocated"]
    rows.append(["Unallocated", _money(u["unallocated_cost"]), "-", "-",
                 f"{u['unallocated_pct']:.1f}% of total" if u.get("unallocated_pct") is not None else "n/a", "-"])
    return rows


HEADERS = ["Department", "Actual", "Budget", "Variance", "Variance %", "MoM %"]


def render(facts: dict[str, Any], outcome: SummaryOutcome, model: str, prompt_tag: str,
           run_id: str) -> Report:
    month = facts["report_month"]
    t = facts["totals"]
    s = outcome.summary if outcome.status == "verified" else None
    subject = f"Cloud cost variance report {month}"
    if outcome.status != "verified":
        subject += " (data only)"

    md: list[str] = [f"# {subject}", ""]
    if s:
        md += [f"**{s['headline']}**", "", s["overview"], ""]
    else:
        md += [f"> AI commentary withheld: {outcome.reason}", ""]
    md += [f"Total cloud cost: **{_money(t['total_cost'])}** · Department actual vs budget: "
           f"{_money(t['departments_actual'])} vs {_money(t['total_budget'])} "
           f"({_money(t['total_variance_amount'])}, {_pct(t['total_variance_pct'])})", ""]

    if s:
        md += ["## What needs attention", ""]
        for item in s["items"]:
            md += [f"### {item.get('title') or item['department']}", "",
                   item["explanation"], "", f"*Next step:* {item.get('recommended_action', '')}", ""]
    else:
        md += ["## Flagged items (from SQL, no commentary)", ""]
        for f in facts["findings"]:
            nums = ", ".join(f"{k}={v}" for k, v in f.items()
                             if isinstance(v, (int, float)) and not isinstance(v, bool))
            md.append(f"- **{f['id']} {f['kind']} · {f['department']}**: {nums}")
        md.append("")

    md += ["## Department table", "", "| " + " | ".join(HEADERS) + " |",
           "|" + "|".join(["---"] * len(HEADERS)) + "|"]
    md += ["| " + " | ".join(r) + " |" for r in _table_rows(facts)]
    md.append("")
    if s and s.get("data_caveats"):
        md += ["## Data notes", ""] + [f"- {c}" for c in s["data_caveats"]] + [""]
    v = outcome.verification
    check = (f"{v.numbers_matched}/{v.numbers_checked} numbers matched SQL" if v else "not run")
    md += ["---", f"Numbers computed in SQL; commentary written by `{model}` (prompt `{prompt_tag}`) and "
                  f"checked by code: {check}. Status: **{outcome.status}**, attempts: {outcome.attempts}. "
                  f"Run `{run_id}`.", ""]
    markdown = "\n".join(md)

    # HTML (email)
    h = ["<html><body style=\"font-family:Arial,Helvetica,sans-serif;color:#1f2933;max-width:760px\">",
         f"<h2>{html.escape(subject)}</h2>"]
    if s:
        h += [f"<p><b>{html.escape(s['headline'])}</b></p>", f"<p>{html.escape(s['overview'])}</p>"]
    else:
        h.append(f"<p style=\"background:#fff4e5;padding:8px\">AI commentary withheld: "
                 f"{html.escape(outcome.reason or '')}</p>")
    if s:
        h.append("<h3>What needs attention</h3>")
        for item in s["items"]:
            h += [f"<p><b>{html.escape(item.get('title') or item['department'])}</b><br>"
                  f"{html.escape(item['explanation'])}<br><i>Next step:</i> "
                  f"{html.escape(item.get('recommended_action', ''))}</p>"]
    h.append("<h3>Department table</h3><table cellpadding=\"6\" style=\"border-collapse:collapse\">")
    h.append("<tr>" + "".join(f"<th style=\"text-align:left;border-bottom:1px solid #ccc\">{c}</th>"
                              for c in HEADERS) + "</tr>")
    for r in _table_rows(facts):
        h.append("<tr>" + "".join(f"<td style=\"border-bottom:1px solid #eee\">{html.escape(c)}</td>"
                                  for c in r) + "</tr>")
    h.append("</table>")
    h.append(f"<p style=\"color:#7b8794;font-size:12px\">Numbers computed in SQL; commentary by "
             f"{html.escape(model)} ({html.escape(prompt_tag)}), verified by code: {html.escape(check)}. "
             f"Run {html.escape(run_id)}.</p></body></html>")

    # Slack (mrkdwn, short)
    sl = [f"*{subject}*"]
    sl.append(f"_{s['headline']}_" if s else f":warning: AI commentary withheld: {outcome.reason}")
    for item in (s["items"] if s else []):
        sl.append(f"• *{item.get('title') or item['department']}*: {item['explanation']}")
    if not s:
        for f in facts["findings"]:
            sl.append(f"• {f['id']} {f['kind']} · {f['department']}")
    sl.append(f"Total {_money(t['total_cost'])} · depts {_money(t['departments_actual'])} vs budget "
              f"{_money(t['total_budget'])} · verification: {check}")
    return Report(month, outcome.status, subject, markdown, "\n".join(h), "\n".join(sl))
