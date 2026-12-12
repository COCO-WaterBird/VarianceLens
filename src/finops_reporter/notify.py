"""Deliver reports and alerts: Slack incoming webhook and/or SMTP email.

Nothing configured -> dry run: the report is only written to outputs/ and the
alert is logged (and printed as a GitHub Actions ::error:: annotation when
running in Actions). Secrets come from environment variables only.
"""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

import requests

from .config import OUTPUT_DIR, Settings
from .report import Report

log = logging.getLogger(__name__)


class DeliveryError(RuntimeError):
    pass


def _post_slack(url: str, text: str) -> None:
    resp = requests.post(url, json={"text": text}, timeout=20)
    if resp.status_code >= 300:
        raise DeliveryError(f"Slack webhook returned {resp.status_code}: {resp.text[:200]}")


def _send_email(settings: Settings, subject: str, text: str, html_body: str | None = None) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.email_from or settings.smtp_user or "finops-reporter@localhost"
    msg["To"] = settings.email_to
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        smtp.starttls()
        if settings.smtp_user and settings.smtp_password:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


def send_report(settings: Settings, report: Report) -> list[str]:
    """Send to every configured channel. Returns the channels delivered to."""
    delivered, errors = [], []
    if settings.slack_webhook_url:
        try:
            _post_slack(settings.slack_webhook_url, report.slack_text)
            delivered.append("slack")
        except Exception as exc:
            errors.append(f"slack: {exc}")
    if settings.smtp_host and settings.email_to:
        try:
            _send_email(settings, report.subject, report.markdown, report.html)
            delivered.append("email")
        except Exception as exc:
            errors.append(f"email: {exc}")
    if not delivered and not errors:
        log.info("no Slack webhook or SMTP configured: dry run, report saved to %s only", OUTPUT_DIR)
    if errors:
        raise DeliveryError("; ".join(errors))
    return delivered


def send_alert(settings: Settings, title: str, details: str) -> list[str]:
    """Alert the operators. Never raises: alerting must not hide the original problem."""
    text = f":rotating_light: *FinOps reporter: {title}*\n{details}"
    log.error("ALERT %s: %s", title, details)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::error title=FinOps reporter::{title}: {details}".replace("\n", " | "))
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUTPUT_DIR / "alerts.log").open("a", encoding="utf-8") as fh:
        fh.write(f"{title}: {details}\n")
    sent = []
    if settings.alert_slack_webhook_url:
        try:
            _post_slack(settings.alert_slack_webhook_url, text)
            sent.append("slack")
        except Exception as exc:
            log.error("alert to Slack failed: %s", exc)
    return sent
