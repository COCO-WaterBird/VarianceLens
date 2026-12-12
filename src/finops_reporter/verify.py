"""Check the LLM's commentary against the SQL facts before anyone sees it.

Rules (a failure in any one rejects the commentary):
  1. Shape: headline, overview, items[] with finding_id/department/kind/
     explanation/numbers.
  2. Coverage: every finding appears exactly once; no invented findings;
     department and kind match the finding.
  3. Structured numbers: each ``items[].numbers`` value must equal that
     finding's value in the facts (relative tolerance 0.5%).
  4. Free-text numbers: every money amount, percentage or other figure in the
     headline, overview, titles, explanations, actions and caveats must match
     some number in the facts (sign-insensitive, same tolerance). The LLM may
     copy numbers; it may not compute or invent them.

``produce_verified_summary`` implements the policy: try, verify, retry once
with the problems as feedback, and if it still fails fall back to the plain
data table and raise an alert.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from .llm_usage import BudgetExceeded, LLMCallError, LLMClient
from .summarize import Prompt, generate_summary

log = logging.getLogger(__name__)

DEFAULT_TOLERANCE = 0.005
PCT_ABS_TOLERANCE = 0.05   # a percentage may be rounded to 0.1 points

MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December|"
          "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec")
_DATE_PATTERNS = [
    re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b"),                                   # 2026-11, 2026-11-17
    re.compile(rf"\b(?:{MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b"),  # Nov 17, 2026
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTHS})\b(?:\s+\d{{4}})?"),     # 17 November 2026
    re.compile(rf"\b(?:{MONTHS})\s+\d{{4}}\b"),                                   # November 2026
    re.compile(r"\bF\d+\b"),                                                      # finding ids
    re.compile(r"\b[A-Za-z]+\d+[A-Za-z0-9]*\b"),                                  # tokens like A100, L4, E2
]
_NUMBER = re.compile(
    r"(?P<sign0>[-−])?(?P<cur>\$)?\s?(?P<sign>[-−])?(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"\s?(?P<unit>%|percent\b|[kK]\b|[mM]\b|million\b|thousand\b)?")


@dataclass
class ExtractedNumber:
    raw: str
    value: float
    is_pct: bool
    is_money: bool


@dataclass
class VerificationResult:
    passed: bool
    numbers_checked: int = 0
    numbers_matched: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def match_rate(self) -> float:
        return 1.0 if self.numbers_checked == 0 else self.numbers_matched / self.numbers_checked

    def feedback(self) -> str:
        return "\n".join(f"- {p}" for p in self.problems[:20])


def extract_numbers(text: str) -> list[ExtractedNumber]:
    """Find the figures in a sentence, ignoring dates, years, ids and small counts."""
    clean = text
    for pat in _DATE_PATTERNS:
        clean = pat.sub(" ", clean)
    out = []
    for m in _NUMBER.finditer(clean):
        start = m.start("int")
        if start > 0 and (clean[start - 1].isalpha() or clean[start - 1] == "."):
            continue
        int_part = m.group("int").replace(",", "")
        value = float(int_part + (m.group("dec") or ""))
        unit = (m.group("unit") or "").lower()
        is_pct = unit in ("%", "percent")
        is_money = bool(m.group("cur"))
        if unit in ("k", "thousand"):
            value *= 1_000
        elif unit in ("m", "million"):
            value *= 1_000_000
        has_shape = is_pct or is_money or unit or "," in m.group("int") or m.group("dec")
        if not has_shape:
            if value < 100:
                continue          # small counts: "3 services", "2 items"
            if 1900 <= value <= 2100:
                continue          # a year
        if m.group("sign") or (m.group("sign0") and (m.group("cur") or start == m.start("sign0") + 1)):
            value = -value
        out.append(ExtractedNumber(m.group(0).strip(), value, is_pct, is_money))
    return out


def numeric_values(obj: Any) -> list[float]:
    """Every number anywhere inside the facts (recursively)."""
    out: list[float] = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        if not math.isnan(float(obj)):
            out.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(numeric_values(v))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out.extend(numeric_values(v))
    return out


def close(a: float, b: float, tol: float, is_pct: bool = False) -> bool:
    if a == b:
        return True
    if is_pct and abs(a - b) <= PCT_ABS_TOLERANCE + 1e-9:
        return True
    denom = max(abs(a), abs(b))
    return denom > 0 and abs(a - b) / denom <= tol


def matches_any(value: float, pool: Iterable[float], tol: float, is_pct: bool = False) -> bool:
    return any(close(abs(value), abs(p), tol, is_pct) for p in pool)


def verify_summary(summary: Any, facts: dict[str, Any], tolerance: float = DEFAULT_TOLERANCE) -> VerificationResult:
    res = VerificationResult(passed=False)
    if not isinstance(summary, dict):
        res.problems.append("output is not a JSON object")
        return res
    for key in ("headline", "overview", "items"):
        if key not in summary:
            res.problems.append(f"missing top-level field '{key}'")
    items = summary.get("items")
    if not isinstance(items, list):
        res.problems.append("'items' must be a list")
        return res

    findings = {f["id"]: f for f in facts.get("findings", [])}
    pool = numeric_values(facts)

    # 2. coverage
    seen: dict[str, int] = {}
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            res.problems.append(f"items[{i}] is not an object")
            continue
        fid = item.get("finding_id")
        seen[fid] = seen.get(fid, 0) + 1
        f = findings.get(fid)
        if f is None:
            res.problems.append(f"items[{i}] refers to unknown finding_id {fid!r}")
            continue
        if item.get("department") != f["department"]:
            res.problems.append(f"{fid}: department {item.get('department')!r} should be {f['department']!r}")
        if item.get("kind") != f["kind"]:
            res.problems.append(f"{fid}: kind {item.get('kind')!r} should be {f['kind']!r}")
        for k in ("explanation", "numbers"):
            if k not in item:
                res.problems.append(f"{fid}: missing '{k}'")

        # 3. structured numbers must equal this finding's own values
        nums = item.get("numbers") or {}
        if not isinstance(nums, dict):
            res.problems.append(f"{fid}: 'numbers' must be an object")
            nums = {}
        for k, v in nums.items():
            res.numbers_checked += 1
            expected = f.get(k)
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                res.problems.append(f"{fid}: numbers.{k} = {v!r} is not a number")
            elif expected is None or isinstance(expected, (dict, list)):
                res.problems.append(f"{fid}: numbers.{k} is not a field of this finding in FACTS")
            elif not close(float(v), float(expected), tolerance, is_pct=k.endswith("_pct")):
                res.problems.append(f"{fid}: numbers.{k} = {v} but FACTS has {expected}")
            else:
                res.numbers_matched += 1
    for fid in findings:
        if seen.get(fid, 0) == 0:
            res.problems.append(f"finding {fid} ({findings[fid]['kind']}, {findings[fid]['department']}) is not covered")
        elif seen[fid] > 1:
            res.problems.append(f"finding {fid} is covered {seen[fid]} times")

    # 4. every number in free text must exist in FACTS
    texts: list[tuple[str, str]] = [("headline", str(summary.get("headline", ""))),
                                    ("overview", str(summary.get("overview", "")))]
    for item in items:
        if isinstance(item, dict):
            for k in ("title", "explanation", "recommended_action"):
                if item.get(k):
                    texts.append((f"{item.get('finding_id')}.{k}", str(item[k])))
    for j, c in enumerate(summary.get("data_caveats") or []):
        texts.append((f"data_caveats[{j}]", str(c)))
    for where, text in texts:
        for n in extract_numbers(text):
            res.numbers_checked += 1
            if matches_any(n.value, pool, tolerance, n.is_pct):
                res.numbers_matched += 1
            else:
                res.problems.append(f"{where}: '{n.raw}' does not match any number in FACTS")

    res.passed = not res.problems
    return res


# --------------------------------------------------------------------------- #
# Retry and fallback policy
# --------------------------------------------------------------------------- #
@dataclass
class SummaryOutcome:
    status: str                     # verified | fallback | skipped
    summary: dict[str, Any] | None
    verification: VerificationResult | None
    attempts: int
    reason: str | None = None
    history: list[VerificationResult] = field(default_factory=list)


def produce_verified_summary(client: LLMClient, prompt: Prompt, facts: dict[str, Any],
                             tolerance: float = DEFAULT_TOLERANCE, max_attempts: int = 2) -> SummaryOutcome:
    feedback = None
    history: list[VerificationResult] = []
    for attempt in range(1, max_attempts + 1):
        try:
            summary, _raw, parse_error = generate_summary(client, prompt, facts, attempt, feedback)
        except BudgetExceeded as exc:
            log.error("LLM budget cap reached: %s", exc)
            return SummaryOutcome("skipped", None, history[-1] if history else None, attempt - 1,
                                  f"LLM budget cap reached: {exc}", history)
        except LLMCallError as exc:
            log.error("LLM call failed: %s", exc)
            vr = VerificationResult(False, problems=[str(exc)])
            history.append(vr)
            feedback = None
            continue
        if parse_error:
            vr = VerificationResult(False, problems=[parse_error])
        else:
            vr = verify_summary(summary, facts, tolerance)
        history.append(vr)
        log.info("attempt %d verification: %s (%d/%d numbers matched)", attempt,
                 "PASS" if vr.passed else "FAIL", vr.numbers_matched, vr.numbers_checked)
        if vr.passed:
            return SummaryOutcome("verified", summary, vr, attempt, None, history)
        for p in vr.problems[:10]:
            log.warning("  %s", p)
        feedback = vr.feedback()
    last = history[-1] if history else None
    return SummaryOutcome("fallback", None, last, len(history),
                          "AI commentary failed verification after "
                          f"{len(history)} attempt(s); sending the data table only.", history)
