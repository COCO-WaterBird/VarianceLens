"""End-to-end monthly run: load -> build -> check -> variance -> AI -> verify -> report -> notify.

    python -m finops_reporter.pipeline                                   # FOCUS sample, Google Cloud rows (2024-03)
    python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11
    python -m finops_reporter.pipeline --month 2026-11 --data-source synthetic-demo --model gemini/gemini-2.5-flash
    python -m finops_reporter.pipeline --checks-only                     # daily data refresh

Data source: --data-source or FINOPS_DATA_SOURCE (default focus-gcp). With
--skip-load the source already in the warehouse is used; naming a different
one is an error.

Month: --month, else the previous calendar month if the data has it, else the
latest billing month in the data.

Exit codes:
    0  report produced (AI commentary verified, or degraded to data-only with an alert)
    1  unexpected error or delivery failure (alert sent)
    2  blocking data-quality failure: nothing was sent (alert sent)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
import uuid
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from .config import DATA_SOURCES, OUTPUT_DIR, RUNS_DIR, Settings, data_source, thresholds as load_thresholds
from .llm_usage import LLMClient, UsageTracker, is_offline
from .load import load_all, loaded_source
from .models import build_models
from .notify import DeliveryError, send_alert, send_report
from .quality import blocking_failures, run_checks
from .report import render
from .summarize import load_prompt, make_offline_writer
from .variance import find_variances, latest_month
from .verify import produce_verified_summary
from .warehouse import Warehouse, connect

log = logging.getLogger("finops_reporter")

EXIT_OK, EXIT_ERROR, EXIT_DQ = 0, 1, 2


def previous_month(today: date | None = None) -> str:
    today = today or date.today()
    y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, default=str) + "\n", encoding="utf-8")


def _save_ai_summary(wh: Warehouse, run_id: str, month: str, outcome, model: str, prompt_tag: str,
                     report_md: str) -> None:
    v = outcome.verification
    row = pd.DataFrame([{
        "run_id": run_id, "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
        "report_month": month, "status": outcome.status, "model": model, "prompt_version": prompt_tag,
        "attempts": int(outcome.attempts), "verified": outcome.status == "verified",
        "numbers_checked": int(v.numbers_checked if v else 0),
        "numbers_matched": int(v.numbers_matched if v else 0),
        "headline": (outcome.summary or {}).get("headline"),
        "summary_json": json.dumps(outcome.summary) if outcome.summary else None,
        "report_markdown": report_md,
    }])
    for c in ("headline", "summary_json"):
        row[c] = row[c].astype(object)
    wh.load_df(row, f"{wh.raw}.ai_summaries", mode="append")


class SourceMismatch(RuntimeError):
    pass


def run(month: str | None, settings: Settings, *, skip_load: bool = False, checks_only: bool = False,
        notify: bool = True, output_dir: Path = OUTPUT_DIR, runs_dir: Path = RUNS_DIR,
        source_explicit: bool = False) -> int:
    """``month`` None: previous calendar month if present in the data, else the latest one."""
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    run_id = f"{month or 'auto'}-{stamp}"
    run_log: dict[str, Any] = {"run_id": run_id, "month": month, "backend": settings.backend,
                               "data_source": settings.data_source, "model": settings.llm_model,
                               "started_at": datetime.now(timezone.utc)}
    wh = None
    try:
        data_source(settings.data_source)          # fail fast on an unknown name
        wh = connect(settings)
        if skip_load:
            present = loaded_source(wh)
            if present and present != settings.data_source:
                if source_explicit:
                    raise SourceMismatch(
                        f"--skip-load: the warehouse holds {present!r}, not {settings.data_source!r}. "
                        f"Rerun without --skip-load to load {settings.data_source!r}.")
                log.info("--skip-load: using the data source already loaded: %s", present)
                settings.data_source = present
        else:
            run_log["loaded"] = load_all(wh, settings.data_source, budget_path=settings.budget_path)
        run_log["data_source"] = settings.data_source
        build_models(wh)
        if month is None:
            month = latest_month(wh, preferred=previous_month())
            if month is None:
                raise LookupError("no billing data loaded")
            log.info("no --month given: reporting %s (latest billing month in the data)", month)
            run_id = f"{month}-{stamp}"
            run_log.update(run_id=run_id, month=month)
        log.info("run %s: month=%s source=%s backend=%s model=%s", run_id, month, settings.data_source,
                 settings.backend, settings.llm_model)
        checks = run_checks(wh, month)
        run_log["checks"] = [c.as_dict() for c in checks]
        blocking = blocking_failures(checks)
        if blocking:
            details = "\n".join(f"{c.check_name}: {c.observed} (expected {c.expected}). {c.detail}" for c in blocking)
            send_alert(settings, f"data-quality check failed for {month}; report NOT sent", details)
            run_log["status"] = "blocked_by_data_quality"
            return EXIT_DQ
        if checks_only:
            run_log["status"] = "checks_passed"
            log.info("all blocking checks passed (checks-only run)")
            return EXIT_OK

        th = load_thresholds()
        result = find_variances(wh, month, th)
        facts = result.facts()
        log.info("%d findings for %s", len(result.findings), month)

        prompt = load_prompt()
        tracker = UsageTracker(run_id, month, prompt.tag, settings.llm_max_tokens_per_run,
                               settings.llm_max_cost_usd_per_run)
        client = LLMClient(settings.llm_model, tracker, settings.llm_max_output_tokens,
                           offline_writer=make_offline_writer(facts, settings.llm_model)
                           if is_offline(settings.llm_model) else None)
        outcome = produce_verified_summary(client, prompt, facts,
                                           tolerance=float(th["verification"]["relative_tolerance"]))
        if outcome.status == "fallback":
            send_alert(settings, f"AI commentary failed verification for {month}",
                       f"{outcome.reason}\nLast problems:\n{outcome.verification.feedback() if outcome.verification else ''}"
                       "\nAction: review the prompt and model output in llm_usage; the data-only report was sent.")
        elif outcome.status == "skipped":
            send_alert(settings, f"AI commentary skipped for {month}",
                       f"{outcome.reason}\nThe data-only report was sent.")

        report = render(facts, outcome, settings.llm_model, prompt.tag, run_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / f"report_{month}.md").write_text(report.markdown, encoding="utf-8")
        (output_dir / f"report_{month}.html").write_text(report.html, encoding="utf-8")
        _write_json(output_dir / f"report_{month}.json", {
            "run_id": run_id, "status": outcome.status, "facts": facts, "summary": outcome.summary,
            "verification": asdict(outcome.verification) if outcome.verification else None,
            "attempt_history": [asdict(v) for v in outcome.history],
        })
        tracker.flush(wh, runs_dir / "llm_usage.jsonl")
        _save_ai_summary(wh, run_id, month, outcome, settings.llm_model, prompt.tag, report.markdown)
        run_log.update(status=f"report_{outcome.status}", findings=len(result.findings),
                       attempts=outcome.attempts,
                       numbers_checked=outcome.verification.numbers_checked if outcome.verification else 0,
                       numbers_matched=outcome.verification.numbers_matched if outcome.verification else 0,
                       llm_tokens=tracker.tokens_used, llm_cost_usd=round(tracker.cost_used, 6),
                       report=str(output_dir / f"report_{month}.md"))

        if notify:
            try:
                run_log["delivered_to"] = send_report(settings, report)
            except DeliveryError as exc:
                send_alert(settings, f"report delivery failed for {month}", str(exc))
                run_log["status"] = "delivery_failed"
                return EXIT_ERROR
        log.info("done: %s -> %s", run_log["status"], run_log["report"])
        return EXIT_OK
    except Exception as exc:
        run_log["status"] = "error"
        run_log["error"] = traceback.format_exc()
        msg = f"{type(exc).__name__}: {exc}"
        if any(s in str(exc) for s in ("does not exist", "Not found: Table", "Not found: Dataset")):
            msg += ("\nHint: a warehouse table is missing (BigQuery sandbox tables expire after 60 days). "
                    "Rerun without --skip-load to reload it. See docs/runbook.md#1.")
        send_alert(settings, f"pipeline error for {month or 'unresolved month'} ({settings.data_source})", msg)
        return EXIT_ERROR
    finally:
        run_log["finished_at"] = datetime.now(timezone.utc)
        _write_json(runs_dir / f"run_{run_id}.json", run_log)
        if wh is not None:
            wh.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", default=None,
                    help="YYYY-MM (default: previous calendar month if in the data, else the latest month)")
    ap.add_argument("--data-source", choices=sorted(DATA_SOURCES),
                    help="focus-gcp (default; real FOCUS sample rows) or synthetic-demo; overrides FINOPS_DATA_SOURCE")
    ap.add_argument("--backend", choices=["duckdb", "bigquery"], help="overrides FINOPS_BACKEND")
    ap.add_argument("--model", help="LiteLLM model name or offline|offline-flaky|offline-faulty; overrides LLM_MODEL")
    ap.add_argument("--skip-load", action="store_true", help="reuse raw tables already in the warehouse")
    ap.add_argument("--checks-only", action="store_true", help="load + build + checks, no report")
    ap.add_argument("--no-notify", action="store_true", help="write outputs/ only, do not send")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("LiteLLM", "litellm", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings.from_env()
    if args.backend:
        settings.backend = args.backend
    if args.model:
        settings.llm_model = args.model
    if args.data_source:
        settings.data_source = args.data_source
    month = args.month
    if month is not None and (len(month) != 7 or month[4] != "-"):
        ap.error("--month must look like 2026-11")
    return run(month, settings, skip_load=args.skip_load, checks_only=args.checks_only,
               notify=not args.no_notify, source_explicit=bool(args.data_source))


if __name__ == "__main__":
    sys.exit(main())
