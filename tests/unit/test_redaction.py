"""NFR-002 (G-18): secrets never reach a log line, a traceback, an alert or a step record.

Every secret here is fake. The log-record factory and excepthook that the CLI
installs are put back after each test.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pytest

from variancelens import pipeline, redaction
from variancelens.config import Settings
from variancelens.monitoring import ErrorCapture
from variancelens.redaction import REDACTED, install, redact, secret_values
from variancelens.report import notify

HOOK = "https://hooks.slack.com/services/T0FAKE/B0FAKE/fakefakefakefake"
GEMINI_KEY = "AIzaFAKEfakeFAKEfakeFAKEfakeFAKEfake123"  # AIza + 35 characters
ENV_KEY = "fake-provider-key-0123456789"


@pytest.fixture(autouse=True)
def restore_logging(monkeypatch: pytest.MonkeyPatch):
    """Tests here install the redaction; undo it so they do not depend on each other's order."""
    factory = logging.getLogRecordFactory()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    yield
    logging.setLogRecordFactory(factory)


# --------------------------------------------------------------------------- AC-NFR-002-4
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"Slack said 404 for {HOOK}", HOOK),
        ("POST https://hooks.slack-gov.com/services/T1/B2/abcdef failed", "hooks.slack-gov.com/services/T1"),
        ("connect to https://alice:pa55word!@smtp.example.com:587 failed", "pa55word!"),
        ("401 Unauthorized (Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.fakefake)", "eyJhbGciOiJIUzI1NiJ9.fakefake"),
        ("request had api_key=fakeKey123456 and failed", "fakeKey123456"),
        ('litellm sent {"api-key": "fakeKey654321"}', "fakeKey654321"),
        ("login failed: password: hunter22hunter", "hunter22hunter"),
        ("secret=topsecretvalue rejected", "topsecretvalue"),
        ("token: abcDEF0123456789", "abcDEF0123456789"),
        ("OpenAI: invalid key sk-proj-FAKEfakeFAKEfake0123456789", "sk-proj-FAKEfakeFAKEfake0123456789"),
        (f"Gemini: API key not valid ({GEMINI_KEY})", GEMINI_KEY),
        ("slack token xoxb-1234567890-FAKEfakeFAKE", "xoxb-1234567890-FAKEfakeFAKE"),
        ("git: ghp_FAKEfakeFAKEfakeFAKEfake0123456789ab", "ghp_FAKEfakeFAKEfakeFAKEfake0123456789ab"),
    ],
)
def test_patterns_are_redacted_ac_nfr_002_4(text: str, secret: str) -> None:
    redacted = redact(text)
    assert secret not in redacted
    assert REDACTED in redacted


