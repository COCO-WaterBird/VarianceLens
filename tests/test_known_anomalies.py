"""Known-answer test: every anomaly injected by synthesize_history.py must be
found by the pipeline AND mentioned in the (verified) commentary."""
from __future__ import annotations

import json

import pytest

from finops_reporter.config import Settings
from finops_reporter.pipeline import run
from finops_reporter.quality import blocking_failures, run_checks
from finops_reporter.summarize import offline_summary
from finops_reporter.variance import find_variances
from finops_reporter.verify import verify_summary

from conftest import synthetic_available

pytestmark = pytest.mark.skipif(not synthetic_available(), reason="synthetic data not generated")


def test_checks_pass_on_synthetic(synthetic_wh, known_anomalies):
    results = run_checks(synthetic_wh, known_anomalies["report_month"])
    assert blocking_failures(results) == []


def test_every_known_anomaly_is_detected(synthetic_wh, known_anomalies):
    res = find_variances(synthetic_wh, known_anomalies["report_month"])
    found = {(f.kind, f.department) for f in res.findings}
    for a in known_anomalies["anomalies"]:
        assert (a["kind"], a["department"]) in found, f"missed {a['id']}"
    spikes = [f for f in res.findings if f.kind == "daily_spike"]
    for a in known_anomalies["anomalies"]:
        if a["kind"] == "daily_spike":
            assert any(f.context.get("date") == a["day"] for f in spikes)


def test_no_false_alarm_in_quiet_month(synthetic_wh):
    """2026-08 has no injected anomaly: nothing should cross the alert thresholds."""
    res = find_variances(synthetic_wh, "2026-08")
    assert [f for f in res.findings if f.severity == "alert"] == []


def test_commentary_mentions_every_anomaly(synthetic_wh, known_anomalies):
    res = find_variances(synthetic_wh, known_anomalies["report_month"])
    facts = res.facts()
    summary = offline_summary(facts)
    assert verify_summary(summary, facts).passed
    by_id = {f["id"]: f for f in facts["findings"]}
    covered = {(by_id[i["finding_id"]]["kind"], i["department"]) for i in summary["items"]}
    text = json.dumps(summary)
    for a in known_anomalies["anomalies"]:
        assert (a["kind"], a["department"]) in covered, a["id"]
        assert a["department"] in text


@pytest.mark.parametrize("model, status, attempts", [
    ("offline", "verified", 1),
    ("offline-flaky", "verified", 2),
    ("offline-faulty", "fallback", 2),
])
def test_pipeline_end_to_end(tmp_path, model, status, attempts, known_anomalies, monkeypatch):
    for var in ("SLACK_WEBHOOK_URL", "ALERT_SLACK_WEBHOOK_URL", "SMTP_HOST"):
        monkeypatch.delenv(var, raising=False)
    import finops_reporter.notify as notify
    monkeypatch.setattr(notify, "OUTPUT_DIR", tmp_path / "out")
    settings = Settings(data_source="synthetic-demo", backend="duckdb", duckdb_path=tmp_path / "wh.duckdb",
                        llm_model=model)
    month = known_anomalies["report_month"]
    code = run(month, settings, output_dir=tmp_path / "out", runs_dir=tmp_path / "runs")
    assert code == 0
    out = json.loads((tmp_path / "out" / f"report_{month}.json").read_text())
    assert out["status"] == status
    assert len(out["attempt_history"]) == attempts
    assert out["facts"]["data_source"]["id"] == "synthetic-demo"
    assert all(v["available"] for v in out["facts"]["availability"].values())
    md = (tmp_path / "out" / f"report_{month}.md").read_text()
    assert "Department table" in md
    assert "[synthetic demo data]" in md.splitlines()[0]
    assert "Not available for this data" not in md
    if status == "fallback":
        assert "AI commentary withheld" in md
        assert "AI commentary failed verification" in (tmp_path / "out" / "alerts.log").read_text()
