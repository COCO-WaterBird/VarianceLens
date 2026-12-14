"""Check the model's commentary against the facts before anyone sees it (REQ-012, NFR-003).

A commentary is rejected when any of these fails:
  1. Shape: headline, overview, items[], each item with finding_id, department, kind, explanation,
     observed_drivers[], hypotheses[], numbers{}.
  2. Coverage: every finding exactly once, no invented finding, department and kind as in the facts.
  3. Structured numbers: each ``numbers`` value equals that finding's own value (0.5% relative).
  4. Observed drivers (AC-REQ-012-3): each names a provider and service from that finding's ``drivers``.
  5. Hypotheses (AC-REQ-012-3): each has a statement and the status ``HYPOTHESIS_STATUS``.
  6. Unexplained findings (AC-NFR-003-3): a budget or month-over-month finding with no drivers says
     the cause needs confirmation from the budget owner.
  7. Free-text numbers (AC-REQ-012-2): every amount, percentage or other figure in the headline,
     overview, titles, explanations, hypotheses, actions and caveats matches a number in the facts
     (sign ignored; 0.5% relative, or 0.05 points for a percentage). The model may copy numbers; it may
     not compute or invent them.

``produce_verified_commentary`` is the policy: try, verify, retry once with the problems as feedback,
and if it still fails give up (the caller sends the data-only report and an alert). A cap refusal
makes no call and also gives up.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .commentary import HYPOTHESIS_STATUS, Prompt, generate
from .llm import BudgetExceeded, LLMCallError, LLMClient

log = logging.getLogger(__name__)

TOLERANCE = Decimal("0.005")  # relative
PCT_POINTS = Decimal("0.05")  # a percentage may be rounded to 0.1 points
EXPLAINED_KINDS = ("over_budget", "under_budget", "mom_swing", "daily_spike")
UNEXPLAINED_WORDS = ("confirm", "budget owner")

_MONTHS = (
    "January|February|March|April|May|June|July|August|September|October|November|December|"
    "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)
_NOT_FIGURES = [
    re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b"),  # 2026-11, 2026-11-17
    re.compile(rf"\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b"),  # Nov 17, 2026
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\b(?:\s+\d{{4}})?"),  # 17 November 2026
    re.compile(rf"\b(?:{_MONTHS})\s+\d{{4}}\b"),  # November 2026
    re.compile(r"\bF\d+\b"),  # finding ids
    re.compile(r"\b[A-Za-z]+\d+[A-Za-z0-9]*\b"),  # tokens like A100, L4, E2
]
_NUMBER = re.compile(
    r"(?P<sign0>[-−])?(?P<cur>\$)?\s?(?P<sign>[-−])?(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"\s?(?P<unit>%|percent\b|[kK]\b|[mM]\b|million\b|thousand\b)?"
)
_PLAIN_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class Figure:
    raw: str
    value: Decimal
    is_pct: bool


@dataclass
class Verification:
    passed: bool
    numbers_checked: int = 0
    numbers_matched: int = 0
    problems: list[str] = field(default_factory=list)

    def feedback(self) -> str:
        return "\n".join(f"- {p}" for p in self.problems[:20])

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "numbers_checked": self.numbers_checked,
            "numbers_matched": self.numbers_matched,
            "problems": self.problems,
        }


def extract_figures(text: str) -> list[Figure]:
    """The figures in a sentence; dates, ids, years and small counts are not figures."""
    clean = text
    for pattern in _NOT_FIGURES:
        clean = pattern.sub(" ", clean)
    out = []
    for m in _NUMBER.finditer(clean):
        start = m.start("int")
        if start > 0 and (clean[start - 1].isalpha() or clean[start - 1] == "."):
            continue
        value = Decimal(m.group("int").replace(",", "") + (m.group("dec") or ""))
        unit = (m.group("unit") or "").lower()
        is_pct = unit in ("%", "percent")
        if unit in ("k", "thousand"):
            value *= 1000
        elif unit in ("m", "million"):
            value *= 1_000_000
        shaped = is_pct or m.group("cur") or unit or "," in m.group("int") or m.group("dec")
        if not shaped and (value < 100 or 1900 <= value <= 2100):
            continue  # a small count ("3 services") or a year
        out.append(Figure(m.group(0).strip(), value, is_pct))
    return out


def fact_numbers(obj: Any) -> list[Decimal]:
    """Every number in the facts: JSON numbers and numeric strings such as ``"217.26"``."""
    out: list[Decimal] = []
    if isinstance(obj, bool) or obj is None:
        return out
    if isinstance(obj, int | float):
        out.append(Decimal(str(obj)))
    elif isinstance(obj, str) and _PLAIN_NUMBER.match(obj):
        out.append(Decimal(obj))
    elif isinstance(obj, dict):
        for value in obj.values():
            out.extend(fact_numbers(value))
    elif isinstance(obj, list):
        for value in obj:
            out.extend(fact_numbers(value))
    return out


def close(a: Decimal, b: Decimal, is_pct: bool = False) -> bool:
    a, b = abs(a), abs(b)
    if a == b:
        return True
    if is_pct and abs(a - b) <= PCT_POINTS:
        return True
    return abs(a - b) / max(a, b) <= TOLERANCE


def matches_any(value: Decimal, pool: Iterable[Decimal], is_pct: bool = False) -> bool:
    return any(close(value, p, is_pct) for p in pool)


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value).replace(",", "").lstrip("$"))
    except InvalidOperation:
        return None


def verify_commentary(commentary: Any, facts: dict[str, Any]) -> Verification:
    """Check one commentary against the facts the model was given (findings carry ``id``)."""
    res = Verification(passed=False)
    if not isinstance(commentary, dict):
        res.problems.append("output is not a JSON object")
        return res
    for key in ("headline", "overview", "items"):
        if key not in commentary:
            res.problems.append(f"missing top-level field '{key}'")
    items = commentary.get("items")
    if not isinstance(items, list):
        res.problems.append("'items' must be a list")
        return res

    findings = {f["id"]: f for f in facts.get("findings", [])}
    pool = fact_numbers(facts)
    texts: list[tuple[str, str]] = [
        ("headline", str(commentary.get("headline", ""))),
        ("overview", str(commentary.get("overview", ""))),
    ]
    seen: dict[str, int] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            res.problems.append(f"items[{i}] is not an object")
            continue
        fid = item.get("finding_id")
        seen[fid] = seen.get(fid, 0) + 1
        finding = findings.get(fid)
        if finding is None:
            res.problems.append(f"items[{i}] refers to unknown finding_id {fid!r}")
            continue
        _check_item(res, fid, item, finding)
        for key in ("title", "explanation", "recommended_action"):
            if item.get(key):
                texts.append((f"{fid}.{key}", str(item[key])))
        for j, hypothesis in enumerate(item.get("hypotheses") or []):
            if isinstance(hypothesis, dict) and hypothesis.get("statement"):
                texts.append((f"{fid}.hypotheses[{j}]", str(hypothesis["statement"])))
    for fid, finding in findings.items():
        if seen.get(fid, 0) == 0:
            res.problems.append(f"finding {fid} ({finding['kind']}, {finding['department']}) is not covered")
        elif seen[fid] > 1:
            res.problems.append(f"finding {fid} is covered {seen[fid]} times")

    for j, caveat in enumerate(commentary.get("data_caveats") or []):
        texts.append((f"data_caveats[{j}]", str(caveat)))
    for where, text in texts:
        for fig in extract_figures(text):
            res.numbers_checked += 1
            if matches_any(fig.value, pool, fig.is_pct):
                res.numbers_matched += 1
            else:
                res.problems.append(f"{where}: '{fig.raw}' does not match any number in FACTS")

    res.passed = not res.problems
    return res


def _check_item(res: Verification, fid: str, item: dict[str, Any], finding: dict[str, Any]) -> None:
    if item.get("department") != finding["department"]:
        res.problems.append(f"{fid}: department {item.get('department')!r} should be {finding['department']!r}")
    if item.get("kind") != finding["kind"]:
        res.problems.append(f"{fid}: kind {item.get('kind')!r} should be {finding['kind']!r}")
    for key in ("explanation", "numbers", "observed_drivers", "hypotheses"):
        if key not in item:
            res.problems.append(f"{fid}: missing '{key}'")

    numbers = item.get("numbers") or {}
    if not isinstance(numbers, dict):
        res.problems.append(f"{fid}: 'numbers' must be an object")
        numbers = {}
    for key, value in numbers.items():
        res.numbers_checked += 1
        got, expected = _as_decimal(value), _as_decimal(finding.get(key))
        if got is None:
            res.problems.append(f"{fid}: numbers.{key} = {value!r} is not a number")
        elif expected is None or key in ("id", "drivers"):
            res.problems.append(f"{fid}: numbers.{key} is not a number of this finding in FACTS")
        elif not close(got, expected, is_pct=key.endswith("_pct")):
            res.problems.append(f"{fid}: numbers.{key} = {value} but FACTS has {finding[key]}")
        else:
            res.numbers_matched += 1

    known = {(d["provider"], d["service"]) for d in finding.get("drivers") or []}
    observed = item.get("observed_drivers") or []
    if not isinstance(observed, list):
        res.problems.append(f"{fid}: 'observed_drivers' must be a list")
        observed = []
    for d in observed:
        pair = (d.get("provider"), d.get("service")) if isinstance(d, dict) else (None, None)
        if pair not in known:
            res.problems.append(
                f"{fid}: observed driver {pair[0]} {pair[1]} is not among this finding's drivers in FACTS; "
                "put unverified causes in 'hypotheses'"
            )

    hypotheses = item.get("hypotheses") or []
    if not isinstance(hypotheses, list):
        res.problems.append(f"{fid}: 'hypotheses' must be a list")
        hypotheses = []
    for j, h in enumerate(hypotheses):
        if not isinstance(h, dict) or not str(h.get("statement") or "").strip():
            res.problems.append(f"{fid}: hypotheses[{j}] needs a 'statement'")
        elif h.get("status") != HYPOTHESIS_STATUS:
            res.problems.append(f"{fid}: hypotheses[{j}] status must be exactly {HYPOTHESIS_STATUS!r}")

    if finding["kind"] in EXPLAINED_KINDS and not known:
        text = str(item.get("explanation") or "").lower()
        if not all(word in text for word in UNEXPLAINED_WORDS):
            res.problems.append(
                f"{fid}: FACTS has no driver for this finding, so the explanation must say the cause needs "
                "confirmation from the budget owner"
            )


@dataclass
class Outcome:
    status: str  # verified | fallback
    commentary: dict[str, Any] | None
    attempts: int
    reason: str | None = None
    history: list[Verification] = field(default_factory=list)

    @property
    def verification(self) -> Verification | None:
        return self.history[-1] if self.history else None


def produce_verified_commentary(
    client: LLMClient, prompt: Prompt, facts: dict[str, Any], max_attempts: int = 2
) -> Outcome:
    """Try, verify, retry once with feedback; ``fallback`` when nothing verified or a cap was reached."""
    feedback: str | None = None
    history: list[Verification] = []
    for attempt in range(1, max_attempts + 1):
        try:
            commentary, parse_error = generate(client, prompt, facts, attempt, feedback)
        except BudgetExceeded as exc:
            log.error("LLM cap reached, no call made: %s", exc)
            return Outcome("fallback", None, attempt - 1, f"LLM cap reached, no call made: {exc}", history)
        except LLMCallError as exc:
            log.error("%s", exc)
            history.append(Verification(False, problems=[str(exc)]))
            feedback = None
            continue
        check = Verification(False, problems=[parse_error]) if parse_error else verify_commentary(commentary, facts)
        history.append(check)
        log.info(
            "attempt %d verification: %s (%d/%d numbers matched)",
            attempt,
            "PASS" if check.passed else "FAIL",
            check.numbers_matched,
            check.numbers_checked,
        )
        if check.passed:
            return Outcome("verified", commentary, attempt, None, history)
        for problem in check.problems[:10]:
            log.warning("  %s", problem)
        feedback = check.feedback()
    return Outcome(
        "fallback",
        None,
        len(history),
        f"AI commentary failed verification after {len(history)} attempt(s); the report has data only",
        history,
    )
