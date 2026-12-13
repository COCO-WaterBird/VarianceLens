"""Run the data checks in ``sql/variancelens/checks/``.

Each file returns exactly one row: check_name, severity ('error' | 'warn'),
passed, observed, expected, detail. A failed 'error' check blocks the report;
a check that cannot run counts as a failed 'error' check. REQ-002 adds the
FOCUS cost-semantics checks; REQ-005 ports the remaining data-quality checks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..config import SQL_DIR
from ..warehouse import DuckDBWarehouse

log = logging.getLogger(__name__)

CHECKS_DIR = "variancelens/checks"
SEVERITIES = ("error", "warn")


@dataclass(frozen=True)
class CheckResult:
    check_name: str
    severity: str
    passed: bool
    observed: str
    expected: str
    detail: str


def check_files() -> list[str]:
    return sorted(f"{CHECKS_DIR}/{p.name}" for p in (SQL_DIR / CHECKS_DIR).glob("*.sql"))


def _run_one(wh: DuckDBWarehouse, path: str) -> CheckResult:
    try:
        rows = wh.query(wh.render(path))
        if len(rows) != 1:
            raise ValueError(f"check returned {len(rows)} rows, expected 1")
        name, severity, passed, observed, expected, detail = rows[0]
        if severity not in SEVERITIES:
            raise ValueError(f"unknown severity {severity!r}")
        return CheckResult(str(name), str(severity), bool(passed), str(observed), str(expected), str(detail))
    except Exception as exc:  # a check that cannot run must not pass silently
        first_line = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
        return CheckResult(
            path, "error", False, f"check could not run: {first_line}", "check runs", "Rebuild staging and rerun."
        )


def run_checks(wh: DuckDBWarehouse) -> list[CheckResult]:
    results = []
    for path in check_files():
        result = _run_one(wh, path)
        if result.passed:
            level = logging.INFO
        else:
            level = logging.ERROR if result.severity == "error" else logging.WARNING
        log.log(
            level,
            "[%s] %s: %s",
            "PASS" if result.passed else result.severity.upper(),
            result.check_name,
            result.observed,
        )
        results.append(result)
    return results


def blocking_failures(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if not r.passed and r.severity == "error"]
