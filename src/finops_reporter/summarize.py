"""Ask the LLM to write the variance commentary as JSON.

The LLM receives only ``VarianceResult.facts()``: department-level aggregates,
service names and sub-account *names*. No raw billing lines, resource IDs,
account IDs or tags are ever sent (data minimization).

Prompts live in prompts/*.md with a version in their front matter; the
version is logged with every call.

The pseudo-models below are deterministic local writers (no network, no cost):
  offline         correct commentary built from the facts (CI, demos)
  offline-flaky   wrong numbers on attempt 1, correct on attempt 2 (retry drill)
  offline-faulty  wrong numbers on every attempt (fallback drill)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined

from .config import PROMPTS_DIR
from .llm_usage import LLMClient

# --------------------------------------------------------------------------- #
# Prompt template
# --------------------------------------------------------------------------- #
_FRONT_MATTER = re.compile(r"^---\n(.*?)\n---\n", re.S)
_SECTION = re.compile(r"^## (system|user)\s*$", re.M)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user_template: str

    @property
    def tag(self) -> str:
        return f"{self.name}@{self.version}"


def load_prompt(path: Path | None = None) -> Prompt:
    path = path or PROMPTS_DIR / "variance_summary.md"
    text = path.read_text(encoding="utf-8")
    m = _FRONT_MATTER.match(text)
    if not m:
        raise ValueError(f"{path}: missing YAML front matter")
    meta = yaml.safe_load(m.group(1))
    body = text[m.end():]
    parts = _SECTION.split(body)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if set(sections) != {"system", "user"}:
        raise ValueError(f"{path}: needs '## system' and '## user' sections")
    return Prompt(meta["name"], str(meta["version"]), sections["system"], sections["user"])


def build_messages(prompt: Prompt, facts: dict[str, Any], feedback: str | None = None) -> list[dict[str, str]]:
    env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)
    user = env.from_string(prompt.user_template).render(
        facts_json=json.dumps(facts, indent=2, default=str), feedback=feedback)
    return [{"role": "system", "content": prompt.system}, {"role": "user", "content": user.strip()}]


def parse_json(text: str) -> dict[str, Any]:
    """Parse the model's JSON, tolerating code fences and leading prose."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in model output")
    obj = json.loads(t[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("model output is not a JSON object")
    return obj


# --------------------------------------------------------------------------- #
# Deterministic offline writer
# --------------------------------------------------------------------------- #
def money(v: float) -> str:
    return f"${abs(v):,.2f}"


def pct(v: float) -> str:
    return f"{abs(v):.1f}%"


def _driver_sentence(drivers: list[dict[str, Any]], direction: str) -> str:
    moved = [d for d in drivers if d.get("change_amount") is not None
             and ((d["change_amount"] > 0) if direction == "up" else (d["change_amount"] < 0))]
    if not moved:
        return "The service-level data does not show a single clear driver; the cause needs confirmation from the budget owner."
    d0 = moved[0]
    verb = "rose" if direction == "up" else "fell"
    s = (f"The largest driver was {d0['provider']} {d0['service']} ({d0['category']}), which {verb} "
         f"{money(d0['change_amount'])} versus last month")
    s += f" ({pct(d0['change_pct'])})." if d0.get("change_pct") is not None else "."
    # Mention a second driver only if it is material (>= 20% of the largest move).
    if len(moved) > 1 and abs(moved[1]["change_amount"]) >= 0.2 * abs(d0["change_amount"]):
        d1 = moved[1]
        s += f" {d1['provider']} {d1['service']} also {verb} {money(d1['change_amount'])}."
    return s


def _item(f: dict[str, Any]) -> dict[str, Any]:
    dept, kind = f["department"], f["kind"]
    num_keys = [k for k, v in f.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    numbers = {k: f[k] for k in num_keys if f[k] is not None}
    if kind == "over_budget":
        title = f"{dept} {pct(f['variance_pct'])} over budget"
        expl = (f"{dept} spent {money(f['actual_cost'])} against a budget of {money(f['budget'])}, "
                f"{money(f['variance_amount'])} ({pct(f['variance_pct'])}) over. "
                + _driver_sentence(f["drivers"], "up"))
        action = (f"Confirm with the {dept} budget owner whether this increase is planned and will continue; "
                  "if so, request a budget revision, otherwise agree a plan to bring spend back to budget.")
    elif kind == "under_budget":
        title = f"{dept} {pct(f['variance_pct'])} under budget"
        expl = (f"{dept} spent {money(f['actual_cost'])} against a budget of {money(f['budget'])}, "
                f"{money(f['variance_amount'])} ({pct(f['variance_pct'])}) under (favorable). "
                + _driver_sentence(f["drivers"], "down"))
        action = (f"Ask the {dept} budget owner whether the saving is permanent; if so, release the "
                  "unused budget in the next forecast.")
    elif kind == "mom_swing":
        direction = "up" if f["mom_change_amount"] > 0 else "down"
        title = f"{dept} spend moved {pct(f['mom_change_pct'])} month over month"
        expl = (f"{dept} spent {money(f['actual_cost'])}, {direction} {money(f['mom_change_amount'])} "
                f"({pct(f['mom_change_pct'])}) from {money(f['prior_month_cost'])} last month, while still "
                "within budget thresholds. " + _driver_sentence(f["drivers"], direction))
        action = f"Check with the {dept} budget owner that the change is expected."
    elif kind == "unallocated":
        title = "Unallocated spend above threshold"
        expl = (f"{money(f['unallocated_cost'])} ({pct(f['unallocated_pct'])}) of this month's cost could not be "
                f"assigned to a department, above the {pct(f['threshold_pct'])} threshold.")
        if f["drivers"]:
            d0 = f["drivers"][0]
            expl += (f" The largest source is the {d0['provider']} sub-account {d0['sub_account_name']} "
                     f"({money(d0['cost'])}), which has no department tag.")
        action = ("Identify the owner of the largest untagged sub-account, add the business_unit tag, "
                  "or add an allocation rule for it.")
    elif kind == "daily_spike":
        date = f.get("context", {}).get("date", "one day")
        title = f"{dept} one-day cost spike on {date}"
        expl = (f"On {date}, {dept} spent {money(f['day_cost'])} in a single day, against a trailing "
                f"average of {money(f['trailing_mean'])} ({money(f['excess_cost'])} above normal).")
        if f["drivers"]:
            d0 = f["drivers"][0]
            expl += f" Most of it was {d0['provider']} {d0['service']} ({money(d0['cost_that_day'])} that day)."
        action = (f"Ask {dept} to identify the job behind the spike and add a budget alert or quota "
                  "so it cannot repeat unnoticed.")
    else:
        title, expl, action = f"{dept}: {kind}", "See the data table.", "Review with the budget owner."
    return {"finding_id": f["id"], "department": dept, "kind": kind, "title": title,
            "explanation": expl, "recommended_action": action, "numbers": numbers}


AVAILABILITY_NAMES = {
    "budget_variance": "Budget comparison",
    "month_over_month": "Month-over-month comparison",
    "variance_drivers": "Service-level drivers",
    "daily_anomalies": "Daily spike detection",
    "unallocated_share": "Unallocated share of total",
    "full_month": "Full-month coverage",
}


def unavailable(facts: dict[str, Any]) -> list[tuple[str, str]]:
    """[(readable name, reason)] for every analysis the data cannot support."""
    return [(AVAILABILITY_NAMES.get(k, k), v.get("reason") or "")
            for k, v in (facts.get("availability") or {}).items() if not v.get("available", True)]


def offline_summary(facts: dict[str, Any]) -> dict[str, Any]:
    t = facts["totals"]
    findings = facts["findings"]
    month = facts["report_month"]
    has_budget = t.get("total_variance_amount") is not None
    headline = f"{month} cloud spend was {money(t['total_cost'])} in effective cost"
    if t.get("total_billed_cost") is not None:
        headline += f" ({money(t['total_billed_cost'])} billed)"
    if has_budget:
        over = t["total_variance_amount"] >= 0
        lead = next((f for f in findings if f["kind"] == "over_budget"), None)
        headline += (f"; departments ran {money(t['total_variance_amount'])} ({pct(t['total_variance_pct'])}) "
                     f"{'over' if over else 'under'} budget")
        headline += f", led by {lead['department']}." if lead else "."
        overview = (f"Department spend was {money(t['departments_actual'])} against a combined budget of "
                    f"{money(t['total_budget'])}. ")
    else:
        headline += "; no budget comparison is available."
        overview = f"There is no budget for {month} in this data, so no budget variance is reported. "
    alerts = [f for f in findings if f["severity"] == "alert"]
    overview += (f"{len(alerts)} item(s) need attention this month; each is listed below with its driver "
                 "and a recommended next step." if alerts else "No item crossed the alert thresholds.")
    caveats = ["Department amounts are amortized effective cost; shared platform costs are spread "
               "in proportion to each department's direct cost. Billed cost is what the provider "
               "invoiced and is reported separately."]
    if (facts.get("data_source") or {}).get("synthetic"):
        caveats.append("All amounts are synthetic demo data, not real billing data.")
    missing = unavailable(facts)
    if missing:
        caveats.append("Not available for this data: " + "; ".join(f"{n} ({r})" for n, r in missing) + ".")
    return {"headline": headline, "overview": overview,
            "items": [_item(f) for f in findings],
            "data_caveats": caveats}


def _corrupt(summary: dict[str, Any]) -> dict[str, Any]:
    """Simulate a hallucinating model: change one number and invent another."""
    s = json.loads(json.dumps(summary))
    for item in s["items"]:
        nums = item["numbers"]
        key = "variance_amount" if "variance_amount" in nums else next(iter(nums), None)
        if key is None:
            continue
        old = nums[key]
        new = round(old * 1.08, 2)
        nums[key] = new
        item["explanation"] = item["explanation"].replace(money(old), money(new))
        item["explanation"] += " Roughly $4,750.00 of this is expected to recur next month."
        break
    return s


def make_offline_writer(facts: dict[str, Any], model: str):
    def writer(messages: list[dict[str, str]], attempt: int) -> str:
        summary = offline_summary(facts)
        if model == "offline-faulty" or (model == "offline-flaky" and attempt == 1):
            summary = _corrupt(summary)
        return json.dumps(summary, indent=2)
    return writer


# --------------------------------------------------------------------------- #
# One attempt
# --------------------------------------------------------------------------- #
def generate_summary(client: LLMClient, prompt: Prompt, facts: dict[str, Any], attempt: int = 1,
                     feedback: str | None = None) -> tuple[dict[str, Any] | None, str, str | None]:
    """Returns (parsed summary or None, raw text, parse error)."""
    messages = build_messages(prompt, facts, feedback)
    raw = client.complete(messages, attempt=attempt)
    try:
        return parse_json(raw), raw, None
    except (ValueError, json.JSONDecodeError) as exc:
        return None, raw, f"output is not valid JSON: {exc}"
