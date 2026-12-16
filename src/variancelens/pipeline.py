"""Command line entry points for VarianceLens.

``python -m variancelens rebuild`` (also ``make rebuild``) rebuilds every table
from ``data/sample/``: load the raw tables, build every model (staging and marts), run the checks. On
the BigQuery sandbox, tables expire after 60 days; this one command restores
them. Running it twice gives the same tables, row counts and totals.

It prints a JSON summary (tables and row counts, cost totals per source,
currency and metric, check results) so two runs can be compared with diff.

``python -m variancelens variance --month YYYY-MM [--metric BilledCost]
[--period-months 3]`` reads the rebuilt tables, reruns the checks and prints
the variance facts of the month (REQ-009) as JSON; nothing is printed when a
blocking check fails or the reported total does not reconcile.

``python -m variancelens report --month YYYY-MM [--metric] [--model]`` (REQ-012)
does the same checks, asks the model for commentary on those facts, verifies
every number and driver, retries once, and writes
``outputs/variancelens/report_<month>.{md,json}``: with the verified
commentary, or data only plus an alert. ``make demo`` = rebuild + report.

``python -m variancelens showback --month YYYY-MM`` (REQ-008) does the same
checks and writes ``outputs/variancelens/showback_<month>.{md,json}``: each
department's direct, shared and total cost for BilledCost and EffectiveCost,
and which shared services its shared cost came from. No LLM is involved; the
files are identical on every rerun with the same data.

``python -m variancelens ai-spend --month YYYY-MM [--metric] [--usage-log]``
(REQ-011) does the same checks, loads the LLM usage log (default
``runs/variancelens/llm_usage.jsonl``) into ``raw_llm_usage`` and prints the
month's AI spend as JSON: AI services in the bill, and VarianceLens's own LLM
calls, never added together.

``python -m variancelens forecast --month YYYY-MM [--metric]`` (REQ-017) does
the same checks and prints the month-end forecast of a month in progress as
JSON (``mart_forecast``: run rate, shared pools, trailing mean, against the
budget). A complete month or one without daily usage has no forecast, and the
JSON says why.

``python -m variancelens notify --month YYYY-MM [--force-send] [--prepared-at TS --max-age-hours H]`` (REQ-013)
reads ``report_<month>.json`` and sends its notification (figures from the
facts, an owner per finding) to Slack and email; with neither configured it
writes ``outputs/variancelens/outbox_<month>.json`` instead. A report already
delivered on a channel is not sent there again. ``report`` delivers its own
alerts (blocked checks, errors, data-only fallback) to the alert webhook. With
``--prepared-at`` and ``--max-age-hours`` (the approval window, G-19) a report
prepared longer ago is not sent: exit 1 and an alert.

``python -m variancelens evals [--model]`` runs every case in ``evals/cases/``
and prints the scores; exit 1 if any case fails.

Every command above appends one record (step, month, times, duration,
outcome, first error) to the step log ``runs/variancelens/steps.jsonl``
(REQ-015). ``python -m variancelens status --month YYYY-MM`` changes nothing:
it prints the last outcome of each step for the month, what each loaded
source holds for it, the checks and the next thing to do
(``variancelens.monitoring``).

Exit codes: 0 ok (warnings allowed; a data-only report is ok), 1 error, 2 a
blocking ('error') check failed or the reported total does not reconcile.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from . import redaction
from .config import COST_METRICS, OUTPUTS_DIR, RUNS_DIR, SAMPLE_DIR, Settings, step_log_path
from .explain.evals import run_evals
from .ingest.llm_usage import load_llm_usage
from .ingest.load import load_sample
from .monitoring import ErrorCapture, append_step, step_record, workflow_status
from .report.monthly import build_report
from .report.notify import ApprovalExpired, ReportFileError, notify, redact, send_alert
from .report.owners import OwnerError
from .report.showback import write_showback
from .schemas import stamp
from .transform.models import build_models, require_tables
from .transform.quality import CheckResult, blocking_failures, run_checks
from .variance.ai_spend import ai_spend
from .variance.analysis import ReconciliationError, find_variances, period_over_period, shift_month, to_json
from .variance.forecast import forecast
from .warehouse import Warehouse, connect

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DQ = 2


@dataclass(frozen=True)
class RebuildSummary:
    backend: str
    dataset: str
    tables: dict[str, int]
    totals: list[dict[str, str]]
    checks: list[CheckResult]

    @property
    def blocked(self) -> bool:
        return bool(blocking_failures(self.checks))

    def as_json(self) -> str:
        data = asdict(self)
        data["blocked"] = self.blocked
        return json.dumps(stamp("rebuild_summary", data), indent=2, sort_keys=True)


def _money(value: Decimal | None) -> str:
    return "0" if value is None else format(value.normalize(), "f")


def rebuild(wh: Warehouse, sample_dir: Path = SAMPLE_DIR) -> RebuildSummary:
    """Rebuild every table from the sample files and report what is there."""
    load_sample(wh, sample_dir)
    build_models(wh)
    checks = run_checks(wh)
    tables = {name: wh.query(f"SELECT COUNT(*) FROM {wh.table(name)}")[0][0] for name in wh.table_names()}
    rows = wh.query(
        f"SELECT source_system, billing_currency, COUNT(*), SUM(billed_cost), SUM(effective_cost) "
        f"FROM {wh.table('stg_billing')} GROUP BY source_system, billing_currency "
        f"ORDER BY source_system, billing_currency"
    )
    totals = [
        {
            "source_system": source,
            "billing_currency": currency,
            "lines": str(lines),
            "billed_cost": _money(billed),
            "effective_cost": _money(effective),
        }
        for source, currency, lines, billed, effective in rows
    ]
    return RebuildSummary(type(wh).__name__, wh.dataset, tables, totals, checks)


def _utc_timestamp(text: str) -> datetime:
    """An ISO 8601 timestamp with a time zone (``Z`` accepted), as UTC; for argparse."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 timestamp: {text!r}") from None
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(f"needs a time zone, e.g. 2026-12-03T15:20:00Z: {text!r}")
    return moment.astimezone(UTC)