def test_given_secrets_and_secret_named_variables_are_redacted_ac_nfr_002_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AC-NFR-002-4: settings secrets, and secret-named variables from the environment and from .env."""
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=dotenv-openai-key-42\nLLM_MODEL=gemini/gemini-2.5-flash\n", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", ENV_KEY)
    monkeypatch.setenv("SMTP_PASSWORD", "mail-pass-77")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-runner-token-xyz")
    monkeypatch.setenv("CLIENT_SECRET", "client-secret-value")
    monkeypatch.setenv("ALERT_SLACK_WEBHOOK_URL", "https://example.invalid/alert-hook")
    monkeypatch.setenv("BACKUP_KEY", "short")  # under 6 characters: too short to tell apart from ordinary text
    monkeypatch.setenv("LLM_MAX_TOKENS_PER_RUN", "200000")  # not a secret name
    values = secret_values(env_file=env_file)
    assert {
        ENV_KEY,
        "mail-pass-77",
        "gh-runner-token-xyz",
        "client-secret-value",
        "https://example.invalid/alert-hook",
        "dotenv-openai-key-42",
    } <= set(values)
    assert "short" not in values and "200000" not in values and "gemini/gemini-2.5-flash" not in values

    monkeypatch.setattr(redaction, "ENV_FILE", env_file)
    text = (
        f"call failed with {ENV_KEY}, dotenv-openai-key-42 and mail-pass-77 "
        "via https://example.invalid/alert-hook; cap 200000"
    )
    assert redact(text, ("explicit-secret",)) == (
        "call failed with [redacted], [redacted] and [redacted] via [redacted]; cap 200000"
    )
    assert redact("the explicit-secret leaked", ("explicit-secret",)) == "the [redacted] leaked"


@pytest.mark.parametrize(
    "line",
    [
        "LLM call offline attempt 1: 1914+820 tokens, $0",
        "attempt 1 verification: PASS (34/34 numbers matched)",
        "[PASS] cost_reconciliation: 0 of 80 totals differ from raw",
        "report for 2026-11 failed: 21 warehouse table(s) missing in dataset variancelens",
        "no price for gemini/gemini-2.5-flash in LiteLLM's map; only the token cap is enforced",
        "Marketing EffectiveCost 627.26 vs budget 410.00 (+217.26, 53.0%)",
        "LLM_MAX_TOKENS_PER_RUN and LLM_MAX_OUTPUT_TOKENS must be > 0",
        "token_lines: 0, token_quantity: null",
        "see https://github.com/COCO-WaterBird/VarianceLens/actions/runs/1",
    ],
)
def test_ordinary_lines_are_unchanged_ac_nfr_002_4(line: str) -> None:
    assert redact(line) == line


# --------------------------------------------------------------------------- AC-NFR-002-5
def test_every_log_record_is_redacted_before_any_handler_ac_nfr_002_5(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-NFR-002-5: messages, arguments and tracebacks, from any library, for every handler."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    install()
    install()  # idempotent: one layer, not two
    capture = ErrorCapture()
    logging.getLogger().addHandler(capture)
    try:
        logging.getLogger("LiteLLM").error("AuthenticationError: key %s rejected", GEMINI_KEY)
        try:
            raise RuntimeError(f"Slack refused {HOOK}")
        except RuntimeError:
            logging.getLogger("variancelens.report.notify").exception("delivery crashed")
    finally:
        logging.getLogger().removeHandler(capture)
    assert GEMINI_KEY not in caplog.text and HOOK not in caplog.text
    assert "AuthenticationError: key [redacted] rejected" in caplog.text
    assert "RuntimeError: Slack refused [redacted]" in caplog.text  # the traceback, redacted
    assert capture.first_error() == "AuthenticationError: key [redacted] rejected"


def test_uncaught_exception_traceback_is_redacted_ac_nfr_002_5(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    install()
    try:
        raise ValueError(f"bad key {GEMINI_KEY} for {HOOK}")
    except ValueError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "ValueError: bad key [redacted] for [redacted]" in err
    assert GEMINI_KEY not in err and HOOK not in err


def test_cli_logs_and_step_record_carry_no_secret_ac_nfr_002_5(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """AC-NFR-002-5/6 end to end: a warehouse error quoting a key and a webhook, through `report`."""
    step_log = tmp_path / "steps.jsonl"
    monkeypatch.setenv("VARIANCELENS_STEP_LOG", str(step_log))
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("GEMINI_API_KEY", ENV_KEY)

    def refuse(settings: Settings):
        raise RuntimeError(f"proxy {HOOK} rejected key {ENV_KEY}")

    monkeypatch.setattr(pipeline, "connect", refuse)
    assert pipeline.main(["report", "--month", "2026-11"]) == pipeline.EXIT_ERROR
    assert ENV_KEY not in caplog.text and HOOK not in caplog.text
    assert "cannot connect to the warehouse: proxy [redacted] rejected key [redacted]" in caplog.text
    (record,) = [json.loads(line) for line in step_log.read_text(encoding="utf-8").splitlines()]
    assert record["error"] == "cannot connect to the warehouse: proxy [redacted] rejected key [redacted]"


# --------------------------------------------------------------------------- AC-NFR-002-6
def test_alert_carries_no_environment_secret_ac_nfr_002_6(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture
) -> None:
    """AC-NFR-002-6: without the log factory installed, send_alert itself keeps the key out of every channel."""
    monkeypatch.setenv("GEMINI_API_KEY", GEMINI_KEY)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    posted: list[str] = []
    monkeypatch.setattr(notify, "post_slack", lambda url, text: posted.append(text))
    settings = Settings(alert_slack_webhook_url=HOOK)
    channels = notify.send_alert(settings, "2026-11 report failed", f"LLMCallError: API key {GEMINI_KEY} invalid")
    assert channels == ["slack"]
    err = capsys.readouterr().err
    for written in (caplog.text, err, *posted):
        assert GEMINI_KEY not in written
        assert "LLMCallError: API key [redacted] invalid" in written
