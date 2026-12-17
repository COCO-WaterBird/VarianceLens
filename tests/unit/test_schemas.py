"""REQ-020 API and JSON integration: every JSON document names a versioned schema and matches it.

The documents are produced by the real commands on the committed sample
(DuckDB, offline models), once per module; the variants cover the shapes a
consumer must handle: a fallback report with no commentary, a period
comparison that is unavailable, AI spend with no AI lines and no usage log.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from variancelens import pipeline
from variancelens.config import EVALS_DIR, SCHEMAS_DIR
from variancelens.explain.commentary import build_messages, facts_for_llm, load_prompt
from variancelens.ingest.load import load_sample
from variancelens.schemas import DOCUMENTS, SHARED, load_schema, schema_path, schema_version, stamp, validator
from variancelens.transform.models import build_models
from variancelens.variance.analysis import find_variances
from variancelens.warehouse import DuckDBWarehouse

# Same list as tests/unit/conftest.py (the autouse guard there is function-scoped).
NOTIFICATION_VARIABLES = (
    "SLACK_WEBHOOK_URL", "ALERT_SLACK_WEBHOOK_URL", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_FROM", "EMAIL_TO",
)  # fmt: skip

# Each schema file's version and SHA-256. A change to a file fails this table on purpose: bump the
# document's schema_version (minor for a new optional field, major for a removed, renamed or retyped
# one), record the new hash, and update docs/data_dictionary.md. A change to common.schema.json changes
# every document that refers to it, so bump those too.
FINGERPRINTS = {
    "common": (None, "17468f20281b4064df4cf231b04190545b11ad03a970d796a5c42756b4d47c3c"),
    "variance_facts": ("1.0", "a800d71d2674d3ef6d042bd3c5e5c4ab22cbec04cd128ebee0eeac235d3bc2da"),
    # 1.1: optional focus_version (ING-04)
    "report": ("1.1", "849a4c2e877e7704f75b94d2856fddb0614d2a356f189e853cc8dfadc4408af7"),
    "run": ("1.0", "2fd5f6b3c41cad6d8a49dd54b8b6ccd631861a2ab28f76bb796f95020216485f"),
    "showback": ("1.1", "7f74e62b710fe95ee1d266f91ffb353257175b3adf8d1d82f48f6f19ab41d524"),
    "ai_spend": ("1.0", "183d333a4dfaf58be1afcd4e9ce403b6058f87d1891856f4cfea9fd5dca10e7e"),
    "forecast": ("1.0", "1c9eab6b08c7e26e1ab6e6bb57162f43f735d0777fda11ca2644cb02706986ab"),
    "rebuild_summary": ("1.0", "13d352ef97e067af3ffb9e7ade94cc62c7394fb44e7937c7db0b79e9c35758a3"),
    "evals_summary": ("1.0", "bed1096f94283800eab9410b28a20ed0c0464fb1e13a49855694d438d63c3065"),
    "llm_usage_record": ("1.0", "f1667add0062d56cb19d72ec656403e891599dca6b1eefa6478c568686bb3444"),
    # 1.1: optional channel attempts (REQ-016)
    "notify_summary": ("1.1", "a2e083d9141b1a46756872404b0fe8d718f11b4c1283fcce73f5ad59195fb93e"),
    "notification": ("1.0", "e99b0afbdefd32a0589d88a45f7496e548050270818774b990ff96ae5bdc7bdd"),
    # 1.1: step "forecast" (REQ-017)
    "step_record": ("1.1", "6538f47daf9ad15b5b589e84e40c0de31b1663d6ef419682733615de7a08c05e"),
    "workflow_status": ("1.1", "a520d718d3ef4a1377daae6f40e9324b82f52e874c9fbaf05961de9b8dc608db"),
}


def run(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = pipeline.main(argv)
    return code, out.getvalue()


@pytest.fixture(scope="module")
def outputs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Every command run once on the sample; documents keyed by a short label."""
    tmp = tmp_path_factory.mktemp("req020")
    docs: dict[str, Any] = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("VARIANCELENS_BACKEND", "duckdb")
        mp.setenv("VARIANCELENS_DUCKDB_PATH", str(tmp / "local.duckdb"))
        mp.setenv("VARIANCELENS_COST_METRIC", "EffectiveCost")
        mp.setenv("LLM_MODEL", "offline")  # never a real model, whatever .env says
        for name in NOTIFICATION_VARIABLES:  # module scope runs before the autouse guard: blank them here too
            mp.setenv(name, "")
        mp.setenv("VARIANCELENS_STEP_LOG", str(tmp / "steps.jsonl"))  # this module's own step log (REQ-015)
        runs, out = tmp / "runs", tmp / "out"

        def cli(label: str, argv: list[str]) -> None:
            code, text = run(argv)
            assert code == pipeline.EXIT_OK, (label, code)
            docs[label] = json.loads(text)

        cli("rebuild", ["rebuild"])
        cli("variance", ["variance", "--month", "2026-11"])
        cli("variance_period", ["variance", "--month", "2026-11", "--period-months", "2", "--metric", "BilledCost"])
        cli("variance_period_unavailable", ["variance", "--month", "2026-11", "--period-months", "3"])
        cli("variance_first_month", ["variance", "--month", "2026-08"])
        report_args = ["--month", "2026-11", "--out-dir", str(out), "--runs-dir", str(runs)]
        cli("run_verified", ["report", *report_args])
        docs["report_verified"] = json.loads((out / "report_2026-11.json").read_text(encoding="utf-8"))
        cli("run_fallback", ["report", *report_args, "--model", "offline-faulty"])
        docs["report_fallback"] = json.loads((out / "report_2026-11.json").read_text(encoding="utf-8"))
        docs["run_file"] = json.loads((runs / f"run_{docs['run_fallback']['run_id']}.json").read_text(encoding="utf-8"))
        cli("notify_dry_run", ["notify", "--month", "2026-11", "--out-dir", str(out), "--runs-dir", str(runs)])
        assert run(["showback", "--month", "2026-11", "--out-dir", str(out)])[0] == pipeline.EXIT_OK
        docs["showback"] = json.loads((out / "showback_2026-11.json").read_text(encoding="utf-8"))
        usage_log = runs / "llm_usage.jsonl"
        docs["usage_lines"] = [json.loads(line) for line in usage_log.read_text(encoding="utf-8").splitlines()]
        cli("ai_spend", ["ai-spend", "--month", "2026-11", "--usage-log", str(usage_log)])
        cli("forecast_complete", ["forecast", "--month", "2026-11"])  # the sample has no month in progress
        wh = DuckDBWarehouse(tmp / "local.duckdb")
        wh.execute(f"DELETE FROM {wh.table('mart_ai_spend')} WHERE billing_month = '2026-11'")  # test-only DML
        wh.close()
        cli("ai_spend_none", ["ai-spend", "--month", "2026-11", "--usage-log", str(tmp / "no_such.jsonl")])
        cli("evals", ["evals", "--model", "offline"])
        cli("status", ["status", "--month", "2026-11"])
        steps = (tmp / "steps.jsonl").read_text(encoding="utf-8").splitlines()
        docs["step_records"] = [json.loads(line) for line in steps]
    return docs