def build_parser() -> argparse.ArgumentParser:
    """The command line; the workflow tests check every command a workflow runs against it."""
    parser = argparse.ArgumentParser(prog="python -m variancelens", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rebuild_cmd = sub.add_parser("rebuild", help="rebuild every table from data/sample/ and run the checks")
    rebuild_cmd.add_argument("--sample-dir", type=Path, default=SAMPLE_DIR)
    variance_cmd = sub.add_parser("variance", help="print the variance facts of a month as JSON (after rebuild)")
    variance_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    variance_cmd.add_argument("--metric", choices=COST_METRICS, help="default: VARIANCELENS_COST_METRIC")
    variance_cmd.add_argument(
        "--period-months", type=int, help="also compare the N months ending at --month with the N months before"
    )
    report_cmd = sub.add_parser("report", help="write the month's report with verified AI commentary (after rebuild)")
    report_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    report_cmd.add_argument("--metric", choices=COST_METRICS, help="default: VARIANCELENS_COST_METRIC")
    report_cmd.add_argument("--model", help="LiteLLM model name or offline / offline-flaky / offline-faulty")
    report_cmd.add_argument("--out-dir", type=Path, default=OUTPUTS_DIR)
    report_cmd.add_argument("--runs-dir", type=Path, default=RUNS_DIR, help="run file and LLM usage log")
    showback_cmd = sub.add_parser("showback", help="write the month's department showback (after rebuild)")
    showback_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    showback_cmd.add_argument("--out-dir", type=Path, default=OUTPUTS_DIR)
    ai_cmd = sub.add_parser("ai-spend", help="print the month's cloud AI and own LLM spend as JSON (after rebuild)")
    ai_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    ai_cmd.add_argument("--metric", choices=COST_METRICS, help="default: VARIANCELENS_COST_METRIC")
    ai_cmd.add_argument("--usage-log", type=Path, default=RUNS_DIR / "llm_usage.jsonl")
    forecast_cmd = sub.add_parser(
        "forecast", help="print the month-end cost forecast of a month in progress as JSON (after rebuild)"
    )
    forecast_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    forecast_cmd.add_argument("--metric", choices=COST_METRICS, help="default: VARIANCELENS_COST_METRIC")
    notify_cmd = sub.add_parser(
        "notify", help="send the month's report notification to Slack and email (dry run when none is configured)"
    )
    notify_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    notify_cmd.add_argument("--out-dir", type=Path, default=OUTPUTS_DIR, help="where report_<month>.json is")
    notify_cmd.add_argument("--runs-dir", type=Path, default=RUNS_DIR, help="log of delivered notifications")
    notify_cmd.add_argument("--force-send", action="store_true", help="send even if this report was already sent")
    notify_cmd.add_argument(
        "--prepared-at", type=_utc_timestamp, help="when the report was prepared, ISO 8601 with time zone (G-19)"
    )
    notify_cmd.add_argument(
        "--max-age-hours", type=float, help="refuse to send a report prepared longer ago than this (approval window)"
    )
    evals_cmd = sub.add_parser("evals", help="score the commentary model on every case in evals/cases/")
    evals_cmd.add_argument("--model", help="default: LLM_MODEL")
    status_cmd = sub.add_parser(
        "status", help="print the month's workflow status: last run of each step, sources, checks (changes nothing)"
    )
    status_cmd.add_argument("--month", required=True, help="billing month, YYYY-MM")
    month_cmd = sub.add_parser(
        "month", help="print the month a scheduled run works on: the previous calendar month or the latest in the data"
    )
    month_cmd.add_argument(
        "--pick",
        choices=("previous", "latest"),
        required=True,
        help="previous: the calendar month before today (UTC), for the month-end close; "
        "latest: the latest billing month in the warehouse, for the weekly month-to-date run",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    redaction.install()  # before anything logs: no secret in any line, traceback or step record (NFR-002)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    for noisy in ("LiteLLM", "litellm", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.command == "status":  # reads only: not recorded in the step log
        return _status(args.month)
    if args.command == "month":  # reads only: not recorded either
        return _month(args.pick)
    return _recorded(args)


def _recorded(args: argparse.Namespace) -> int:
    """Run one command and append its step record (REQ-015), whatever the outcome."""
    capture = ErrorCapture()
    package_log = logging.getLogger("variancelens")
    package_log.addHandler(capture)
    started = datetime.now(UTC)
    settings: Settings | None = None
    code, crash = EXIT_ERROR, None
    try:
        code, settings = _dispatch(args)
    except BaseException as exc:  # unexpected: recorded as an error, then raised as before
        crash = f"unexpected {type(exc).__name__}: {exc}"
        raise
    finally:
        package_log.removeHandler(capture)
        error = capture.first_error() or crash
        record = step_record(
            args.command,
            getattr(args, "month", None),
            started,
            datetime.now(UTC),
            code,
            None if error is None else redact(error, settings.secrets if settings else ()),
            settings.backend if settings else None,
        )
        append_step(step_log_path(), record)
    return code


def _dispatch(args: argparse.Namespace) -> tuple[int, Settings | None]:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        log.error("bad setting: %s", exc)
        return EXIT_ERROR, None
    return _command(args, settings), settings


def _command(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == "evals":
        return _evals(args.model or settings.llm_model, settings)
    if args.command == "notify":
        return _notify(
            settings, args.month, args.out_dir, args.runs_dir, args.force_send, args.prepared_at, args.max_age_hours
        )
    try:
        wh = connect(settings)
    except Exception as exc:
        log.error("cannot connect to the warehouse: %s", exc)
        return EXIT_ERROR
    if args.command == "report":
        return _report(wh, args.month, settings, args.metric, args.model, args.out_dir, args.runs_dir)
    if args.command == "showback":
        return _showback(wh, args.month, args.out_dir)
    if args.command == "ai-spend":
        return _ai_spend(wh, args.month, args.metric or settings.cost_metric, args.usage_log)
    if args.command == "forecast":
        return _forecast(wh, args.month, args.metric or settings.cost_metric)
    if args.command == "variance":
        return _variance(wh, args.month, args.metric or settings.cost_metric, args.period_months)
    try:
        summary = rebuild(wh, args.sample_dir)
    except Exception as exc:
        log.error("rebuild failed: %s", exc)
        return EXIT_ERROR
    finally:
        wh.close()

    print(summary.as_json())
    if summary.blocked:
        names = ", ".join(r.check_name for r in blocking_failures(summary.checks))
        log.error("blocking checks failed: %s (see docs/runbook.md section 2)", names)
        return EXIT_DQ
    return EXIT_OK


def _variance(wh: Warehouse, month: str, metric: str, period_months: int | None) -> int:
    try:
        require_tables(wh)
        blocking = blocking_failures(run_checks(wh))
        if blocking:
            log.error(
                "blocking checks failed: %s; no variance is reported (docs/runbook.md section 2)",
                ", ".join(r.check_name for r in blocking),
            )
            return EXIT_DQ
        facts = find_variances(wh, month, metric)
        if period_months:
            facts["period_over_period"] = period_over_period(wh, month, period_months, metric)
    except ReconciliationError as exc:
        log.error("%s", exc)
        return EXIT_DQ
    except Exception as exc:
        log.error("variance for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        return EXIT_ERROR
    finally:
        wh.close()
    print(to_json(stamp("variance_facts", facts)))
    return EXIT_OK


def _blocked(wh: Warehouse) -> list[str]:
    """Names of the blocking checks that failed (logged); empty when the report may go out.

    Raises ``LookupError`` first when tables are missing: that is a rebuild, not a data-quality block.
    """
    require_tables(wh)
    names = [r.check_name for r in blocking_failures(run_checks(wh))]
    if names:
        log.error("blocking checks failed: %s; no report is produced (docs/runbook.md section 2)", ", ".join(names))
    return names


def _report(
    wh: Warehouse,
    month: str,
    settings: Settings,
    metric: str | None,
    model: str | None,
    out_dir: Path,
    runs_dir: Path,
) -> int:
    try:
        blocking = _blocked(wh)
        if blocking:
            send_alert(
                settings,
                f"{month} report blocked",
                f"Blocking checks failed: {', '.join(blocking)}. No report was produced. "
                "See docs/runbook.md section 2.",
            )
            return EXIT_DQ
        run = build_report(wh, month, settings, cost_metric=metric, model=model, out_dir=out_dir, runs_dir=runs_dir)
    except ReconciliationError as exc:
        log.error("%s; no report is produced", exc)
        send_alert(
            settings, f"{month} report blocked", f"{exc}. No report was produced. See docs/runbook.md section 2."
        )
        return EXIT_DQ
    except Exception as exc:
        log.error("report for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        send_alert(
            settings,
            f"{month} report failed",
            f"{type(exc).__name__}: {exc}. Run `make rebuild` first if tables are missing (docs/runbook.md section 1).",
        )
        return EXIT_ERROR
    finally:
        wh.close()
    for alert in run.alerts:  # data-only fallback or LLM cap: the report went out without AI text
        send_alert(settings, f"{month} report sent as data only", alert)
    print(json.dumps(run.as_dict(), indent=2))
    return EXIT_OK


def _showback(wh: Warehouse, month: str, out_dir: Path) -> int:
    try:
        if _blocked(wh):
            return EXIT_DQ
        files = write_showback(wh, month, out_dir)
    except ReconciliationError as exc:
        log.error("%s; no showback is produced", exc)
        return EXIT_DQ
    except Exception as exc:
        log.error("showback for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        return EXIT_ERROR
    finally:
        wh.close()
    print(json.dumps({"markdown_path": str(files.markdown_path), "json_path": str(files.json_path)}, indent=2))
    return EXIT_OK


def _ai_spend(wh: Warehouse, month: str, metric: str, usage_log: Path) -> int:
    try:
        if _blocked(wh):
            return EXIT_DQ
        rows = load_llm_usage(wh, usage_log)
        facts = ai_spend(wh, month, metric, rows, usage_log)
    except Exception as exc:
        log.error("AI spend for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        return EXIT_ERROR
    finally:
        wh.close()
    print(to_json(stamp("ai_spend", facts)))
    return EXIT_OK


def _forecast(wh: Warehouse, month: str, metric: str) -> int:
    try:
        if _blocked(wh):
            return EXIT_DQ
        facts = forecast(wh, month, metric)
    except ReconciliationError as exc:
        log.error("%s; no forecast is reported", exc)
        return EXIT_DQ
    except Exception as exc:
        log.error("forecast for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        return EXIT_ERROR
    finally:
        wh.close()
    print(to_json(stamp("forecast", facts)))
    return EXIT_OK


def _notify(
    settings: Settings,
    month: str,
    out_dir: Path,
    runs_dir: Path,
    force: bool,
    prepared_at: datetime | None = None,
    max_age_hours: float | None = None,
) -> int:
    try:
        summary = notify(
            settings, month, out_dir, runs_dir, force=force, prepared_at=prepared_at, max_age_hours=max_age_hours
        )
    except ApprovalExpired as exc:  # approved too late (G-19): an operator must know nothing went out
        log.error("notification for %s not sent: %s", month, exc)
        send_alert(settings, f"{month} report not sent: approval window passed", str(exc))
        return EXIT_ERROR
    except (ReportFileError, OwnerError, ValueError) as exc:
        log.error("notification for %s not sent: %s", month, exc)
        return EXIT_ERROR
    except Exception as exc:  # unexpected: never let a secret reach the log
        log.error("notification for %s failed: %s", month, redact(f"{type(exc).__name__}: {exc}", settings.secrets))
        return EXIT_ERROR
    print(json.dumps(summary, indent=2))
    failed = [c["channel"] for c in summary["channels"] if c["result"] == "failed"]
    if failed:
        log.error("notification for %s failed on %s (docs/runbook.md section 13)", month, ", ".join(failed))
        return EXIT_ERROR
    return EXIT_OK


def _evals(model: str, settings: Settings) -> int:
    try:
        summary = run_evals(model, settings)
    except Exception as exc:
        log.error("evals failed: %s", exc)
        return EXIT_ERROR
    print(json.dumps(stamp("evals_summary", summary), indent=2))
    if summary["passed"] != summary["cases"]:
        log.error("%d of %d eval cases failed", summary["cases"] - summary["passed"], summary["cases"])
        return EXIT_ERROR
    return EXIT_OK


def _status(month: str) -> int:
    """Print the month's workflow status (REQ-015); the exit code is the document's ``exit_code``."""
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        log.error("bad setting: %s", exc)
        return EXIT_ERROR
    try:
        wh = connect(settings)
    except Exception as exc:
        log.error("cannot connect to the warehouse: %s", exc)
        return EXIT_ERROR
    try:
        status = workflow_status(wh, month, step_log_path(), settings.backend)
    except Exception as exc:
        log.error("status for %s failed: %s", month, redact(f"{type(exc).__name__}: {exc}", settings.secrets))
        return EXIT_ERROR
    finally:
        wh.close()
    print(json.dumps(status, indent=2))
    for problem in status["problems"]:
        log.error("%s status: %s", month, problem)
    if status["next_action"]:
        log.info("next: %s", status["next_action"])
    return status["exit_code"]


def previous_month(today: date) -> str:
    """The calendar month before ``today``: the month a close on the 3rd reports."""
    return shift_month(f"{today.year:04d}-{today.month:02d}", -1)


def _month(pick: str) -> int:
    """Print one month (``YYYY-MM``) for a scheduled run (REQ-014); exit 1 when there is none."""
    if pick == "previous":
        print(previous_month(datetime.now(UTC).date()))
        return EXIT_OK
    try:
        settings = Settings.from_env()
        wh = connect(settings)
    except Exception as exc:
        log.error("cannot read the warehouse settings or connect: %s", exc)
        return EXIT_ERROR
    try:
        require_tables(wh)
        latest = wh.query(f"SELECT MAX(billing_month) FROM {wh.table('stg_billing')}")[0][0]
    except Exception as exc:
        log.error("latest billing month unknown: %s (run `make rebuild` first if tables are missing)", exc)
        return EXIT_ERROR
    finally:
        wh.close()
    if latest is None:
        log.error("latest billing month unknown: stg_billing has no lines (check data/sample/, then `make rebuild`)")
        return EXIT_ERROR
    print(latest)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
