"""REQ-012 LLM-assisted variance summary and NFR-003: commentary, verification, caps, usage log, report.

No test calls a real model: the offline writers stand in, and the one test of
the LiteLLM path replaces ``litellm.completion`` with a function that fails.
The sample facts come from SQL on the committed synthetic sample.
"""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens import pipeline
from variancelens.config import Settings
from variancelens.explain import llm as llm_module
from variancelens.explain.commentary import (
    HYPOTHESIS_STATUS,
    build_messages,
    facts_for_llm,
    load_prompt,
    make_offline_writer,
    offline_commentary,
)
from variancelens.explain.llm import BudgetExceeded, LLMCallError, LLMClient, UsageTracker
from variancelens.explain.verify import extract_figures, produce_verified_commentary, verify_commentary
from variancelens.ingest.load import load_sample
from variancelens.report.markdown import DATA_ONLY_NOTE, HYPOTHESES_HEADING, render_markdown
from variancelens.report.monthly import build_report
from variancelens.transform.models import build_models
from variancelens.variance.analysis import find_variances
from variancelens.warehouse import DuckDBWarehouse

OFFLINE = Settings(llm_model="offline")


@pytest.fixture(scope="module")
def sample_wh():
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    yield wh
    wh.close()


@pytest.fixture(scope="module")
def facts(sample_wh: DuckDBWarehouse) -> dict:
    """2026-11 as the model sees it: F1 unallocated 257.29 (5.8%), F2 Marketing over budget, driver Cloud Run."""
    return facts_for_llm(find_variances(sample_wh, "2026-11"))


def tracker(max_tokens: int = 20000, max_cost: str = "0.50") -> UsageTracker:
    return UsageTracker("run-test", "2026-11", "variancelens_commentary", "1.0.0", max_tokens, Decimal(max_cost))


def client_for(facts: dict, model: str = "offline", **kwargs) -> LLMClient:
    return LLMClient(model, kwargs.pop("tracker", None) or tracker(), offline_writer=make_offline_writer(facts, model))


def marketing(commentary: dict) -> dict:
    (item,) = [i for i in commentary["items"] if i["department"] == "Marketing"]
    return item


# --------------------------------------------------------------------------- AC-REQ-012-1
def test_facts_sent_carry_no_identifiers_ac_req_012_1(sample_wh: DuckDBWarehouse, facts: dict) -> None:
    """AC-REQ-012-1: no account, resource or line id, and no tag text, from the sample reaches the model."""
    text = json.dumps(build_messages(load_prompt(), facts))
    stg = sample_wh.table("stg_billing")
    identifiers = {
        value
        for column in (
            "line_id",
            "billing_account_id",
            "sub_account_id",
            "resource_id",
            "commitment_discount_id",
            "tags",
        )
        for (value,) in sample_wh.query(f"SELECT DISTINCT {column} FROM {stg} WHERE {column} IS NOT NULL")
    }
    assert len(identifiers) > 600  # the check is not vacuous: every line id, accounts, resources, tags
    leaked = sorted(i for i in identifiers if i in text)
    assert leaked == []
    for key in ("sub_account_id", "resource_id", "line_id", "billing_account_id", '"tags"'):
        assert key not in text


def test_identifier_fields_are_refused_before_any_call_ac_req_012_1(facts: dict) -> None:
    """AC-REQ-012-1: facts with an identifier field are refused in code, not only by the prompt."""
    bad = copy.deepcopy(facts)
    bad["findings"][1]["drivers"][0]["resource_id"] = "projects/x/instances/y"
    with pytest.raises(ValueError, match=r"facts\.findings\[1\]\.drivers\[0\]\.resource_id"):
        facts_for_llm(bad)


def test_findings_are_numbered_and_source_named(facts: dict) -> None:
    assert [(f["id"], f["kind"], f["department"]) for f in facts["findings"]] == [
        ("F1", "unallocated", "Unallocated"),
        ("F2", "over_budget", "Marketing"),
        ("F3", "daily_spike", "SRE"),
    ]
    assert facts["data_source"] == {"name": "data/sample", "synthetic": True}


# --------------------------------------------------------------------------- AC-REQ-012-2
def test_offline_commentary_verifies(facts: dict) -> None:
    result = verify_commentary(offline_commentary(facts), facts)
    assert result.passed, result.problems
    assert result.numbers_checked == result.numbers_matched > 20


