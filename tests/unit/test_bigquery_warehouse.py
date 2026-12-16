"""REQ-003 BigQuery Integration, without BigQuery: a fake client records every call.

The fake implements only the client methods the warehouse may use. Streaming
inserts raise, so any use of them fails the test.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from google.api_core.exceptions import NotFound

from variancelens import pipeline
from variancelens.config import ROOT, SQL_DIR, Settings
from variancelens.ingest.load import load_sample
from variancelens.transform.staging import build_staging
from variancelens.warehouse import BigQueryWarehouse, DuckDBWarehouse, connect


class FakeJob:
    def __init__(self, rows: list | None = None):
        self._rows = rows or []

    def result(self) -> list:
        return self._rows


class FakeClient:
    def __init__(self, project: str = "sample-project", location: str = "US"):
        self.project = project
        self.location = location
        self.datasets: list[tuple[str, str, bool]] = []
        self.loads: list[tuple[str, object, pa.Table]] = []
        self.queries: list[str] = []
        self.tables: dict[str, pa.Table] = {}

    def create_dataset(self, dataset, exists_ok: bool = False) -> None:
        self.datasets.append((dataset.dataset_id, dataset.location, exists_ok))

    def load_table_from_file(self, file_obj, destination: str, job_config=None) -> FakeJob:
        table = pq.read_table(file_obj)
        self.loads.append((destination, job_config, table))
        self.tables[destination] = table
        return FakeJob()

    def query(self, sql: str) -> FakeJob:
        self.queries.append(sql)
        return FakeJob()

    def get_table(self, table_id: str):
        if table_id not in self.tables:
            raise NotFound(table_id)
        return SimpleNamespace(schema=[SimpleNamespace(name=n) for n in self.tables[table_id].column_names])

    def list_tables(self, dataset_id: str) -> list:
        return [SimpleNamespace(table_id=t.rsplit(".", 1)[1]) for t in self.tables if t.startswith(dataset_id + ".")]

    def insert_rows(self, *args, **kwargs):
        raise AssertionError("streaming insert used: the BigQuery sandbox rejects it")

    insert_rows_json = insert_rows
    insert_rows_from_dataframe = insert_rows

    def close(self) -> None:
        pass


@pytest.fixture()
def fake() -> FakeClient:
    return FakeClient()


@pytest.fixture()
def bq(fake: FakeClient) -> BigQueryWarehouse:
    return BigQueryWarehouse("sample-project", "vl_test", "US", client=fake)


def test_loads_use_parquet_load_jobs_with_write_truncate_ac_req_003_2(fake: FakeClient, bq: BigQueryWarehouse) -> None:
    """AC-REQ-003-2: every raw table is a load job with WRITE_TRUNCATE; no streaming insert."""
    load_sample(bq)

    destinations = [destination for destination, _, _ in fake.loads]
    assert destinations == [
        "sample-project.vl_test.raw_focus_billing",
        "sample-project.vl_test.raw_gcp_billing_export",
        "sample-project.vl_test.raw_budget",
        "sample-project.vl_test.raw_cloudability_costs",  # empty without the optional export (REQ-019)
        "sample-project.vl_test.raw_load_manifest",
    ]
    for _, job_config, _ in fake.loads:
        assert job_config.write_disposition == "WRITE_TRUNCATE"
        assert job_config.source_format == "PARQUET"
    assert ("vl_test", "US", True) in fake.datasets


def test_loaded_parquet_keeps_exact_money_types_ac_req_003_2(fake: FakeClient, bq: BigQueryWarehouse) -> None:
    """AC-REQ-003-2: the load job carries decimal(38, 9) money (NUMERIC in BigQuery) and UTC timestamps."""
    load_sample(bq)
    focus = fake.tables["sample-project.vl_test.raw_focus_billing"]
    assert focus.num_rows == 646
    assert focus.schema.field("BilledCost").type == pa.decimal128(38, 9)
    assert focus.schema.field("ChargePeriodStart").type == pa.timestamp("us", tz="UTC")
    assert sum(focus.column("BilledCost").to_pylist(), Decimal(0)) == Decimal("15433.83")


def test_reload_is_truncate_again_ac_req_003_2(fake: FakeClient, bq: BigQueryWarehouse) -> None:
    """AC-REQ-003-2: a second load replaces again (there is no append path)."""
    load_sample(bq)
    load_sample(bq)
    assert len(fake.loads) == 10
    assert {job_config.write_disposition for _, job_config, _ in fake.loads} == {"WRITE_TRUNCATE"}


def test_staging_sql_runs_as_ddl_in_the_configured_dataset_ac_req_003_3(
    fake: FakeClient, bq: BigQueryWarehouse
) -> None:
    """AC-REQ-003-3: the SQL sent to BigQuery uses the dataset from settings, as DDL only."""
    load_sample(bq)
    build_staging(bq)
    (sql,) = fake.queries
    assert sql.startswith("-- Staging") and "CREATE OR REPLACE TABLE vl_test.stg_billing AS" in sql
    assert "FROM vl_test.raw_focus_billing" in sql and "FROM vl_test.raw_gcp_billing_export" in sql
    assert "FORMAT_TIMESTAMP('%Y-%m'" in sql and "DECIMAL(38, 9)" not in sql


def test_project_and_dataset_come_from_settings_ac_req_003_3(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-REQ-003-3: GCP_PROJECT_ID and BQ_DATASET select the project and dataset."""
    created: list[tuple[str, str]] = []

    def client_factory(project: str, location: str) -> FakeClient:
        created.append((project, location))
        return FakeClient(project, location)

    monkeypatch.setattr("google.cloud.bigquery.Client", client_factory)
    settings = Settings.from_env(
        {
            "VARIANCELENS_BACKEND": "bigquery",
            "GCP_PROJECT_ID": "my-sandbox",
            "BQ_DATASET": "finance_vl",
            "BQ_LOCATION": "EU",
        },
        env_file=None,
    )
    wh = connect(settings)
    assert isinstance(wh, BigQueryWarehouse)
    assert (wh.project, wh.dataset, wh.location) == ("my-sandbox", "finance_vl", "EU")
    assert created == [("my-sandbox", "EU")]
    assert wh.table("stg_billing") == "finance_vl.stg_billing"


