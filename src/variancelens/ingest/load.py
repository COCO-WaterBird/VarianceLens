"""Load the billing files in ``data/sample/`` into the raw layer (REQ-001).

Every file is read and checked before any table is written, so a missing,
empty or malformed file loads nothing. Each raw table is then replaced as a
whole (never appended), which makes a rerun give the same tables and lets the
BigQuery sandbox's 60-day expiry be repaired by loading again.

Values are typed, not changed: text stays as written (an empty field is
NULL), timestamps must carry a time zone and are stored in UTC, and money and
quantities become exact decimals (38 digits, scale 9). A number that does not
fit that scale is rejected instead of rounded.

``raw_load_manifest`` records, per raw table, the data source, file, row
count, SHA-256 of the file and load time, and for the FOCUS file its FOCUS
version (``focus_version``: declared in ``focus_metadata.json`` or read from
the columns, see ``focus_version``).
"""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa

from ..config import ROOT, SAMPLE_COMMAND, SAMPLE_DIR
from ..warehouse import Warehouse
from . import cloudability, focus_version
from .focus_version import FocusVersion

DATA_SOURCE = "sample"

DECIMAL_TYPE = pa.decimal128(38, 9)
_SCALE = Decimal("1e-9")
TIMESTAMP_TYPE = pa.timestamp("us", tz="UTC")

FOCUS_TIMESTAMPS = ("BillingPeriodStart", "BillingPeriodEnd", "ChargePeriodStart", "ChargePeriodEnd")
FOCUS_DECIMALS = (
    "BilledCost",
    "EffectiveCost",
    "ListCost",
    "ContractedCost",
    "ListUnitPrice",
    "ContractedUnitPrice",
    "ConsumedQuantity",
    "PricingQuantity",
)
# The loader needs these to type and reconcile a file; full FOCUS column checks belong to REQ-002 / REQ-005.
FOCUS_REQUIRED = ("BillingPeriodStart", "ChargePeriodStart", "BilledCost", "EffectiveCost", "BillingCurrency")


@dataclass(frozen=True)
class SourceFile:
    """One input file and the raw table it is loaded into."""

    table: str
    file_name: str
    timestamps: tuple[str, ...] = ()
    decimals: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    unique_key: tuple[str, ...] = ()
    focus: bool = False  # a FOCUS cost-and-usage file: its FOCUS version is detected and recorded


GCP_REQUIRED = (
    "billing_account_id",
    "invoice_month",
    "cost_type",
    "service_description",
    "usage_start_time",
    "cost",
    "credits_amount",
    "currency",
)

SOURCES = (
    SourceFile("raw_focus_billing", "focus_billing.csv", FOCUS_TIMESTAMPS, FOCUS_DECIMALS, FOCUS_REQUIRED, focus=True),
    SourceFile(
        "raw_gcp_billing_export",
        "gcp_billing_export.csv",
        timestamps=("usage_start_time", "usage_end_time"),
        decimals=("cost", "cost_at_list", "credits_amount", "usage_amount"),
        required=GCP_REQUIRED,
    ),
    SourceFile(
        "raw_budget",
        "budget.csv",
        decimals=("budget_usd",),
        required=("department", "month", "budget_usd"),
        unique_key=("department", "month"),
    ),
)
MANIFEST_TABLE = "raw_load_manifest"
# Optional, read by ingest.cloudability (its columns come from config/cloudability_import.yaml).
CLOUDABILITY_SOURCE = SourceFile(cloudability.TABLE, cloudability.FILE_NAME)


class SourceMissing(FileNotFoundError):
    """An input file is missing or has no data rows; the message names the command that creates it."""


@dataclass(frozen=True)
class LoadedTable:
    table: str
    source_file: str
    row_count: int
    sha256: str
    focus_version: FocusVersion | None = None


@dataclass(frozen=True)
class _Prepared:
    source: SourceFile
    path: Path
    data: pa.Table
    sha256: str
    focus_version: FocusVersion | None = None


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def _read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    if not path.is_file():
        raise SourceMissing(f"{_display_path(path)} not found. Create it with: {SAMPLE_COMMAND}")
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if len(rows) < 2:
        raise SourceMissing(f"{_display_path(path)} has no data rows. Recreate it with: {SAMPLE_COMMAND}")
    header, body = rows[0], rows[1:]
    for i, row in enumerate(body, start=2):
        if len(row) != len(header):
            raise ValueError(f"{_display_path(path)} line {i}: {len(row)} fields, header has {len(header)}")
    return header, body


