"""Workflow monitoring (REQ-015): a record of every command run, and the status of a month's workflow.

Every command except ``status`` appends one line to the step log
(``runs/variancelens/steps.jsonl``, or ``VARIANCELENS_STEP_LOG``): the step,
the month, start and end time, duration, outcome (``ok``, ``blocked`` for
exit 2, ``error`` for exit 1), exit code and the first error it logged. The
log is append-only, like the other logs in ``runs/``: a rerun adds a line,
it never rewrites one.

``python -m variancelens status --month YYYY-MM`` reads the log and the
warehouse and prints, without changing anything:

* the last outcome of each step for the month (``rebuild`` has no month: its
  last run counts);
* each loaded source: file, rows, load time, and what it holds for the month
  (``ok``, ``partial``: the charges do not cover the whole billing period,
  ``missing_data``: nothing for the month), from SQL;
* the data-quality checks, run again on the current tables;
* the problems, warnings and the next thing to do.

Exit codes follow the other commands: 0 healthy, 1 a step whose last run
failed or tables missing, 2 the data itself blocks the month (a blocking
check fails or there is no billing line for it). The status of a month in
progress is ``partial``, a warning: a daily run may report it every day
until the month is closed.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .schemas import stamp
from .transform.models import require_tables
from .transform.quality import blocking_failures, run_checks
from .warehouse import Warehouse

log = logging.getLogger(__name__)

# Every monitored command, in workflow order. ``status`` itself is not recorded: it only reads.
STEPS = ("rebuild", "variance", "report", "showback", "ai-spend", "forecast", "notify", "evals")
# The monthly close; the other steps run on demand and are never "due".
MONTHLY_STEPS = ("rebuild", "report", "showback", "notify")
ERROR_TEXT_LIMIT = 500
BILLING_TABLES = ("raw_focus_billing", "raw_gcp_billing_export", "raw_cloudability_costs")


def outcome(exit_code: int) -> str:
    return {0: "ok", 2: "blocked"}.get(exit_code, "error")


class ErrorCapture(logging.Handler):
    """Collects the ERROR lines a command logs, so its step record can name what went wrong."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def first_error(self) -> str | None:
        """The command's own error line if it logged one, else the first error from any module."""
        own = [r for r in self.records if r.name == "variancelens.pipeline"]
        chosen = (own or self.records)[:1]
        return chosen[0].getMessage() if chosen else None


def step_record(
    step: str,
    month: str | None,
    started: datetime,
    finished: datetime,
    exit_code: int,
    error: str | None,
    backend: str | None,
) -> dict[str, Any]:
    if error is not None and len(error) > ERROR_TEXT_LIMIT:
        error = error[: ERROR_TEXT_LIMIT - 3] + "..."
    return stamp(
        "step_record",
        {
            "run_id": uuid.uuid4().hex[:12],
            "step": step,
            "report_month": month,
            "started_at": started.astimezone(UTC).isoformat(timespec="seconds"),
            "finished_at": finished.astimezone(UTC).isoformat(timespec="seconds"),
            "duration_seconds": round((finished - started).total_seconds(), 3),
            "status": outcome(exit_code),
            "exit_code": exit_code,
            "error": error if exit_code != 0 else None,
            "backend": backend,
        },
    )