def test_number_not_in_facts_fails_ac_req_012_2(facts: dict) -> None:
    """AC-REQ-012-2: a figure more than 0.5% from every fact fails; one within 0.5% passes."""
    commentary = offline_commentary(facts)
    marketing(commentary)["explanation"] += " This adds $218.40 to the quarter."  # 217.26 + 0.52%: not a fact
    result = verify_commentary(commentary, facts)
    assert not result.passed
    assert result.problems == ["F2.explanation: '$218.40' does not match any number in FACTS"]

    near = offline_commentary(facts)
    marketing(near)["explanation"] += " About $218.00 over."  # 217.26 + 0.34%
    assert verify_commentary(near, facts).passed


def test_structured_number_must_equal_its_own_finding_ac_req_012_2(facts: dict) -> None:
    commentary = offline_commentary(facts)
    marketing(commentary)["numbers"]["variance_amount"] = "257.29"  # a real fact, but not this finding's
    result = verify_commentary(commentary, facts)
    assert result.problems == ["F2: numbers.variance_amount = 257.29 but FACTS has 217.26"]


def test_coverage_missing_and_invented_findings_fail(facts: dict) -> None:
    commentary = offline_commentary(facts)
    commentary["items"] = [marketing(commentary), {**marketing(commentary), "finding_id": "F9"}]
    problems = verify_commentary(commentary, facts).problems
    assert "items[1] refers to unknown finding_id 'F9'" in problems
    assert "finding F1 (unallocated, Unallocated) is not covered" in problems


def test_retry_once_with_feedback_then_verified_ac_req_012_2(facts: dict) -> None:
    """AC-REQ-012-2: attempt 1 fails, attempt 2 gets the problems as feedback and passes."""
    seen: list[list[dict]] = []
    writer = make_offline_writer(facts, "offline-flaky")
    client = LLMClient("offline-flaky", tracker(), offline_writer=lambda m, a: (seen.append(m), writer(m, a))[1])
    outcome = produce_verified_commentary(client, load_prompt(), facts)
    assert (outcome.status, outcome.attempts) == ("verified", 2)
    assert "rejected by the automated check" not in seen[0][1]["content"]
    assert "'$4,750.00' does not match any number in FACTS" in seen[1][1]["content"]


def test_second_failure_gives_data_only_report_and_alert_ac_req_012_2(
    sample_wh: DuckDBWarehouse, tmp_path: Path
) -> None:
    """AC-REQ-012-2: fails twice -> no third call, data-only report, alert recorded, exit path not an error."""
    run = build_report(
        sample_wh, "2026-11", OFFLINE, model="offline-faulty", out_dir=tmp_path / "out", runs_dir=tmp_path / "runs"
    )
    assert (run.status, run.attempts) == ("fallback", 2)
    assert run.alerts == [
        "VarianceLens 2026-11: AI commentary failed verification after 2 attempt(s); the report has data only. "
        "See docs/runbook.md section 10."
    ]
    markdown = Path(run.markdown_path).read_text(encoding="utf-8")
    assert DATA_ONLY_NOTE in markdown
    for unverified in ("$4,750.00", "Quantum Annealer", "## Summary", HYPOTHESES_HEADING):
        assert unverified not in markdown
    assert "| Marketing | $627.26 | $410.00 | $217.26 | 53.0% |" in markdown  # the SQL figures are still there
    report = json.loads(Path(run.json_path).read_text(encoding="utf-8"))
    assert report["status"] == "fallback" and report["commentary"] is None
    saved = json.loads((tmp_path / "runs" / f"run_{run.run_id}.json").read_text(encoding="utf-8"))
    assert saved["alerts"] == run.alerts


def test_call_error_is_retried_then_falls_back(facts: dict) -> None:
    def broken(messages, attempt):
        raise TimeoutError("provider timed out")

    t = tracker()
    outcome = produce_verified_commentary(LLMClient("offline", t, offline_writer=broken), load_prompt(), facts)
    assert (outcome.status, outcome.attempts) == ("fallback", 2)
    assert [r.status for r in t.records] == ["error", "error"]
    assert "TimeoutError: provider timed out" in t.records[0].error


def test_litellm_failure_is_recorded_not_raised_raw(monkeypatch: pytest.MonkeyPatch, facts: dict) -> None:
    """The real-model path, with litellm.completion replaced: the failure becomes LLMCallError and a log row."""
    import litellm

    def fail(**kwargs):
        raise ConnectionError("no network in tests")

    monkeypatch.setattr(litellm, "completion", fail)
    monkeypatch.setattr(llm_module, "estimate_tokens", lambda model, messages: 1000)
    monkeypatch.setattr(llm_module, "estimate_cost", lambda model, p, c: Decimal("0.001"))
    t = tracker()
    with pytest.raises(LLMCallError, match="no network in tests"):
        LLMClient("gemini/gemini-2.5-flash", t).complete(build_messages(load_prompt(), facts))
    assert [(r.model, r.status) for r in t.records] == [("gemini/gemini-2.5-flash", "error")]


