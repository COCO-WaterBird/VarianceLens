"""Import a Cloudability-format cost report CSV (REQ-019). MOCKED FORMAT, no live API.

The export's columns are mapped onto fixed fields by ``config/cloudability_import.yaml``.
That file's default column names are an assumed shape of a Cloudability cost report
(one row per day, vendor, account, service and region, unblended and amortized
cost). They have not been checked against a real export, and VarianceLens has no
Cloudability API integration.

The file ``cloudability_costs.csv`` in the data directory is optional. Without it,
``raw_cloudability_costs`` is an empty table with the same columns, so staging and
every figure are unchanged. With it, every row is read and checked before
anything is written, like the other sources (``ingest.load``): values are typed,
not changed. Columns are renamed to the fields, columns the mapping does not
name are left out (and listed in the log), and a missing currency column takes
``default_currency``.
"""

from __future__ import annotations

import csv
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pyarrow as pa
import yaml

from ..config import CLOUDABILITY_IMPORT_FILE

log = logging.getLogger(__name__)

TABLE = "raw_cloudability_costs"
FILE_NAME = "cloudability_costs.csv"
REQUIRED_FIELDS = ("usage_date", "vendor", "service_name", "unblended_cost", "amortized_cost")
OPTIONAL_FIELDS = ("account_id", "account_name", "region", "currency")
FIELDS = ("usage_date", "vendor", "account_id", "account_name", "service_name", "region", "currency",
          "unblended_cost", "amortized_cost")  # fmt: skip
DECIMAL_FIELDS = ("unblended_cost", "amortized_cost")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ImportConfigError(ValueError):
    """``config/cloudability_import.yaml`` is malformed; the message names the key."""


@dataclass(frozen=True)
class ImportConfig:
    version: str
    columns: dict[str, str]  # field -> CSV header; an optional field may be absent
    default_currency: str
    provider_names: dict[str, str]
    service_categories: dict[str, str]


def _str_map(cfg: dict[str, Any], key: str, path: Path) -> dict[str, str]:
    value = cfg.get(key) or {}
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ImportConfigError(f"{path}: {key} must map text to text")
    return dict(value)


def load_config(path: Path = CLOUDABILITY_IMPORT_FILE) -> ImportConfig:
    with path.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    if cfg.get("version") is None:
        raise ImportConfigError(f"{path} has no top-level version")
    columns = _str_map(cfg, "columns", path)
    unknown = sorted(set(columns) - set(FIELDS))
    if unknown:
        raise ImportConfigError(f"{path}: unknown fields under columns: {unknown}; known: {', '.join(FIELDS)}")
    missing = [f for f in REQUIRED_FIELDS if not columns.get(f, "").strip()]
    if missing:
        raise ImportConfigError(f"{path}: columns needs a CSV header for {missing}")
    headers = [h for h in columns.values() if h.strip()]
    if len(set(headers)) != len(headers):
        raise ImportConfigError(f"{path}: two fields under columns name the same CSV header")
    currency = str(cfg.get("default_currency", ""))
    if not _CURRENCY.match(currency):
        raise ImportConfigError(f"{path}: default_currency {currency!r} is not a 3-letter ISO 4217 code")
    return ImportConfig(
        version=str(cfg["version"]),
        columns={f: h for f, h in columns.items() if h.strip()},
        default_currency=currency,
        provider_names=_str_map(cfg, "provider_names", path),
        service_categories=_str_map(cfg, "service_categories", path),
    )


def schema() -> pa.Schema:
    from .load import DECIMAL_TYPE  # the loader's money type; imported here to keep load -> cloudability one-way

    def type_of(field: str) -> pa.DataType:
        if field in DECIMAL_FIELDS:
            return DECIMAL_TYPE
        return pa.date32() if field == "usage_date" else pa.string()

    return pa.schema([(f, type_of(f)) for f in FIELDS])


def empty_table() -> pa.Table:
    """The raw table when there is no export: same columns, no rows."""
    return schema().empty_table()


def read_export(path: Path, cfg: ImportConfig) -> pa.Table:
    """The export as ``raw_cloudability_costs`` rows; ``ValueError`` names the line and column of a bad value."""
    from .load import _decimal, _display_path

    shown = _display_path(path)
    with path.open(newline="", encoding="utf-8-sig") as fh:  # exports often start with a byte-order mark
        rows = list(csv.reader(fh))
    if len(rows) < 2:
        raise ValueError(f"{shown} has no data rows; remove the file to import nothing")
    header, body = rows[0], rows[1:]
    if len(set(header)) != len(header):
        raise ValueError(f"{shown} has duplicate column names")
    missing = [f"{cfg.columns[f]} ({f})" for f in REQUIRED_FIELDS if cfg.columns[f] not in header]
    if missing:
        raise ValueError(
            f"{shown} is missing required columns: {missing}. MOCKED FORMAT: if the export names them "
            "otherwise, map them under columns in config/cloudability_import.yaml"
        )
    ignored = [h for h in header if h not in cfg.columns.values()]
    if ignored:
        log.info("%s: columns not imported (not mapped in config/cloudability_import.yaml): %s", shown, ignored)

    index = {f: header.index(h) for f, h in cfg.columns.items() if h in header}
    values: dict[str, list[Any]] = {f: [] for f in FIELDS}
    for line, row in enumerate(body, start=2):
        if len(row) != len(header):
            raise ValueError(f"{shown} line {line}: {len(row)} fields, header has {len(header)}")
        for field in FIELDS:
            raw = row[index[field]].strip() if field in index else ""
            where = f"{shown} line {line}, column {cfg.columns.get(field, field)}"
            if field in REQUIRED_FIELDS and raw == "":
                raise ValueError(f"{where}: empty, but required")
            values[field].append(_value(field, raw, where, cfg, _decimal))
    return pa.table({f: pa.array(values[f], schema().field(f).type) for f in FIELDS})


def _value(field: str, raw: str, where: str, cfg: ImportConfig, decimal: Any) -> Any:
    if field == "usage_date":
        if not _DATE.match(raw):
            raise ValueError(f"{where}: {raw!r} is not a date YYYY-MM-DD")
        try:
            return date.fromisoformat(raw)
        except ValueError:
            raise ValueError(f"{where}: {raw!r} is not a calendar date") from None
    if field in DECIMAL_FIELDS:
        return decimal(raw, where)
    if field == "currency":
        currency = raw or cfg.default_currency
        if not _CURRENCY.match(currency):
            raise ValueError(f"{where}: {currency!r} is not a 3-letter ISO 4217 code")
        return currency
    return raw or None


def staging_context(cfg: ImportConfig, literal: Any) -> dict[str, str]:
    """SQL ``CASE`` expressions of the provider and category maps, for ``stg_billing``."""

    def case(column: str, mapping: dict[str, str], otherwise: str) -> str:
        if not mapping:
            return otherwise
        whens = " ".join(f"WHEN {literal(k)} THEN {literal(v)}" for k, v in sorted(mapping.items()))
        return f"CASE TRIM({column}) {whens} ELSE {otherwise} END"

    return {
        "cloudability_provider": case("vendor", cfg.provider_names, "TRIM(vendor)"),
        "cloudability_category": case("service_name", cfg.service_categories, literal("Other")),
    }
