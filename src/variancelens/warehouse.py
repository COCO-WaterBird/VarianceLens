"""Warehouse access and SQL rendering for VarianceLens.

Tables are written only as whole tables (``CREATE OR REPLACE``): the BigQuery
sandbox has no DML, and replacing makes every load idempotent.

SQL lives in ``sql/variancelens/`` as Jinja templates. A dialect object
supplies the few things that differ between DuckDB and BigQuery (type names,
month formatting), so one file runs on both.

Two backends with the same methods (``Warehouse``):

* ``BigQueryWarehouse``: the primary warehouse, sandbox-compatible. Data
  arrives only through load jobs (Parquet, ``WRITE_TRUNCATE``), tables are
  built only with DDL; no DML, no streaming inserts.
* ``DuckDBWarehouse``: local runs and unit tests, no credentials.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.parquet as pq
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import DEFAULT_DATASET, RECONCILIATION_TOLERANCE, SQL_DIR, Settings

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_identifier(name: str) -> str:
    """Guard for dataset, table and column names interpolated into SQL."""
    if not _IDENT.match(name):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return name


class Dialect:
    name = "base"
    STRING = "STRING"
    MONEY = "NUMERIC"  # exact decimal, 38 digits, scale 9 in both backends
    TIMESTAMP = "TIMESTAMP"  # UTC instant
    INT = "INT64"
    BOOL = "BOOL"

    def literal(self, value: Any) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, int):
            return str(value)
        return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"

    def month_str(self, timestamp_expr: str) -> str:
        """``YYYY-MM`` of a UTC timestamp."""
        raise NotImplementedError

    def money_str(self, money_expr: str) -> str:
        """An amount as text with exactly two decimals (``-0.01``, ``1601.35``), for check output."""
        raise NotImplementedError

    def regex_match(self, expr: str, pattern: str) -> str:
        """TRUE when ``pattern`` matches anywhere in ``expr`` (NULL when ``expr`` is NULL)."""
        raise NotImplementedError

    def json_str(self, json_expr: str, key: str) -> str:
        """The string value of top-level ``key`` in a JSON object held as text."""
        raise NotImplementedError

    def month_spine(self, from_clause: str, first_month: str, last_month: str) -> str:
        """``SELECT billing_month`` for every month from ``first_month`` to ``last_month`` (``YYYY-MM`` columns
        of the one-row ``from_clause``), so a month without cost still gets a row."""
        raise NotImplementedError

    def day_spine(self, from_clause: str, first_date: str, last_date: str) -> str:
        """``SELECT charge_date`` (DATE) for every calendar day from ``first_date`` to ``last_date`` (DATE
        columns of the one-row ``from_clause``), so a day without cost still gets a row."""
        raise NotImplementedError

    def seconds_between(self, start_expr: str, end_expr: str) -> str:
        """Whole seconds from one UTC timestamp to another."""
        raise NotImplementedError

    @staticmethod
    def json_path(key: str) -> str:
        # Quote the key so keys with spaces or a leading blank (" org") work.
        return '$."' + key.replace('"', '\\"') + '"'


class DuckDBDialect(Dialect):
    name = "duckdb"
    STRING = "VARCHAR"
    MONEY = "DECIMAL(38, 9)"
    TIMESTAMP = "TIMESTAMPTZ"
    INT = "BIGINT"
    BOOL = "BOOLEAN"

    def literal(self, value: Any) -> str:
        if isinstance(value, str):
            return "'" + value.replace("'", "''") + "'"
        return super().literal(value)

    def month_str(self, timestamp_expr: str) -> str:
        return f"strftime({timestamp_expr}, '%Y-%m')"  # the connection's time zone is UTC

    def money_str(self, money_expr: str) -> str:
        return f"CAST(CAST(ROUND({money_expr}, 2) AS DECIMAL(38, 2)) AS VARCHAR)"

    def regex_match(self, expr: str, pattern: str) -> str:
        return f"regexp_matches({expr}, {self.literal(pattern)})"

    def json_str(self, json_expr: str, key: str) -> str:
        return f"json_extract_string({json_expr}, {self.literal(self.json_path(key))})"

    def month_spine(self, from_clause: str, first_month: str, last_month: str) -> str:
        # The list form of generate_series: DuckDB table functions cannot take column arguments.
        return (
            f"SELECT strftime(month_start, '%Y-%m') AS billing_month FROM ("
            f"SELECT unnest(generate_series(CAST(CONCAT({first_month}, '-01') AS TIMESTAMP), "
            f"CAST(CONCAT({last_month}, '-01') AS TIMESTAMP), INTERVAL 1 MONTH)) AS month_start "
            f"FROM {from_clause}) AS spine"
        )

    def day_spine(self, from_clause: str, first_date: str, last_date: str) -> str:
        return (
            f"SELECT CAST(day_start AS DATE) AS charge_date FROM ("
            f"SELECT unnest(generate_series(CAST({first_date} AS TIMESTAMP), CAST({last_date} AS TIMESTAMP), "
            f"INTERVAL 1 DAY)) AS day_start FROM {from_clause}) AS spine"
        )

    def seconds_between(self, start_expr: str, end_expr: str) -> str:
        return f"date_diff('second', {start_expr}, {end_expr})"


class BigQueryDialect(Dialect):
    name = "bigquery"

    def month_str(self, timestamp_expr: str) -> str:
        return f"FORMAT_TIMESTAMP('%Y-%m', {timestamp_expr}, 'UTC')"

    def money_str(self, money_expr: str) -> str:
        # ROUND keeps NUMERIC exact; FORMAT %f then prints the two decimals without a float detour.
        return f"FORMAT('%.2f', ROUND({money_expr}, 2))"

    def regex_match(self, expr: str, pattern: str) -> str:
        return f"REGEXP_CONTAINS({expr}, {self.literal(pattern)})"

    def json_str(self, json_expr: str, key: str) -> str:
        return f"JSON_VALUE({json_expr}, {self.literal(self.json_path(key))})"

    def month_spine(self, from_clause: str, first_month: str, last_month: str) -> str:
        return (
            f"SELECT FORMAT_DATE('%Y-%m', month_start) AS billing_month FROM {from_clause}, "
            f"UNNEST(GENERATE_DATE_ARRAY(CAST(CONCAT({first_month}, '-01') AS DATE), "
            f"CAST(CONCAT({last_month}, '-01') AS DATE), INTERVAL 1 MONTH)) AS month_start"
        )

    def day_spine(self, from_clause: str, first_date: str, last_date: str) -> str:
        return (
            f"SELECT charge_date FROM {from_clause}, "
            f"UNNEST(GENERATE_DATE_ARRAY({first_date}, {last_date}, INTERVAL 1 DAY)) AS charge_date"
        )

    def seconds_between(self, start_expr: str, end_expr: str) -> str:
        return f"TIMESTAMP_DIFF({end_expr}, {start_expr}, SECOND)"


def render_sql(template: str, dialect: Dialect, dataset: str, sql_dir: Path = SQL_DIR, **context: Any) -> str:
    """Render a template (path relative to ``sql_dir``) for one dialect."""
    env = Environment(loader=FileSystemLoader(str(sql_dir)), undefined=StrictUndefined, keep_trailing_newline=True)
    ctx: dict[str, Any] = {
        "ds": check_identifier(dataset),
        "dialect": dialect.name,
        "STRING": dialect.STRING,
        "MONEY": dialect.MONEY,
        "TIMESTAMP": dialect.TIMESTAMP,
        "INT": dialect.INT,
        "BOOL": dialect.BOOL,
        "lit": dialect.literal,
        "month_str": dialect.month_str,
        "money_str": dialect.money_str,
        "month_spine": dialect.month_spine,
        "day_spine": dialect.day_spine,
        "regex_match": dialect.regex_match,
        "seconds_between": dialect.seconds_between,
        "TOLERANCE": RECONCILIATION_TOLERANCE,
    }
    ctx.update(context)
    return env.get_template(template).render(**ctx).strip().rstrip(";")


def optional_column(present: Iterable[str]):
    """Template helper: a column the source may lack, or a typed NULL in its place.

    FOCUS columns come and go between versions (ProviderName was removed in
    1.4); rendering a NULL keeps staging running instead of failing on a
    missing column, while the raw table keeps exactly what the file had.
    """
    names = set(present)

    def column(name: str, sql_type: str) -> str:
        check_identifier(name)
        return name if name in names else f"CAST(NULL AS {sql_type})"

    return column


class Warehouse(Protocol):
    """What the pipeline needs from a warehouse; both backends implement it."""

    dataset: str
    dialect: Dialect

    def table(self, name: str) -> str: ...

    def replace_table(self, name: str, data: pa.Table) -> int: ...

    def render(self, template: str, **context: Any) -> str: ...

    def execute(self, sql: str) -> None: ...

    def query(self, sql: str) -> list[tuple]: ...

    def columns(self, name: str) -> list[str]: ...

    def table_names(self) -> list[str]: ...

    def close(self) -> None: ...


class DuckDBWarehouse:
    """Local warehouse: a DuckDB file or ``:memory:``; the dataset is a schema."""

    dialect = DuckDBDialect()

    def __init__(self, path: Path | str = ":memory:", dataset: str = DEFAULT_DATASET):
        import duckdb

        self.dataset = check_identifier(dataset)
        self.path = str(path)
        if self.path != ":memory:":
            if Path(self.path).stem == dataset:
                # DuckDB would name the catalog like the schema and reject "dataset.table" as ambiguous.
                raise ValueError(f"DuckDB file {self.path} must not be named like the dataset {dataset!r}")
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(self.path)
        # Dates, months and casts to timestamps are evaluated in UTC, as in BigQuery.
        self.con.execute("SET TimeZone = 'UTC'")

    def table(self, name: str) -> str:
        """Qualified name of a table in this warehouse's dataset."""
        return f"{self.dataset}.{check_identifier(name)}"

    def ensure_dataset(self) -> None:
        self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {self.dataset}")

    def replace_table(self, name: str, data: pa.Table) -> int:
        """Create or replace ``dataset.name`` with exactly ``data``; returns the row count."""
        self.ensure_dataset()
        self.con.register("_incoming", data)
        try:
            self.con.execute(f"CREATE OR REPLACE TABLE {self.table(name)} AS SELECT * FROM _incoming")
        finally:
            self.con.unregister("_incoming")
        return data.num_rows

    def render(self, template: str, **context: Any) -> str:
        return render_sql(template, self.dialect, self.dataset, **context)

    def execute(self, sql: str) -> None:
        self.ensure_dataset()
        self.con.execute(sql)

    def query(self, sql: str) -> list[tuple]:
        return self.con.execute(sql).fetchall()

    def columns(self, name: str) -> list[str]:
        rows = self.con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
            [self.dataset, check_identifier(name)],
        ).fetchall()
        return [r[0] for r in rows]

    def table_names(self) -> list[str]:
        rows = self.con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name",
            [self.dataset],
        ).fetchall()
        return [r[0] for r in rows]

    def close(self) -> None:
        self.con.close()