def test_no_dataset_name_hard_coded_ac_req_003_3() -> None:
    """AC-REQ-003-3: SQL and Python of the package reference tables only through the configured dataset."""
    qualified = re.compile(r"\b(variancelens|finops_raw|finops_mart)\.(raw|stg|mart)_\w+")
    files = [*(SQL_DIR / "variancelens").rglob("*.sql"), *(ROOT / "src" / "variancelens").rglob("*.py")]
    offenders = [str(p.relative_to(ROOT)) for p in files if qualified.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_bigquery_backend_needs_a_project_ac_req_003_3() -> None:
    """AC-REQ-003-3: BigQuery without GCP_PROJECT_ID stops with what to set and how to sign in."""
    with pytest.raises(ValueError, match="GCP_PROJECT_ID.*gcloud auth application-default login"):
        Settings.from_env({"VARIANCELENS_BACKEND": "bigquery"}, env_file=None)
    with pytest.raises(ValueError, match="not one of duckdb, bigquery"):
        Settings.from_env({"VARIANCELENS_BACKEND": "postgres"}, env_file=None)


def test_env_file_is_read_and_environment_wins(tmp_path: Path) -> None:
    """REQ-003: .env values (inline comments stripped) are used unless the environment sets the variable."""
    env_file = tmp_path / ".env"
    env_file.write_text("BQ_DATASET=from_file   # dataset\nBQ_LOCATION=EU\n", encoding="utf-8")
    settings = Settings.from_env({"BQ_LOCATION": "US"}, env_file=env_file)
    assert (settings.backend, settings.bq_dataset, settings.bq_location) == ("duckdb", "from_file", "US")


def test_dml_never_appears_in_sql_ac_req_003_1() -> None:
    """AC-REQ-003-1: no file under sql/ contains INSERT, UPDATE, DELETE or MERGE (comments ignored)."""
    dml = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE)\b", re.IGNORECASE)
    offenders = []
    for path in sorted(SQL_DIR.rglob("*.sql")):
        code = "\n".join(line.split("--", 1)[0] for line in path.read_text(encoding="utf-8").splitlines())
        if dml.search(code):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_duckdb_file_named_like_the_dataset_is_refused(tmp_path: Path) -> None:
    """REQ-003: DuckDB would name the catalog like the schema and every query would be ambiguous."""
    with pytest.raises(ValueError, match="must not be named like the dataset"):
        DuckDBWarehouse(tmp_path / "variancelens.duckdb", "variancelens")


def run_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, env: dict[str, str], *args: str):
    for key in ("VARIANCELENS_BACKEND", "GCP_PROJECT_ID", "BQ_DATASET", "VARIANCELENS_DUCKDB_PATH"):
        monkeypatch.setenv(key, env.get(key, ""))
    code = pipeline.main(["rebuild", *args])
    return code, capsys.readouterr().out


