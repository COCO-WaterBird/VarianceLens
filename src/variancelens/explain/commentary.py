"""Ask the model for the variance commentary as JSON (REQ-012).

The model sees only the facts from ``variance.find_variances``: aggregates and
names. ``facts_for_llm`` numbers the findings (``F1``...), adds the data
source, and refuses facts that carry an identifier field (account, resource
or line ids, tags): AC-REQ-012-1 is enforced in code, before any call.

The prompt lives in ``prompts/variancelens_commentary.md`` with a ``version``
in its front matter; the version is logged with every call.

Offline writers (no network, no cost), selected by model name:
  offline         correct commentary built from the facts (CI, demos, evals)
  offline-flaky   a wrong number and an invented driver on attempt 1, correct on attempt 2 (retry drill)
  offline-faulty  wrong on every attempt (fallback drill)
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined

from ..config import COMMENTARY_PROMPT_FILE
from .llm import LLMClient

HYPOTHESIS_STATUS = "unverified: needs confirmation by the budget owner"
UNEXPLAINED = "the cause needs confirmation from the budget owner"
# Field names that would carry identifiers or raw billing data; none may reach the model.
FORBIDDEN_KEYS = frozenset(
    {
        "sub_account_id",
        "billing_account_id",
        "resource_id",
        "resource_name",
        "line_id",
        "tags",
        "x_tags",
        "labels",
        "commitment_discount_id",
        "invoice_id",
    }
)
METRIC_MEANING = {
    "EffectiveCost": "effective cost (amortized, after discounts and credits)",
    "BilledCost": "billed cost (what the provider invoiced)",
}

_FRONT_MATTER = re.compile(r"^---\n(.*?)\n---\n", re.S)
_SECTION = re.compile(r"^## (system|user)\s*$", re.M)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user_template: str


def load_prompt(path: Path = COMMENTARY_PROMPT_FILE) -> Prompt:
    text = path.read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(text)
    if not match:
        raise ValueError(f"{path}: missing YAML front matter")
    meta = yaml.safe_load(match.group(1)) or {}
    if not meta.get("name") or not meta.get("version"):
        raise ValueError(f"{path}: front matter needs name and version")
    parts = _SECTION.split(text[match.end() :])
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if set(sections) != {"system", "user"}:
        raise ValueError(f"{path}: needs '## system' and '## user' sections")
    return Prompt(str(meta["name"]), str(meta["version"]), sections["system"], sections["user"])


def identifier_paths(obj: Any, path: str = "facts") -> list[str]:
    """Paths of every forbidden (identifier) key anywhere in ``obj``."""
    found: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in FORBIDDEN_KEYS:
                found.append(f"{path}.{key}")
            found.extend(identifier_paths(value, f"{path}.{key}"))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            found.extend(identifier_paths(value, f"{path}[{i}]"))
    return found


def facts_for_llm(facts: dict[str, Any], synthetic: bool = True) -> dict[str, Any]:
    """The facts as the model sees them: findings numbered F1.., data source named, no identifiers."""
    bad = identifier_paths(facts)
    if bad:
        raise ValueError(f"facts carry identifier fields and must not be sent to a model: {', '.join(bad)}")
    out = copy.deepcopy(facts)
    out["data_source"] = {"name": "data/sample" if synthetic else "billing export", "synthetic": synthetic}
    out["findings"] = [{"id": f"F{i}", **f} for i, f in enumerate(out.get("findings", []), start=1)]
    return out


def build_messages(prompt: Prompt, facts: dict[str, Any], feedback: str | None = None) -> list[dict[str, str]]:
    env = Environment(undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False)
    user = env.from_string(prompt.user_template).render(facts_json=json.dumps(facts, indent=2), feedback=feedback)
    return [{"role": "system", "content": prompt.system}, {"role": "user", "content": user.strip()}]


def parse_json(text: str) -> dict[str, Any]:
    """The model's JSON object, tolerating code fences and leading prose."""
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = stripped.find("{"), stripped.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in model output")
    obj = json.loads(stripped[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("model output is not a JSON object")
    return obj


def generate(
    client: LLMClient, prompt: Prompt, facts: dict[str, Any], attempt: int = 1, feedback: str | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """One attempt: ``(parsed commentary or None, parse error or None)``."""
    raw = client.complete(build_messages(prompt, facts, feedback), attempt=attempt)
    try:
        return parse_json(raw), None
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        return None, f"output is not valid JSON: {exc}"


# --------------------------------------------------------------------------- #
# Deterministic offline writer
# --------------------------------------------------------------------------- #
def usd(value: str | None) -> str:
    """``"-1234.5"`` -> ``"$1,234.50"`` (sign dropped: the words say over or under)."""
    return f"${abs(Decimal(value)):,.2f}"


def percent(value: str | None) -> str:
    return f"{abs(Decimal(value)):.1f}%"


def _numbers(finding: dict[str, Any]) -> dict[str, str]:
    return {
        k: v
        for k, v in finding.items()
        if k not in ("id", "kind", "department", "severity", "drivers", "date") and isinstance(v, str)
    }


def _drivers_sentence(finding: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    drivers = finding.get("drivers") or []
    if not drivers:
        return f"The service-level data shows no single driver; {UNEXPLAINED}.", []
    first = drivers[0]
    verb = "rose" if Decimal(first["change_amount"]) > 0 else "fell"
    sentence = (
        f"The largest observed driver was {first['provider']} {first['service']}, which {verb} "
        f"{usd(first['change_amount'])} from {usd(first['prior_cost'])} to {usd(first['cost'])}."
    )
    return sentence, [{"provider": d["provider"], "service": d["service"]} for d in drivers]


def _item(finding: dict[str, Any], metric: str) -> dict[str, Any]:
    dept, kind = finding["department"], finding["kind"]
    hypotheses: list[dict[str, str]] = []
    observed: list[dict[str, str]] = []
    if kind == "unallocated":
        title = "Unallocated spend above threshold"
        explanation = (
            f"{usd(finding['unallocated_cost'])} ({percent(finding['unallocated_pct'])}) of this month's "
            f"{metric} matched no allocation rule, above the {percent(finding['threshold_pct'])} threshold."
        )
        action = "Find the owners of the unallocated lines and add tags or allocation rules for them."
    elif kind == "daily_spike":
        title = f"{dept} daily spend spike on {finding['date']}"
        explanation = (
            f"On {finding['date']} {dept} spent {usd(finding['day_cost'])} in {metric}, "
            f"{usd(finding['excess_cost'])} above its average of {usd(finding['baseline_mean'])} a day over the "
            f"previous {finding['baseline_days']} days. The data shows no driver for the day; {UNEXPLAINED}."
        )
        action = f"Ask the {dept} budget owner what ran on {finding['date']} and whether it will recur."
        hypotheses.append(
            {
                "statement": f"A one-off job or a misconfigured resource may have run in {dept}.",
                "status": HYPOTHESIS_STATUS,
            }
        )
    else:
        drivers_text, observed = _drivers_sentence(finding)
        if kind in ("over_budget", "under_budget"):
            side = "over" if kind == "over_budget" else "under"
            title = f"{dept} {percent(finding['variance_pct'])} {side} budget"
            explanation = (
                f"{dept} spent {usd(finding['actual_cost'])} against a budget of {usd(finding['budget'])}, "
                f"{usd(finding['variance_amount'])} ({percent(finding['variance_pct'])}) {side}. {drivers_text}"
            )
            action = (
                f"Confirm with the {dept} budget owner whether the change is planned; if it will continue, "
                "revise the budget, otherwise agree how to bring spend back to plan."
            )
        else:  # mom_swing
            direction = "up" if Decimal(finding["mom_change_amount"]) > 0 else "down"
            title = f"{dept} spend moved {percent(finding['mom_change_pct'])} month over month"
            explanation = (
                f"{dept} spent {usd(finding['actual_cost'])}, {direction} {usd(finding['mom_change_amount'])} "
                f"({percent(finding['mom_change_pct'])}) from {usd(finding['prior_month_cost'])} last month. "
                f"{drivers_text}"
            )
            action = f"Check with the {dept} budget owner that the change is expected."
        if kind != "under_budget":
            hypotheses.append(
                {
                    "statement": f"The change may reflect new or growing workloads in {dept}.",
                    "status": HYPOTHESIS_STATUS,
                }
            )
    return {
        "finding_id": finding["id"],
        "department": dept,
        "kind": kind,
        "title": title,
        "explanation": explanation,
        "observed_drivers": observed,
        "hypotheses": hypotheses,
        "recommended_action": action,
        "numbers": _numbers(finding),
    }


AVAILABILITY_NAMES = {
    "budget_variance": "Budget comparison",
    "month_over_month": "Month-over-month comparison",
    "variance_drivers": "Service-level drivers",
    "full_month": "Full-month coverage",
    "daily_anomalies": "Daily spike detection",
}


def unavailable(facts: dict[str, Any]) -> list[tuple[str, str]]:
    """``[(readable name, reason)]`` for every analysis the data cannot support."""
    return [
        (AVAILABILITY_NAMES.get(k, k), v.get("reason") or "")
        for k, v in (facts.get("availability") or {}).items()
        if not v.get("available", True)
    ]


def offline_commentary(facts: dict[str, Any]) -> dict[str, Any]:
    """Correct commentary built from the facts alone: every number copied, every cause a SQL driver."""
    metric = METRIC_MEANING.get(facts["cost_metric"], facts["cost_metric"])
    totals, findings = facts["totals"], facts["findings"]
    headline = f"{facts['report_month']} cloud spend was {usd(totals['total_cost'])} in {metric}"
    if totals.get("variance_amount") is not None:
        side = "over" if Decimal(totals["variance_amount"]) >= 0 else "under"
        headline += (
            f"; budgeted departments ran {usd(totals['variance_amount'])} ({percent(totals['variance_pct'])}) "
            f"{side} budget."
        )
        overview = (
            f"Departments with a budget spent {usd(totals['budgeted_departments_cost'])} against "
            f"{usd(totals['budget'])}. "
        )
    else:
        headline += "; no budget comparison is available."
        overview = f"There is no budget for {facts['report_month']} in this data. "
    alerts = [f for f in findings if f["severity"] == "alert"]
    overview += (
        f"{len(alerts)} item(s) need attention; each is listed with its observed drivers and a next step."
        if alerts
        else "No item crossed the alert thresholds."
    )
    caveats = [f"All amounts are {metric} in {facts['currency']}; shared costs are spread by direct cost."]
    if (facts.get("data_source") or {}).get("synthetic"):
        caveats.append("All amounts are synthetic sample data, not real billing data.")
    for correction in facts.get("corrections") or []:
        caveats.append(
            f"{correction['department']} has {usd(correction['amount'])} of corrections for earlier periods, "
            "shown apart from this month's variance."
        )
    missing = unavailable(facts)
    if missing:
        caveats.append("Not available for this data: " + "; ".join(f"{n} ({r})" for n, r in missing) + ".")
    return {
        "headline": headline,
        "overview": overview,
        "items": [_item(f, metric) for f in findings],
        "data_caveats": caveats,
    }


def _corrupt(commentary: dict[str, Any]) -> dict[str, Any]:
    """A hallucinating model: change one copied number, invent an amount and a driver."""
    out = copy.deepcopy(commentary)
    for item in out["items"]:
        if not item["numbers"]:
            continue
        key = next(iter(item["numbers"]))
        item["numbers"][key] = str((Decimal(item["numbers"][key]) * Decimal("1.08")).quantize(Decimal("0.01")))
        item["explanation"] += " Roughly $4,750.00 of this is expected to recur next month."
        item["observed_drivers"].append({"provider": "Google Cloud", "service": "Quantum Annealer"})
        break
    return out


def make_offline_writer(facts: dict[str, Any], model: str):
    def writer(messages: list[dict[str, str]], attempt: int) -> str:
        commentary = offline_commentary(facts)
        if model == "offline-faulty" or (model == "offline-flaky" and attempt == 1):
            commentary = _corrupt(commentary)
        return json.dumps(commentary, indent=2)

    return writer
