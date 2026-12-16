"""REQ-015 Workflow monitoring: a step record per command run, source coverage, and the status command.

Every test uses its own DuckDB file and step log; the committed sample gives
the expected counts (data/sample/: 161 FOCUS lines, 5 GCP export lines and 5
budget rows for 2026-11, no correction among them).
"""

from __future__ import annotations

import csv
import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from variancelens import pipeline
from variancelens.config import SAMPLE_DIR, step_log_path
from variancelens.schemas import validator
from variancelens.warehouse import DuckDBWarehouse

HOOK = "https://hooks.slack.com/services/T0000/B0000/SECRETTOKEN123"
MONTH = "2026-11"


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A DuckDB file rebuilt from the sample (copied by each test that changes it)."""
    path = tmp_path_factory.mktemp("req015") / "built.duckdb"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("VARIANCELENS_BACKEND", "duckdb")
        mp.setenv("VARIANCELENS_DUCKDB_PATH", str(path))
        mp.setenv("VARIANCELENS_STEP_LOG", str(path.parent / "fixture_steps.jsonl"))
        assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    return path


class Env:
    """One test's warehouse file, step log and output folders, with a CLI runner."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, db: Path | None = None) -> None:
        self.tmp, self.capsys = tmp, capsys
        self.db = tmp / "local.duckdb"
        if db is not None:
            shutil.copy(db, self.db)
        self.log = tmp / "steps.jsonl"
        monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
        monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(self.db))
        monkeypatch.setenv("VARIANCELENS_STEP_LOG", str(self.log))
        monkeypatch.setenv("LLM_MODEL", "offline")

    def run(self, *argv: str) -> tuple[int, str]:
        extra: list[str] = []
        if argv[0] in ("report", "notify"):
            extra = ["--out-dir", str(self.tmp / "out"), "--runs-dir", str(self.tmp / "runs")]
        elif argv[0] == "showback":
            extra = ["--out-dir", str(self.tmp / "out")]
        elif argv[0] == "ai-spend":
            extra = ["--usage-log", str(self.tmp / "no_usage.jsonl")]
        code = pipeline.main([*argv, *extra])
        return code, self.capsys.readouterr().out

    def status(self, month: str = MONTH) -> tuple[int, dict[str, Any]]:
        code, out = self.run("status", "--month", month)
        return code, json.loads(out)

    def records(self) -> list[dict[str, Any]]:
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, built: Path) -> Env:
    return Env(tmp_path, monkeypatch, capsys, built)


@pytest.fixture()
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> Env:
    return Env(tmp_path, monkeypatch, capsys)


def sample_copy(tmp: Path, keep_focus_row=lambda row: True, edit_focus_row=lambda row: row) -> Path:
    """data/sample/ copied to ``tmp``, FOCUS rows filtered or edited (a broken or late delivery)."""
    folder = tmp / "sample"
    shutil.copytree(SAMPLE_DIR, folder)
    path = folder / "focus_billing.csv"
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields, rows = reader.fieldnames, [edit_focus_row(dict(r)) for r in reader if keep_focus_row(r)]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return folder


def errors(name: str, document: Any) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator(name).iter_errors(document)]


def step(status: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in status["steps"] if s["step"] == name)


# --------------------------------------------------------------------------- AC-REQ-015-1
def test_every_command_run_appends_one_record_ac_req_015_1(env: Env) -> None:
    """AC-REQ-015-1: seven commands -> seven valid records, in order, with month, times, outcome and backend."""
    for argv in (
        ("rebuild",),
        ("variance", "--month", MONTH),
        ("report", "--month", MONTH),
        ("showback", "--month", MONTH),
        ("ai-spend", "--month", MONTH),
        ("notify", "--month", MONTH),
        ("evals", "--model", "offline"),
    ):
        assert env.run(*argv)[0] == pipeline.EXIT_OK, argv
    records = env.records()
    assert [(r["step"], r["report_month"]) for r in records] == [
        ("rebuild", None),
        ("variance", MONTH),
        ("report", MONTH),
        ("showback", MONTH),
        ("ai-spend", MONTH),
        ("notify", MONTH),
        ("evals", None),
    ]
    for r in records:
        assert errors("step_record", r) == []
        assert (r["status"], r["exit_code"], r["error"], r["backend"]) == ("ok", 0, None, "duckdb")
        assert r["started_at"] <= r["finished_at"] and r["duration_seconds"] >= 0
    assert len({r["run_id"] for r in records}) == 7


