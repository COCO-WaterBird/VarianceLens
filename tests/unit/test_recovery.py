"""REQ-016 Error handling and recovery: retry policy, retried delivery, atomic outputs, clean failures.

No test waits: ``retry.sleep`` is replaced by the ``retry_waits`` recorder
(tests/unit/conftest.py). No test reaches Slack or SMTP: ``requests.post``
and ``smtplib.SMTP`` are replaced by scripted fakes.
"""

from __future__ import annotations

import json
import logging
import shutil
import smtplib
from pathlib import Path
from typing import Any

import pytest
import requests

from variancelens import files, pipeline
from variancelens.config import DELIVERY_FILE, Settings
from variancelens.ingest.load import load_sample
from variancelens.report import notify as notify_module
from variancelens.report.monthly import build_report
from variancelens.report.notify import notify, post_slack, send_alert, send_email
from variancelens.report.retry import (
    DeliveryError,
    RetryPolicy,
    TransientDeliveryError,
    deliver,
    load_retry_policy,
)
from variancelens.report.showback import write_showback
from variancelens.transform.models import build_models, require_tables
from variancelens.warehouse import DuckDBWarehouse

HOOK = "https://hooks.slack.com/services/T0000/B0000/SECRETTOKEN123"
EMAIL = dict(smtp_host="smtp.example.com", email_to="finance@example.com")
POLICY = RetryPolicy("test", max_attempts=3, base_delay_seconds=1, max_delay_seconds=30)


class ScriptedPost:
    """``requests.post`` stand-in answering each call with the next scripted status code or exception."""

    def __init__(self, *script: int | Exception, headers: dict[str, str] | None = None) -> None:
        self.script, self.headers, self.calls = list(script), headers or {}, 0

    def __call__(self, url: str, json: dict[str, Any], timeout: int) -> Any:
        step = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(step, Exception):
            raise step
        return type("Response", (), {"status_code": step, "text": f"status {step}", "headers": self.headers})()


class ScriptedSMTP:
    """``smtplib.SMTP`` stand-in: each session raises the next scripted error on login, or sends."""

    script: list[Exception | None] = []
    sent = 0

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.step = ScriptedSMTP.script.pop(0) if ScriptedSMTP.script else None

    def __enter__(self) -> ScriptedSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self) -> None:
        if self.step:
            raise self.step

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, msg: Any) -> None:
        ScriptedSMTP.sent += 1


@pytest.fixture()
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[ScriptedSMTP]:
    ScriptedSMTP.script, ScriptedSMTP.sent = [], 0
    monkeypatch.setattr(notify_module.smtplib, "SMTP", ScriptedSMTP)
    return ScriptedSMTP


