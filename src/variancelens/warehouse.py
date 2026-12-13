"""Warehouse access for VarianceLens.

Tables are written only as whole tables (``CREATE OR REPLACE``): the BigQuery
sandbox has no DML, and replacing makes every load idempotent.

Only the DuckDB backend exists so far; it runs the unit tests without
credentials. The BigQuery backend (load jobs with ``WRITE_TRUNCATE``) is added
with REQ-003 behind the same methods.
"""

from __future__ import annotations

import re
from pathlib import Path

import pyarrow as pa

from .config import DEFAULT_DATASET

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_identifier(name: str) -> str:
    """Guard for dataset and table names interpolated into SQL."""
    if not _IDENT.match(name):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return name


class DuckDBWarehouse:
    """Local warehouse: a DuckDB file or ``:memory:``; the dataset is a schema."""

    def __init__(self, path: Path | str = ":memory:", dataset: str = DEFAULT_DATASET):
        import duckdb

        self.dataset = check_identifier(dataset)
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(self.path)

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

    def query(self, sql: str) -> list[tuple]:
        return self.con.execute(sql).fetchall()

    def table_names(self) -> list[str]:
        rows = self.con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name",
            [self.dataset],
        ).fetchall()
        return [r[0] for r in rows]

    def close(self) -> None:
        self.con.close()
