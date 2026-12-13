"""Break the local DuckDB warehouse on purpose, to rehearse the runbook.

Load the synthetic demo first (bad-dates changes its 2026-11 lines):
    python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --no-notify

    python scripts/simulate_failure.py drop-raw       # BigQuery sandbox table expiry
    python scripts/simulate_failure.py bad-dates      # late/mis-dated billing lines

Then run the pipeline with --skip-load to see the failure, and follow
docs/runbook.md to recover. The two LLM failures need no damage:
    python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11 --model offline-faulty
    LLM_MAX_TOKENS_PER_RUN=1000 python -m finops_reporter.pipeline --data-source synthetic-demo --month 2026-11

Only the local DuckDB file is touched; this script refuses to run against BigQuery.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finops_reporter.config import Settings  # noqa: E402
from finops_reporter.warehouse import DuckDBWarehouse  # noqa: E402

SCENARIOS = {
    "drop-raw": [
        "DROP TABLE IF EXISTS finops_raw.focus_billing",
        "DROP TABLE IF EXISTS finops_raw.gcp_billing_export",
    ],
    "bad-dates": [
        # 40 November lines get a December charge date: they now fall outside
        # their billing period.
        "UPDATE finops_raw.focus_billing SET ChargePeriodStart = ChargePeriodStart + INTERVAL 20 DAY "
        "WHERE rowid IN (SELECT rowid FROM finops_raw.focus_billing "
        "WHERE BillingPeriodStart = TIMESTAMP '2026-11-01' AND ChargePeriodStart >= TIMESTAMP '2026-11-20' LIMIT 40)",
    ],
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in SCENARIOS:
        print(__doc__, file=sys.stderr)
        return 2
    settings = Settings.from_env()
    if settings.backend != "duckdb":
        print("refusing: simulate_failure.py only touches the local DuckDB warehouse", file=sys.stderr)
        return 2
    wh = DuckDBWarehouse(settings.duckdb_path)
    try:
        for sql in SCENARIOS[argv[0]]:
            wh.execute(sql)
            print("ran:", sql)
    finally:
        wh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
