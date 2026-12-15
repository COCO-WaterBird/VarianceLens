"""Bounded retry for delivery steps (REQ-016, OPS-04, G-15), policy in ``config/delivery.yaml``.

A delivery function raises ``TransientDeliveryError`` for a failure worth
retrying (optionally with the server's Retry-After) and ``DeliveryError``
for one that is not. ``deliver`` retries only the first kind, waits with
exponential backoff capped by the policy, and returns the number of attempts.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..config import DELIVERY_FILE

log = logging.getLogger(__name__)

# Looked up at call time so tests can replace it without waiting.
sleep: Callable[[float], None] = time.sleep


class DeliveryError(RuntimeError):
    """A channel did not accept the message; the text never contains a secret."""

    def __init__(self, message: str, attempts: int = 1) -> None:
        super().__init__(message)
        self.attempts = attempts


class TransientDeliveryError(DeliveryError):
    """A failure that may pass on its own (timeout, connection, HTTP 429/5xx, SMTP 4xx)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class RetryPolicy:
    version: str
    max_attempts: int
    base_delay_seconds: float
    max_delay_seconds: float

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Seconds to wait after failed attempt ``attempt`` (1-based)."""
        wanted = retry_after if retry_after is not None else self.base_delay_seconds * 2 ** (attempt - 1)
        return max(0.0, min(wanted, self.max_delay_seconds))


def load_retry_policy(path: Path = DELIVERY_FILE) -> RetryPolicy:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    retry = cfg.get("retry") or {}
    if "version" not in cfg:
        raise ValueError(f"{path.name}: no version")
    values = {}
    for key in ("max_attempts", "base_delay_seconds", "max_delay_seconds"):
        if key not in retry:
            raise ValueError(f"{path.name}: retry.{key} is missing")
        value = retry[key]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{path.name}: retry.{key} = {value!r} is not a number")
        values[key] = value
    if not isinstance(values["max_attempts"], int) or values["max_attempts"] < 1:
        raise ValueError(f"{path.name}: retry.max_attempts = {values['max_attempts']!r} must be a whole number >= 1")
    if values["base_delay_seconds"] < 0:
        raise ValueError(f"{path.name}: retry.base_delay_seconds must be >= 0")
    if values["max_delay_seconds"] < values["base_delay_seconds"]:
        raise ValueError(f"{path.name}: retry.max_delay_seconds must be >= retry.base_delay_seconds")
    return RetryPolicy(
        str(cfg["version"]), values["max_attempts"], values["base_delay_seconds"], values["max_delay_seconds"]
    )


def deliver(send: Callable[[], None], policy: RetryPolicy, what: str) -> int:
    """Call ``send`` until it succeeds or the policy gives up; returns the attempts used.

    Raises ``DeliveryError`` (with ``attempts`` set) when a permanent error occurs or the attempts run out.
    """
    for attempt in range(1, policy.max_attempts + 1):
        try:
            send()
            return attempt
        except TransientDeliveryError as exc:
            if attempt == policy.max_attempts:
                raise DeliveryError(f"{exc} (gave up after {attempt} attempts)", attempts=attempt) from None
            wait = policy.delay(attempt, exc.retry_after)
            log.warning("%s attempt %d failed: %s; retrying in %.1f s", what, attempt, exc, wait)
            sleep(wait)
        except DeliveryError as exc:
            raise DeliveryError(str(exc), attempts=attempt) from None
    raise AssertionError("unreachable: max_attempts >= 1")
