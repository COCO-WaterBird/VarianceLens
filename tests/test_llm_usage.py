"""LLM cost control and usage logging."""
from __future__ import annotations

import json

import pytest

from finops_reporter.llm_usage import BudgetExceeded, LLMCallError, LLMClient, UsageTracker
from finops_reporter.summarize import load_prompt
from finops_reporter.verify import produce_verified_summary

MESSAGES = [{"role": "system", "content": "s" * 400}, {"role": "user", "content": "u" * 400}]


def tracker(max_tokens=10_000, max_cost=1.0):
    return UsageTracker("run1", "2026-11", "variance_summary@test", max_tokens, max_cost)


def test_offline_call_is_recorded():
    t = tracker()
    client = LLMClient("offline", t, max_output_tokens=100, offline_writer=lambda m, a: '{"ok": 1}')
    assert client.complete(MESSAGES) == '{"ok": 1}'
    (r,) = t.records
    assert r.status == "ok" and r.model == "offline" and r.cost_usd == 0.0
    assert r.prompt_tokens == 200 and r.total_tokens > 200
    assert len(r.input_sha256) == 64 and r.prompt_version == "variance_summary@test"


def test_token_cap_refuses_before_calling():
    called = []
    t = tracker(max_tokens=250)
    client = LLMClient("offline", t, max_output_tokens=100, offline_writer=lambda m, a: called.append(1) or "{}")
    with pytest.raises(BudgetExceeded, match="token cap"):
        client.complete(MESSAGES)
    assert called == []                       # the model was never called
    assert t.records[0].status == "refused_budget"


def test_cost_cap_counts_previous_calls(monkeypatch):
    import finops_reporter.llm_usage as mod

    monkeypatch.setattr(mod, "estimate_cost", lambda model, p, c: 0.04)
    t = tracker(max_cost=0.05)
    t.records.append(mod.UsageRecord(**{**_rec(), "cost_usd": 0.03}))
    with pytest.raises(BudgetExceeded, match="cost cap"):
        t.guard("gemini/gemini-2.5-flash", 100, 100)


def _rec():
    from datetime import datetime, timezone
    return dict(run_id="r", call_id="c", called_at=datetime.now(timezone.utc), report_month="2026-11",
                attempt=1, model="m", prompt_version="p", input_sha256="x", input_chars=1, prompt_tokens=1,
                completion_tokens=1, total_tokens=2, cost_usd=0.0, latency_ms=1, status="ok", error=None,
                output_text="{}")


def test_writer_error_is_logged_and_wrapped():
    def boom(m, a):
        raise TimeoutError("upstream timeout")
    t = tracker()
    client = LLMClient("offline", t, offline_writer=boom)
    with pytest.raises(LLMCallError):
        client.complete(MESSAGES)
    assert t.records[0].status == "error" and "timeout" in t.records[0].error


def test_budget_exceeded_skips_ai_and_reports_reason():
    t = tracker(max_tokens=10)
    client = LLMClient("offline", t, offline_writer=lambda m, a: "{}")
    out = produce_verified_summary(client, load_prompt(), {"findings": []})
    assert out.status == "skipped" and "budget cap" in out.reason


def test_flush_writes_jsonl_and_table(tmp_path, tiny_wh):
    t = tracker()
    client = LLMClient("offline", t, offline_writer=lambda m, a: "{}")
    client.complete(MESSAGES)
    client.complete(MESSAGES, attempt=2)
    t.flush(tiny_wh, tmp_path / "usage.jsonl")
    lines = (tmp_path / "usage.jsonl").read_text().splitlines()
    assert [json.loads(x)["attempt"] for x in lines] == [1, 2]
    df = tiny_wh.query_df("SELECT * FROM finops_mart.mart_llm_usage_monthly")
    assert df.calls[0] == 2 and df.successful_calls[0] == 2
