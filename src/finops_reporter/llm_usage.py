"""LLM calls through LiteLLM, with a per-run budget and a usage log.

Every call is recorded (tokens, USD cost from ``litellm.completion_cost``,
model, prompt version, SHA-256 of the input, the output) into
``finops_raw.llm_usage`` and ``runs/llm_usage.jsonl``. So the reporter's own AI
spend shows up next to the cloud spend it explains.

Cost control: before each call the tracker estimates the call's worst case
(prompt tokens + max output tokens) and refuses with ``BudgetExceeded`` if the
run would go over ``LLM_MAX_TOKENS_PER_RUN`` or ``LLM_MAX_COST_USD_PER_RUN``.

Usage is recorded synchronously from the response rather than from an async
LiteLLM success callback, so the budget check before the retry always sees the
first call's cost.

Model names follow LiteLLM: ``gemini/gemini-2.5-flash``,
``anthropic/claude-sonnet-5-5``, ``openai/gpt-4o-mini``... The pseudo-models
``offline``, ``offline-flaky`` and ``offline-faulty`` never leave the machine
(see summarize.py); they exist for CI, demos and failure drills.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .config import RUNS_DIR

log = logging.getLogger(__name__)

OUTPUT_LOG_LIMIT = 20_000  # characters of model output kept per call


class BudgetExceeded(RuntimeError):
    """The next LLM call would exceed the run's token or cost cap."""


class LLMCallError(RuntimeError):
    pass