@pytest.fixture(scope="module")
def reports(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A verified 2026-11 report built from the sample."""
    out = tmp_path_factory.mktemp("req016")
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    build_report(wh, "2026-11", Settings(llm_model="offline"), out_dir=out / "out", runs_dir=out / "runs")
    wh.close()
    return out / "out"


@pytest.fixture()
def out_dir(reports: Path, tmp_path: Path) -> Path:
    out = tmp_path / "out"
    shutil.copytree(reports, out)
    return out


# --------------------------------------------------------------------------- AC-REQ-016-1
def test_committed_policy_and_backoff_ac_req_016_1() -> None:
    """AC-REQ-016-1: 3 attempts; waits 1 s then 2 s; Retry-After honoured up to the 30 s cap."""
    policy = load_retry_policy()
    assert (policy.version, policy.max_attempts, policy.base_delay_seconds, policy.max_delay_seconds) == ("1", 3, 1, 30)
    assert [policy.delay(n) for n in (1, 2, 3, 6)] == [1, 2, 4, 30]
    assert (policy.delay(1, retry_after=7), policy.delay(1, retry_after=120)) == (7, 30)


@pytest.mark.parametrize(
    ("retry", "error"),
    [
        ({"base_delay_seconds": 1, "max_delay_seconds": 30}, "retry.max_attempts is missing"),
        ({"max_attempts": 0, "base_delay_seconds": 1, "max_delay_seconds": 30}, "retry.max_attempts = 0"),
        ({"max_attempts": 2.5, "base_delay_seconds": 1, "max_delay_seconds": 30}, "retry.max_attempts = 2.5"),
        ({"max_attempts": True, "base_delay_seconds": 1, "max_delay_seconds": 30}, "retry.max_attempts = True"),
        ({"max_attempts": 3, "base_delay_seconds": -1, "max_delay_seconds": 30}, "retry.base_delay_seconds"),
        ({"max_attempts": 3, "base_delay_seconds": 5, "max_delay_seconds": 2}, "retry.max_delay_seconds"),
        ({"max_attempts": 3, "base_delay_seconds": "1", "max_delay_seconds": 30}, "retry.base_delay_seconds = '1'"),
    ],
)
def test_invalid_policies_are_refused_ac_req_016_1(tmp_path: Path, retry: dict[str, Any], error: str) -> None:
    import yaml

    path = tmp_path / "delivery.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "retry": retry}), encoding="utf-8")
    with pytest.raises(ValueError, match=error.replace(".", r"\.")):
        load_retry_policy(path)
    assert DELIVERY_FILE.name == "delivery.yaml"


@pytest.mark.parametrize(
    ("answer", "transient"),
    [
        (429, True),
        (500, True),
        (503, True),
        (400, False),
        (403, False),
        (404, False),
        (requests.Timeout("read timed out"), True),
        (requests.ConnectionError(f"Max retries exceeded with url: {HOOK}"), True),
        (requests.exceptions.InvalidURL("bad url"), False),
    ],
)
def test_slack_errors_are_classified_ac_req_016_1(
    monkeypatch: pytest.MonkeyPatch, answer: int | Exception, transient: bool
) -> None:
    monkeypatch.setattr(notify_module.requests, "post", ScriptedPost(answer, headers={"Retry-After": "7"}))
    with pytest.raises(DeliveryError) as raised:
        post_slack(HOOK, "text")
    assert isinstance(raised.value, TransientDeliveryError) is transient
    assert HOOK not in str(raised.value)
    if answer == 429:
        assert raised.value.retry_after == 7


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (smtplib.SMTPServerDisconnected("connection unexpectedly closed"), True),
        (smtplib.SMTPConnectError(421, b"service not available"), True),
        (smtplib.SMTPResponseException(451, b"local error in processing"), True),
        (TimeoutError("timed out"), True),
        (ConnectionRefusedError(61, "connection refused"), True),
        (smtplib.SMTPAuthenticationError(535, b"authentication failed"), False),
        (smtplib.SMTPResponseException(554, b"transaction failed"), False),
        (smtplib.SMTPNotSupportedError("STARTTLS extension not supported"), False),
    ],
)
def test_smtp_errors_are_classified_ac_req_016_1(smtp: type[ScriptedSMTP], error: Exception, transient: bool) -> None:
    smtp.script = [error]
    with pytest.raises(DeliveryError) as raised:
        send_email(Settings(**EMAIL), "subject", "text")
    assert isinstance(raised.value, TransientDeliveryError) is transient


def test_deliver_retries_only_transient_errors_ac_req_016_1(retry_waits: list[float]) -> None:
    calls: list[int] = []

    def flaky() -> None:
        calls.append(1)
        if len(calls) < 3:
            raise TransientDeliveryError("busy", retry_after=None if len(calls) == 1 else 5)

    assert deliver(flaky, POLICY, "test") == 3
    assert retry_waits == [1, 5]

    def broken() -> None:
        raise DeliveryError("HTTP 400")

    with pytest.raises(DeliveryError) as raised:
        deliver(broken, POLICY, "test")
    assert (raised.value.attempts, str(raised.value)) == (1, "HTTP 400")


# --------------------------------------------------------------------------- AC-REQ-016-2
def records(runs: Path) -> list[dict[str, Any]]:
    path = runs / "notifications.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


@pytest.mark.parametrize(
    ("script", "result", "attempts", "waits"),
    [
        ((503, 200), "sent", 2, [1]),
        ((429, 200), "sent", 2, [7]),
        ((400,), "failed", 1, []),
        ((requests.Timeout("t"), requests.Timeout("t"), requests.Timeout("t")), "failed", 3, [1, 2]),
    ],
)
def test_notify_retries_transient_failures_ac_req_016_2(
    out_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    retry_waits: list[float],
    script: tuple[int | Exception, ...],
    result: str,
    attempts: int,
    waits: list[float],
) -> None:
    post = ScriptedPost(*script, headers={"Retry-After": "7"} if script[0] == 429 else None)
    monkeypatch.setattr(notify_module.requests, "post", post)
    summary = notify(Settings(slack_webhook_url=HOOK), "2026-11", out_dir, tmp_path / "runs")
    (channel,) = summary["channels"]
    assert (channel["result"], channel["attempts"], post.calls, retry_waits) == (result, attempts, attempts, waits)
    assert len(records(tmp_path / "runs")) == (1 if result == "sent" else 0)
    if attempts == 3:
        assert channel["error"] == "Slack webhook unreachable (Timeout) (gave up after 3 attempts)"


def test_rerun_after_an_outage_sends_only_what_failed_ac_req_016_2(
    out_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, smtp: type[ScriptedSMTP], capsys: Any
) -> None:
    """AC-REQ-016-2: Slack down (3 timeouts), email sent, exit 1; Slack back: rerun sends Slack only."""
    runs = tmp_path / "runs"
    args = ["notify", "--month", "2026-11", "--out-dir", str(out_dir), "--runs-dir", str(runs)]
    monkeypatch.setenv("SLACK_WEBHOOK_URL", HOOK)
    monkeypatch.setenv("SMTP_HOST", EMAIL["smtp_host"])
    monkeypatch.setenv("EMAIL_TO", EMAIL["email_to"])
    monkeypatch.setattr(notify_module.requests, "post", ScriptedPost(requests.ConnectionError(f"down: {HOOK}")))
    assert pipeline.main(args) == pipeline.EXIT_ERROR
    first = json.loads(capsys.readouterr().out)
    assert [(c["channel"], c["result"], c["attempts"]) for c in first["channels"]] == [
        ("slack", "failed", 3),
        ("email", "sent", 1),
    ]
    assert HOOK not in json.dumps(first)
    monkeypatch.setattr(notify_module.requests, "post", ScriptedPost(200))
    assert pipeline.main(args) == pipeline.EXIT_OK
    second = json.loads(capsys.readouterr().out)
    assert [(c["channel"], c["result"]) for c in second["channels"]] == [
        ("slack", "sent"),
        ("email", "skipped_already_sent"),
    ]
    assert sorted(r["channel"] for r in records(runs)) == ["email", "slack"]
    assert smtp.sent == 1


def test_alert_retries_and_never_changes_the_exit_code_ac_req_016_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, retry_waits: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", HOOK)
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    post = ScriptedPost(503)
    monkeypatch.setattr(notify_module.requests, "post", post)
    caplog.set_level(logging.INFO)
    args = ["report", "--month", "2026-11", "--model", "offline-faulty", "--out-dir", str(tmp_path / "out")]
    assert pipeline.main([*args, "--runs-dir", str(tmp_path / "runs")]) == pipeline.EXIT_OK
    assert (post.calls, retry_waits) == (3, [1, 2])
    assert "alert delivery to Slack failed: Slack webhook returned HTTP 503: status 503 (gave up after 3 attempts)" in (
        caplog.text
    )
    assert HOOK not in caplog.text


def test_alert_goes_out_once_with_a_broken_policy_ac_req_016_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = tmp_path / "delivery.yaml"
    broken.write_text("version: 2\nretry: {max_attempts: 0, base_delay_seconds: 1, max_delay_seconds: 30}\n")
    monkeypatch.setattr(notify_module, "load_retry_policy", lambda: load_retry_policy(broken))
    post = ScriptedPost(200)
    monkeypatch.setattr(notify_module.requests, "post", post)
    assert send_alert(Settings(alert_slack_webhook_url=HOOK), "2026-11 report failed", "details") == ["slack"]
    assert post.calls == 1
    assert "retry.max_attempts = 0" in caplog.text and "sending the alert once without retries" in caplog.text


# --------------------------------------------------------------------------- AC-REQ-016-3
class FailOnWrite:
    """Make the n-th temporary write fail half-way (disk full), after writing part of the text."""

    def __init__(self, fail_on: int) -> None:
        self.fail_on, self.count, self.real = fail_on, 0, files._write_temp

    def __call__(self, temp: Path, text: str) -> None:
        self.count += 1
        if self.count == self.fail_on:
            temp.write_text(text[: len(text) // 2], encoding="utf-8")
            raise OSError(28, "No space left on device")
        self.real(temp, text)


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}


def test_write_files_atomic_is_all_or_nothing_ac_req_016_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = tmp_path / "a.md", tmp_path / "a.json"
    files.write_files_atomic({a: "old md", b: "old json"})
    monkeypatch.setattr(files, "_write_temp", FailOnWrite(2))
    with pytest.raises(OSError, match="No space left"):
        files.write_files_atomic({a: "new md", b: "new json"})
    assert snapshot(tmp_path) == {"a.json": b"old json", "a.md": b"old md"}
    monkeypatch.undo()
    files.write_files_atomic({a: "new md", b: "new json"})
    assert snapshot(tmp_path) == {"a.json": b"new json", "a.md": b"new md"}


@pytest.fixture(scope="module")
def sample_wh():
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    yield wh
    wh.close()


def test_failed_report_write_keeps_the_previous_pair_ac_req_016_3(
    sample_wh: DuckDBWarehouse, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-REQ-016-3: the .json write fails: the previous .md and .json stay, no temp file; a rerun writes both."""
    out, runs = tmp_path / "out", tmp_path / "runs"
    first = build_report(sample_wh, "2026-11", Settings(llm_model="offline"), out_dir=out, runs_dir=runs)
    before = snapshot(out)
    monkeypatch.setattr(files, "_write_temp", FailOnWrite(2))
    with pytest.raises(OSError):
        build_report(sample_wh, "2026-11", Settings(llm_model="offline-faulty"), out_dir=out, runs_dir=runs)
    assert snapshot(out) == before
    assert [p.name for p in runs.glob("run_*.json")] == [f"run_{first.run_id}.json"]
    monkeypatch.undo()
    again = build_report(sample_wh, "2026-11", Settings(llm_model="offline-faulty"), out_dir=out, runs_dir=runs)
    report = json.loads((out / "report_2026-11.json").read_text(encoding="utf-8"))
    assert (report["run_id"], report["status"]) == (again.run_id, "fallback")
    assert "Data-only report" in (out / "report_2026-11.md").read_text(encoding="utf-8")
    assert sorted(p.name for p in out.iterdir()) == ["report_2026-11.json", "report_2026-11.md"]


def test_failed_showback_and_outbox_writes_leave_nothing_half_written_ac_req_016_3(
    sample_wh: DuckDBWarehouse, out_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    showback_dir = tmp_path / "showback"
    monkeypatch.setattr(files, "_write_temp", FailOnWrite(1))
    with pytest.raises(OSError):
        write_showback(sample_wh, "2026-11", showback_dir)
    assert list(showback_dir.iterdir()) == []
    before = snapshot(out_dir)
    monkeypatch.setattr(files, "_write_temp", FailOnWrite(1))
    with pytest.raises(OSError):
        notify(Settings(), "2026-11", out_dir, tmp_path / "runs")
    assert snapshot(out_dir) == before  # no outbox, no temp file
    monkeypatch.undo()
    write_showback(sample_wh, "2026-11", showback_dir)
    assert sorted(p.name for p in showback_dir.iterdir()) == ["showback_2026-11.json", "showback_2026-11.md"]


# --------------------------------------------------------------------------- AC-REQ-016-4
@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["variance"], "variance for 2026-11 failed"),
        (["report"], "report for 2026-11 failed"),
        (["showback"], "showback for 2026-11 failed"),
        (["ai-spend"], "AI spend for 2026-11 failed"),
    ],
)
def test_commands_fail_cleanly_without_tables_ac_req_016_4(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: Any,
    command: list[str],
    message: str,
) -> None:
    """AC-REQ-016-4: empty warehouse: exit 1, one error naming the month and `make rebuild`, no file, no traceback."""
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "empty.duckdb"))
    post = ScriptedPost(200)
    monkeypatch.setattr(notify_module.requests, "post", post)
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", HOOK)
    out = tmp_path / "out"
    extra = ["--out-dir", str(out)] if command[0] in ("report", "showback") else []
    if command[0] == "report":
        extra += ["--runs-dir", str(tmp_path / "runs")]
    if command[0] == "ai-spend":
        extra += ["--usage-log", str(tmp_path / "none.jsonl")]
    caplog.set_level(logging.INFO)
    assert pipeline.main([*command, "--month", "2026-11", *extra]) == pipeline.EXIT_ERROR
    assert capsys.readouterr().out == ""
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and r.name == "variancelens.pipeline"]
    assert len(errors) == 1
    assert message in errors[0].getMessage() and "make rebuild" in errors[0].getMessage()
    assert "Traceback" not in caplog.text
    assert not out.exists() or list(out.iterdir()) == []
    assert post.calls == (1 if command[0] == "report" else 0)  # only the report sends an alert
    if command[0] == "report":
        assert "docs/runbook.md section 1" in caplog.text


def test_require_tables_names_what_is_missing_ac_req_016_4(sample_wh: DuckDBWarehouse) -> None:
    require_tables(sample_wh)  # a rebuilt warehouse passes
    empty = DuckDBWarehouse(":memory:")
    with pytest.raises(LookupError, match=r"20 warehouse table\(s\) missing in dataset variancelens: raw_focus_bil"):
        require_tables(empty)
    empty.close()


def test_exit_codes_are_unchanged_ac_req_016_4() -> None:
    assert (pipeline.EXIT_OK, pipeline.EXIT_ERROR, pipeline.EXIT_DQ) == (0, 1, 2)
