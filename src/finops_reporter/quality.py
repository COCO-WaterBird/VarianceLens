"""Run the data-quality assertions in sql/checks/.

Each check file returns exactly one row:
    check_name, severity ('error' | 'warn'), passed, observed, expected, detail
A failed 'error' check stops the report from being sent.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass

from .config import SQL_DIR
from .warehouse import Warehouse

log = logging.getLogger(__name__)


@dataclass
class CheckResult:
    check_name: str
    severity: str
    passed: bool
    observed: str
    expected: str
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


def check_files() -> list[str]:
    return sorted(f"checks/{p.name}" for p in (SQL_DIR / "checks").glob("*.sql"))


def run_checks(wh: Warehouse, month: str) -> list[CheckResult]:
    results = []
    for path in check_files():
        try:
            df = wh.query_file(path, month=month)
            if len(df) != 1:
                raise ValueError(f"check returned {len(df)} rows, expected 1")
            row = df.iloc[0]
            res = CheckResult(str(row.check_name), str(row.severity), bool(row.passed),
                              str(row.observed), str(row.expected), str(row.detail))
        except Exception as exc:  # a check that cannot run is a failed check
            res = CheckResult(path, "error", False, f"check could not run: {exc}".splitlines()[0][:300],
                              "check runs", "Usually a missing table: rerun load and build.")
        level = logging.INFO if res.passed else (logging.ERROR if res.severity == "error" else logging.WARNING)
        log.log(level, "[%s] %s: %s", "PASS" if res.passed else res.severity.upper(), res.check_name, res.observed)
        results.append(res)
    return results


def blocking_failures(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if not r.passed and r.severity == "error"]
