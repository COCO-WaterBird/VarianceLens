"""REQ-011 Cloud and AI/LLM Spend Analysis: mart_ai_spend, the usage-log load and ai-spend.

A fixture placed by the committed config/allocation_rules.yaml (tag
business_unit suffix -> department). Every expected value is worked out by hand.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.ingest.llm_usage import load_llm_usage, read_usage_log
from variancelens.ingest.load import load_sample
from variancelens.transform.models import build_models
from variancelens.variance.ai_spend import ai_spend
from variancelens.warehouse import DuckDBWarehouse

FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "SubAccountId", "ServiceCategory", "ServiceName",
    "SubAccountName", "Tags", "ConsumedQuantity", "ConsumedUnit", "BilledCost", "EffectiveCost",
]  # fmt: skip
PERIODS = {
    "2026-09": ["2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z"],
    "2026-10": ["2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"],
    "2026-11": ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"],
}
AI_TAG, DATA_TAG = '{"business_unit": "TempeAI"}', '{"business_unit": "PeoriaData"}'


def line(lid: str, month: str, category: str, service: str, tags: str, qty: str, unit: str, billed: str, eff: str):
    start, end = PERIODS[month]
    return [lid, "USD", start, end, "Usage", start, end, "Google Cloud", "ACCT-SECRET-1", category, service,
            "Sub X", tags, qty, unit, billed, eff]  # fmt: skip


AI_ML = "AI and Machine Learning"
LINES = [
    line("S1", "2026-09", "Compute", "Compute Engine", DATA_TAG, "10", "Hours", "50.00", "50.00"),  # no AI
    line("O1", "2026-10", AI_ML, "Gemini API", AI_TAG, "1000000", "Tokens", "2.00", "2.00"),
    line("O2", "2026-10", "Compute", "Compute Engine", DATA_TAG, "10", "Hours", "60.00", "60.00"),
    # November: Gemini API 2,000,000 tokens for 4.00 billed (3.70 effective: one line discounted);
    # Vertex AI 20.00 in hours + 5.00 in "1K Tokens"; Compute Engine 76.00 (not AI). Month total 105.00 billed.
    line("N1", "2026-11", AI_ML, "Gemini API", AI_TAG, "1500000", "Tokens", "3.00", "2.70"),
    line("N2", "2026-11", AI_ML, "Gemini API", AI_TAG, "500000", "tokens", "1.00", "1.00"),
    line("N3", "2026-11", AI_ML, "Vertex AI", DATA_TAG, "10", "Hours", "20.00", "20.00"),
    line("N4", "2026-11", AI_ML, "Vertex AI", DATA_TAG, "1000", "1K Tokens", "5.00", "5.00"),  # scaled: not counted
    line("N5", "2026-11", "Compute", "Compute Engine", DATA_TAG, "10", "Hours", "76.00", "76.00"),
]
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
GCP = [["BA-G", "202609", "tax", "Tax", "2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z", "0.00", "0", "USD"]]


def usage(called_at: str, model: str, status: str, prompt: int, completion: int, cost: str) -> dict:
    return {
        "run_id": "RUN-SECRET", "call_id": "CALL-SECRET", "called_at": called_at, "report_month": "2026-10",
        "attempt": 1, "model": model, "prompt_name": "variancelens_commentary", "prompt_version": "1.1.0",
        "input_sha256": "abc", "input_chars": 10, "prompt_tokens": prompt, "completion_tokens": completion,
        "total_tokens": prompt + completion, "cost_usd": cost, "latency_ms": 5, "status": status,
        "error": None, "output_text": "text",
    }  # fmt: skip


USAGE = [
    usage("2026-11-05T09:00:00+00:00", "gemini/gemini-2.5-flash", "ok", 1000, 200, "0.0012"),
    usage("2026-11-05T09:01:00+00:00", "gemini/gemini-2.5-flash", "refused_budget", 0, 0, "0"),
    usage("2026-11-06T10:00:00+00:00", "offline", "ok", 400, 100, "0"),
    usage("2026-12-01T00:00:00+00:00", "gemini/gemini-2.5-flash", "ok", 9000, 900, "0.5"),  # December
]


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def write_log(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


@pytest.fixture()
def sample_dir(tmp_path: Path) -> Path:
    sample = tmp_path / "sample"
    sample.mkdir()
    write_csv(sample / "focus_billing.csv", FOCUS_HEADER, LINES)
    write_csv(sample / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(sample / "budget.csv", ["department", "month", "budget_usd"], [["AI", "2026-11", "10.00"]])
    return sample


@pytest.fixture()
def wh(sample_dir: Path):
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse, sample_dir)
    build_models(warehouse)
    yield warehouse
    warehouse.close()


def test_ai_spend_in_the_bill_ac_req_011_1(wh: DuckDBWarehouse) -> None:
    """AC-REQ-011-1: 4.00 + 25.00 = 29.00 of 105.00 (27.6%), +27.00 on October's 2.00; per service and department."""
    ai = ai_spend(wh, "2026-11", "BilledCost")["cloud_ai"]
    assert (ai["total_cost"], ai["share_of_month_pct"], ai["prior_month_cost"], ai["change_amount"]) == (
        "29.00", "27.6", "2.00", "27.00"
    )  # fmt: skip
    assert ai["lines"] == 4
    assert [
        (s["service"], s["cost"], s["prior_cost"], s["change_amount"], s["change_pct"]) for s in ai["services"]
    ] == [
        ("Vertex AI", "25.00", "0.00", "25.00", None),
        ("Gemini API", "4.00", "2.00", "2.00", "100.0"),
    ]
    assert [(d["department"], d["cost"], d["lines"]) for d in ai["departments"]] == [
        ("Data", "25.00", 2),
        ("AI", "4.00", 2),
    ]
    effective = ai_spend(wh, "2026-11", "EffectiveCost")
    assert effective["cost_metric"] == "EffectiveCost"
    # 3.70 + 25.00 = 28.70 of 104.70 = 27.4%
    assert (effective["cloud_ai"]["total_cost"], effective["cloud_ai"]["share_of_month_pct"]) == ("28.70", "27.4")
    assert ai_spend(wh, "2026-09", "BilledCost")["cloud_ai"] == {
        "available": False,
        "reason": "no line with ServiceCategory 'AI and Machine Learning' in 2026-09",
    }


