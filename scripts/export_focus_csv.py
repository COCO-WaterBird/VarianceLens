"""Export synthetic FOCUS billing to a CSV that focus_validator can read.

FOCUS 1.0 wants date-times as ISO 8601 UTC ("2026-11-01T00:00:00Z"); the
parquet stores real timestamps, so they are formatted here.

Usage: python scripts/export_focus_csv.py [--rows 5000] [--out outputs/focus_export.csv]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATETIME_COLUMNS = ["BillingPeriodStart", "BillingPeriodEnd", "ChargePeriodStart", "ChargePeriodEnd"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT / "data" / "synthetic" / "focus_billing.parquet"))
    ap.add_argument("--rows", type=int, default=5000, help="random sample size (0 = all rows)")
    ap.add_argument("--out", default=str(ROOT / "outputs" / "focus_export.csv"))
    args = ap.parse_args(argv)
    df = pd.read_parquet(args.src)
    if args.rows and len(df) > args.rows:
        df = df.sample(n=args.rows, random_state=7).sort_index()
    for col in DATETIME_COLUMNS:
        df[col] = pd.to_datetime(df[col]).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"wrote {len(df):,} rows to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
