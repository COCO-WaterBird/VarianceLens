"""Tell stakeholders about the monthly report, and operators about alerts (REQ-013).

The message is built from ``report_<month>.json`` only: figures from the SQL
facts (formatted, never computed), the AI headline only when the report is
``verified``, and the budget owner of every finding (``config/owners.yaml``).

Channels: a Slack incoming webhook and SMTP email. With neither configured
nothing leaves the machine: the message is written to
``outputs/variancelens/outbox_<month>.json`` (a dry run). Each delivered
message is appended to ``runs/variancelens/notifications.jsonl``; the same
report (month, kind, channel, status, facts hash) is not sent twice unless
forced. A failed channel does not stop the other one.

Webhook URLs and the SMTP password are secrets: errors are rebuilt without
them (no exception chaining that could carry a URL) and every text that is
logged or written passes through ``redact``. Transient failures (timeouts,
connection errors, HTTP 429/5xx, SMTP 4xx) are retried with the policy in
``config/delivery.yaml`` (REQ-016, ``retry.py``); permanent ones fail at once.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import smtplib
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests

from ..config import OUTPUTS_DIR, RUNS_DIR, SENT_LOG_NAME, Settings
from ..files import write_files_atomic
from ..schemas import stamp
from .markdown import finding_numbers, money, percent
from .owners import Owners, load_owners
from .retry import DeliveryError, RetryPolicy, TransientDeliveryError, deliver, load_retry_policy

log = logging.getLogger(__name__)

SLACK_TIMEOUT_S = 20
SMTP_TIMEOUT_S = 30
_SLACK_HOOK = re.compile(r"https://hooks\.slack(?:-gov)?\.com/\S+")
KIND_LABEL = {
    "unallocated": "unallocated spend above threshold",
    "over_budget": "over budget",
    "under_budget": "under budget",
    "mom_swing": "month-over-month swing",
    "daily_spike": "daily spike",
}


__all__ = ["DeliveryError", "ReportFileError", "build_message", "load_report", "notify", "redact", "send_alert"]


class ReportFileError(ValueError):
    """The report file is missing or is not a report this version can read."""


@dataclass(frozen=True)
class Message:
    kind: str  # report | alert
    report_month: str
    report_status: str
    facts_sha256: str
    subject: str
    text: str


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """``text`` without the given secret values or any Slack webhook URL."""
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    return _SLACK_HOOK.sub("[redacted]", text)


def facts_sha256(facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def load_report(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ReportFileError(f"no report file {path.name}; run `python -m variancelens report --month` first")
    report = json.loads(path.read_text(encoding="utf-8"))
    version = str(report.get("schema_version", ""))
    if report.get("schema") != "report" or version.split(".")[0] != "1":
        raise ReportFileError(
            f"{path.name} is schema {report.get('schema')!r} version {version!r}; this version reads 'report' 1.x"
        )
    return report


def build_message(report: dict[str, Any], owners: Owners, report_name: str) -> Message:
    """The notification text: every figure copied from the facts, the AI headline only when verified."""
    facts, status = report["facts"], report["status"]
    month, metric, currency = facts["report_month"], facts["cost_metric"], facts["currency"]
    totals, findings = facts["totals"], facts["findings"]
    lines = [f"VarianceLens {month}: {metric} {money(totals['total_cost'])} {currency}."]
    if totals["budget"] is not None:
        variance = f"{money(totals['variance_amount'])} ({percent(totals['variance_pct'])})"
        lines.append(
            f"Departments with a budget: {money(totals['budgeted_departments_cost'])} against "
            f"{money(totals['budget'])}, variance {variance}."
        )
    else:
        lines.append("No budget for this month: budget variance not available.")
    if status == "verified":
        lines += [f"Summary (AI, verified against the data): {report['commentary']['headline']}"]
    else:
        lines += ["Data only: no AI commentary passed verification for this report; the figures come from SQL."]
    if findings:
        lines += ["", f"Findings ({len(findings)}):"]
        for f in findings:
            owner = owners.of(f["department"])
            line = f"- [{f['severity']}] {f['department']}: {KIND_LABEL.get(f['kind'], f['kind'])}. "
            line += finding_numbers(f)[0]
            drivers = f.get("drivers") or []
            if drivers:
                d = drivers[0]
                line += f" Top observed driver: {d['provider']} {d['service']}, change {money(d['change_amount'])}."
            lines.append(f"{line} Owner: {owner.label()}")
    else:
        lines += ["", "No department crossed the thresholds."]
    lines.append("")
    if facts.get("data_source", {}).get("synthetic"):
        lines.append("Data: synthetic sample (data/sample/), not real billing data.")
    lines.append(f"Full report: {report_name}")
    subject = f"VarianceLens {month}: {metric} {money(totals['total_cost'])} {currency}, {len(findings)} finding(s)"
    if status != "verified":
        subject += " (data only)"
    return Message("report", month, status, facts_sha256(facts), subject, "\n".join(lines))


def channels(settings: Settings) -> list[str]:
    out = []
    if settings.slack_webhook_url:
        out.append("slack")
    if settings.smtp_host and settings.email_to:
        out.append("email")
    return out


def dedupe_key(message: Message, channel: str) -> str:
    raw = "|".join((message.kind, message.report_month, channel, message.report_status, message.facts_sha256))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _retry_after(resp: Any) -> float | None:
    value = (getattr(resp, "headers", None) or {}).get("Retry-After")
    try:
        return None if value is None else float(value)
    except ValueError:  # an HTTP date: use the backoff instead
        return None


def post_slack(url: str, text: str) -> None:
    """One post; ``TransientDeliveryError`` for timeouts, connection errors, 429 and 5xx (REQ-016)."""
    try:
        resp = requests.post(url, json={"text": text}, timeout=SLACK_TIMEOUT_S)
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise TransientDeliveryError(f"Slack webhook unreachable ({type(exc).__name__})") from None
    except requests.RequestException as exc:  # invalid URL or request: retrying cannot help
        raise DeliveryError(f"Slack webhook request invalid ({type(exc).__name__})") from None
    if resp.status_code >= 300:
        error = f"Slack webhook returned HTTP {resp.status_code}: {redact(resp.text[:200], (url,))}"
        if resp.status_code == 429 or resp.status_code >= 500:
            raise TransientDeliveryError(error, retry_after=_retry_after(resp))
        raise DeliveryError(error)


def send_email(settings: Settings, subject: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.email_from or settings.smtp_user or "variancelens@localhost"
    msg["To"] = settings.email_to
    msg.set_content(text)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_S) as smtp:
            smtp.starttls()
            if settings.smtp_user and settings.smtp_password:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        error = f"email failed ({type(exc).__name__}: {redact(str(exc), settings.secrets)})"
        if _smtp_transient(exc):
            raise TransientDeliveryError(error) from None
        raise DeliveryError(error) from None


def _smtp_transient(exc: BaseException) -> bool:
    """Connection refused, dropped or timed out, or a 4xx reply; not authentication or a 5xx reply (REQ-016)."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return False
    if isinstance(exc, smtplib.SMTPServerDisconnected | smtplib.SMTPConnectError | TimeoutError | ConnectionError):
        return True
    code = getattr(exc, "smtp_code", None)
    return isinstance(code, int) and 400 <= code < 500