def test_status_is_not_recorded_ac_req_015_1(env: Env) -> None:
    env.status()
    assert env.records() == []


def test_blocked_run_records_its_own_error_line_ac_req_015_1(tmp_path: Path, empty: Env) -> None:
    """AC-REQ-015-1: exit 2 -> blocked, and the error is the command's line, not the first check's."""
    broken = sample_copy(
        tmp_path, edit_focus_row=lambda r: {**r, "ServiceName": ""} if r["x_LineId"] == "L000001" else r
    )
    assert empty.run("rebuild", "--sample-dir", str(broken))[0] == pipeline.EXIT_DQ
    assert empty.run("variance", "--month", MONTH)[0] == pipeline.EXIT_DQ
    rebuild, variance = empty.records()
    assert (rebuild["status"], rebuild["exit_code"]) == ("blocked", 2)
    assert rebuild["error"] == ("blocking checks failed: staging_key_fields_not_null (see docs/runbook.md section 2)")
    assert variance["error"] == (
        "blocking checks failed: staging_key_fields_not_null; no variance is reported (docs/runbook.md section 2)"
    )


def test_failed_run_records_the_error_ac_req_015_1(empty: Env) -> None:
    """AC-REQ-015-1: exit 1 -> error with the command's own line (the alert line that follows is not chosen)."""
    assert empty.run("report", "--month", MONTH)[0] == pipeline.EXIT_ERROR
    (record,) = empty.records()
    assert (record["status"], record["exit_code"]) == ("error", 1)
    assert record["error"].startswith(
        "report for 2026-11 failed: 22 warehouse table(s) missing in dataset variancelens: raw_focus_billing, "
    )


def test_bad_settings_are_recorded_without_a_backend_ac_req_015_1(empty: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "bigquery")
    monkeypatch.setenv("GCP_PROJECT_ID", "")
    assert empty.run("rebuild")[0] == pipeline.EXIT_ERROR
    (record,) = empty.records()
    assert (record["step"], record["status"], record["backend"]) == ("rebuild", "error", None)
    assert record["error"].startswith("bad setting: VARIANCELENS_BACKEND=bigquery needs GCP_PROJECT_ID")
    assert errors("step_record", record) == []


