"""Warehouse backends and SQL rendering.

Two backends run the *same* SQL files:

* BigQuery (production / BigQuery sandbox) -- google-cloud-bigquery client.
* DuckDB (local development and CI) -- no credentials needed.

The few dialect differences are hidden behind Jinja macros (``regex_match``,
``json_str``, ``month_str``...). Datasets map to DuckDB schemas, so
``finops_mart.mart_budget_variance`` means the same thing in both.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import pandas as pd
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import SQL_DIR, Settings


# --------------------------------------------------------------------------- #
# Dialect macros
# --------------------------------------------------------------------------- #
def _sql_string(value: str) -> str:
    """Quote a Python string as a SQL string literal (both dialects)."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class Dialect:
    name = "base"

    def regex_match(self, expr: str, pattern: str) -> str:
        raise NotImplementedError

    def json_str(self, expr: str, key: str) -> str:
        raise NotImplementedError

    def month_str(self, expr: str) -> str:
        raise NotImplementedError

    def to_date(self, expr: str) -> str:
        return f"CAST({expr} AS DATE)"

    def add_days(self, expr: str, n: int) -> str:
        raise NotImplementedError

    float_type = "DOUBLE"
    string_type = "VARCHAR"
    int_type = "BIGINT"
    bool_type = "BOOLEAN"

    def literal(self, value: Any) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, (int, float)):
            return repr(value)
        return _sql_string(str(value))

    def json_path(self, key: str) -> str:
        # Quote the key so keys with spaces or leading blanks (" org") work.
        return '$."' + key.replace('"', '\\"') + '"'


class DuckDBDialect(Dialect):
    name = "duckdb"
    float_type = "DOUBLE"
    string_type = "VARCHAR"

    def literal(self, value: Any) -> str:
        if isinstance(value, str):
            # DuckDB string literals do not use backslash escapes.
            return "'" + value.replace("'", "''") + "'"
        return super().literal(value)

    def regex_match(self, expr: str, pattern: str) -> str:
        return f"regexp_matches({expr}, {self.literal(pattern)})"

    def json_str(self, expr: str, key: str) -> str:
        return f"json_extract_string({expr}, {self.literal(self.json_path(key))})"

    def month_str(self, expr: str) -> str:
        return f"strftime({expr}, '%Y-%m')"

    def add_days(self, expr: str, n: int) -> str:
        op = "+" if n >= 0 else "-"
        return f"CAST({expr} {op} INTERVAL {abs(int(n))} DAY AS DATE)"


class BigQueryDialect(Dialect):
    name = "bigquery"
    float_type = "FLOAT64"
    string_type = "STRING"
    int_type = "INT64"
    bool_type = "BOOL"

    def regex_match(self, expr: str, pattern: str) -> str:
        return f"REGEXP_CONTAINS({expr}, {self.literal(pattern)})"

    def json_str(self, expr: str, key: str) -> str:
        return f"JSON_VALUE({expr}, {self.literal(self.json_path(key))})"

    def month_str(self, expr: str) -> str:
        return f"FORMAT_DATE('%Y-%m', {self.to_date(expr)})"

    def add_days(self, expr: str, n: int) -> str:
        return f"DATE_ADD({self.to_date(expr)}, INTERVAL {int(n)} DAY)"


# --------------------------------------------------------------------------- #
# SQL rendering
# --------------------------------------------------------------------------- #
def render_sql(template: str | Path, dialect: Dialect, raw: str, mart: str,
               sql_dir: Path = SQL_DIR, **context: Any) -> str:
    """Render a SQL template file (path relative to sql/) or an inline string."""
    env = Environment(loader=FileSystemLoader(str(sql_dir)), undefined=StrictUndefined,
                      keep_trailing_newline=True)
    ctx = dict(
        raw=raw, mart=mart, dialect=dialect.name,
        regex_match=dialect.regex_match, json_str=dialect.json_str,
        month_str=dialect.month_str, to_date=dialect.to_date, lit=dialect.literal,
        add_days=dialect.add_days,
        FLOAT=dialect.float_type, STRING=dialect.string_type,
        INT=dialect.int_type, BOOL=dialect.bool_type,
    )
    ctx.update(context)
    if isinstance(template, Path) or (isinstance(template, str) and template.endswith(".sql")
                                      and "\n" not in template):
        tpl = env.get_template(str(template).replace("\\", "/"))
    else:
        tpl = env.from_string(str(template))
    return tpl.render(**ctx).strip().rstrip(";")


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #
class Warehouse(ABC):
    dialect: Dialect

    def __init__(self, raw_dataset: str, mart_dataset: str):
        self.raw = raw_dataset
        self.mart = mart_dataset

    def render(self, template: str | Path, **context: Any) -> str:
        return render_sql(template, self.dialect, self.raw, self.mart, **context)

    def run_file(self, template: str | Path, **context: Any) -> None:
        self.execute(self.render(template, **context))

    def query_file(self, template: str | Path, **context: Any) -> pd.DataFrame:
        return self.query_df(self.render(template, **context))

    @abstractmethod
    def ensure_datasets(self) -> None: ...

    @abstractmethod
    def execute(self, sql: str) -> None: ...

    @abstractmethod
    def query_df(self, sql: str) -> pd.DataFrame: ...

    @abstractmethod
    def load_df(self, df: pd.DataFrame, table: str, mode: str = "replace") -> int:
        """Load a DataFrame into ``dataset.table``. mode: replace | append."""

    @abstractmethod
    def table_exists(self, table: str) -> bool: ...

    def close(self) -> None:  # pragma: no cover - trivial
        pass


