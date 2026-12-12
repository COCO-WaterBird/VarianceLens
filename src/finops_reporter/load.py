"""Load source files into the raw layer (finops_raw).

Every run reloads the raw tables from files (WRITE_TRUNCATE). That makes the
pipeline idempotent and survives the BigQuery sandbox's 60-day table expiry:
if a table disappeared, the next run simply recreates it.

Log tables (llm_usage, ai_summaries) are append-only and only created if
missing.

Usage: python -m finops_reporter.load [--backend duckdb|bigquery]
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

from .config import DATA_DIR, SYNTH_DIR, Settings
from .warehouse import Warehouse, connect

log = logging.getLogger(__name__)

FOCUS_TIMESTAMPS = ["BillingPeriodStart", "BillingPeriodEnd", "ChargePeriodStart", "ChargePeriodEnd"]
FOCUS_NUMERIC = ["BilledCost", "EffectiveCost", "ListCost", "ContractedCost", "ConsumedQuantity"]
GCP_TIMESTAMPS = ["usage_start_time", "usage_end_time"]
GCP_NUMERIC = ["cost", "cost_at_list", "credits_amount", "usage_amount"]


class SourceMissing(FileNotFoundError):
    pass


def _read(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise SourceMissing(
            f"{path} not found. Run: python scripts/download_sample.py && python scripts/synthesize_history.py")
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    return pd.read_csv(path, low_memory=False, na_values=["NULL"])


def _to_object_strings(df: pd.DataFrame) -> pd.DataFrame:
    """Use plain object strings: both DuckDB and the BigQuery client map them to STRING."""
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col]) and not pd.api.types.is_numeric_dtype(df[col]):
            df[col] = df[col].astype(object).where(df[col].notna(), None)
    return df


def prepare_focus(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for col in FOCUS_TIMESTAMPS:
        df[col] = pd.to_datetime(df[col], utc=True).dt.tz_localize(None)
    for col in FOCUS_NUMERIC:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    return _to_object_strings(df)


def prepare_gcp(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for col in GCP_TIMESTAMPS:
        df[col] = pd.to_datetime(df[col], utc=True).dt.tz_localize(None)
    for col in GCP_NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    df["invoice_month"] = df["invoice_month"].astype(str)
    return _to_object_strings(df)


def prepare_budget(df: pd.DataFrame) -> pd.DataFrame:
    required = {"department", "month", "budget_usd"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"budget.csv is missing columns: {sorted(missing)}")
    df = df[["department", "month", "budget_usd"]].copy()
    df["month"] = df["month"].astype(str)
    df["budget_usd"] = df["budget_usd"].astype("float64")
    if df.duplicated(["department", "month"]).any():
        raise ValueError("budget.csv has duplicate department x month rows")
    return _to_object_strings(df)


def ensure_log_tables(wh: Warehouse) -> None:
    wh.ensure_datasets()
    wh.run_file("raw/create_log_tables.sql")


def load_all(wh: Warehouse, synth_dir: Path = SYNTH_DIR, budget_path: Path | None = None) -> dict[str, int]:
    budget_path = budget_path or DATA_DIR / "budget.csv"
    wh.ensure_datasets()
    counts = {
        f"{wh.raw}.focus_billing": wh.load_df(prepare_focus(_read(synth_dir / "focus_billing.parquet")),
                                              f"{wh.raw}.focus_billing"),
        f"{wh.raw}.gcp_billing_export": wh.load_df(prepare_gcp(_read(synth_dir / "gcp_billing_export.parquet")),
                                                   f"{wh.raw}.gcp_billing_export"),
        f"{wh.raw}.budget": wh.load_df(prepare_budget(_read(budget_path)), f"{wh.raw}.budget"),
    }
    ensure_log_tables(wh)
    for table, n in counts.items():
        log.info("loaded %s rows into %s", f"{n:,}", table)
    return counts


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Load raw billing files into the warehouse.")
    ap.add_argument("--backend", choices=["duckdb", "bigquery"])
    args = ap.parse_args(argv)
    settings = Settings.from_env()
    if args.backend:
        settings.backend = args.backend
    wh = connect(settings)
    try:
        load_all(wh)
    finally:
        wh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
