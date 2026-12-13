"""Warehouse access and SQL rendering for VarianceLens.

Tables are written only as whole tables (``CREATE OR REPLACE``): the BigQuery
sandbox has no DML, and replacing makes every load idempotent.

SQL lives in ``sql/variancelens/`` as Jinja templates. A dialect object
supplies the few things that differ between DuckDB and BigQuery (type names,
month formatting), so one file runs on both. Only the DuckDB backend executes
SQL so far; it runs the unit tests without credentials. The BigQuery backend
(load jobs with ``WRITE_TRUNCATE``) is added with REQ-003; until then the
BigQuery dialect is used to render SQL for parse tests.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pyarrow as pa
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import DEFAULT_DATASET, SQL_DIR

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


class BigQueryDialect(Dialect):
    name = "bigquery"

    def month_str(self, timestamp_expr: str) -> str:
        return f"FORMAT_TIMESTAMP('%Y-%m', {timestamp_expr}, 'UTC')"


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


class DuckDBWarehouse:
    """Local warehouse: a DuckDB file or ``:memory:``; the dataset is a schema."""

    dialect = DuckDBDialect()

    def __init__(self, path: Path | str = ":memory:", dataset: str = DEFAULT_DATASET):
        import duckdb

        self.dataset = check_identifier(dataset)
        self.path = str(path)
        if self.path != ":memory:":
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
