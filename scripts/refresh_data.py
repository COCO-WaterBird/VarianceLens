"""Refresh the warehouse: load raw files, rebuild staging + marts, run checks.

No LLM, no notifications -- this is the daily data refresh.

Usage: python scripts/refresh_data.py [--data-source focus-gcp|synthetic-demo] [--month YYYY-MM]
                                      [--backend duckdb|bigquery] [--skip-load] [--show]
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finops_reporter.config import DATA_SOURCES, Settings  # noqa: E402
from finops_reporter.load import load_all  # noqa: E402
from finops_reporter.models import build_models  # noqa: E402
from finops_reporter.quality import blocking_failures, run_checks  # noqa: E402
from finops_reporter.variance import latest_month  # noqa: E402
from finops_reporter.warehouse import connect  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-source", choices=sorted(DATA_SOURCES))
    ap.add_argument("--month", default=None, help="default: latest billing month in the data")
    ap.add_argument("--backend", choices=["duckdb", "bigquery"])
    ap.add_argument("--skip-load", action="store_true")
    ap.add_argument("--show", action="store_true", help="print the month's variance table")
    args = ap.parse_args(argv)
    settings = Settings.from_env()
    if args.backend:
        settings.backend = args.backend
    if args.data_source:
        settings.data_source = args.data_source
    wh = connect(settings)
    try:
        if not args.skip_load:
            load_all(wh, settings.data_source, budget_path=settings.budget_path)
        build_models(wh)
        month = args.month or latest_month(wh)
        results = run_checks(wh, month)
        if args.show:
            import pandas as pd
            pd.set_option("display.width", 200)
            pd.set_option("display.max_columns", 20)
            print(wh.query_df(f"SELECT * FROM {wh.mart}.mart_budget_variance "
                              f"WHERE billing_month = '{month}' ORDER BY variance_amount DESC"))
            print(wh.query_df(f"SELECT * FROM {wh.mart}.mart_unallocated "
                              f"WHERE billing_month = '{month}' ORDER BY account_rank"))
            print(wh.query_df(f"SELECT * FROM {wh.mart}.mart_daily_anomalies "
                              f"WHERE billing_month = '{month}' ORDER BY z_score DESC LIMIT 5"))
            print(wh.query_df(f"SELECT billing_month, ROUND(SUM(total_cost),0) AS total FROM {wh.mart}.mart_department_monthly "
                              "GROUP BY 1 ORDER BY 1"))
    finally:
        wh.close()
    return 2 if blocking_failures(results) else 0


if __name__ == "__main__":
    sys.exit(main())