def append_step(path: Path, record: dict[str, Any]) -> None:
    """Append one record; never raises, so monitoring cannot change a command's outcome."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=False) + "\n")
    except OSError as exc:
        log.warning("step log %s not written: %s", path.name, exc)


def read_steps(path: Path) -> tuple[list[dict[str, Any]], int]:
    """The records of the step log in file order, and the number of lines that could not be read."""
    if not path.is_file():
        return [], 0
    records, unreadable = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            unreadable += 1
            continue
        if isinstance(record, dict) and record.get("schema") == "step_record" and record.get("step") in STEPS:
            records.append(record)
        else:
            unreadable += 1
    return records, unreadable


def last_steps(records: list[dict[str, Any]], month: str) -> list[dict[str, Any]]:
    """The last run of each step for ``month`` (any month for ``rebuild``), or ``not_run``."""
    latest: dict[str, dict[str, Any]] = {}
    for record in records:
        if record["step"] in ("rebuild", "evals") or record.get("report_month") == month:
            latest[record["step"]] = record
    steps = []
    for step in STEPS:
        record = latest.get(step)
        if record is None:
            steps.append(
                {"step": step, "last_status": "not_run", "run_id": None, "finished_at": None,
                 "duration_seconds": None, "exit_code": None, "error": None}
            )  # fmt: skip
        else:
            steps.append(
                {"step": step, "last_status": record["status"], "run_id": record["run_id"],
                 "finished_at": record["finished_at"], "duration_seconds": record["duration_seconds"],
                 "exit_code": record["exit_code"], "error": record["error"]}
            )  # fmt: skip
    return steps


def source_status(wh: Warehouse, month: str) -> list[dict[str, Any]]:
    """Each loaded source and what it holds for ``month`` (SQL: analysis/source_status.sql)."""
    rows = wh.query(wh.render("variancelens/analysis/source_status.sql", month=month))
    sources = []
    for table, source_file, row_count, loaded_at, lines, first, last, complete in rows:
        lines = int(lines)
        status = "missing_data" if lines == 0 else ("ok" if complete else "partial")
        if isinstance(loaded_at, datetime):
            loaded_at = loaded_at.astimezone(UTC).isoformat(timespec="seconds")
        sources.append(
            {
                "table_name": table,
                "source_file": source_file,
                "rows_loaded": int(row_count),
                "loaded_at": str(loaded_at),
                "lines_in_month": lines,
                "first_charge_date": first,
                "last_charge_date": last,
                "status": status,
            }
        )
    return sources


def _command(step: str, month: str) -> str:
    if step == "rebuild":
        return "make rebuild"
    if step == "evals":
        return "make evals"
    return f"python -m variancelens {step} --month {month}"


def workflow_status(
    wh: Warehouse, month: str, step_log: Path, backend: str, now: datetime | None = None
) -> dict[str, Any]:
    """The status document of ``month`` (schema ``workflow_status``); its ``exit_code`` is the command's."""
    records, unreadable = read_steps(step_log)
    steps = last_steps(records, month)
    problems: list[str] = []
    warnings: list[str] = []
    data_problem = False
    actions: list[str] = []
    sources: list[dict[str, Any]] = []
    checks: dict[str, Any] = {"run": False, "passed": 0, "failed_errors": [], "failed_warnings": []}
    try:
        require_tables(wh)
        tables_error = None
    except LookupError as exc:
        tables_error = str(exc)
        problems.append(f"{tables_error}; checks and sources not read")
        actions.append("run `make rebuild` (docs/runbook.md section 1)")
    if tables_error is None:
        results = run_checks(wh)
        blocking = [r.check_name for r in blocking_failures(results)]
        checks = {
            "run": True,
            "passed": sum(1 for r in results if r.passed),
            "failed_errors": blocking,
            "failed_warnings": [r.check_name for r in results if not r.passed and r.severity != "error"],
        }
        if blocking:
            data_problem = True
            problems.append(f"blocking checks failed: {', '.join(blocking)}")
            actions.append("fix the data behind the failed checks, then `make rebuild` (docs/runbook.md section 2)")
        if checks["failed_warnings"]:
            warnings.append(f"warning checks failed: {', '.join(checks['failed_warnings'])}")
        sources = source_status(wh, month)
        billing = [s for s in sources if s["table_name"] in BILLING_TABLES]
        if billing and all(s["status"] == "missing_data" for s in billing):
            data_problem = True
            problems.append(f"no billing lines for {month} in any source")
            actions.append(f"load the billing files for {month} into data/sample/, then `make rebuild`")
        for s in sources:
            if s["status"] == "partial":
                warnings.append(
                    f"{s['table_name']}: charges for {month} cover {s['first_charge_date']} to "
                    f"{s['last_charge_date']} only, not the whole billing period"
                )
            elif s["status"] == "missing_data" and not data_problem:
                warnings.append(f"{s['table_name']}: no rows for {month}")
    failed = [s for s in steps if s["last_status"] in ("error", "blocked")]
    for s in failed:
        problems.append(f"last {s['step']} run {s['last_status']} (exit {s['exit_code']}): {s['error']}")
    if failed:
        actions.append(
            f"rerun `{_command(failed[0]['step'], month)}` once the cause is fixed (docs/runbook.md section 14)"
        )
    due = [s["step"] for s in steps if s["step"] in MONTHLY_STEPS and s["last_status"] == "not_run"]
    if due:
        actions.append(f"run `{_command(due[0], month)}`")
    if unreadable:
        warnings.append(f"{unreadable} line(s) of {step_log.name} could not be read")
    exit_code = 2 if data_problem else (1 if problems else 0)
    return stamp(
        "workflow_status",
        {
            "report_month": month,
            "checked_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds"),
            "healthy": not problems,
            "exit_code": exit_code,
            "problems": problems,
            "warnings": warnings,
            "next_action": actions[0] if actions else None,
            "warehouse": {"backend": backend, "dataset": wh.dataset, "tables_present": tables_error is None},
            "sources": sources,
            "checks": checks,
            "steps": steps,
            "step_log": {"file": step_log.name, "records": len(records), "unreadable_lines": unreadable},
        },
    )