class BigQueryWarehouse:
    """BigQuery (sandbox) warehouse in one dataset of one project.

    ``client`` is injectable so tests can pass a fake; by default a
    ``google.cloud.bigquery.Client`` with Application Default Credentials.
    """

    dialect = BigQueryDialect()

    def __init__(self, project: str, dataset: str = DEFAULT_DATASET, location: str = "US", client: Any = None):
        from google.cloud import bigquery

        self._bq = bigquery
        self.project = project
        self.dataset = check_identifier(dataset)
        self.location = location
        self.client = client if client is not None else bigquery.Client(project=project, location=location)

    def table(self, name: str) -> str:
        return f"{self.dataset}.{check_identifier(name)}"

    def _table_id(self, name: str) -> str:
        return f"{self.project}.{self.table(name)}"

    def ensure_dataset(self) -> None:
        dataset = self._bq.Dataset(f"{self.project}.{self.dataset}")
        dataset.location = self.location
        self.client.create_dataset(dataset, exists_ok=True)

    def replace_table(self, name: str, data: pa.Table) -> int:
        """Replace the table with ``data`` through a load job (Parquet, WRITE_TRUNCATE).

        Parquet keeps the exact types: decimal(38, 9) loads as NUMERIC and UTC
        timestamps as TIMESTAMP. The sandbox accepts load jobs but no DML or
        streaming inserts.
        """
        self.ensure_dataset()
        buffer = io.BytesIO()
        pq.write_table(data, buffer)
        buffer.seek(0)
        job_config = self._bq.LoadJobConfig(
            source_format=self._bq.SourceFormat.PARQUET,
            write_disposition=self._bq.WriteDisposition.WRITE_TRUNCATE,
            decimal_target_types=["NUMERIC", "BIGNUMERIC"],
        )
        job = self.client.load_table_from_file(buffer, self._table_id(name), job_config=job_config)
        job.result()
        return data.num_rows

    def render(self, template: str, **context: Any) -> str:
        return render_sql(template, self.dialect, self.dataset, **context)

    def execute(self, sql: str) -> None:
        self.ensure_dataset()
        self.client.query(sql).result()

    def query(self, sql: str) -> list[tuple]:
        return [tuple(row.values()) for row in self.client.query(sql).result()]

    def columns(self, name: str) -> list[str]:
        from google.api_core.exceptions import NotFound

        try:
            return [field.name for field in self.client.get_table(self._table_id(name)).schema]
        except NotFound:
            return []

    def table_names(self) -> list[str]:
        from google.api_core.exceptions import NotFound

        try:
            return sorted(t.table_id for t in self.client.list_tables(f"{self.project}.{self.dataset}"))
        except NotFound:
            return []

    def close(self) -> None:
        self.client.close()


def connect(settings: Settings) -> Warehouse:
    """The warehouse the settings name; BigQuery needs GCP_PROJECT_ID (checked by Settings)."""
    if settings.backend == "bigquery":
        return BigQueryWarehouse(settings.gcp_project_id, settings.bq_dataset, settings.bq_location)
    return DuckDBWarehouse(settings.duckdb_path, settings.bq_dataset)
