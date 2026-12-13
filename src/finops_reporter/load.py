"""Load source files into the raw layer (finops_raw).

Every run reloads the raw tables from files (WRITE_TRUNCATE). That makes the
pipeline idempotent and survives the BigQuery sandbox's 60-day table expiry:
if a table disappeared, the next run simply recreates it.

Two data sources (config.DATA_SOURCES):

* ``focus-gcp`` (default): the Google Cloud rows of the official FOCUS 1.0
  sample (data/raw/focus_gcp/focus_gcp_billing.csv, from
  scripts/download_sample.py) go into ``focus_billing`` unchanged. There is no
  GCP native export and no budget: those tables are loaded empty (typed), so
  the same SQL runs and the report says which analyses are unavailable. A
  budget is only used when one is given explicitly (FINOPS_BUDGET_PATH).
* ``synthetic-demo``: the 12-month synthetic history, the synthetic GCP
  native export and data/budget.csv.

``load_manifest`` records what was loaded (source, file, row count) so later
steps and the data-quality checks know what to expect, also with --skip-load.

Log tables (llm_usage, ai_summaries) are append-only and only created if
missing.

Usage: python -m finops_reporter.load [--data-source focus-gcp|synthetic-demo] [--backend duckdb|bigquery]
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .config import DATA_DIR, DATA_SOURCES, DEFAULT_DATA_SOURCE, FOCUS_GCP_CSV, ROOT, SYNTH_DIR, Settings, \
    data_source
from .warehouse import Warehouse, connect

log = logging.getLogger(__name__)

FOCUS_TIMESTAMPS = ["BillingPeriodStart", "BillingPeriodEnd", "ChargePeriodStart", "ChargePeriodEnd"]
FOCUS_NUMERIC = ["BilledCost", "EffectiveCost", "ListCost", "ContractedCost", "ConsumedQuantity",
                 "ContractedUnitPrice", "ListUnitPrice", "PricingQuantity"]
GCP_TIMESTAMPS = ["usage_start_time", "usage_end_time"]
GCP_NUMERIC = ["cost", "cost_at_list", "credits_amount", "usage_amount"]
GCP_STRINGS = ["billing_account_id", "invoice_month", "cost_type", "service_id", "service_description",
               "sku_id", "sku_description", "project_id", "project_name", "labels", "location_region",
               "currency", "usage_unit"]
RAW_TABLES = ["focus_billing", "gcp_billing_export", "budget"]


class SourceMissing(FileNotFoundError):
    pass


def _read(path: Path, prepare: str) -> pd.DataFrame:
    if not path.exists():
        raise SourceMissing(f"{path} not found. Run: {prepare}")
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    # Text as text: no column is guessed numeric unless prepare_* says so.
    return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=["", "NULL"])


def _as_strings(s: pd.Series) -> pd.Series:
    """Object strings for both DuckDB and the BigQuery client (STRING).

    A column with no values at all becomes pandas ``string``: as ``object`` it
    would get DuckDB's NULL type (and a float NaN column would become DOUBLE).
    """
    if not s.notna().any():
        return pd.Series(pd.NA, index=s.index, dtype="string")
    if pd.api.types.is_string_dtype(s) and not pd.api.types.is_numeric_dtype(s):
        return s.astype(object).where(s.notna(), None)
    return s


def _to_object_strings(df: pd.DataFrame, skip: list[str] | tuple[str, ...] = ()) -> pd.DataFrame:
    for col in df.columns:
        if col not in skip:
            df[col] = _as_strings(df[col])
    return df


def prepare_focus(df: pd.DataFrame) -> pd.DataFrame:
    """Type the FOCUS columns. Values are not changed.

    ``Id`` (the line identifier in the FOCUS sample; not a FOCUS 1.0 column) is
    added empty when the source has none, so staging can use it in the
    duplicate key either way.
    """
    df = df.copy()
    if "Id" not in df:
        df["Id"] = pd.Series(pd.NA, index=df.index, dtype="string")
    for col in FOCUS_TIMESTAMPS:
        df[col] = pd.to_datetime(df[col], utc=True, format="ISO8601").dt.tz_localize(None)
    for col in FOCUS_NUMERIC:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    return _to_object_strings(df, skip=FOCUS_TIMESTAMPS + FOCUS_NUMERIC)


def prepare_gcp(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for col in GCP_TIMESTAMPS:
        df[col] = pd.to_datetime(df[col], utc=True).dt.tz_localize(None)
    for col in GCP_NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    df["invoice_month"] = df["invoice_month"].astype(str)
    return _to_object_strings(df, skip=GCP_TIMESTAMPS + GCP_NUMERIC)


def prepare_budget(df: pd.DataFrame) -> pd.DataFrame:
    required = {"department", "month", "budget_usd"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"budget file is missing columns: {sorted(missing)}")
    df = df[["department", "month", "budget_usd"]].copy()
    df["month"] = df["month"].astype(str)
    df["budget_usd"] = pd.to_numeric(df["budget_usd"]).astype("float64")
    if df.duplicated(["department", "month"]).any():
        raise ValueError("budget file has duplicate department x month rows")
    return _to_object_strings(df, skip=["budget_usd"])


def empty_gcp_export() -> pd.DataFrame:
    """A typed, empty GCP native export: the source has none, the SQL still runs."""
    cols = {c: pd.Series(dtype="string") for c in GCP_STRINGS}
    cols.update({c: pd.Series(dtype="datetime64[ns]") for c in GCP_TIMESTAMPS})
    cols.update({c: pd.Series(dtype="float64") for c in GCP_NUMERIC})
    return pd.DataFrame(cols)


def empty_budget() -> pd.DataFrame:
    return pd.DataFrame({"department": pd.Series(dtype="string"), "month": pd.Series(dtype="string"),
                         "budget_usd": pd.Series(dtype="float64")})


def ensure_log_tables(wh: Warehouse) -> None:
    wh.ensure_datasets()
    wh.run_file("raw/create_log_tables.sql")


def _rel(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return Path(path).name


def load_all(wh: Warehouse, source: str = DEFAULT_DATA_SOURCE, *, synth_dir: Path = SYNTH_DIR,
             budget_path: Path | None = None, focus_csv: Path | None = None) -> dict[str, int]:
    """Load one data source into the raw tables and record it in load_manifest."""
    ds = data_source(source)
    focus_csv = focus_csv or FOCUS_GCP_CSV
    if source == "synthetic-demo":
        budget_path = budget_path or DATA_DIR / "budget.csv"
        files = {"focus_billing": synth_dir / "focus_billing.parquet",
                 "gcp_billing_export": synth_dir / "gcp_billing_export.parquet",
                 "budget": budget_path}
        frames = {"focus_billing": prepare_focus(_read(files["focus_billing"], ds.prepare)),
                  "gcp_billing_export": prepare_gcp(_read(files["gcp_billing_export"], ds.prepare)),
                  "budget": prepare_budget(_read(budget_path, ds.prepare))}
        required = {"focus_billing": True, "gcp_billing_export": True, "budget": True}
    else:
        files = {"focus_billing": focus_csv, "gcp_billing_export": None, "budget": budget_path}
        frames = {"focus_billing": prepare_focus(_read(focus_csv, ds.prepare)),
                  "gcp_billing_export": empty_gcp_export(),
                  "budget": (prepare_budget(_read(budget_path, "check FINOPS_BUDGET_PATH"))
                             if budget_path else empty_budget())}
        required = {"focus_billing": True, "gcp_billing_export": False, "budget": False}

    wh.ensure_datasets()
    counts = {f"{wh.raw}.{t}": wh.load_df(frames[t], f"{wh.raw}.{t}") for t in RAW_TABLES}
    loaded_at = datetime.now(timezone.utc).replace(tzinfo=None)
    manifest = pd.DataFrame([{
        "data_source": ds.id, "data_label": ds.label, "is_synthetic": ds.synthetic,
        "table_name": t, "source_file": _rel(files[t]) or "(none)",
        "row_count": len(frames[t]), "required_nonempty": required[t], "loaded_at": loaded_at,
    } for t in RAW_TABLES])
    wh.load_df(_to_object_strings(manifest, skip=["is_synthetic", "row_count", "required_nonempty", "loaded_at"]),
               f"{wh.raw}.load_manifest")
    ensure_log_tables(wh)
    log.info("data source: %s (%s)", ds.id, ds.label)
    for table, n in counts.items():
        log.info("loaded %s rows into %s", f"{n:,}", table)
    return counts


def loaded_source(wh: Warehouse) -> str | None:
    """The data source currently in the raw tables (None if nothing was loaded by this version)."""
    if not wh.table_exists(f"{wh.raw}.load_manifest"):
        return None
    df = wh.query_df(f"SELECT DISTINCT data_source FROM {wh.raw}.load_manifest")
    return str(df.data_source.iloc[0]) if len(df) == 1 else None


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Load raw billing files into the warehouse.")
    ap.add_argument("--data-source", choices=sorted(DATA_SOURCES))
    ap.add_argument("--backend", choices=["duckdb", "bigquery"])
    args = ap.parse_args(argv)
    settings = Settings.from_env()
    if args.backend:
        settings.backend = args.backend
    if args.data_source:
        settings.data_source = args.data_source
    wh = connect(settings)
    try:
        load_all(wh, settings.data_source, budget_path=settings.budget_path)
    finally:
        wh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
