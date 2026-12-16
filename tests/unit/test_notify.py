"""REQ-013 Stakeholder notifications: owners, message, channels, dry run, no repeats, alerts.

No test reaches Slack or an SMTP server: ``requests.post`` and ``smtplib.SMTP``
are replaced with recorders. The reports are built from SQL on the committed
sample with the offline models (verified) and offline-faulty (data only).
"""

from __future__ import annotations

import copy
import json
import logging
import shutil
import smtplib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests

from variancelens import pipeline
from variancelens.config import Settings
from variancelens.explain.verify import extract_figures, fact_numbers, matches_any
from variancelens.ingest.load import load_sample
from variancelens.report import notify as notify_module
from variancelens.report.monthly import build_report
from variancelens.report.notify import (
    ApprovalExpired,
    ReportFileError,
    build_message,
    check_approval_window,
    load_report,
    notify,
    redact,
    send_alert,
)
from variancelens.report.owners import OwnerError, load_owners
from variancelens.schemas import validator
from variancelens.transform.models import build_models
from variancelens.warehouse import DuckDBWarehouse

HOOK = "https://hooks.slack.com/services/T0000/B0000/SECRETTOKEN123"
ALERT_HOOK = "https://hooks.slack.com/services/T0000/B9999/ALERTSECRET456"
PASSWORD = "smtp-pass-SECRET-789"
SLACK = Settings(slack_webhook_url=HOOK)
EMAIL = Settings(smtp_host="smtp.example.com", email_to="finance@example.com", smtp_user="bot", smtp_password=PASSWORD)
BOTH = Settings(
    slack_webhook_url=HOOK, smtp_host="smtp.example.com", email_to="finance@example.com", smtp_user="bot",
    smtp_password=PASSWORD,
)  # fmt: skip


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Verified and data-only reports for 2026-11, and the sample's identifiers."""
    tmp = tmp_path_factory.mktemp("req013")
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    for name, model in (("verified", "offline"), ("fallback", "offline-faulty")):
        build_report(wh, "2026-11", Settings(llm_model=model), out_dir=tmp / name, runs_dir=tmp / f"{name}-runs")
    stg = wh.table("stg_billing")
    ids = {
        value
        for column in ("line_id", "billing_account_id", "sub_account_id", "resource_id", "tags")
        for (value,) in wh.query(f"SELECT DISTINCT {column} FROM {stg} WHERE {column} IS NOT NULL")
    }
    wh.close()
    return {"dir": tmp, "ids": ids}


@pytest.fixture()
def out_dir(sample: dict[str, Any], tmp_path: Path) -> Path:
    """A fresh copy of the verified report (tests write outboxes next to it)."""
    out = tmp_path / "out"
    shutil.copytree(sample["dir"] / "verified", out)
    return out


def use_fallback(sample: dict[str, Any], out: Path) -> None:
    shutil.copy(sample["dir"] / "fallback" / "report_2026-11.json", out / "report_2026-11.json")


class FakePost:
    """Stands in for ``requests.post``: records calls; answers with the given status or raises."""

    def __init__(self, status: int = 200, raise_exc: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status, self.raise_exc = status, raise_exc

    def __call__(self, url: str, json: dict[str, Any], timeout: int) -> Any:
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.raise_exc:
            raise self.raise_exc
        return type(
            "Response", (), {"status_code": self.status, "text": "invalid_payload" if self.status >= 300 else "ok"}
        )()


class FakeSMTP:
    """Stands in for ``smtplib.SMTP``: records every session."""

    sessions: list[dict[str, Any]] = []
    fail_with: Exception | None = None

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.session = {"host": host, "port": port, "timeout": timeout, "tls": False, "login": None, "sent": []}
        FakeSMTP.sessions.append(self.session)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self) -> None:
        self.session["tls"] = True

    def login(self, user: str, password: str) -> None:
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with
        self.session["login"] = (user, password)

    def send_message(self, msg: Any) -> None:
        self.session["sent"].append(msg)


@pytest.fixture()
def post(monkeypatch: pytest.MonkeyPatch) -> FakePost:
    fake = FakePost()
    monkeypatch.setattr(notify_module.requests, "post", fake)
    return fake