def _decimal(value: str, where: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{where}: {value!r} is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{where}: {value!r} is not a finite number")
    scaled = number.quantize(_SCALE)
    if scaled != number:
        raise ValueError(f"{where}: {value!r} has more than 9 decimal places")
    return scaled


def _timestamp(value: str, where: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{where}: {value!r} is not an ISO 8601 date-time") from None
    if moment.tzinfo is None:
        raise ValueError(f"{where}: {value!r} has no time zone (expected UTC, e.g. 2026-11-01T00:00:00Z)")
    return moment.astimezone(UTC)


def _column(values: list[str], name: str, source: SourceFile, path: Path) -> pa.Array:
    def where(i: int) -> str:
        return f"{_display_path(path)} line {i + 2}, column {name}"

    if name in source.decimals:
        return pa.array([_decimal(v, where(i)) if v != "" else None for i, v in enumerate(values)], DECIMAL_TYPE)
    if name in source.timestamps:
        return pa.array([_timestamp(v, where(i)) if v != "" else None for i, v in enumerate(values)], TIMESTAMP_TYPE)
    return pa.array([v if v != "" else None for v in values], pa.string())


def _prepare(source: SourceFile, sample_dir: Path) -> _Prepared:
    path = sample_dir / source.file_name
    header, body = _read_rows(path)
    missing = [c for c in source.required if c not in header]
    if missing:
        raise ValueError(f"{_display_path(path)} is missing required columns: {missing}")
    if len(set(header)) != len(header):
        raise ValueError(f"{_display_path(path)} has duplicate column names")
    if source.unique_key:
        idx = [header.index(c) for c in source.unique_key]
        keys = [tuple(row[i] for i in idx) for row in body]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{_display_path(path)} has duplicate {' x '.join(source.unique_key)} rows")
    version = None
    if source.focus:
        metadata = sample_dir / focus_version.METADATA_FILE
        try:
            version = focus_version.detect(header, metadata, _display_path(metadata))
        except ValueError as exc:
            raise ValueError(f"{_display_path(path)}: {exc}") from None
    columns = list(zip(*body, strict=True))
    data = pa.table({name: _column(list(columns[i]), name, source, path) for i, name in enumerate(header)})
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return _Prepared(source, path, data, sha256, version)


def _manifest(prepared: list[_Prepared], loaded_at: datetime) -> pa.Table:
    def version_field(name: str) -> pa.Array:
        return pa.array([getattr(p.focus_version, name, None) for p in prepared], pa.string())

    return pa.table(
        {
            "data_source": pa.array([DATA_SOURCE] * len(prepared), pa.string()),
            "table_name": pa.array([p.source.table for p in prepared], pa.string()),
            "source_file": pa.array([_display_path(p.path) for p in prepared], pa.string()),
            "row_count": pa.array([p.data.num_rows for p in prepared], pa.int64()),
            "file_sha256": pa.array([p.sha256 for p in prepared], pa.string()),
            "loaded_at": pa.array([loaded_at] * len(prepared), TIMESTAMP_TYPE),
            # FOCUS file only (NULL elsewhere); focus_version is NULL when the columns allow a range.
            "focus_version": version_field("version"),
            "focus_version_min": version_field("minimum"),
            "focus_version_max": version_field("maximum"),
            "focus_version_source": version_field("source"),
        }
    )


def _prepare_cloudability(sample_dir: Path) -> _Prepared | None:
    """The optional Cloudability-format export (REQ-019, mocked format), or ``None`` without the file."""
    path = sample_dir / cloudability.FILE_NAME
    if not path.is_file():
        return None
    data = cloudability.read_export(path, cloudability.load_config())
    return _Prepared(CLOUDABILITY_SOURCE, path, data, hashlib.sha256(path.read_bytes()).hexdigest())


def load_sample(
    wh: Warehouse, sample_dir: Path = SAMPLE_DIR, *, loaded_at: datetime | None = None
) -> list[LoadedTable]:
    """Replace every raw table with the files in ``sample_dir`` and write the load manifest.

    Raises ``SourceMissing`` for a missing or empty file and ``ValueError`` for a
    malformed one; in both cases no table is written. ``cloudability_costs.csv``
    is optional: without it ``raw_cloudability_costs`` is replaced by an empty
    table and the manifest has no row for it.
    """
    prepared = [_prepare(source, sample_dir) for source in SOURCES]
    optional = _prepare_cloudability(sample_dir)
    if optional is not None:
        prepared.append(optional)
    loaded_at = (loaded_at or datetime.now(UTC)).astimezone(UTC)
    for p in prepared:
        wh.replace_table(p.source.table, p.data)
    if optional is None:
        wh.replace_table(cloudability.TABLE, cloudability.empty_table())
    wh.replace_table(MANIFEST_TABLE, _manifest(prepared, loaded_at))
    return [
        LoadedTable(p.source.table, _display_path(p.path), p.data.num_rows, p.sha256, p.focus_version) for p in prepared
    ]


def loaded_focus_version(wh: Warehouse) -> dict[str, str | None] | None:
    """The FOCUS version the last load recorded for the FOCUS file (ING-04), or ``None`` without one.

    ``version`` is NULL when the columns allowed a range (ADR 0001).
    """
    rows = wh.query(
        "SELECT focus_version, focus_version_min, focus_version_max, focus_version_source "
        f"FROM {wh.table(MANIFEST_TABLE)} WHERE table_name = 'raw_focus_billing'"
    )
    if not rows or rows[0][3] is None:
        return None
    version, minimum, maximum, source = rows[0]
    return {"version": version, "minimum": minimum, "maximum": maximum, "source": source}
