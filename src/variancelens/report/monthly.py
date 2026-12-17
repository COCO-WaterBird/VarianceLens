"""Build the monthly report: facts, verified commentary or data-only fallback, files, usage log (REQ-012).

The caller has already run the checks (a blocking failure means no report).
Here: the facts come from SQL (``find_variances``, which also refuses a total
that does not reconcile), the model writes words, ``verify`` checks them, and
the report is written either with the verified commentary or as data only.

LLM problems degrade, they do not crash: failed verification, a cap refusal
or a failed call give the data-only report plus an alert. Alerts are recorded
in the run file; the ``report`` command logs and delivers them
(``report.notify.send_alert``, REQ-013).
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import OUTPUTS_DIR, RUNS_DIR, Settings
from ..explain.commentary import facts_for_llm, load_prompt, make_offline_writer
from ..explain.llm import LLMClient, UsageTracker, is_offline
from ..explain.verify import produce_verified_commentary
from ..files import write_files_atomic
from ..ingest.load import loaded_focus_version
from ..schemas import stamp
from ..variance.analysis import find_variances
from ..warehouse import Warehouse
from .markdown import render_markdown

log = logging.getLogger(__name__)


@dataclass
class ReportRun:
    run_id: str
    report_month: str
    cost_metric: str
    model: str
    prompt_version: str
    status: str  # verified | fallback
    attempts: int
    markdown_path: str
    json_path: str
    usage_path: str
    tokens_used: int
    cost_usd: str
    alerts: list[str] = field(default_factory=list)
    verification: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return stamp("run", dict(self.__dict__))


def build_report(
    wh: Warehouse,
    month: str,
    settings: Settings,
    cost_metric: str | None = None,
    model: str | None = None,
    out_dir: Path = OUTPUTS_DIR,
    runs_dir: Path = RUNS_DIR,
    synthetic: bool = True,
) -> ReportRun:
    metric = cost_metric or settings.cost_metric
    model = model or settings.llm_model
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    facts = facts_for_llm(find_variances(wh, month, metric), synthetic=synthetic)
    # Kept out of the facts: the model has no use for it, and its "1.2" would be a number the commentary
    # could repeat without a source in the facts (ING-04).
    focus_version = loaded_focus_version(wh)
    prompt = load_prompt()
    tracker = UsageTracker(
        run_id=run_id,
        report_month=month,
        prompt_name=prompt.name,
        prompt_version=prompt.version,
        max_tokens=settings.llm_max_tokens_per_run,
        max_cost_usd=settings.llm_max_cost_usd_per_run,
    )
    client = LLMClient(
        model,
        tracker,
        max_output_tokens=settings.llm_max_output_tokens,
        offline_writer=make_offline_writer(facts, model) if is_offline(model) else None,
    )
    outcome = produce_verified_commentary(client, prompt, facts)

    alerts = []
    if outcome.status != "verified":
        alerts.append(f"VarianceLens {month}: {outcome.reason}. See docs/runbook.md section 10.")

    markdown_path = out_dir / f"report_{month}.md"
    json_path = out_dir / f"report_{month}.json"
    verification = outcome.verification.as_dict() if outcome.verification else None
    report_json = stamp(
        "report",
        {
            "run_id": run_id,
            "status": outcome.status,
            "model": model,
            "prompt": {"name": prompt.name, "version": prompt.version},
            "verification": verification,
            "focus_version": focus_version,
            "facts": facts,
            "commentary": outcome.commentary,
        },
    )
    # Both files or neither (REQ-016): a failed write keeps the previous report pair.
    write_files_atomic(
        {
            markdown_path: render_markdown(
                facts, outcome.commentary, outcome.status, outcome.reason, model, prompt.version, focus_version
            ),
            json_path: json.dumps(report_json, indent=2) + "\n",
        }
    )
    usage_path = runs_dir / "llm_usage.jsonl"
    tracker.write_jsonl(usage_path)
    run = ReportRun(
        run_id=run_id,
        report_month=month,
        cost_metric=metric,
        model=model,
        prompt_version=prompt.version,
        status=outcome.status,
        attempts=outcome.attempts,
        markdown_path=str(markdown_path),
        json_path=str(json_path),
        usage_path=str(usage_path),
        tokens_used=tracker.tokens_used,
        cost_usd=str(tracker.cost_used),
        alerts=alerts,
        verification=verification,
    )
    write_files_atomic({runs_dir / f"run_{run_id}.json": json.dumps(run.as_dict(), indent=2) + "\n"})
    return run