@pytest.fixture()
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.sessions, FakeSMTP.fail_with = [], None
    monkeypatch.setattr(notify_module.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def message_for(out: Path) -> Any:
    report = load_report(out / "report_2026-11.json")
    return report, build_message(report, load_owners(), "report_2026-11.md")


# --------------------------------------------------------------------------- AC-REQ-013-1
def test_every_department_has_a_synthetic_owner_ac_req_013_1() -> None:
    """AC-REQ-013-1: 10 departments + Unallocated + Shared, every address on example.com."""
    owners = load_owners()
    assert len(owners.by_department) == 12
    assert {"Unallocated", "Shared", "AI", "SRE", "Marketing"} <= set(owners.by_department)
    assert all(o.email.endswith("@example.com") for o in owners.by_department.values())
    assert owners.of("Marketing").label() == (
        "Marketing budget owner (@marketing-budget-owner, marketing-budget-owner@example.com)"
    )


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda o: o.pop("SRE"), "no owner for SRE"),
        (lambda o: o.update(Legal=dict(o["AI"])), "Legal is not a department"),
        (lambda o: o["Data"].update(email="not-an-address"), "owner of 'Data': email 'not-an-address'"),
        (lambda o: o["Data"].update(slack="data owner"), "owner of 'Data': slack 'data owner'"),
        (lambda o: o["IT"].pop("name"), "owner of 'IT' needs exactly name, slack and email"),
    ],
)
def test_bad_owner_files_are_refused_ac_req_013_1(tmp_path: Path, change: Any, error: str) -> None:
    import yaml

    from variancelens.config import OWNERS_FILE

    cfg = yaml.safe_load(OWNERS_FILE.read_text(encoding="utf-8"))
    change(cfg["owners"])
    path = tmp_path / "owners.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(OwnerError, match=error):
        load_owners(path)


def test_each_finding_names_its_owner_ac_req_013_1(out_dir: Path) -> None:
    _, message = message_for(out_dir)
    findings = [line for line in message.text.splitlines() if line.startswith("- [")]
    assert len(findings) == 3
    assert findings[0].startswith("- [alert] Unallocated: unallocated spend above threshold.")
    assert findings[0].endswith("Owner: FinOps team (@finops-team, finops-team@example.com)")
    assert "Top observed driver: Google Cloud Cloud Run, change $225.20." in findings[1]
    assert findings[1].endswith(
        "Owner: Marketing budget owner (@marketing-budget-owner, marketing-budget-owner@example.com)"
    )
    assert findings[2].startswith("- [alert] SRE: daily spike. 2026-11-18: $57.00, $47.04 above the 28-day average")
    assert findings[2].endswith("Owner: SRE budget owner (@sre-budget-owner, sre-budget-owner@example.com)")


# --------------------------------------------------------------------------- AC-REQ-013-2
def test_message_figures_all_come_from_the_facts_ac_req_013_2(out_dir: Path, sample: dict[str, Any]) -> None:
    """AC-REQ-013-2: month, metric, currency, total, variance, headline; every figure is a fact; no ids or paths."""
    report, message = message_for(out_dir)
    text = message.text
    assert text.startswith("VarianceLens 2026-11: EffectiveCost $4,449.17 USD.")
    assert "Departments with a budget: $4,191.89 against $4,180.00, variance $11.89 (0.3%)." in text
    assert f"Summary (AI, verified against the data): {report['commentary']['headline']}" in text
    assert text.endswith(
        "Data: synthetic sample (data/sample/), not real billing data.\nFull report: report_2026-11.md"
    )
    assert message.subject == "VarianceLens 2026-11: EffectiveCost $4,449.17 USD, 3 finding(s)"
    pool = fact_numbers(report["facts"])
    figures = extract_figures(text)
    assert len(figures) > 20
    assert [f.raw for f in figures if not matches_any(f.value, pool, f.is_pct)] == []
    assert str(out_dir) not in text and "/Users/" not in text
    assert len(sample["ids"]) > 600
    assert sorted(i for i in sample["ids"] if i in text) == []


def test_fallback_report_goes_out_as_data_only_ac_req_013_2(out_dir: Path, sample: dict[str, Any]) -> None:
    use_fallback(sample, out_dir)
    report, message = message_for(out_dir)
    assert report["status"] == "fallback"
    assert "Summary (AI" not in message.text
    assert "Data only: no AI commentary passed verification for this report" in message.text
    assert message.subject.endswith("3 finding(s) (data only)")


