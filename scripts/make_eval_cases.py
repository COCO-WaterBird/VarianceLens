"""Write the commentary evaluation cases in evals/cases/ from the synthetic sample (REQ-012).

Every case's facts come from SQL (``variance.find_variances`` on an in-memory
DuckDB built from ``data/sample/``); nothing is typed by hand. One case
changes the facts on purpose and says so in its description: drivers removed,
to test that an unexplained variance is reported as needing the budget
owner's confirmation. Output is deterministic: running the script twice
gives byte-identical files (``tests/unit/test_evals.py`` checks it).

    uv run python scripts/make_eval_cases.py
"""

from __future__ import annotations

import argparse
import copy
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from variancelens.config import EVALS_DIR, SAMPLE_DIR
from variancelens.ingest.load import load_sample
from variancelens.transform.models import build_models
from variancelens.variance.analysis import find_variances, load_thresholds
from variancelens.warehouse import DuckDBWarehouse


def build_cases(sample_dir: Path = SAMPLE_DIR) -> list[dict[str, Any]]:
    wh = DuckDBWarehouse()
    try:
        load_sample(wh, sample_dir)
        build_models(wh)
        default = load_thresholds()
        # Low thresholds flag more departments on the same SQL figures: in 2026-10 Engineering, Data and SRE
        # are under budget (>= 4% and $20) and AI and Marketing moved month over month (>= 3% and $20).
        sensitive = replace(
            default,
            version=f"{default.version}-eval-sensitive",
            under_pct=Decimal("4"),
            under_amount=Decimal("20"),
            mom_pct=Decimal("3"),
            mom_amount=Decimal("20"),
        )
        november = find_variances(wh, "2026-11", "EffectiveCost")
        unexplained = copy.deepcopy(november)
        for finding in unexplained["findings"]:
            finding["drivers"] = []
        return [
            case(
                "sample-2026-11-effective",
                "Default thresholds, EffectiveCost: the injected Marketing overrun, the injected SRE daily spike and "
                "the unallocated share.",
                november,
            ),
            case(
                "sample-2026-11-billed",
                "The same month in BilledCost: figures and the metric named in the commentary change.",
                find_variances(wh, "2026-11", "BilledCost"),
            ),
            case(
                "sample-2026-08-first-month",
                "First month of the data: no month-over-month comparison and no drivers (reported unavailable).",
                find_variances(wh, "2026-08", "EffectiveCost"),
            ),
            case(
                "sample-2026-10-correction-sensitive",
                "A month with a correction for an earlier period, and low thresholds: under-budget and "
                "month-over-month findings together.",
                find_variances(wh, "2026-10", "EffectiveCost", sensitive),
            ),
            case(
                "sample-2026-11-unexplained",
                "2026-11 facts with every finding's drivers removed on purpose: the commentary must name no "
                "driver and say the cause needs confirmation from the budget owner.",
                unexplained,
            ),
        ]
    finally:
        wh.close()


def case(name: str, description: str, facts: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "description": description, "synthetic": True, "facts": facts}


def write(cases: list[dict[str, Any]], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for c in cases:
        (out_dir / f"{c['name']}.json").write_text(json.dumps(c, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=EVALS_DIR)
    args = parser.parse_args()
    cases = build_cases()
    write(cases, args.out)
    print(f"wrote {len(cases)} cases to {args.out}")


if __name__ == "__main__":
    main()