class DuckDBWarehouse(Warehouse):
    dialect = DuckDBDialect()

    def __init__(self, path: Path | str, raw_dataset: str = "finops_raw",
                 mart_dataset: str = "finops_mart"):
        import duckdb

        super().__init__(raw_dataset, mart_dataset)
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(self.path)

    def ensure_datasets(self) -> None:
        for schema in (self.raw, self.mart):
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    def execute(self, sql: str) -> None:
        self.con.execute(sql)

    def query_df(self, sql: str) -> pd.DataFrame:
        return self.con.execute(sql).df()

    def load_df(self, df: pd.DataFrame, table: str, mode: str = "replace") -> int:
        self.ensure_datasets()
        self.con.register("_incoming", df)
        try:
            if mode == "replace" or not self.table_exists(table):
                self.con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM _incoming")
            else:
                self.con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM _incoming")
        finally:
            self.con.unregister("_incoming")
        return len(df)

    def table_exists(self, table: str) -> bool:
        schema, name = table.split(".", 1)
        n = self.con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
            [schema, name],
        ).fetchone()[0]
        return n > 0

    def close(self) -> None:
        self.con.close()


class BigQueryWarehouse(Warehouse):
    dialect = BigQueryDialect()

    def __init__(self, project: str | None, location: str = "US",
                 raw_dataset: str = "finops_raw", mart_dataset: str = "finops_mart"):
        from google.cloud import bigquery

        super().__init__(raw_dataset, mart_dataset)
        self._bq = bigquery
        self.client = bigquery.Client(project=project, location=location)
        self.location = location

    def ensure_datasets(self) -> None:
        for ds in (self.raw, self.mart):
            dataset = self._bq.Dataset(f"{self.client.project}.{ds}")
            dataset.location = self.location
            self.client.create_dataset(dataset, exists_ok=True)

    def execute(self, sql: str) -> None:
        self.client.query(sql).result()

    def query_df(self, sql: str) -> pd.DataFrame:
        return self.client.query(sql).result().to_dataframe()

    def load_df(self, df: pd.DataFrame, table: str, mode: str = "replace") -> int:
        self.ensure_datasets()
        disposition = (self._bq.WriteDisposition.WRITE_TRUNCATE if mode == "replace"
                       else self._bq.WriteDisposition.WRITE_APPEND)
        job_config = self._bq.LoadJobConfig(write_disposition=disposition)
        target = f"{self.client.project}.{table}"
        if mode == "append" and self.table_exists(table):
            # Appending to a log table: use its declared schema (e.g. TIMESTAMP
            # columns) instead of letting the client infer types from pandas.
            job_config.schema = self.client.get_table(target).schema
        # Load jobs (not DML) are used throughout: the BigQuery sandbox has no DML.
        job = self.client.load_table_from_dataframe(df, target, job_config=job_config)
        job.result()
        return len(df)

    def table_exists(self, table: str) -> bool:
        from google.api_core.exceptions import NotFound

        try:
            self.client.get_table(f"{self.client.project}.{table}")
            return True
        except NotFound:
            return False


def connect(settings: Settings) -> Warehouse:
    if settings.backend == "bigquery":
        return BigQueryWarehouse(settings.gcp_project, settings.bq_location,
                                 settings.raw_dataset, settings.mart_dataset)
    if settings.backend == "duckdb":
        return DuckDBWarehouse(settings.duckdb_path, settings.raw_dataset, settings.mart_dataset)
    raise ValueError(f"unknown backend {settings.backend!r} (expected duckdb or bigquery)")


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_identifier(name: str) -> str:
    """Guard for identifiers interpolated into SQL (dataset/table names)."""
    if not _IDENT.match(name):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return name
