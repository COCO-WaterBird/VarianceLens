"""REQ-014 Workflow automation: the scheduled GitHub Actions workflow, checked without GitHub.

The workflow file is parsed with PyYAML (no actionlint in the dev group). Every
``python -m variancelens`` command in it is parsed with the package's own
command line, and the weekly and close sequences are run locally on DuckDB
with the offline model, exactly as the workflow runs them.
"""

from __future__ import annotations

import json
import re
import shlex
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from variancelens import pipeline
from variancelens.config import ROOT

WORKFLOW = ROOT / ".github" / "workflows" / "variancelens.yml"
OLD_WORKFLOW = ROOT / ".github" / "workflows" / "monthly_report.yml"
COMMAND = re.compile(r"uv run python -m variancelens ([^)>|\n]*)")
SCHEDULES = {"0 13 * * *": "status", "0 14 * * 1": "weekly", "0 15 3 * *": "close"}

# NFR-001: the reviewed version of every action the workflows use. Each runs on Node 24 (its action.yml says
# `runs.using: node24`; checked 2026-12-17), since Node 20 actions are deprecated on GitHub-hosted runners.
# setup-uv publishes no major tags since v8 (immutable releases), so it is pinned to the commit of v10.4.2.
ACTIONS = {
    "actions/checkout": "v7",
    "actions/setup-python": "v7",
    "actions/cache": "v6",
    "actions/cache/restore": "v6",
    "actions/cache/save": "v6",
    "actions/upload-artifact": "v7",
    "actions/download-artifact": "v8",
    "astral-sh/setup-uv": "36300bab3f61b84e19f32b6bd26b7897f3c7e951",
    "google-github-actions/auth": "v3",
}
CHECKOUT = f"actions/checkout@{ACTIONS['actions/checkout']}"
SETUP_UV = f"astral-sh/setup-uv@{ACTIONS['astral-sh/setup-uv']}"


