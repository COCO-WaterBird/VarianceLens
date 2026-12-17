"""AC-NFR-001-5 (integration, manual): BigQuery gives the same tables and outputs as DuckDB.

The unit tests run every model, check and output on DuckDB; the same SQL
renders for BigQuery and parses there (AC-REQ-003-1), but only a real run
shows that it gives the same numbers. This module loads the committed sample
into the sandbox dataset and into an in-memory DuckDB with the same load
time, then compares, value by value:

* every raw table, model table and reporting view (columns, rows, values);
* the data-quality checks;
* the JSON the commands print or write: variance facts (both metrics, with
  period over period), showback, forecast (every month), AI spend (with a
  fixed LLM usage log), source status;
* the 2026-11 report with the offline model: verified on BigQuery, same facts
  and the same Markdown as on DuckDB.

Money is compared exactly up to 0.000001 (a division may round its ninth
decimal differently in the two engines; reports round to cents). Every other
value must be equal.

Every test that uses the sandbox is skipped unless ``VARIANCELENS_INTEGRATION=1``;
then it needs ``VARIANCELENS_BACKEND=bigquery``, ``GCP_PROJECT_ID``, optionally
``BQ_DATASET`` / ``BQ_LOCATION``, and Application Default Credentials
(``gcloud auth application-default login``). It replaces the tables of that
dataset with the committed synthetic sample and reads nothing else. The offline
test of the comparison itself always runs. Run it with ``make integration``
(docs/runbook.md section 20).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from variancelens.config import COST_METRICS, SAMPLE_DIR, Settings
from variancelens.ingest import cloudability
from variancelens.ingest.llm_usage import TABLE as USAGE_TABLE
from variancelens.ingest.llm_usage import load_llm_usage
from variancelens.ingest.load import MANIFEST_TABLE, SOURCES, load_sample
from variancelens.monitoring import source_status
from variancelens.report.monthly import build_report
from variancelens.report.showback import showback_facts
from variancelens.transform.models import MODELS, build_models
from variancelens.transform.quality import CheckResult, blocking_failures, run_checks
from variancelens.variance.ai_spend import ai_spend
from variancelens.variance.analysis import find_variances, period_over_period, to_json
from variancelens.variance.forecast import forecast
from variancelens.warehouse import BigQueryWarehouse, DuckDBWarehouse, Warehouse, connect

ENABLE_VARIABLE = "VARIANCELENS_INTEGRATION"
# Same guard as tests/unit/conftest.py: a real webhook or SMTP host in .env is never used by a test.
NOTIFICATION_VARIABLES = (
    "SLACK_WEBHOOK_URL",
    "ALERT_SLACK_WEBHOOK_URL",
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "EMAIL_FROM",
    "EMAIL_TO",
)
LOADED_AT = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
MONEY_TOLERANCE = Decimal("0.000001")
REPORT_MONTH = "2026-11"
SAMPLE_MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")
MAX_DIFFERENCES = 20

TABLES = sorted(
    [source.table for source in SOURCES]
    + [cloudability.TABLE, MANIFEST_TABLE, USAGE_TABLE]
    + [model.name for model in MODELS]
)

# One synthetic call per status, two of them in the report month: exercises llm_usage_monthly.sql.
USAGE_LOG = [
    {
        "run_id": "parity-run",
        "call_id": f"parity-call-{n}",
        "report_month": REPORT_MONTH,
        "model": "offline",
        "prompt_name": "variancelens_commentary",
        "prompt_version": "1.0.0",
        "status": status,
        "attempt": n,
        "prompt_tokens": 1000 * n,
        "completion_tokens": 100 * n,
        "total_tokens": 1100 * n,
        "called_at": called_at,
        "cost_usd": cost,
    }
    for n, (status, called_at, cost) in enumerate(
        [
            ("ok", "2026-11-03T09:00:00Z", "0.001234"),
            ("error", "2026-11-30T23:59:59Z", "0"),
            ("refused_budget", "2026-12-01T00:00:00Z", "0"),
        ],
        start=1,
    )
]


class Pair:
    """The same data in both engines."""

    def __init__(self, duck: DuckDBWarehouse, bq: BigQueryWarehouse, usage_log: Path, usage_rows: int | None):
        self.duck = duck
        self.bq = bq
        self.usage_log = usage_log
        self.usage_rows = usage_rows
        self.checks = {"duckdb": run_checks(duck), "bigquery": run_checks(bq)}

    def both(self) -> list[tuple[str, Warehouse]]:
        return [("duckdb", self.duck), ("bigquery", self.bq)]


def _build(wh: Warehouse, usage_log: Path) -> int | None:
    load_sample(wh, SAMPLE_DIR, loaded_at=LOADED_AT)
    build_models(wh)
    return load_llm_usage(wh, usage_log)


@pytest.fixture(scope="module")
def bigquery_settings() -> Iterator[Settings]:
    """The settings of the sandbox run: skips without the opt-in, fails with what to set when not BigQuery."""
    if os.environ.get(ENABLE_VARIABLE) != "1":
        pytest.skip(f"manual BigQuery test: set {ENABLE_VARIABLE}=1 (make integration)")
    with pytest.MonkeyPatch.context() as mp:
        for name in NOTIFICATION_VARIABLES:
            mp.setenv(name, "")
        settings = Settings.from_env()
        assert settings.backend == "bigquery", "set VARIANCELENS_BACKEND=bigquery (and GCP_PROJECT_ID)"
        yield settings


@pytest.fixture(scope="module")
def pair(bigquery_settings: Settings, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pair]:
    usage_log = tmp_path_factory.mktemp("usage") / "llm_usage.jsonl"
    usage_log.write_text("".join(json.dumps(r) + "\n" for r in USAGE_LOG), encoding="utf-8")
    bq = connect(bigquery_settings)
    assert isinstance(bq, BigQueryWarehouse)
    duck = DuckDBWarehouse(":memory:", bq.dataset)
    try:
        rows = _build(duck, usage_log)
        assert _build(bq, usage_log) == rows == len(USAGE_LOG)
        yield Pair(duck, bq, usage_log, rows)
    finally:
        bq.close()
        duck.close()


def _canonical(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    return value


def _sort_text(value: Any) -> tuple[bool, str]:
    if isinstance(value, Decimal):
        return (False, format(value.quantize(Decimal("0.0001")), "f"))
    if isinstance(value, datetime | date):
        return (False, value.isoformat())
    return (value is None, str(value))


def _rows(wh: Warehouse, table: str, columns: list[str]) -> list[tuple]:
    rows = [
        tuple(_canonical(v) for v in row) for row in wh.query(f"SELECT {', '.join(columns)} FROM {wh.table(table)}")
    ]
    return sorted(rows, key=lambda row: tuple(_sort_text(v) for v in row))


def _same(left: Any, right: Any) -> bool:
    numbers = (int, Decimal)
    if (
        isinstance(left, numbers)
        and isinstance(right, numbers)
        and not isinstance(left, bool)
        and not isinstance(right, bool)
        and (isinstance(left, Decimal) or isinstance(right, Decimal))
    ):
        return abs(Decimal(left) - Decimal(right)) <= MONEY_TOLERANCE
    return left == right and type(left) is type(right)


def table_differences(table: str, columns: list[str], duck: list[tuple], bq: list[tuple]) -> list[str]:
    """Readable differences between two sorted row lists (at most MAX_DIFFERENCES)."""
    if len(duck) != len(bq):
        return [f"{table}: {len(duck)} rows in DuckDB, {len(bq)} in BigQuery"]
    found = []
    for number, (left, right) in enumerate(zip(duck, bq, strict=True)):
        for column, x, y in zip(columns, left, right, strict=True):
            if not _same(x, y):
                found.append(f"{table} row {number} {column}: DuckDB {x!r}, BigQuery {y!r}")
    return found[:MAX_DIFFERENCES]


def _json(document: dict[str, Any]) -> Any:
    return json.loads(to_json(document))


def test_every_table_and_view_is_built_in_bigquery_ac_nfr_001_5(pair: Pair) -> None:
    """AC-NFR-001-5: the sandbox dataset holds every raw table, model and view that DuckDB holds.

    Other tables in the dataset (left by an older version) are not compared and do not fail the run.
    """
    assert pair.duck.table_names() == TABLES
    assert set(TABLES) <= set(pair.bq.table_names())


@pytest.mark.parametrize("table", TABLES)
def test_table_matches_duckdb_ac_nfr_001_5(pair: Pair, table: str) -> None:
    """AC-NFR-001-5: same columns in the same order, same rows, same values."""
    columns = pair.duck.columns(table)
    assert columns, f"{table} has no columns in DuckDB"
    assert pair.bq.columns(table) == columns
    duck, bq = _rows(pair.duck, table, columns), _rows(pair.bq, table, columns)
    assert table_differences(table, columns, duck, bq) == []


def test_differences_are_reported_by_row_and_column_ac_nfr_001_5() -> None:
    """AC-NFR-001-5: the comparison itself: money within 0.000001, types and NULLs exact."""
    columns = ["department", "cost", "lines"]
    duck = [("A", Decimal("1.000000000"), 2), ("B", Decimal("2.5"), None)]
    assert table_differences("t", columns, duck, [("A", Decimal("1.0000001"), 2), ("B", Decimal("2.5"), None)]) == []
    assert table_differences("t", columns, duck, [("A", Decimal("1.00001"), 2), ("B", Decimal("2.5"), 0)]) == [
        "t row 0 cost: DuckDB Decimal('1.000000000'), BigQuery Decimal('1.00001')",
        "t row 1 lines: DuckDB None, BigQuery 0",
    ]
    assert table_differences("t", columns, duck, duck[:1]) == ["t: 2 rows in DuckDB, 1 in BigQuery"]
    assert table_differences("t", ["flag"], [(True,)], [(1,)]) == ["t row 0 flag: DuckDB True, BigQuery 1"]


def test_checks_match_and_none_blocks_ac_nfr_001_5(pair: Pair) -> None:
    """AC-NFR-001-5 (with AC-REQ-005-1): every check gives the same result in BigQuery; none blocks the sample."""
    duck: list[CheckResult] = pair.checks["duckdb"]
    assert pair.checks["bigquery"] == duck
    assert duck
    assert blocking_failures(pair.checks["bigquery"]) == []


@pytest.mark.parametrize("metric", COST_METRICS)
def test_variance_facts_match_ac_nfr_001_5(pair: Pair, metric: str) -> None:
    """AC-NFR-001-5: the variance facts (findings, drivers, spikes, totals) and period over period are identical."""
    facts = {}
    for name, wh in pair.both():
        document = find_variances(wh, REPORT_MONTH, metric)
        document["period_over_period"] = period_over_period(wh, REPORT_MONTH, 3, metric)
        facts[name] = _json(document)
    assert facts["bigquery"] == facts["duckdb"]
    assert facts["duckdb"]["findings"], "the sample's 2026-11 has flagged findings"


def test_showback_matches_ac_nfr_001_5(pair: Pair) -> None:
    """AC-NFR-001-5: the showback (direct, shared, total per metric, shared breakdown) is identical."""
    duck, bq = (_json(showback_facts(wh, REPORT_MONTH)) for _, wh in pair.both())
    assert bq == duck


@pytest.mark.parametrize("month", SAMPLE_MONTHS)
@pytest.mark.parametrize("metric", COST_METRICS)
def test_forecast_matches_ac_nfr_001_5(pair: Pair, month: str, metric: str) -> None:
    """AC-NFR-001-5: the forecast, or the reason there is none, is identical for every month of the sample."""
    duck, bq = (_json(forecast(wh, month, metric)) for _, wh in pair.both())
    assert bq == duck


@pytest.mark.parametrize("month", ["2026-10", REPORT_MONTH])
def test_ai_spend_matches_ac_nfr_001_5(pair: Pair, month: str) -> None:
    """AC-NFR-001-5: AI services in the bill and the logged LLM calls (months by UTC call date) are identical.

    2026-11 counts the two calls up to 23:59:59 UTC on the 30th, not the one at midnight on 1 December.
    """
    duck, bq = (_json(ai_spend(wh, month, "BilledCost", pair.usage_rows, pair.usage_log)) for _, wh in pair.both())
    assert bq == duck
    usage = duck["own_llm_usage"]
    assert usage["available"] == (month == REPORT_MONTH)
    if usage["available"]:
        assert usage["calls"] == 2


def test_source_status_matches_ac_nfr_001_5(pair: Pair) -> None:
    """AC-NFR-001-5: what each loaded source holds for the month (status command) is identical."""
    duck, bq = (source_status(wh, REPORT_MONTH) for _, wh in pair.both())
    assert bq == duck
    assert len(duck) == len(SOURCES)


def test_offline_report_is_verified_on_bigquery_ac_nfr_001_5(
    pair: Pair, bigquery_settings: Settings, tmp_path: Path
) -> None:
    """AC-NFR-001-5 (with AC-REQ-012-4): the 2026-11 report from BigQuery is verified and equals DuckDB's."""
    written = {}
    for name, wh in pair.both():
        out = tmp_path / name
        run = build_report(wh, REPORT_MONTH, bigquery_settings, model="offline", out_dir=out, runs_dir=out)
        assert run.status == "verified", run.alerts
        report = json.loads(Path(run.json_path).read_text(encoding="utf-8"))
        written[name] = (report["facts"], report["commentary"], Path(run.markdown_path).read_text(encoding="utf-8"))
    assert written["bigquery"] == written["duckdb"]