SCHEMA_OF = {
    "rebuild": "rebuild_summary",
    "variance": "variance_facts",
    "variance_period": "variance_facts",
    "variance_period_unavailable": "variance_facts",
    "variance_first_month": "variance_facts",
    "run_verified": "run",
    "run_fallback": "run",
    "run_file": "run",
    "report_verified": "report",
    "report_fallback": "report",
    "showback": "showback",
    "ai_spend": "ai_spend",
    "ai_spend_none": "ai_spend",
    "forecast_complete": "forecast",
    "evals": "evals_summary",
    "notify_dry_run": "notify_summary",
    "status": "workflow_status",
}


def errors(name: str, document: Any) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator(name).iter_errors(document)]


# --------------------------------------------------------------------------- AC-REQ-020-1
def test_every_document_has_a_valid_schema_ac_req_020_1() -> None:
    """AC-REQ-020-1: one Draft 2020-12 schema per document, each valid, with a urn $id and a schema_version const."""
    files = sorted(p.name for p in SCHEMAS_DIR.glob("*.schema.json"))
    assert files == sorted(f"{n}.schema.json" for n in (*DOCUMENTS, SHARED))
    for name in (*DOCUMENTS, SHARED):
        schema = load_schema(name)
        Draft202012Validator.check_schema(schema)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert schema["$id"] == f"urn:variancelens:schema:{name}"
    for name in DOCUMENTS:
        assert load_schema(name)["properties"]["schema"] == {"const": name}
        assert schema_version(name) == FINGERPRINTS[name][0]
    with pytest.raises(ValueError, match="unknown schema"):
        schema_path("facts")