# --------------------------------------------------------------------------- AC-REQ-012-3
def test_observed_driver_not_in_facts_fails_ac_req_012_3(facts: dict) -> None:
    """AC-REQ-012-3: an observed driver must be one of the finding's SQL drivers."""
    commentary = offline_commentary(facts)
    marketing(commentary)["observed_drivers"].append({"provider": "Google Cloud", "service": "BigQuery"})
    assert verify_commentary(commentary, facts).problems == [
        "F2: observed driver Google Cloud BigQuery is not among this finding's drivers in FACTS; "
        "put unverified causes in 'hypotheses'"
    ]
    commentary = offline_commentary(facts)
    commentary["items"][0]["observed_drivers"] = [{"provider": "Google Cloud", "service": "Cloud Run"}]
    assert not verify_commentary(commentary, facts).passed  # a real driver, but of another finding


def test_hypothesis_needs_the_unverified_label_ac_req_012_3(facts: dict) -> None:
    commentary = offline_commentary(facts)
    assert marketing(commentary)["hypotheses"][0]["status"] == HYPOTHESIS_STATUS
    marketing(commentary)["hypotheses"][0]["status"] = "confirmed"
    marketing(commentary)["hypotheses"].append({"status": HYPOTHESIS_STATUS})
    assert verify_commentary(commentary, facts).problems == [
        f"F2: hypotheses[0] status must be exactly {HYPOTHESIS_STATUS!r}",
        "F2: hypotheses[1] needs a 'statement'",
    ]


def test_hypothesis_numbers_are_checked_too(facts: dict) -> None:
    commentary = offline_commentary(facts)
    marketing(commentary)["hypotheses"][0]["statement"] = "A $1,000.00 launch campaign may explain it."
    assert verify_commentary(commentary, facts).problems == [
        "F2.hypotheses[0]: '$1,000.00' does not match any number in FACTS"
    ]


def test_hypotheses_render_under_their_own_heading_ac_req_012_3(facts: dict) -> None:
    """AC-REQ-012-3: hypotheses appear only under the distinct heading, after the findings with their drivers."""
    commentary = offline_commentary(facts)
    markdown = render_markdown(facts, commentary, "verified", model="offline", prompt_version="1.0.0")
    findings, rest = markdown.split(f"## {HYPOTHESES_HEADING}")
    statement = marketing(commentary)["hypotheses"][0]["statement"]
    assert statement not in findings
    assert f"- F2 Marketing: {statement} _({HYPOTHESIS_STATUS})_" in rest.split("## Departments")[0]
    assert "| Google Cloud | Cloud Run | $385.60 | $610.80 | $225.20 | 58.4% |" in findings


def test_unexplained_variance_must_say_owner_confirms_ac_nfr_003_3(facts: dict) -> None:
    """AC-NFR-003-3: no SQL driver -> the explanation says the cause needs the budget owner's confirmation."""
    no_drivers = copy.deepcopy(facts)
    no_drivers["findings"][1]["drivers"] = []
    commentary = offline_commentary(no_drivers)
    assert marketing(commentary)["observed_drivers"] == []
    assert verify_commentary(commentary, no_drivers).passed
    marketing(commentary)["explanation"] = "Marketing spent $627.26 against a budget of $410.00."
    assert verify_commentary(commentary, no_drivers).problems == [
        "F2: FACTS has no driver for this finding, so the explanation must say the cause needs confirmation "
        "from the budget owner"
    ]


# --------------------------------------------------------------------------- AC-NFR-003-2 / -4
def test_every_call_is_logged_ac_nfr_003_2(facts: dict, tmp_path: Path) -> None:
    """AC-NFR-003-2: model, prompt version, input hash, tokens and USD cost for each call."""
    t = tracker()
    produce_verified_commentary(client_for(facts, "offline-flaky", tracker=t), load_prompt(), facts)
    t.write_jsonl(tmp_path / "usage.jsonl")
    rows = [json.loads(line) for line in (tmp_path / "usage.jsonl").read_text().splitlines()]
    assert [(r["attempt"], r["status"]) for r in rows] == [(1, "ok"), (2, "ok")]
    for r in rows:
        assert r["model"] == "offline-flaky" and r["prompt_version"] == "1.0.0"
        assert len(r["input_sha256"]) == 64 and r["total_tokens"] == r["prompt_tokens"] + r["completion_tokens"] > 0
        assert r["cost_usd"] == "0"
    assert rows[0]["input_sha256"] != rows[1]["input_sha256"]  # the retry carries feedback