def test_rebuild_twice_gives_identical_tables_and_totals(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path
) -> None:
    """AC-REQ-003-4 locally (DuckDB file): two rebuilds print the same tables, row counts and totals."""
    env = {"VARIANCELENS_BACKEND": "duckdb", "VARIANCELENS_DUCKDB_PATH": str(tmp_path / "local.duckdb")}
    first_code, first = run_cli(monkeypatch, capsys, env)
    second_code, second = run_cli(monkeypatch, capsys, env)
    assert (first_code, second_code) == (pipeline.EXIT_OK, pipeline.EXIT_OK)
    assert first == second
    summary = json.loads(first)
    # mart_cost_monthly by hand: FOCUS 11 groups x 4 months + Oct correction + Nov adjustment = 46; GCP 4 x 4 + 1 = 17.
    # mart_cost_allocated: one row per staged line. mart_department_monthly: 4 months x 2 cost metrics x
    # 6 departments (AI, Data, Engineering, Marketing, SRE, Unallocated; the pool is spread every month).
    # mart_reconciliation: (2 sources + ALL) x 4 months x 4 layers x 2 metrics + department 4 x 2 = 104.
    # mart_budget_variance and mart_forecast: the same 4 x 2 x 6.
    # mart_variance_drivers: 3 months with a prior month x 2 metrics x
    # 10 department-services (AI 2, Data 2, Engineering 1, Marketing 1, SRE 1, Shared 1, Unallocated 2).
    # mart_shared_breakdown: 4 months x 2 metrics x 5 receiving departments x 1 pool service = 40.
    # mart_shared_pools: the one committed pool (Shared) x 4 months x 2 metrics = 8.
    # mart_daily_anomalies: 122 days (2026-08-01..2026-11-30) x 2 metrics x 5 departments with daily usage = 1220.
    # mart_ai_spend: Vertex AI (AI department) only: 4 months x 2 metrics = 8.
    # Reporting views (REQ-018) have their mart's rows; rpt_service_month: mart_cost_monthly without the
    # sub-account and source columns, both metrics as rows: 9 provider x service x charge category x class groups
    # a month (Vertex AI, BigQuery, Cloud Run, Compute Engine credit / purchase / usage, Load Balancing, Tax,
    # Cloud Storage), + the October correction, + 2 November adjustments = 39, x 2 metrics = 78.
    # rpt_data_freshness: one row per raw table in the manifest.
    assert summary["tables"] == {
        "mart_ai_spend": 8,
        "mart_daily_anomalies": 1220,
        "rpt_ai_spend": 8,
        "rpt_daily_cost": 1220,
        "rpt_data_freshness": 3,
        "rpt_department_month": 48,
        "rpt_shared_breakdown": 40,
        "rpt_service_month": 78,
        "mart_shared_breakdown": 40,
        "mart_shared_pools": 8,
        "mart_budget_variance": 48,
        "mart_forecast": 48,
        "mart_variance_drivers": 60,
        "mart_cost_allocated": 663,
        "mart_cost_monthly": 63,
        "mart_department_monthly": 48,
        "mart_reconciliation": 104,
        "raw_budget": 20,
        "raw_cloudability_costs": 0,
        "raw_focus_billing": 646,
        "raw_gcp_billing_export": 17,
        "raw_load_manifest": 3,
        "stg_billing": 663,
    }
    assert [(t["source_system"], t["billed_cost"], t["effective_cost"]) for t in summary["totals"]] == [
        ("FOCUS", "15433.83", "15433.83"),
        ("GCP_NATIVE", "1601.35", "1601.35"),
    ]


def test_rebuild_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path) -> None:
    """REQ-003: missing project -> 1 (error); a blocking check failure -> 2."""
    code, _ = run_cli(monkeypatch, capsys, {"VARIANCELENS_BACKEND": "bigquery"})
    assert code == pipeline.EXIT_ERROR

    sample = tmp_path / "sample"
    sample.mkdir()
    for path in (ROOT / "data" / "sample").glob("*.csv"):
        text = path.read_text(encoding="utf-8")
        if path.name == "focus_billing.csv":  # break a credit line: EffectiveCost <> BilledCost
            text = text.replace(",-25.00,,-25.00,-25.00,", ",-25.00,,-25.00,-20.00,", 1)
        (sample / path.name).write_text(text, encoding="utf-8")
    env = {"VARIANCELENS_BACKEND": "duckdb", "VARIANCELENS_DUCKDB_PATH": str(tmp_path / "local.duckdb")}
    code, out = run_cli(monkeypatch, capsys, env, "--sample-dir", str(sample))
    assert code == pipeline.EXIT_DQ
    assert json.loads(out)["blocked"] is True