def test_tokens_only_when_every_line_is_in_tokens_ac_req_011_2(wh: DuckDBWarehouse) -> None:
    """AC-REQ-011-2: Gemini 2,000,000 tokens for 4.00 = 2.00 per million (1.85 effective); Vertex (hours and
    a scaled "1K Tokens" unit): none."""
    services = {s["service"]: s["tokens"] for s in ai_spend(wh, "2026-11", "BilledCost")["cloud_ai"]["services"]}
    assert services["Gemini API"] == {
        "available": True,
        "reason": None,
        "token_quantity": "2000000",
        "cost_per_million_tokens": "2.00",
    }
    assert services["Vertex AI"] == {
        "available": False,
        "reason": "0 of 2 lines are measured in tokens; token figures would not cover the cost",
        "token_quantity": None,
        "cost_per_million_tokens": None,
    }
    effective = ai_spend(wh, "2026-11", "EffectiveCost")["cloud_ai"]["services"]
    assert [s["tokens"]["cost_per_million_tokens"] for s in effective if s["service"] == "Gemini API"] == ["1.85"]


def test_own_llm_usage_per_model_ac_req_011_3(wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-REQ-011-3: November has 3 calls (one refused); December's call is left out."""
    log = write_log(tmp_path / "llm_usage.jsonl", USAGE)
    rows = load_llm_usage(wh, log)
    own = ai_spend(wh, "2026-11", "BilledCost", rows, log)["own_llm_usage"]
    assert (own["calls"], own["total_tokens"], own["cost_usd"]) == (3, 1700, "0.001200")
    assert own["models"] == [
        {"model": "gemini/gemini-2.5-flash", "prompt_name": "variancelens_commentary", "prompt_version": "1.1.0",
         "calls": 2, "ok_calls": 1, "error_calls": 0, "refused_calls": 1, "prompt_tokens": 1000,
         "completion_tokens": 200, "total_tokens": 1200, "cost_usd": "0.001200"},
        {"model": "offline", "prompt_name": "variancelens_commentary", "prompt_version": "1.1.0",
         "calls": 1, "ok_calls": 1, "error_calls": 0, "refused_calls": 0, "prompt_tokens": 400,
         "completion_tokens": 100, "total_tokens": 500, "cost_usd": "0.000000"},
    ]  # fmt: skip
    assert "not billed cost" in own["note"]
    assert ai_spend(wh, "2026-10", "BilledCost", rows, log)["own_llm_usage"]["available"] is False


def test_missing_or_malformed_log_ac_req_011_3(wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-REQ-011-3: no log -> unavailable; a bad line -> ValueError naming it, nothing loaded."""
    missing = tmp_path / "none.jsonl"
    assert load_llm_usage(wh, missing) is None
    own = ai_spend(wh, "2026-11", "BilledCost", None, missing)["own_llm_usage"]
    assert own["available"] is False and own["reason"].startswith("no LLM usage log at ")
    bad = write_log(tmp_path / "bad.jsonl", [USAGE[0], {**USAGE[1], "prompt_tokens": -1}])
    with pytest.raises(ValueError, match="bad.jsonl line 2: prompt_tokens -1 is not a whole number >= 0"):
        load_llm_usage(wh, bad)
    assert "raw_llm_usage" not in wh.table_names()
    assert read_usage_log(write_log(tmp_path / "ok.jsonl", USAGE)).num_rows == 4


def test_command_prints_labelled_id_free_json_ac_req_011_4(
    sample_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """AC-REQ-011-4: rebuild, then ai-spend: exit 0, metric named, labels present, no ids or tags."""
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    assert pipeline.main(["rebuild", "--sample-dir", str(sample_dir)]) == pipeline.EXIT_OK
    capsys.readouterr()
    log = write_log(tmp_path / "llm_usage.jsonl", USAGE)
    code = pipeline.main(["ai-spend", "--month", "2026-11", "--metric", "BilledCost", "--usage-log", str(log)])
    text = capsys.readouterr().out
    assert code == pipeline.EXIT_OK
    facts = json.loads(text)
    assert (facts["cost_metric"], facts["data_source"]["synthetic"]) == ("BilledCost", True)
    assert facts["own_llm_usage"]["calls"] == 3
    for secret in ("ACCT-SECRET-1", "Sub X", "business_unit", "TempeAI", "N1", "RUN-SECRET", "CALL-SECRET", "abc"):
        assert secret not in text, secret