def is_offline(model: str) -> bool:
    return model.startswith("offline")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def estimate_tokens(model: str, messages: list[dict[str, str]]) -> int:
    if not is_offline(model):
        try:
            import litellm

            return int(litellm.token_counter(model=model, messages=messages))
        except Exception:  # unknown tokenizer: fall back to the 4-chars rule
            pass
    return max(1, sum(len(m["content"]) for m in messages) // 4)


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    if is_offline(model):
        return 0.0
    try:
        import litellm

        p, c = litellm.cost_per_token(model=model, prompt_tokens=prompt_tokens,
                                      completion_tokens=completion_tokens)
        return float(p + c)
    except Exception:
        return None  # model not in LiteLLM's price map


@dataclass
class UsageRecord:
    run_id: str
    call_id: str
    called_at: datetime
    report_month: str
    attempt: int
    model: str
    prompt_version: str
    input_sha256: str
    input_chars: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    latency_ms: int
    status: str            # ok | error | refused_budget
    error: str | None
    output_text: str | None


@dataclass
class UsageTracker:
    run_id: str
    report_month: str
    prompt_version: str
    max_tokens: int
    max_cost_usd: float
    records: list[UsageRecord] = field(default_factory=list)

    @property
    def tokens_used(self) -> int:
        return sum(r.total_tokens for r in self.records)

    @property
    def cost_used(self) -> float:
        return sum(r.cost_usd for r in self.records)

    def guard(self, model: str, prompt_tokens: int, max_output_tokens: int) -> None:
        worst_tokens = self.tokens_used + prompt_tokens + max_output_tokens
        if worst_tokens > self.max_tokens:
            raise BudgetExceeded(
                f"token cap: used {self.tokens_used} + next call up to {prompt_tokens + max_output_tokens} "
                f"> LLM_MAX_TOKENS_PER_RUN={self.max_tokens}")
        est = estimate_cost(model, prompt_tokens, max_output_tokens)
        if est is None:
            log.warning("no price for %s in LiteLLM's map; enforcing the token cap only", model)
            est = 0.0
        if self.cost_used + est > self.max_cost_usd:
            raise BudgetExceeded(
                f"cost cap: used ${self.cost_used:.4f} + next call up to ${est:.4f} "
                f"> LLM_MAX_COST_USD_PER_RUN=${self.max_cost_usd:.2f}")

    def add(self, rec: UsageRecord) -> None:
        self.records.append(rec)

    def frame(self) -> pd.DataFrame:
        cols = list(UsageRecord.__dataclass_fields__)
        df = pd.DataFrame([asdict(r) for r in self.records], columns=cols)
        if not df.empty:
            df["called_at"] = pd.to_datetime(df["called_at"], utc=True).dt.tz_localize(None)
            for c in ("attempt", "input_chars", "prompt_tokens", "completion_tokens", "total_tokens", "latency_ms"):
                df[c] = df[c].astype("int64")
            df["cost_usd"] = df["cost_usd"].astype("float64")
            for c in ("error", "output_text"):
                df[c] = df[c].astype(object)
        return df

    def flush(self, wh: Any | None, jsonl_path: Path | None = None) -> None:
        """Append records to the warehouse log table and the local JSONL log."""
        if not self.records:
            return
        jsonl_path = jsonl_path or RUNS_DIR / "llm_usage.jsonl"
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with jsonl_path.open("a", encoding="utf-8") as fh:
            for r in self.records:
                fh.write(json.dumps(asdict(r), default=str) + "\n")
        if wh is not None:
            wh.load_df(self.frame(), f"{wh.raw}.llm_usage", mode="append")


OfflineWriter = Callable[[list[dict[str, str]], int], str]


class LLMClient:
    """One place where model calls happen: budget guard -> call -> record."""

    def __init__(self, model: str, tracker: UsageTracker, max_output_tokens: int = 1500,
                 offline_writer: OfflineWriter | None = None, temperature: float = 0.2,
                 timeout_s: int = 120):
        self.model = model
        self.tracker = tracker
        self.max_output_tokens = max_output_tokens
        self.offline_writer = offline_writer
        self.temperature = temperature
        self.timeout_s = timeout_s

    def complete(self, messages: list[dict[str, str]], attempt: int = 1) -> str:
        input_text = "\n".join(m["content"] for m in messages)
        prompt_tokens_est = estimate_tokens(self.model, messages)
        base = dict(run_id=self.tracker.run_id, call_id=uuid.uuid4().hex[:12],
                    called_at=datetime.now(timezone.utc), report_month=self.tracker.report_month,
                    attempt=attempt, model=self.model, prompt_version=self.tracker.prompt_version,
                    input_sha256=sha256(input_text), input_chars=len(input_text))
        try:
            self.tracker.guard(self.model, prompt_tokens_est, self.max_output_tokens)
        except BudgetExceeded as exc:
            self.tracker.add(UsageRecord(**base, prompt_tokens=0, completion_tokens=0, total_tokens=0,
                                         cost_usd=0.0, latency_ms=0, status="refused_budget",
                                         error=str(exc), output_text=None))
            raise

        t0 = time.monotonic()
        try:
            if is_offline(self.model):
                if self.offline_writer is None:
                    raise LLMCallError("offline model selected but no offline writer configured")
                text = self.offline_writer(messages, attempt)
                p_tok, c_tok, cost = prompt_tokens_est, max(1, len(text) // 4), 0.0
            else:
                text, p_tok, c_tok, cost = self._litellm_call(messages)
        except BudgetExceeded:
            raise
        except Exception as exc:
            self.tracker.add(UsageRecord(**base, prompt_tokens=prompt_tokens_est, completion_tokens=0,
                                         total_tokens=prompt_tokens_est, cost_usd=0.0,
                                         latency_ms=int((time.monotonic() - t0) * 1000), status="error",
                                         error=f"{type(exc).__name__}: {exc}"[:1000], output_text=None))
            raise LLMCallError(f"{self.model} call failed: {exc}") from exc

        self.tracker.add(UsageRecord(**base, prompt_tokens=p_tok, completion_tokens=c_tok,
                                     total_tokens=p_tok + c_tok, cost_usd=cost,
                                     latency_ms=int((time.monotonic() - t0) * 1000), status="ok",
                                     error=None, output_text=text[:OUTPUT_LOG_LIMIT]))
        log.info("LLM call %s attempt %d: %d+%d tokens, $%.5f", self.model, attempt, p_tok, c_tok, cost)
        return text

    def _litellm_call(self, messages: list[dict[str, str]]) -> tuple[str, int, int, float]:
        import litellm

        resp = litellm.completion(
            model=self.model, messages=messages, max_tokens=self.max_output_tokens,
            temperature=self.temperature, response_format={"type": "json_object"},
            timeout=self.timeout_s, num_retries=1,
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        c_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        try:
            cost = float(litellm.completion_cost(completion_response=resp))
        except Exception:
            log.warning("LiteLLM has no price for %s; cost recorded as 0", self.model)
            cost = 0.0
        return text, p_tok, c_tok, cost