def test_unreadable_report_files_are_refused_ac_req_013_2(out_dir: Path) -> None:
    with pytest.raises(ReportFileError, match="no report file report_2026-12.json; run `python -m variancelens report"):
        load_report(out_dir / "report_2026-12.json")
    path = out_dir / "report_2026-11.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    for schema, version in (("run", "1.0"), ("report", "2.0")):
        path.write_text(json.dumps({**report, "schema": schema, "schema_version": version}), encoding="utf-8")
        with pytest.raises(ReportFileError, match="this version reads 'report' 1.x"):
            load_report(path)


@pytest.mark.parametrize("status", ["draft", "blocked", None])
def test_only_verified_or_data_only_reports_are_sent_ac_req_013_6(
    out_dir: Path, tmp_path: Path, post: FakePost, status: str | None
) -> None:
    """AC-REQ-013-6 (G-19): a report file whose status is neither verified nor fallback never reaches a channel."""
    path = out_dir / "report_2026-11.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**report, "status": status}), encoding="utf-8")
    with pytest.raises(ReportFileError, match=f"has status {status!r}; only verified or fallback reports are sent"):
        notify(SLACK, "2026-11", out_dir, tmp_path / "runs")
    assert post.calls == []


# --------------------------------------------------------------------------- AC-REQ-013-3
def test_dry_run_sends_nothing_and_writes_the_outbox_ac_req_013_3(
    out_dir: Path, tmp_path: Path, post: FakePost, smtp: type[FakeSMTP]
) -> None:
    summary = notify(Settings(), "2026-11", out_dir, tmp_path / "runs")
    assert (summary["mode"], summary["channels"]) == ("dry_run", [])
    outbox = out_dir / "outbox_2026-11.json"
    first = outbox.read_bytes()
    notify(Settings(), "2026-11", out_dir, tmp_path / "runs")
    assert outbox.read_bytes() == first
    assert json.loads(first) == summary
    assert list(validator("notify_summary").iter_errors(summary)) == []
    assert post.calls == [] and smtp.sessions == []
    assert not (tmp_path / "runs" / "notifications.jsonl").exists()


def test_slack_gets_one_post_with_the_text_ac_req_013_3(out_dir: Path, tmp_path: Path, post: FakePost) -> None:
    summary = notify(SLACK, "2026-11", out_dir, tmp_path / "runs")
    assert summary["channels"] == [{"channel": "slack", "result": "sent", "error": None, "attempts": 1}]
    assert post.calls == [{"url": HOOK, "json": {"text": summary["message"]["text"]}, "timeout": 20}]
    assert not (out_dir / "outbox_2026-11.json").exists()


@pytest.mark.parametrize(("password", "login"), [(PASSWORD, ("bot", PASSWORD)), (None, None)])
def test_email_uses_starttls_and_logs_in_only_with_credentials_ac_req_013_3(
    out_dir: Path, tmp_path: Path, smtp: type[FakeSMTP], password: str | None, login: Any
) -> None:
    settings = Settings(
        smtp_host="smtp.example.com", email_to="finance@example.com", smtp_user="bot", smtp_password=password
    )
    summary = notify(settings, "2026-11", out_dir, tmp_path / "runs")
    assert summary["channels"] == [{"channel": "email", "result": "sent", "error": None, "attempts": 1}]
    (session,) = smtp.sessions
    assert (session["host"], session["port"], session["tls"], session["login"]) == (
        "smtp.example.com",
        587,
        True,
        login,
    )
    (msg,) = session["sent"]
    assert (msg["Subject"], msg["To"]) == (summary["message"]["subject"], "finance@example.com")
    assert msg.get_content().strip() == summary["message"]["text"]


