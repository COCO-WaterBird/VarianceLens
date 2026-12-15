"""Shared unit-test guards.

Settings read ``.env``; a developer's real Slack webhook or SMTP host there
must never be used by a test. Real environment variables win over ``.env``,
and an empty value means "not configured", so blanking them here keeps every
CLI test a dry run unless the test configures a (mocked) channel itself.
"""

from __future__ import annotations

import pytest

NOTIFICATION_VARIABLES = (
    "SLACK_WEBHOOK_URL",
    "ALERT_SLACK_WEBHOOK_URL",
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "EMAIL_FROM",
    "EMAIL_TO",
)


@pytest.fixture(scope="session", autouse=True)
def session_step_log(tmp_path_factory: pytest.TempPathFactory):
    """Commands run by tests record their steps here, never in runs/variancelens/steps.jsonl (REQ-015).

    Session scope, so it is in place before any module-scoped fixture runs the CLI.
    """
    path = tmp_path_factory.mktemp("steps") / "steps.jsonl"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("VARIANCELENS_STEP_LOG", str(path))
        yield path


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in NOTIFICATION_VARIABLES:
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture(autouse=True)
def retry_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Delivery retries never sleep in tests; the waits they asked for are recorded here (REQ-016)."""
    from variancelens.report import retry

    waits: list[float] = []
    monkeypatch.setattr(retry, "sleep", waits.append)
    return waits