@pytest.mark.parametrize("label", sorted(SCHEMA_OF))
def test_each_output_names_its_schema_ac_req_020_1(outputs: dict[str, Any], label: str) -> None:
    """AC-REQ-020-1: every document a command writes or prints starts with schema and schema_version."""
    document = outputs[label]
    assert list(document)[:2] == ["schema", "schema_version"] or label == "rebuild"  # rebuild sorts its keys
    assert (document["schema"], document["schema_version"]) == (SCHEMA_OF[label], FINGERPRINTS[SCHEMA_OF[label]][0])


def test_usage_log_lines_name_their_schema_ac_req_020_1(outputs: dict[str, Any]) -> None:
    """AC-REQ-020-1: each usage-log line written by the two report runs carries the stamp."""
    lines = outputs["usage_lines"]
    assert len(lines) == 3  # offline: 1 call; offline-faulty: first call and the retry
    assert {(r["schema"], r["schema_version"]) for r in lines} == {("llm_usage_record", "1.0")}


# --------------------------------------------------------------------------- AC-REQ-020-2
@pytest.mark.parametrize("label", sorted(SCHEMA_OF))
def test_outputs_match_their_schema_ac_req_020_2(outputs: dict[str, Any], label: str) -> None:
    """AC-REQ-020-2: real outputs, including the unavailable and fallback variants, validate."""
    assert errors(SCHEMA_OF[label], outputs[label]) == []


def test_usage_log_lines_match_their_schema_ac_req_020_2(outputs: dict[str, Any]) -> None:
    for line in outputs["usage_lines"]:
        assert errors("llm_usage_record", line) == []


def test_step_records_match_their_schema_ac_req_020_2(outputs: dict[str, Any]) -> None:
    """Every command run by the fixture (all but status) left one valid step record (REQ-015)."""
    records = outputs["step_records"]
    assert [r["step"] for r in records] == [
        "rebuild", "variance", "variance", "variance", "variance", "report", "report", "notify",
        "showback", "ai-spend", "forecast", "ai-spend", "evals",
    ]  # fmt: skip
    for record in records:
        assert errors("step_record", record) == []


def test_variants_are_what_they_claim_ac_req_020_2(outputs: dict[str, Any]) -> None:
    """AC-REQ-020-2: the variant documents really exercise the optional shapes."""
    assert outputs["report_verified"]["status"] == "verified" and outputs["report_verified"]["commentary"]
    assert (outputs["report_fallback"]["status"], outputs["report_fallback"]["commentary"]) == ("fallback", None)
    assert outputs["variance_period"]["period_over_period"]["available"] is True
    assert outputs["variance_period_unavailable"]["period_over_period"]["available"] is False
    assert outputs["variance_first_month"]["availability"]["month_over_month"]["available"] is False
    assert [f["kind"] for f in outputs["variance"]["findings"]] == ["unallocated", "over_budget", "daily_spike"]
    assert outputs["ai_spend"]["cloud_ai"]["available"] is True
    assert outputs["ai_spend_none"]["cloud_ai"]["available"] is False
    assert outputs["forecast_complete"]["forecast"]["available"] is False
    assert outputs["ai_spend_none"]["own_llm_usage"]["available"] is False
    assert outputs["evals"]["passed"] == outputs["evals"]["cases"] == len(list(EVALS_DIR.glob("*.json")))


