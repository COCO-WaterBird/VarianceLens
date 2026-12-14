"""LLM calls through LiteLLM, with per-run caps and a usage log (REQ-012, AC-NFR-003-2, AC-NFR-003-4).

Every call is recorded: model, prompt name and version, SHA-256 of the input,
tokens, USD cost, latency, status. Before each call the tracker adds the
call's worst case (estimated prompt tokens plus the output limit) to what the
run has used and refuses with ``BudgetExceeded`` if the run would pass
``LLM_MAX_TOKENS_PER_RUN`` or ``LLM_MAX_COST_USD_PER_RUN``; the refusal is
recorded too. Usage is taken from each response synchronously, so the check
before a retry sees the first call's cost.

The usage log is ``runs/variancelens/llm_usage.jsonl`` (one JSON object per
call, appended). On the BigQuery sandbox, log tables expire after 60 days, so
the file (uploaded as a GitHub Actions artifact) is the durable record.

Models ``offline``, ``offline-flaky`` and ``offline-faulty`` never leave the
machine: a local writer function produces the text (``commentary.py``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ..config import OFFLINE_MODELS
from ..schemas import stamp

log = logging.getLogger(__name__)

OUTPUT_LOG_LIMIT = 20_000  # characters of model output kept per call


class BudgetExceeded(RuntimeError):
    """The next LLM call would take the run over its token or USD cap; no call was made."""


class LLMCallError(RuntimeError):
    """The model call failed (network, provider error, timeout)."""


def is_offline(model: str) -> bool:
    return model in OFFLINE_MODELS


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def estimate_tokens(model: str, messages: list[dict[str, str]]) -> int:
    """Prompt tokens: LiteLLM's tokenizer for real models, else about 4 characters a token."""
    if not is_offline(model):
        try:
            import litellm

            return int(litellm.token_counter(model=model, messages=messages))
        except Exception:  # unknown tokenizer: fall back to the 4-characters rule
            log.debug("no tokenizer for %s; estimating 4 characters a token", model)
    return max(1, sum(len(m["content"]) for m in messages) // 4)


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
    """USD for these tokens from LiteLLM's price map; ``None`` when the model has no price there."""
    if is_offline(model):
        return Decimal("0")
    try:
        import litellm

        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
        )
        return Decimal(str(prompt_cost)) + Decimal(str(completion_cost))
    except Exception:
        return None


@dataclass
class UsageRecord:
    run_id: str
    call_id: str
    called_at: str
    report_month: str
    attempt: int
    model: str
    prompt_name: str
    prompt_version: str
    input_sha256: str
    input_chars: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal
    latency_ms: int
    status: str  # ok | error | refused_budget
    error: str | None
    output_text: str | None


@dataclass
class UsageTracker:
    """What one run has spent on LLM calls, and the caps it must stay under."""

    run_id: str
    report_month: str
    prompt_name: str
    prompt_version: str
    max_tokens: int
    max_cost_usd: Decimal
    records: list[UsageRecord] = field(default_factory=list)

    @property
    def tokens_used(self) -> int:
        return sum(r.total_tokens for r in self.records)

    @property
    def cost_used(self) -> Decimal:
        return sum((r.cost_usd for r in self.records), Decimal("0"))

    def guard(self, model: str, prompt_tokens: int, max_output_tokens: int) -> None:
        """Raise ``BudgetExceeded`` if the next call's worst case would pass a cap."""
        worst = prompt_tokens + max_output_tokens
        if self.tokens_used + worst > self.max_tokens:
            raise BudgetExceeded(
                f"token cap: used {self.tokens_used} + next call up to {worst} "
                f"> LLM_MAX_TOKENS_PER_RUN={self.max_tokens}"
            )
        estimate = estimate_cost(model, prompt_tokens, max_output_tokens)
        if estimate is None:
            log.warning("no price for %s in LiteLLM's map; only the token cap is enforced", model)
            estimate = Decimal("0")
        if self.cost_used + estimate > self.max_cost_usd:
            raise BudgetExceeded(
                f"cost cap: used ${self.cost_used:.4f} + next call up to ${estimate:.4f} "
                f"> LLM_MAX_COST_USD_PER_RUN=${self.max_cost_usd:.2f}"
            )

    def add(self, record: UsageRecord) -> None:
        self.records.append(record)

    def write_jsonl(self, path: Path) -> None:
        """Append this run's records to the usage log (one JSON object per line)."""
        if not self.records:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for record in self.records:
                fh.write(json.dumps(stamp("llm_usage_record", asdict(record)), default=str) + "\n")