@pytest.mark.parametrize(
    "failure",
    [FakePost(status=500), FakePost(raise_exc=requests.ConnectionError(f"Max retries exceeded with url: {HOOK}"))],
)
def test_one_failed_channel_does_not_stop_the_other_ac_req_013_3(
    out_dir: Path,
    tmp_path: Path,
    smtp: type[FakeSMTP],
    failure: FakePost,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-REQ-013-3: Slack fails, email is still sent, only email is logged as sent; no secret anywhere."""
    monkeypatch.setattr(notify_module.requests, "post", failure)
    caplog.set_level(logging.INFO)
    summary = notify(BOTH, "2026-11", out_dir, tmp_path / "runs")
    assert [(c["channel"], c["result"]) for c in summary["channels"]] == [("slack", "failed"), ("email", "sent")]
    assert summary["channels"][0]["error"].startswith("Slack webhook")
    records = [json.loads(line) for line in (tmp_path / "runs" / "notifications.jsonl").read_text().splitlines()]
    assert [r["channel"] for r in records] == ["email"]
    everything = json.dumps(summary) + json.dumps(records) + caplog.text + repr(BOTH)
    for secret in (HOOK, "SECRETTOKEN123", PASSWORD):
        assert secret not in everything


def test_smtp_errors_are_redacted_ac_req_013_3(
    out_dir: Path, tmp_path: Path, smtp: type[FakeSMTP], caplog: pytest.LogCaptureFixture
) -> None:
    smtp.fail_with = smtplib.SMTPAuthenticationError(535, f"bad credentials for bot/{PASSWORD}".encode())
    summary = notify(EMAIL, "2026-11", out_dir, tmp_path / "runs")
    (channel,) = summary["channels"]
    assert channel["result"] == "failed"
    assert channel["error"].startswith("email failed (SMTPAuthenticationError")
    assert "[redacted]" in channel["error"]
    assert PASSWORD not in channel["error"] + caplog.text


def test_redact_and_settings_repr_hide_secrets_ac_req_013_3() -> None:
    assert redact(f"posting to {HOOK} failed", ()) == "posting to [redacted] failed"
    assert redact(f"user bot pass {PASSWORD}", (PASSWORD,)) == "user bot pass [redacted]"
    text = repr(BOTH)
    assert HOOK not in text and PASSWORD not in text and "smtp.example.com" in text
    settings = Settings.from_env(
        {"SLACK_WEBHOOK_URL": HOOK, "SMTP_PASSWORD": PASSWORD, "SMTP_PORT": "2525"}, env_file=None
    )
    assert (settings.slack_webhook_url, settings.smtp_password, settings.smtp_port) == (HOOK, PASSWORD, 2525)
    assert set(settings.secrets) == {HOOK, PASSWORD}


# --------------------------------------------------------------------------- AC-REQ-013-4
def test_same_report_is_not_sent_twice_ac_req_013_4(
    out_dir: Path, tmp_path: Path, post: FakePost, sample: dict[str, Any]
) -> None:
    runs = tmp_path / "runs"
    notify(SLACK, "2026-11", out_dir, runs)
    again = notify(SLACK, "2026-11", out_dir, runs)
    assert again["channels"] == [{"channel": "slack", "result": "skipped_already_sent", "error": None, "attempts": 0}]
    assert len(post.calls) == 1
    forced = notify(SLACK, "2026-11", out_dir, runs, force=True)
    assert forced["channels"][0]["result"] == "sent" and len(post.calls) == 2
    use_fallback(sample, out_dir)  # status changed: a different report
    assert notify(SLACK, "2026-11", out_dir, runs)["channels"][0]["result"] == "sent"
    records = [json.loads(line) for line in (runs / "notifications.jsonl").read_text().splitlines()]
    assert [r["report_status"] for r in records] == ["verified", "verified", "fallback"]
    for record in records:
        assert list(validator("notification").iter_errors(record)) == []


def test_changed_facts_are_sent_again_ac_req_013_4(out_dir: Path, tmp_path: Path, post: FakePost) -> None:
    runs = tmp_path / "runs"
    notify(SLACK, "2026-11", out_dir, runs)
    path = out_dir / "report_2026-11.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    changed = copy.deepcopy(report)
    changed["facts"]["totals"]["budget"] = "4200.00"  # e.g. a corrected budget file, report rebuilt
    path.write_text(json.dumps(changed), encoding="utf-8")
    assert notify(SLACK, "2026-11", out_dir, runs)["channels"][0]["result"] == "sent"
    assert len(post.calls) == 2


def test_dry_run_records_nothing_so_a_later_run_sends_ac_req_013_4(
    out_dir: Path, tmp_path: Path, post: FakePost
) -> None:
    runs = tmp_path / "runs"
    notify(Settings(), "2026-11", out_dir, runs)
    assert notify(SLACK, "2026-11", out_dir, runs)["channels"][0]["result"] == "sent"


def test_notify_command_exit_codes_ac_req_013_4(
    out_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-013-4: CLI: sent 0, repeat skipped 0, a failed channel 1, a missing report 1."""
    runs = tmp_path / "runs"
    args = ["notify", "--month", "2026-11", "--out-dir", str(out_dir), "--runs-dir", str(runs)]
    monkeypatch.setenv("SLACK_WEBHOOK_URL", HOOK)
    monkeypatch.setattr(notify_module.requests, "post", FakePost())
    assert pipeline.main(args) == pipeline.EXIT_OK
    assert json.loads(capsys.readouterr().out)["channels"][0]["result"] == "sent"
    assert pipeline.main(args) == pipeline.EXIT_OK
    assert json.loads(capsys.readouterr().out)["channels"][0]["result"] == "skipped_already_sent"
    monkeypatch.setattr(notify_module.requests, "post", FakePost(status=403))
    assert pipeline.main([*args, "--force-send"]) == pipeline.EXIT_ERROR
    out = capsys.readouterr().out
    assert json.loads(out)["channels"][0]["error"] == "Slack webhook returned HTTP 403: invalid_payload"
    assert HOOK not in out
    assert pipeline.main(["notify", "--month", "2026-12", "--out-dir", str(out_dir)]) == pipeline.EXIT_ERROR


# --------------------------------------------------------------------------- AC-REQ-013-5
def test_send_alert_targets_and_never_raises_ac_req_013_5(
    post: FakePost, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, caplog: pytest.LogCaptureFixture
) -> None:
    assert send_alert(Settings(), "2026-11 report failed", "details") == []
    assert post.calls == []
    assert send_alert(Settings(slack_webhook_url=HOOK, alert_slack_webhook_url=ALERT_HOOK), "t", "d") == ["slack"]
    assert send_alert(Settings(slack_webhook_url=HOOK), "t", "d") == ["slack"]
    assert [c["url"] for c in post.calls] == [ALERT_HOOK, HOOK]
    assert post.calls[0]["json"] == {"text": "VarianceLens alert: t\nd"}
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(
        notify_module.requests, "post", FakePost(raise_exc=requests.Timeout(f"timeout on {ALERT_HOOK}"))
    )
    caplog.set_level(logging.INFO)
    assert (
        send_alert(Settings(alert_slack_webhook_url=ALERT_HOOK), "2026-11 report failed", f"url was {ALERT_HOOK}") == []
    )
    captured = capsys.readouterr()
    assert captured.err.startswith("::error title=VarianceLens::VarianceLens alert: 2026-11 report failed")
    assert captured.out == ""  # stdout carries the command's JSON only
    assert ALERT_HOOK not in caplog.text and "alert delivery to Slack failed" in caplog.text


@pytest.fixture()
def rebuilt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("LLM_MODEL", "offline")
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    return ["--month", "2026-11", "--out-dir", str(tmp_path / "out"), "--runs-dir", str(tmp_path / "runs")]


def test_report_delivers_its_alerts_ac_req_013_5(
    rebuilt: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-013-5: verified run sends no alert; data-only run alerts; a blocked run alerts and exits 2."""
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", ALERT_HOOK)
    fake = FakePost()
    monkeypatch.setattr(notify_module.requests, "post", fake)
    capsys.readouterr()
    assert pipeline.main(["report", *rebuilt]) == pipeline.EXIT_OK
    assert fake.calls == []
    assert pipeline.main(["report", *rebuilt, "--model", "offline-faulty"]) == pipeline.EXIT_OK
    (call,) = fake.calls
    assert call["url"] == ALERT_HOOK
    assert call["json"]["text"].startswith(
        "VarianceLens alert: 2026-11 report sent as data only\nVarianceLens 2026-11:"
    )

    wh = DuckDBWarehouse(tmp_path / "local.duckdb")
    wh.execute(f"UPDATE {wh.table('stg_billing')} SET service_name = NULL WHERE billing_month = '2026-11'")
    wh.close()
    assert pipeline.main(["report", *rebuilt]) == pipeline.EXIT_DQ
    text = fake.calls[-1]["json"]["text"]
    assert text.startswith("VarianceLens alert: 2026-11 report blocked\nBlocking checks failed: ")
    assert "staging_key_fields_not_null" in text and "docs/runbook.md section 2" in text


def test_alert_annotation_keeps_report_stdout_json_ac_req_013_5(
    rebuilt: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-013-5: on GitHub Actions a data-only run still prints only its run JSON on stdout.

    Regression: the ``::error`` annotation went to stdout and broke the JSON that callers parse.
    """
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    capsys.readouterr()
    assert pipeline.main(["report", *rebuilt, "--model", "offline-faulty"]) == pipeline.EXIT_OK
    captured = capsys.readouterr()
    assert json.loads(captured.out)["report_month"] == "2026-11"
    assert "::error title=VarianceLens::VarianceLens alert: 2026-11 report sent as data only" in captured.err


def test_failed_alert_delivery_keeps_the_exit_code_ac_req_013_5(
    rebuilt: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SLACK_WEBHOOK_URL", HOOK)  # no alert webhook: falls back to the report channel
    monkeypatch.setattr(notify_module.requests, "post", FakePost(status=500))
    caplog.set_level(logging.INFO)
    assert pipeline.main(["report", *rebuilt, "--model", "offline-faulty"]) == pipeline.EXIT_OK
    assert "alert delivery to Slack failed: Slack webhook returned HTTP 500" in caplog.text
    assert HOOK not in caplog.text


# --------------------------------------------------------------------------- AC-REQ-013-6 (G-19)
PREPARED = datetime(2026, 12, 3, 15, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("hours_later", "sent"),
    [(0, True), (71.9, True), (72.1, False), (24 * 30, False)],
)
def test_approval_window_ac_req_013_6(
    out_dir: Path, tmp_path: Path, post: FakePost, hours_later: float, sent: bool
) -> None:
    """AC-REQ-013-6: approved within 72 h it is sent; later, nothing goes out and nothing is recorded."""
    now = PREPARED + timedelta(hours=hours_later)
    runs = tmp_path / "runs"
    kwargs = {"prepared_at": PREPARED, "max_age_hours": 72, "now": now}
    if sent:
        summary = notify(SLACK, "2026-11", out_dir, runs, **kwargs)
        assert [c["result"] for c in summary["channels"]] == ["sent"]
        assert len(post.calls) == 1
        return
    with pytest.raises(ApprovalExpired, match=r"prepared at 2026-12-03T15:20:00Z is 72\.1 h old|720\.0 h old"):
        notify(SLACK, "2026-11", out_dir, runs, **kwargs)
    assert post.calls == []
    assert not (runs / "notifications.jsonl").exists()
    with pytest.raises(ApprovalExpired):  # a dry run is refused too: no outbox
        notify(Settings(), "2026-11", out_dir, runs, **kwargs)
    assert not (out_dir / "outbox_2026-11.json").exists()


@pytest.mark.parametrize(
    ("prepared_at", "max_age_hours", "error"),
    [
        (None, 72, "--max-age-hours needs --prepared-at"),
        (PREPARED, None, "--prepared-at needs --max-age-hours"),
        (PREPARED, 0, "max-age-hours must be positive"),
        (PREPARED + timedelta(hours=1), 72, "is in the future"),
        (PREPARED.replace(tzinfo=None), 72, "has no time zone"),
    ],
)
def test_approval_window_needs_both_values_ac_req_013_6(
    prepared_at: datetime | None, max_age_hours: float | None, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        check_approval_window("2026-11", prepared_at, max_age_hours, now=PREPARED)
    check_approval_window("2026-11", None, None)  # no window: local runs are unchanged
    check_approval_window("2026-11", PREPARED, 72, now=PREPARED + timedelta(minutes=3))  # small clock skew


def test_expired_approval_from_the_command_alerts_ac_req_013_6(
    out_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-REQ-013-6: exit 1, the alert says the window passed, and nothing reaches the report channel."""
    monkeypatch.setenv("SLACK_WEBHOOK_URL", HOOK)
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", ALERT_HOOK)
    fake = FakePost()
    monkeypatch.setattr(notify_module.requests, "post", fake)
    caplog.set_level(logging.INFO)
    args = ["notify", "--month", "2026-11", "--out-dir", str(out_dir), "--runs-dir", str(tmp_path / "runs")]
    assert pipeline.main([*args, "--prepared-at", "2020-01-01T00:00:00Z", "--max-age-hours", "72"]) == 1
    assert capsys.readouterr().out == ""
    assert [c["url"] for c in fake.calls] == [ALERT_HOOK]
    assert "2026-11 report not sent: approval window passed" in fake.calls[0]["json"]["text"]
    assert "nothing was sent" in caplog.text
    fresh = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert pipeline.main([*args, "--prepared-at", fresh, "--max-age-hours", "72"]) == pipeline.EXIT_OK
    assert [c["url"] for c in fake.calls] == [ALERT_HOOK, HOOK]
    assert pipeline.main([*args, "--max-age-hours", "72"]) == pipeline.EXIT_ERROR  # window without a time
    with pytest.raises(SystemExit):  # argparse refuses a timestamp without a time zone
        pipeline.main([*args, "--prepared-at", "2026-12-03T15:20:00", "--max-age-hours", "72"])