def test_errors_are_redacted_and_bounded_ac_req_015_1(empty: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", HOOK)

    def leaky(args: Any, settings: Any) -> int:
        logging.getLogger("variancelens.pipeline").error("could not post to %s %s", HOOK, "x" * 2000)
        return pipeline.EXIT_ERROR

    monkeypatch.setattr(pipeline, "_command", leaky)
    assert empty.run("variance", "--month", MONTH)[0] == pipeline.EXIT_ERROR
    (record,) = empty.records()
    assert HOOK not in record["error"] and record["error"].startswith("could not post to [redacted] xxx")
    assert len(record["error"]) == 500 and record["error"].endswith("...")
    assert errors("step_record", record) == []


def test_unexpected_exception_is_recorded_then_raised_ac_req_015_1(empty: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(args: Any, settings: Any) -> int:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(pipeline, "_command", crash)
    with pytest.raises(RuntimeError, match="disk on fire"):
        empty.run("showback", "--month", MONTH)
    (record,) = empty.records()
    assert (record["status"], record["exit_code"], record["error"]) == (
        "error",
        1,
        "unexpected RuntimeError: disk on fire",
    )


def test_unwritable_step_log_never_changes_the_exit_code_ac_req_015_1(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = env.tmp / "a_file"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("VARIANCELENS_STEP_LOG", str(blocker / "steps.jsonl"))
    assert env.run("variance", "--month", MONTH)[0] == pipeline.EXIT_OK
    assert "step log steps.jsonl not written" in caplog.text


def test_step_log_path_default_and_override(tmp_path: Path) -> None:
    assert step_log_path({}, env_file=None).parts[-3:] == ("runs", "variancelens", "steps.jsonl")
    assert step_log_path({"VARIANCELENS_STEP_LOG": str(tmp_path / "s.jsonl")}, env_file=None) == tmp_path / "s.jsonl"


# --------------------------------------------------------------------------- AC-REQ-015-2
def test_sources_of_a_complete_month_ac_req_015_2(env: Env) -> None:
    """AC-REQ-015-2: the sample's three sources hold 2026-11 in full."""
    _, status = env.status()
    sources = {s["table_name"]: s for s in status["sources"]}
    assert sorted(sources) == ["raw_budget", "raw_focus_billing", "raw_gcp_billing_export"]
    focus, gcp, budget = sources["raw_focus_billing"], sources["raw_gcp_billing_export"], sources["raw_budget"]
    assert (focus["source_file"], focus["rows_loaded"], focus["lines_in_month"]) == (
        "data/sample/focus_billing.csv",
        646,
        161,
    )
    assert (focus["first_charge_date"], focus["last_charge_date"], focus["status"]) == (
        "2026-11-01",
        "2026-11-30",
        "ok",
    )
    assert (gcp["rows_loaded"], gcp["lines_in_month"], gcp["status"]) == (17, 5, "ok")
    assert (budget["rows_loaded"], budget["lines_in_month"], budget["status"]) == (20, 5, "ok")
    assert (budget["first_charge_date"], budget["last_charge_date"]) == (None, None)
    assert focus["loaded_at"].endswith("+00:00")


def test_late_delivery_is_partial_and_a_warning_ac_req_015_2(tmp_path: Path, empty: Env) -> None:
    """AC-REQ-015-2: FOCUS charges after 2026-11-19 not delivered -> partial, ending 2026-11-19; still exit 0."""
    late = sample_copy(tmp_path, keep_focus_row=lambda r: r["ChargePeriodEnd"] <= "2026-11-20T00:00:00Z")
    assert empty.run("rebuild", "--sample-dir", str(late))[0] == pipeline.EXIT_OK
    code, status = empty.status()
    focus = next(s for s in status["sources"] if s["table_name"] == "raw_focus_billing")
    assert (focus["first_charge_date"], focus["last_charge_date"], focus["status"]) == (
        "2026-11-01",
        "2026-11-19",
        "partial",
    )
    assert (
        "raw_focus_billing: charges for 2026-11 cover 2026-11-01 to 2026-11-19 only, not the whole billing period"
        in (status["warnings"])
    )
    assert (code, status["healthy"]) == (pipeline.EXIT_OK, True)


def test_month_without_billing_lines_is_a_data_problem_ac_req_015_2(env: Env) -> None:
    code, status = env.status("2026-12")
    assert code == status["exit_code"] == pipeline.EXIT_DQ
    assert [s["status"] for s in status["sources"]] == ["missing_data"] * 3
    assert status["problems"] == ["no billing lines for 2026-12 in any source"]
    assert status["next_action"] == "load the billing files for 2026-12 into data/sample/, then `make rebuild`"


# --------------------------------------------------------------------------- AC-REQ-015-3
def test_a_complete_monthly_close_is_healthy_ac_req_015_3(env: Env) -> None:
    """AC-REQ-015-3: rebuild, report, showback, notify all ok -> exit 0, nothing due; status changes nothing."""
    for argv in (
        ("rebuild",),
        ("report", "--month", MONTH),
        ("showback", "--month", MONTH),
        ("notify", "--month", MONTH),
    ):
        assert env.run(*argv)[0] == pipeline.EXIT_OK
    log_before = env.log.read_bytes()
    code, status = env.status()
    assert (code, status["healthy"], status["problems"], status["next_action"]) == (0, True, [], None)
    assert [(s["step"], s["last_status"]) for s in status["steps"]] == [
        ("rebuild", "ok"),
        ("variance", "not_run"),
        ("report", "ok"),
        ("showback", "ok"),
        ("ai-spend", "not_run"),
        ("forecast", "not_run"),
        ("notify", "ok"),
        ("evals", "not_run"),
    ]
    assert status["checks"]["run"] and status["checks"]["failed_errors"] == []
    assert status["step_log"] == {"file": "steps.jsonl", "records": 4, "unreadable_lines": 0}
    assert errors("workflow_status", status) == []
    assert str(env.tmp) not in json.dumps(status)
    assert env.log.read_bytes() == log_before  # read-only
    wh = DuckDBWarehouse(env.db)
    assert wh.query(f"SELECT COUNT(*) FROM {wh.table('stg_billing')}")[0][0] == 663
    wh.close()


def test_a_due_step_is_the_next_action_but_not_a_problem_ac_req_015_3(env: Env) -> None:
    env.run("rebuild")
    code, status = env.status()
    assert (code, status["healthy"]) == (0, True)
    assert status["next_action"] == "run `python -m variancelens report --month 2026-11`"


def test_a_failed_step_until_it_is_rerun_ac_req_015_3(empty: Env) -> None:
    """AC-REQ-015-3: report failed (no tables), then rebuild -> exit 1 naming the rerun; a good report clears it."""
    assert empty.run("report", "--month", MONTH)[0] == pipeline.EXIT_ERROR
    assert empty.run("rebuild")[0] == pipeline.EXIT_OK
    code, status = empty.status()
    assert (code, status["healthy"]) == (pipeline.EXIT_ERROR, False)
    assert status["problems"][0].startswith("last report run error (exit 1): report for 2026-11 failed: 22 warehouse")
    assert status["next_action"] == (
        "rerun `python -m variancelens report --month 2026-11` once the cause is fixed (docs/runbook.md section 14)"
    )
    assert empty.run("report", "--month", MONTH)[0] == pipeline.EXIT_OK
    code, status = empty.status()
    assert (code, status["problems"], step(status, "report")["last_status"]) == (0, [], "ok")
    assert status["next_action"] == "run `python -m variancelens showback --month 2026-11`"


def test_blocking_check_exits_2_ac_req_015_3(tmp_path: Path, empty: Env) -> None:
    broken = sample_copy(
        tmp_path, edit_focus_row=lambda r: {**r, "ServiceName": ""} if r["x_LineId"] == "L000001" else r
    )
    empty.run("rebuild", "--sample-dir", str(broken))
    code, status = empty.status()
    assert code == pipeline.EXIT_DQ
    assert status["checks"]["failed_errors"] == ["staging_key_fields_not_null"]
    assert status["problems"][0] == "blocking checks failed: staging_key_fields_not_null"
    assert status["problems"][1].startswith("last rebuild run blocked (exit 2)")
    assert status["next_action"] == (
        "fix the data behind the failed checks, then `make rebuild` (docs/runbook.md section 2)"
    )


def test_missing_tables_exit_1_ac_req_015_3(empty: Env) -> None:
    code, status = empty.status()
    assert code == pipeline.EXIT_ERROR
    assert (status["warehouse"]["tables_present"], status["sources"], status["checks"]["run"]) == (False, [], False)
    assert status["problems"][0].startswith("22 warehouse table(s) missing in dataset variancelens")
    assert status["next_action"] == "run `make rebuild` (docs/runbook.md section 1)"
    assert errors("workflow_status", status) == []


def test_unreadable_log_line_is_a_warning_ac_req_015_3(env: Env) -> None:
    env.run("rebuild")
    with env.log.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    code, status = env.status()
    assert code == 0
    assert "1 line(s) of steps.jsonl could not be read" in status["warnings"]
    assert status["step_log"] == {"file": "steps.jsonl", "records": 1, "unreadable_lines": 1}