# (messages, attempt) -> model text; used for the offline models.
OfflineWriter = Callable[[list[dict[str, str]], int], str]


class LLMClient:
    """The one place model calls happen: cap check, call, record."""

    def __init__(
        self,
        model: str,
        tracker: UsageTracker,
        max_output_tokens: int = 1500,
        offline_writer: OfflineWriter | None = None,
        temperature: float = 0.2,
        timeout_s: int = 120,
    ):
        self.model = model
        self.tracker = tracker
        self.max_output_tokens = max_output_tokens
        self.offline_writer = offline_writer
        self.temperature = temperature
        self.timeout_s = timeout_s

    def complete(self, messages: list[dict[str, str]], attempt: int = 1) -> str:
        input_text = "\n".join(m["content"] for m in messages)
        prompt_tokens = estimate_tokens(self.model, messages)
        base = {
            "run_id": self.tracker.run_id,
            "call_id": uuid.uuid4().hex[:12],
            "called_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "report_month": self.tracker.report_month,
            "attempt": attempt,
            "model": self.model,
            "prompt_name": self.tracker.prompt_name,
            "prompt_version": self.tracker.prompt_version,
            "input_sha256": sha256(input_text),
            "input_chars": len(input_text),
        }
        try:
            self.tracker.guard(self.model, prompt_tokens, self.max_output_tokens)
        except BudgetExceeded as exc:
            self.tracker.add(
                UsageRecord(
                    **base,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    cost_usd=Decimal("0"),
                    latency_ms=0,
                    status="refused_budget",
                    error=str(exc),
                    output_text=None,
                )
            )
            raise

        started = time.monotonic()
        try:
            if is_offline(self.model):
                if self.offline_writer is None:
                    raise LLMCallError(f"model {self.model} needs an offline writer")
                text = self.offline_writer(messages, attempt)
                used_prompt, used_completion, cost = prompt_tokens, max(1, len(text) // 4), Decimal("0")
            else:
                text, used_prompt, used_completion, cost = self._litellm_call(messages)
        except Exception as exc:
            self.tracker.add(
                UsageRecord(
                    **base,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=0,
                    total_tokens=prompt_tokens,
                    cost_usd=Decimal("0"),
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="error",
                    error=f"{type(exc).__name__}: {exc}"[:1000],
                    output_text=None,
                )
            )
            raise LLMCallError(f"{self.model} call failed: {exc}") from exc

        self.tracker.add(
            UsageRecord(
                **base,
                prompt_tokens=used_prompt,
                completion_tokens=used_completion,
                total_tokens=used_prompt + used_completion,
                cost_usd=cost,
                latency_ms=int((time.monotonic() - started) * 1000),
                status="ok",
                error=None,
                output_text=text[:OUTPUT_LOG_LIMIT],
            )
        )
        log.info("LLM call %s attempt %d: %d+%d tokens, $%s", self.model, attempt, used_prompt, used_completion, cost)
        return text

    def _litellm_call(self, messages: list[dict[str, str]]) -> tuple[str, int, int, Decimal]:
        import litellm

        response = litellm.completion(
            model=self.model,
            messages=messages,
            max_tokens=self.max_output_tokens,
            temperature=self.temperature,
            response_format={"type": "json_object"},
            timeout=self.timeout_s,
            num_retries=1,
        )
        text = response.choices[0].message.content or ""
        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        try:
            cost = Decimal(str(litellm.completion_cost(completion_response=response)))
        except Exception:
            log.warning("LiteLLM has no price for %s; cost recorded as 0", self.model)
            cost = Decimal("0")
        return text, prompt_tokens, completion_tokens, cost
