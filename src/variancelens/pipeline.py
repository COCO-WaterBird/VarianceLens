"""Command line entry points for VarianceLens.

``python -m variancelens rebuild`` (also ``make rebuild``) rebuilds every table
from ``data/sample/``: load the raw tables, build every model (staging and marts), run the checks. On
the BigQuery sandbox, tables expire after 60 days; this one command restores
them. Running it twice gives the same tables, row counts and totals.

It prints a JSON summary (tables and row counts, cost totals per source,
currency and metric, check results) so two runs can be compared with diff.

Exit codes: 0 ok (warnings allowed), 1 error, 2 a blocking ('error') check
failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from .config import SAMPLE_DIR, Settings
from .ingest.load import load_sample
from .transform.models import build_models
from .transform.quality import CheckResult, blocking_failures, run_checks
from .warehouse import Warehouse, connect

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DQ = 2


@dataclass(frozen=True)
class RebuildSummary:
    backend: str
    dataset: str
    tables: dict[str, int]
    totals: list[dict[str, str]]
    checks: list[CheckResult]

    @property
    def blocked(self) -> bool:
        return bool(blocking_failures(self.checks))

    def as_json(self) -> str:
        data = asdict(self)
        data["blocked"] = self.blocked
        return json.dumps(data, indent=2, sort_keys=True)


def _money(value: Decimal | None) -> str:
    return "0" if value is None else format(value.normalize(), "f")


def rebuild(wh: Warehouse, sample_dir: Path = SAMPLE_DIR) -> RebuildSummary:
    """Rebuild every table from the sample files and report what is there."""
    load_sample(wh, sample_dir)
    build_models(wh)
    checks = run_checks(wh)
    tables = {name: wh.query(f"SELECT COUNT(*) FROM {wh.table(name)}")[0][0] for name in wh.table_names()}
    rows = wh.query(
        f"SELECT source_system, billing_currency, COUNT(*), SUM(billed_cost), SUM(effective_cost) "
        f"FROM {wh.table('stg_billing')} GROUP BY source_system, billing_currency "
        f"ORDER BY source_system, billing_currency"
    )
    totals = [
        {
            "source_system": source,
            "billing_currency": currency,
            "lines": str(lines),
            "billed_cost": _money(billed),
            "effective_cost": _money(effective),
        }
        for source, currency, lines, billed, effective in rows
    ]
    return RebuildSummary(type(wh).__name__, wh.dataset, tables, totals, checks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m variancelens", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rebuild_cmd = sub.add_parser("rebuild", help="rebuild every table from data/sample/ and run the checks")
    rebuild_cmd.add_argument("--sample-dir", type=Path, default=SAMPLE_DIR)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    try:
        settings = Settings.from_env()
        wh = connect(settings)
    except Exception as exc:
        log.error("cannot connect to the warehouse: %s", exc)
        return EXIT_ERROR
    try:
        summary = rebuild(wh, args.sample_dir)
    except Exception as exc:
        log.error("rebuild failed: %s", exc)
        return EXIT_ERROR
    finally:
        wh.close()

    print(summary.as_json())
    if summary.blocked:
        names = ", ".join(r.check_name for r in blocking_failures(summary.checks))
        log.error("blocking checks failed: %s (see docs/runbook.md section 2)", names)
        return EXIT_DQ
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