def _report(outputs: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(outputs["report_verified"])


BROKEN = {
    "money as a JSON number": lambda d: d["facts"]["totals"].update(total_cost=4449.17),
    "money with three places": lambda d: d["facts"]["totals"].update(total_cost="4449.170"),
    "required field missing": lambda d: d["facts"].pop("cost_metric"),
    "unknown field in SQL facts": lambda d: d["facts"].update(account_id="123"),
    "unknown field in a finding": lambda d: d["facts"]["findings"][0].update(resource_id="r-1"),
    "metric not FOCUS": lambda d: d["facts"].update(cost_metric="ListCost"),
    "finding without id sent to the model": lambda d: d["facts"]["findings"][0].pop("id"),
    "verified without commentary": lambda d: d.update(commentary=None),
    "hypothesis not labelled": lambda d: d["commentary"]["items"][1]["hypotheses"][0].update(status="likely"),
    "wrong schema version": lambda d: d.update(schema_version="2.0"),
    "schema stamp missing": lambda d: d.pop("schema"),
}


@pytest.mark.parametrize("change", sorted(BROKEN))
def test_broken_documents_fail_ac_req_020_2(outputs: dict[str, Any], change: str) -> None:
    """AC-REQ-020-2: a contract break is caught, not silently accepted."""
    document = _report(outputs)
    BROKEN[change](document)
    assert errors("report", document), change


def test_minimal_verified_commentary_validates_ac_req_020_2(outputs: dict[str, Any]) -> None:
    """AC-REQ-020-2: the commentary schema promises only what verify enforces (nulls and extra keys allowed)."""
    document = _report(outputs)
    for item in document["commentary"]["items"]:
        item.update(observed_drivers=None, hypotheses=None, numbers=None, note="extra key from the model")
        item.pop("title"), item.pop("recommended_action")
    document["commentary"].pop("data_caveats")
    assert errors("report", document) == []


# --------------------------------------------------------------------------- AC-REQ-020-3
def test_schema_files_match_their_recorded_version_ac_req_020_3() -> None:
    """AC-REQ-020-3: changing a schema without recording a new version (and hash) fails here."""

    def fingerprint(name: str) -> str:
        return hashlib.sha256(schema_path(name).read_bytes()).hexdigest()

    actual = {
        name: (None if name == SHARED else schema_version(name), fingerprint(name)) for name in (*DOCUMENTS, SHARED)
    }
    assert actual == FINGERPRINTS


def test_stamp_uses_the_schema_file_version_ac_req_020_3() -> None:
    """AC-REQ-020-3: the code stamps the version the schema declares; an existing stamp is replaced, input unchanged."""
    original = {"schema": "old", "schema_version": "0.9", "a": 1}
    stamped = stamp("run", original)
    assert stamped == {"schema": "run", "schema_version": schema_version("run"), "a": 1}
    assert original["schema"] == "old"
    with pytest.raises(ValueError, match="no version of their own"):
        schema_version(SHARED)


def test_usage_lines_from_before_req_020_still_validate_ac_req_020_3(outputs: dict[str, Any]) -> None:
    """AC-REQ-020-3: the log is append-only; a line without the stamp reads as 1.0, a half stamp does not."""
    line = {k: v for k, v in outputs["usage_lines"][0].items() if k not in ("schema", "schema_version")}
    assert errors("llm_usage_record", line) == []
    assert errors("llm_usage_record", {**line, "schema": "llm_usage_record"})


# --------------------------------------------------------------------------- AC-REQ-020-4
def test_model_input_is_not_stamped_ac_req_020_4() -> None:
    """AC-REQ-020-4: the facts and messages sent to the model carry no schema fields."""
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    facts = facts_for_llm(find_variances(wh, "2026-11"))
    wh.close()
    assert "schema" not in facts and "schema_version" not in facts
    text = json.dumps(build_messages(load_prompt(), facts))
    assert "schema_version" not in text and "llm_usage_record" not in text
    for case in EVALS_DIR.glob("*.json"):
        assert "schema_version" not in case.read_text(encoding="utf-8"), case.name


def test_report_facts_equal_the_facts_sent_ac_req_020_4(outputs: dict[str, Any]) -> None:
    """AC-REQ-020-4: the report's facts are what the model saw: the variance facts plus data source and ids."""
    sent = outputs["report_verified"]["facts"]
    printed = {k: v for k, v in outputs["variance"].items() if k not in ("schema", "schema_version")}
    assert {k: v for k, v in sent.items() if k != "data_source"} == {
        **printed,
        "findings": [{"id": f"F{i}", **f} for i, f in enumerate(printed["findings"], start=1)],
    }