def load(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["on"] = document.pop(True, document.get("on"))  # YAML 1.1 reads the key `on` as true
    return document


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    return load(WORKFLOW)


def by_name(job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s.get("name", s.get("uses")): s for s in job["steps"]}


@pytest.fixture(scope="module")
def steps(workflow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return by_name(workflow["jobs"]["prepare"])


@pytest.fixture(scope="module")
def deliver(workflow: dict[str, Any]) -> dict[str, Any]:
    return workflow["jobs"]["deliver"]


def all_steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


def commands(script: str) -> list[list[str]]:
    return [shlex.split(m.group(1).strip()) for m in COMMAND.finditer(script)]


def substitute(argv: list[str], month: str, prepared_at: str) -> list[str]:
    values = {"$MONTH": month, "$PREPARED_AT": prepared_at, "$MAX_AGE_HOURS": "72"}
    return [values.get(a, a) for a in argv]


# --------------------------------------------------------------------------- AC-REQ-014-1
def test_three_schedules_each_with_one_mode_ac_req_014_1(workflow: dict[str, Any], steps: dict[str, Any]) -> None:
    """AC-REQ-014-1: daily status, Monday weekly, 3rd close; the mode step maps each cron, nothing else."""
    crons = [s["cron"] for s in workflow["on"]["schedule"]]
    assert crons == list(SCHEDULES)
    for cron in crons:
        fields = cron.split()
        assert len(fields) == 5 and all(re.fullmatch(r"[0-9*]+", f) for f in fields), cron
    script = steps["Choose mode"]["run"]
    mapped = dict(re.findall(r'"([^"]+)"\) mode=(\w+) ;;', script))
    assert mapped == SCHEDULES
    assert steps["Choose mode"]["env"]["EVENT_SCHEDULE"] == "${{ github.event.schedule }}"


def test_manual_dispatch_and_one_run_at_a_time_ac_req_014_1(workflow: dict[str, Any]) -> None:
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["mode"]["options"] == ["status", "weekly", "close"] and inputs["mode"]["default"] == "status"
    assert set(inputs) == {"mode", "month", "model"}
    assert "concurrency" not in workflow  # per job: a delivery waiting for approval must not hold up status runs
    prepare = workflow["jobs"]["prepare"]
    assert prepare["concurrency"] == {"group": "variancelens", "cancel-in-progress": False}
    assert prepare["timeout-minutes"] == 30
    assert list(workflow["jobs"]) == ["prepare", "deliver"]


# --------------------------------------------------------------------------- AC-REQ-014-2
def test_steps_in_order_ac_req_014_2(steps: dict[str, Any]) -> None:
    assert list(steps) == [
        CHECKOUT,
        SETUP_UV,
        "Install",
        "Authenticate to Google Cloud (Workload Identity Federation)",
        "Restore delivery and step logs",
        "Choose mode",
        "Rebuild every table from data/sample/",
        "Choose month",
        "Report",
        "Showback",
        "Mark report prepared",
        "Status",
        "Save delivery and step logs",
        "Upload outputs and logs",
        "Alert on workflow failure",
    ]
    assert steps["Install"]["run"] == "uv sync --locked --no-dev"
    for name in ("Report", "Showback", "Mark report prepared"):
        assert steps[name]["if"] == "steps.plan.outputs.mode != 'status'"
    assert steps["Choose month"]["if"].startswith("always()")
    assert steps["Status"]["if"] == "always() && steps.month.outputs.month != ''"
    assert steps["Upload outputs and logs"]["if"] == "always()"
    assert steps["Upload outputs and logs"]["with"]["path"].split() == ["outputs/variancelens/", "runs/variancelens/"]
    assert steps["Upload outputs and logs"]["with"]["retention-days"] == 90
    assert steps["Alert on workflow failure"]["if"] == "failure()"


def test_delivery_and_step_logs_carry_over_between_runs_ac_req_014_2(steps: dict[str, Any]) -> None:
    """AC-REQ-014-2: without the delivery log every weekly run would resend the same report (REQ-013 dedupe)."""
    restore, save = steps["Restore delivery and step logs"], steps["Save delivery and step logs"]
    logs = ["runs/variancelens/notifications.jsonl", "runs/variancelens/steps.jsonl"]
    assert restore["uses"] == "actions/cache/restore@v6" and save["uses"] == "actions/cache/save@v6"
    assert restore["with"]["path"].split() == save["with"]["path"].split() == logs
    assert restore["with"]["key"] == save["with"]["key"] == "variancelens-logs-${{ github.run_id }}"
    assert restore["with"]["restore-keys"] == "variancelens-logs-"
    assert save["if"].startswith("always()")


def test_every_command_parses_with_the_cli_ac_req_014_2(workflow: dict[str, Any]) -> None:
    """AC-REQ-014-2: each variancelens command in the workflow is valid for the package's command line."""
    parser = pipeline.build_parser()
    found = []
    for step in all_steps(workflow):
        for argv in commands(step.get("run", "")):
            parser.parse_args(substitute(argv, "2026-11", "2026-12-03T15:20:00Z"))
            found.append(argv[0])
    assert sorted(found) == ["month", "month", "notify", "rebuild", "report", "showback", "status"]


def test_month_is_validated_and_pipefail_is_on_ac_req_014_2(workflow: dict[str, Any], steps: dict[str, Any]) -> None:
    assert workflow["defaults"] == {"run": {"shell": "bash"}}  # GitHub runs `shell: bash` with -eo pipefail
    assert "^[0-9]{4}-(0[1-9]|1[0-2])$" in steps["Choose month"]["run"]
    assert "--pick previous" in steps["Choose month"]["run"].split('"close" ]; then')[1].split("else")[0]


# --------------------------------------------------------------------------- AC-REQ-014-3
def test_permissions_secrets_and_defaults_ac_req_014_3(workflow: dict[str, Any], steps: dict[str, Any]) -> None:
    """AC-REQ-014-3: least privilege; secrets and inputs only through env; runs without any secret by default."""
    assert workflow["permissions"] == {"contents": "read", "id-token": "write"}
    for step in all_steps(workflow):
        script = step.get("run", "")
        assert "${{" not in script, (step.get("name"), "expressions belong in env, not in the script")
    for job in workflow["jobs"].values():
        assert "permissions" not in job  # no job widens the workflow's permissions
    auth = steps["Authenticate to Google Cloud (Workload Identity Federation)"]
    assert auth["if"] == "env.VARIANCELENS_BACKEND == 'bigquery'"
    assert set(auth["with"]) == {"workload_identity_provider", "service_account"}
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "credentials_json" not in text and "GOOGLE_APPLICATION_CREDENTIALS" not in text
    env = workflow["jobs"]["prepare"]["env"]
    assert env["VARIANCELENS_BACKEND"] == "${{ vars.VARIANCELENS_BACKEND || 'duckdb' }}"
    assert env["LLM_MODEL"] == "${{ inputs.model || vars.LLM_MODEL || 'offline' }}"
    for name in ("SLACK_WEBHOOK_URL", "ALERT_SLACK_WEBHOOK_URL", "SMTP_PASSWORD", "GEMINI_API_KEY"):
        assert env[name] == f"${{{{ secrets.{name} }}}}"


def test_old_workflow_runs_only_by_hand_ac_req_014_3() -> None:
    """AC-REQ-014-3 (owner decision 2026-12-14): two schedules would send two reports for one month."""
    old = load(OLD_WORKFLOW)
    assert list(old["on"]) == ["workflow_dispatch"]
    assert "schedule:" not in OLD_WORKFLOW.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- AC-REQ-014-4
@pytest.mark.parametrize(
    ("today", "expected"),
    [(date(2026, 12, 3), "2026-11"), (date(2027, 1, 15), "2026-12"), (date(2026, 3, 31), "2026-02")],
)
def test_previous_month_ac_req_014_4(today: date, expected: str) -> None:
    assert pipeline.previous_month(today) == expected


def test_month_command_ac_req_014_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, caplog: Any) -> None:
    """AC-REQ-014-4: latest is 2026-11 on the sample; without tables exit 1 naming make rebuild; never recorded."""
    log = tmp_path / "steps.jsonl"
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("VARIANCELENS_STEP_LOG", str(log))
    assert pipeline.main(["month", "--pick", "latest"]) == pipeline.EXIT_ERROR
    assert capsys.readouterr().out == ""
    assert "make rebuild" in caplog.text
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    capsys.readouterr()
    log_before = log.read_bytes()
    assert pipeline.main(["month", "--pick", "latest"]) == pipeline.EXIT_OK
    assert capsys.readouterr().out == "2026-11\n"
    assert pipeline.main(["month", "--pick", "previous"]) == pipeline.EXIT_OK
    assert re.fullmatch(r"\d{4}-\d{2}\n", capsys.readouterr().out)
    assert log.read_bytes() == log_before


# --------------------------------------------------------------------------- AC-REQ-014-5
@pytest.mark.parametrize(("mode", "month_input"), [("weekly", None), ("close", "2026-11")])
def test_workflow_sequence_runs_locally_ac_req_014_5(
    mode: str,
    month_input: str | None,
    steps: dict[str, Any],
    deliver: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    """AC-REQ-014-5: the workflow's own commands, in its order, on DuckDB offline: all exit 0, status healthy.

    ``close`` is dispatched with month 2026-11 (the previous calendar month depends on today's date).
    The prepare job ends with status; the deliver job then notifies within the approval window (G-19).
    """
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("VARIANCELENS_STEP_LOG", str(tmp_path / "steps.jsonl"))
    monkeypatch.setenv("LLM_MODEL", "offline")
    monkeypatch.chdir(tmp_path)  # outputs go to the package defaults; keep them out of the repository
    out, runs = tmp_path / "out", tmp_path / "runs"
    prepared_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def run(argv: list[str], month: str | None = None) -> str:
        argv = substitute(argv, month or "", prepared_at)
        if argv[0] in ("report", "notify"):
            argv += ["--out-dir", str(out), "--runs-dir", str(runs)]
        elif argv[0] == "showback":
            argv += ["--out-dir", str(out)]
        assert pipeline.main(argv) == pipeline.EXIT_OK, argv
        return capsys.readouterr().out

    (rebuild,) = commands(steps["Rebuild every table from data/sample/"]["run"])
    run(rebuild)
    month = month_input
    if month is None:
        (latest,) = [c for c in commands(steps["Choose month"]["run"]) if c[-1] == "latest"]
        month = run(latest).strip()
    assert month == "2026-11"
    for name in ("Report", "Showback"):
        (argv,) = commands(steps[name]["run"])
        run(argv, month)
    (status_argv,) = commands(steps["Status"]["run"])
    status = json.loads(run(status_argv, month))
    assert (status["healthy"], status["problems"]) == (True, [])
    assert [s["step"] for s in status["steps"] if s["last_status"] == "ok"] == ["rebuild", "report", "showback"]
    (notify_argv,) = commands(by_name(deliver)["Notify"]["run"])
    run(notify_argv, month)
    status = json.loads(run(status_argv, month))
    assert (status["healthy"], status["problems"], status["next_action"]) == (True, [], None)
    assert [s["step"] for s in status["steps"] if s["last_status"] == "ok"] == [
        "rebuild",
        "report",
        "showback",
        "notify",
    ]


# --------------------------------------------------------------------------- AC-REQ-013-7
def test_delivery_waits_in_an_environment_ac_req_013_7(workflow: dict[str, Any], deliver: dict[str, Any]) -> None:
    """AC-REQ-013-7: notify runs only in the deliver job, after prepare, in the environment reviewers can gate."""
    assert deliver["needs"] == "prepare"
    assert deliver["environment"] == "variancelens-delivery"
    assert deliver["concurrency"] == {"group": "variancelens-delivery", "cancel-in-progress": False}
    # Status after the report may fail (exit 1 or 2) without holding the report back; a cancelled run never sends.
    assert deliver["if"] == "${{ !cancelled() && needs.prepare.outputs.prepared_at != '' }}"
    outputs = workflow["jobs"]["prepare"]["outputs"]
    assert outputs["prepared_at"] == "${{ steps.prepared.outputs.prepared_at }}"
    assert outputs["month"] == "${{ steps.month.outputs.month }}"
    assert outputs["mode"] == "${{ steps.plan.outputs.mode }}"
    notifying = [
        (job_name, step.get("name"))
        for job_name, job in workflow["jobs"].items()
        for step in job["steps"]
        for argv in commands(step.get("run", ""))
        if argv[0] == "notify"
    ]
    assert notifying == [("deliver", "Notify")]
    assert "GEMINI_API_KEY" not in deliver["env"] and "LLM_MODEL" not in deliver["env"]  # delivery calls no model


def test_delivery_checks_the_approval_window_ac_req_013_7(steps: dict[str, Any], deliver: dict[str, Any]) -> None:
    """AC-REQ-013-7: notify gets the preparation time and the window; the report files come from prepare."""
    named = by_name(deliver)
    assert list(named) == [
        CHECKOUT,
        SETUP_UV,
        "Install",
        "Download prepared report",
        "Notify",
        "Save delivery and step logs",
        "Upload delivery logs",
        "Alert on delivery failure",
    ]
    (argv,) = commands(named["Notify"]["run"])
    assert argv == ["notify", "--month", "$MONTH", "--prepared-at", "$PREPARED_AT", "--max-age-hours", "$MAX_AGE_HOURS"]
    env = named["Notify"]["env"]
    assert env["PREPARED_AT"] == "${{ needs.prepare.outputs.prepared_at }}"
    assert env["MAX_AGE_HOURS"] == "${{ vars.VARIANCELENS_APPROVAL_MAX_AGE_HOURS || '72' }}"
    uploaded = steps["Upload outputs and logs"]["with"]["name"]
    downloaded = named["Download prepared report"]["with"]["name"]
    assert downloaded == uploaded.replace("steps.plan.outputs.mode", "needs.prepare.outputs.mode")
    mark = steps["Mark report prepared"]["run"]
    assert "date -u +%Y-%m-%dT%H:%M:%SZ" in mark and "$GITHUB_OUTPUT" in mark
    # Cache keys are immutable: prepare already saved under the run id, so delivery saves under its own key,
    # which the next run's restore prefix still finds.
    save = named["Save delivery and step logs"]
    assert save["with"]["key"] == "variancelens-logs-${{ github.run_id }}-deliver"
    assert save["with"]["key"].startswith(steps["Restore delivery and step logs"]["with"]["restore-keys"])
    assert named["Alert on delivery failure"]["if"] == "failure()"


# --------------------------------------------------------------------------- AC-NFR-001-6
def test_every_action_is_a_reviewed_node24_version_ac_nfr_001_6() -> None:
    """AC-NFR-001-6: every `uses:` in every workflow is the reviewed version in ACTIONS, and nothing else."""
    used = set()
    for path in sorted(WORKFLOW.parent.glob("*.yml")):
        for job_name, job in load(path)["jobs"].items():
            for step in job["steps"]:
                if "uses" not in step:
                    continue
                action, _, ref = step["uses"].partition("@")
                assert ACTIONS.get(action) == ref, f"{path.name} {job_name}: {step['uses']} is not a reviewed version"
                used.add(action)
    assert used == set(ACTIONS)  # no stale entry: every reviewed action is still used
    assert re.fullmatch(r"[0-9a-f]{40}", ACTIONS["astral-sh/setup-uv"])  # a commit, never a movable tag