def _sent_keys(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {json.loads(line)["dedupe_key"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def _record(message: Message, channel: str, key: str) -> dict[str, Any]:
    return stamp(
        "notification",
        {
            "sent_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": message.kind,
            "report_month": message.report_month,
            "channel": channel,
            "report_status": message.report_status,
            "facts_sha256": message.facts_sha256,
            "dedupe_key": key,
            "subject": message.subject,
            "text_sha256": hashlib.sha256(message.text.encode("utf-8")).hexdigest(),
        },
    )


def notify(
    settings: Settings,
    month: str,
    out_dir: Path = OUTPUTS_DIR,
    runs_dir: Path = RUNS_DIR,
    force: bool = False,
    owners: Owners | None = None,
    policy: RetryPolicy | None = None,
) -> dict[str, Any]:
    """Send (or, with no channel configured, write) the month's report notification; returns the summary."""
    report_path = out_dir / f"report_{month}.json"
    report = load_report(report_path)
    message = build_message(report, owners or load_owners(), report_path.with_suffix(".md").name)
    configured = channels(settings)
    results: list[dict[str, Any]] = []
    if configured:
        policy = policy or load_retry_policy()
        log_path = runs_dir / SENT_LOG_NAME
        sent = _sent_keys(log_path)
        for channel in configured:
            key = dedupe_key(message, channel)
            if key in sent and not force:
                log.info("%s: this report was already sent for %s; skipped (use --force-send)", channel, month)
                results.append({"channel": channel, "result": "skipped_already_sent", "error": None, "attempts": 0})
                continue

            def send(channel: str = channel) -> None:
                if channel == "slack":
                    post_slack(settings.slack_webhook_url or "", message.text)
                else:
                    send_email(settings, message.subject, message.text)

            try:
                attempts = deliver(send, policy, f"{channel} delivery for {month}")
            except DeliveryError as exc:
                error = redact(str(exc), settings.secrets)
                log.error("%s delivery for %s failed: %s", channel, month, error)
                results.append({"channel": channel, "result": "failed", "error": error, "attempts": exc.attempts})
                continue
            runs_dir.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(_record(message, channel, key)) + "\n")
            results.append({"channel": channel, "result": "sent", "error": None, "attempts": attempts})
    summary = stamp(
        "notify_summary",
        {
            "report_month": month,
            "mode": "delivery" if configured else "dry_run",
            "report_status": message.report_status,
            "facts_sha256": message.facts_sha256,
            "message": {"kind": message.kind, "subject": message.subject, "text": message.text},
            "channels": results,
        },
    )
    if not configured:
        out_dir.mkdir(parents=True, exist_ok=True)
        outbox = out_dir / f"outbox_{month}.json"
        write_files_atomic({outbox: json.dumps(summary, indent=2) + "\n"})
        log.info("no Slack webhook or SMTP host configured: dry run, message written to %s only", outbox.name)
    return summary


def send_alert(settings: Settings, title: str, details: str, policy: RetryPolicy | None = None) -> list[str]:
    """Alert the operators, retrying transient errors; never raises, so a failed alert cannot hide the problem."""
    text = redact(f"VarianceLens alert: {title}\n{details}", settings.secrets)
    log.error("ALERT %s", text.replace("\n", " | "))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # stderr: Actions reads annotations from both streams, and stdout carries the command's JSON.
        print(f"::error title=VarianceLens::{text}".replace("\n", " | "), file=sys.stderr)
    url = settings.alert_slack_webhook_url or settings.slack_webhook_url
    if not url:
        return []
    if policy is None:
        try:
            policy = load_retry_policy()
        except (OSError, ValueError) as exc:  # a broken policy must not silence the alert: send it once
            log.error("retry policy unusable (%s); sending the alert once without retries", exc)
            policy = RetryPolicy("single-attempt", max_attempts=1, base_delay_seconds=0, max_delay_seconds=0)
    try:
        deliver(lambda: post_slack(url, text), policy, "alert delivery to Slack")
    except Exception as exc:  # an alert must never raise
        log.error("alert delivery to Slack failed: %s", redact(str(exc), settings.secrets))
        return []
    return ["slack"]
