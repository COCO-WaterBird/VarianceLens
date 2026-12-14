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

``python -m variancelens evals [--model]`` runs every case in ``evals/cases/``
and prints the scores; exit 1 if any case fails.

Exit codes: 0 ok (warnings allowed; a data-only report is ok), 1 error, 2 a
blocking ('error') check failed or the reported total does not reconcile.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from .config import COST_METRICS, OUTPUTS_DIR, RUNS_DIR, SAMPLE_DIR, Settings
from .explain.evals import run_evals
from .ingest.llm_usage import load_llm_usage
from .ingest.load import load_sample
from .report.monthly import build_report
from .report.showback import write_showback
from .schemas import stamp
from .transform.models import build_models
from .transform.quality import CheckResult, blocking_failures, run_checks
from .variance.ai_spend import ai_spend
from .variance.analysis import ReconciliationError, find_variances, period_over_period, to_json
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


def main(argv: list[str] | None = None) -> int:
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
    evals_cmd = sub.add_parser("evals", help="score the commentary model on every case in evals/cases/")
    evals_cmd.add_argument("--model", help="default: LLM_MODEL")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    for noisy in ("LiteLLM", "litellm", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    try:
        settings = Settings.from_env()
    except ValueError as exc:
        log.error("bad setting: %s", exc)
        return EXIT_ERROR
    if args.command == "evals":
        return _evals(args.model or settings.llm_model, settings)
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


def _blocked(wh: Warehouse) -> bool:
    blocking = blocking_failures(run_checks(wh))
    if blocking:
        log.error(
            "blocking checks failed: %s; no report is produced (docs/runbook.md section 2)",
            ", ".join(r.check_name for r in blocking),
        )
    return bool(blocking)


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
        if _blocked(wh):
            return EXIT_DQ
        run = build_report(wh, month, settings, cost_metric=metric, model=model, out_dir=out_dir, runs_dir=runs_dir)
    except ReconciliationError as exc:
        log.error("%s; no report is produced", exc)
        return EXIT_DQ
    except Exception as exc:
        log.error("report for %s failed: %s (run `make rebuild` first if tables are missing)", month, exc)
        return EXIT_ERROR
    finally:
        wh.close()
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


if __name__ == "__main__":
    sys.exit(main())