def test_cap_refuses_before_calling_ac_nfr_003_4(sample_wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-NFR-003-4: a run whose token cap would be passed makes no call, logs the refusal, sends data only."""
    capped = Settings(llm_model="offline", llm_max_tokens_per_run=500)
    run = build_report(sample_wh, "2026-11", capped, out_dir=tmp_path / "out", runs_dir=tmp_path / "runs")
    assert (run.status, run.attempts, run.tokens_used) == ("fallback", 0, 0)
    (row,) = [json.loads(x) for x in (tmp_path / "runs" / "llm_usage.jsonl").read_text().splitlines()]
    assert row["status"] == "refused_budget" and "LLM_MAX_TOKENS_PER_RUN=500" in row["error"]
    assert "LLM cap reached, no call made" in run.alerts[0]
    assert DATA_ONLY_NOTE in Path(run.markdown_path).read_text(encoding="utf-8")


def test_cost_cap_counts_what_was_already_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_module, "estimate_cost", lambda model, p, c: Decimal("0.30"))
    t = tracker(max_cost="0.50")
    t.guard("some/model", 100, 100)  # 0 + 0.30 <= 0.50
    t.records.append(llm_module.UsageRecord(**{**_record(), "cost_usd": Decimal("0.25")}))
    with pytest.raises(BudgetExceeded, match=r"cost cap: used \$0.2500 \+ next call up to \$0.3000"):
        t.guard("some/model", 100, 100)


def _record() -> dict:
    return dict(
        run_id="r", call_id="c", called_at="t", report_month="2026-11", attempt=1, model="m", prompt_name="p",
        prompt_version="1", input_sha256="0" * 64, input_chars=1, prompt_tokens=1, completion_tokens=1,
        total_tokens=2, cost_usd=Decimal("0"), latency_ms=1, status="ok", error=None, output_text=None,
    )  # fmt: skip


# --------------------------------------------------------------------------- pieces
def test_figures_ignore_dates_ids_years_and_small_counts() -> None:
    text = "In 2026-11 (November 2026), F2 rose $1,234.56 or 19.6%, across 3 services and 1,200 hours on A100."
    assert [(f.raw, f.value, f.is_pct) for f in extract_figures(text)] == [
        ("$1,234.56", Decimal("1234.56"), False),
        ("19.6%", Decimal("19.6"), True),
        ("1,200", Decimal("1200"), False),
    ]


def test_prompt_loads_with_version() -> None:
    prompt = load_prompt()
    assert (prompt.name, prompt.version) == ("variancelens_commentary", "1.1.0")
    assert HYPOTHESIS_STATUS in prompt.system and HYPOTHESIS_STATUS in prompt.user_template


def test_llm_settings_from_env() -> None:
    s = Settings.from_env(
        {"LLM_MODEL": "gemini/gemini-2.5-flash", "LLM_MAX_TOKENS_PER_RUN": "9000", "LLM_MAX_COST_USD_PER_RUN": "0.10"},
        env_file=None,
    )
    assert (s.llm_model, s.llm_max_tokens_per_run, s.llm_max_cost_usd_per_run) == (
        "gemini/gemini-2.5-flash", 9000, Decimal("0.10")
    )  # fmt: skip
    with pytest.raises(ValueError, match="LLM_MAX_TOKENS_PER_RUN='lots' is not a whole number"):
        Settings.from_env({"LLM_MAX_TOKENS_PER_RUN": "lots"}, env_file=None)


def test_cli_report_writes_verified_report_and_blocks_on_failed_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.setenv("VARIANCELENS_BACKEND", "duckdb")
    monkeypatch.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp_path / "local.duckdb"))
    monkeypatch.setenv("LLM_MODEL", "offline")  # never a real model, whatever .env says
    assert pipeline.main(["rebuild"]) == pipeline.EXIT_OK
    capsys.readouterr()
    args = ["report", "--month", "2026-11", "--out-dir", str(tmp_path / "out"), "--runs-dir", str(tmp_path / "runs")]
    assert pipeline.main(args) == pipeline.EXIT_OK
    run = json.loads(capsys.readouterr().out)
    assert (run["status"], run["model"], run["alerts"]) == ("verified", "offline", [])
    markdown = (tmp_path / "out" / "report_2026-11.md").read_text(encoding="utf-8")
    assert "## Summary" in markdown and f"## {HYPOTHESES_HEADING}" in markdown

    wh = DuckDBWarehouse(tmp_path / "local.duckdb")
    wh.execute(f"UPDATE {wh.table('stg_billing')} SET service_name = NULL WHERE billing_month = '2026-11'")
    wh.close()
    (tmp_path / "out" / "report_2026-11.md").unlink()
    assert pipeline.main(args) == pipeline.EXIT_DQ
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "out" / "report_2026-11.md").exists()
