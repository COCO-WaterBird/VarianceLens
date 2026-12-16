"""Keep secrets out of every log line, traceback, alert and step record (NFR-002, G-18).

``redact`` replaces with ``[redacted]``:

* the secret values it is given (the settings' webhook URLs and SMTP password);
* the value of every variable, in the environment or ``.env``, whose name ends
  in one of ``SECRET_NAME_SUFFIXES`` (API keys read by LiteLLM, tokens, ...);
  values shorter than ``MIN_SECRET_LENGTH`` are left alone, since they cannot
  be told apart from ordinary text;
* text that looks like a credential whatever its source (``PATTERNS``): Slack
  webhook URLs, ``user:password@`` in a URL, ``Bearer`` tokens, ``api_key=``
  style pairs and common API key formats.

``install`` makes it apply to everything the process logs: a log-record
factory redacts each record (message, arguments and traceback) when it is
created, before any handler (console, step record, test capture) sees it, and
whichever library logged it. An uncaught exception's traceback is printed
redacted too. The CLI installs it first thing (``pipeline.main``).
"""

from __future__ import annotations

import logging
import os
import re
import sys
import traceback
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import ENV_FILE

REDACTED = "[redacted]"
SECRET_NAME_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "PASSWORD", "_WEBHOOK_URL")
MIN_SECRET_LENGTH = 6

PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"https://hooks\.slack(?:-gov)?\.com/\S+"), REDACTED),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), rf"\1{REDACTED}@"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), f"Bearer {REDACTED}"),
    (
        re.compile(
            r"""(?i)\b(api[_-]?key|access[_-]?token|token|secret|password|passwd)\b(["']?\s*[=:]\s*["']?)"""
            r"""[^\s"',;&)]+"""
        ),
        rf"\1\2{REDACTED}",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), REDACTED),  # OpenAI, Anthropic
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), REDACTED),  # Google API keys (Gemini)
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), REDACTED),  # Slack tokens
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), REDACTED),  # GitHub tokens
)


def _is_secret_name(name: str) -> bool:
    return name.upper().endswith(SECRET_NAME_SUFFIXES)


@lru_cache(maxsize=8)
def _dotenv_secrets(path: str, mtime: float) -> tuple[str, ...]:
    from dotenv import dotenv_values

    return tuple(v for k, v in dotenv_values(path).items() if v and _is_secret_name(k))


def secret_values(environ: dict[str, str] | None = None, env_file: Path | None = None) -> tuple[str, ...]:
    """Values of secret-named variables in ``environ`` (default: the process) and ``env_file`` (default: .env)."""
    env = os.environ if environ is None else environ
    values = [v for k, v in env.items() if _is_secret_name(k)]
    path = ENV_FILE if env_file is None else env_file
    try:
        values += _dotenv_secrets(str(path), path.stat().st_mtime)
    except OSError:  # no .env: nothing to add
        pass
    return tuple({v.strip() for v in values if len(v.strip()) >= MIN_SECRET_LENGTH})


def redact(text: str, secrets: tuple[str, ...] | list[str] = ()) -> str:
    """``text`` with the given secrets, secret-named variables' values and credential-like text replaced."""
    known = {s for s in secrets if s} | set(secret_values())
    for secret in sorted(known, key=len, reverse=True):  # longest first: a secret may contain another
        text = text.replace(secret, REDACTED)
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


_FORMATTER = logging.Formatter()


def _redacted_record(record: logging.LogRecord) -> logging.LogRecord:
    try:
        message = record.getMessage()
    except Exception:  # a malformed call: leave it to logging's own error report
        return record
    record.msg, record.args = redact(message), ()
    if record.exc_info and not record.exc_text:
        record.exc_text = redact(_FORMATTER.formatException(record.exc_info))
    if record.stack_info:
        record.stack_info = redact(record.stack_info)
    return record


def _redacting_excepthook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
    sys.stderr.write(redact("".join(traceback.format_exception(exc_type, exc, tb))))


def install() -> None:
    """Redact every log record and uncaught traceback of this process from now on (idempotent)."""
    base = logging.getLogRecordFactory()
    if not getattr(base, "redacting", False):

        def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            return _redacted_record(base(*args, **kwargs))

        factory.redacting = True  # type: ignore[attr-defined]
        logging.setLogRecordFactory(factory)
    sys.excepthook = _redacting_excepthook
