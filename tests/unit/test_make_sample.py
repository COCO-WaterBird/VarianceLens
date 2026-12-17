"""REQ-001: the committed synthetic sample is deterministic, small, and covers the FOCUS record types.

Relationships follow docs/benchmarking/FOCUS_ANALYSIS.md section 6 (FOCUS 1.5
text, rules common with 1.2). They are checked on the CSV directly; the SQL
cost-semantics checks over the staged data belong to REQ-002 / REQ-005.
"""

from __future__ import annotations

import csv
import importlib.util
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.config import ROOT, SAMPLE_DIR

SAMPLE_FILES = [
    "focus_billing.csv",
    "gcp_billing_export.csv",
    "budget.csv",
    "known_anomalies.json",
    "focus_metadata.json",
]


def load_generator():
    spec = importlib.util.spec_from_file_location("make_sample", ROOT / "scripts" / "make_sample.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rows() -> list[dict[str, str]]:
    with (SAMPLE_DIR / "focus_billing.csv").open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def d(value: str) -> Decimal:
    return Decimal(value)


def by_type(rows: list[dict[str, str]], record_type: str) -> list[dict[str, str]]:
    found = [r for r in rows if r["x_RecordType"] == record_type]
    assert found, f"no {record_type} rows in the sample"
    return found


def test_generator_is_deterministic_and_committed_files_are_current(tmp_path: Path) -> None:
    """REQ-001: a fresh run is byte-identical to the committed data/sample/ (fixed seed, exact decimals)."""
    load_generator().write(tmp_path)
    for name in SAMPLE_FILES:
        assert (tmp_path / name).read_bytes() == (SAMPLE_DIR / name).read_bytes(), (
            f"data/sample/{name} is stale: run uv run python scripts/make_sample.py"
        )


def test_sample_is_small() -> None:
    """REQ-001: the committed sample stays under 1 MB so a clone needs no download."""
    assert sum((SAMPLE_DIR / name).stat().st_size for name in SAMPLE_FILES) < 1_000_000


def test_line_ids_are_unique(rows: list[dict[str, str]]) -> None:
    assert len({r["x_LineId"] for r in rows}) == len(rows)


def test_usage_on_demand_and_negotiated(rows: list[dict[str, str]]) -> None:
    """FOCUS_ANALYSIS 6.1 and 6.2: EC = BC; CC = LC on demand, CC < LC negotiated; LC = unit price x quantity."""
    for r in by_type(rows, "usage_on_demand"):
        assert d(r["EffectiveCost"]) == d(r["BilledCost"]) == d(r["ContractedCost"]) == d(r["ListCost"])
        assert d(r["ListCost"]) == d(r["ListUnitPrice"]) * d(r["PricingQuantity"])
    for r in by_type(rows, "usage_negotiated"):
        assert d(r["EffectiveCost"]) == d(r["BilledCost"]) == d(r["ContractedCost"]) < d(r["ListCost"])
        assert d(r["ListCost"]) == d(r["ListUnitPrice"]) * d(r["PricingQuantity"])


def test_commitment_rows_and_coverage_invariant(rows: list[dict[str, str]]) -> None:
    """FOCUS_ANALYSIS 6.3 to 6.6: purchase EC = 0; covered BC = 0; unused BC = 0, EC > 0; sum EC = sum BC."""
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for record_type in ("commitment_purchase", "usage_commitment_used", "commitment_unused"):
        for r in by_type(rows, record_type):
            groups[r["BillingPeriodStart"]].append(r)
    assert len(groups) == 4
    for month_rows in groups.values():
        kinds = {r["x_RecordType"]: r for r in month_rows}
        assert d(kinds["commitment_purchase"]["EffectiveCost"]) == 0
        assert kinds["commitment_purchase"]["ChargeCategory"] == "Purchase"
        assert d(kinds["usage_commitment_used"]["BilledCost"]) == 0
        assert kinds["usage_commitment_used"]["CommitmentDiscountStatus"] == "Used"
        assert kinds["usage_commitment_used"]["ResourceId"] != ""
        unused = kinds["commitment_unused"]
        assert unused["CommitmentDiscountStatus"] == "Unused" and unused["ConsumedQuantity"] == ""
        assert d(unused["BilledCost"]) == 0 < d(unused["EffectiveCost"])
        assert sum(d(r["EffectiveCost"]) for r in month_rows) == sum(d(r["BilledCost"]) for r in month_rows)


def test_credit_tax_correction_adjustment(rows: list[dict[str, str]]) -> None:
    """FOCUS_ANALYSIS 6.7 to 6.10."""
    for r in by_type(rows, "credit"):
        assert r["ChargeCategory"] == "Credit"
        assert d(r["BilledCost"]) < 0
        assert d(r["EffectiveCost"]) == d(r["ListCost"]) == d(r["ContractedCost"]) == d(r["BilledCost"])
    for r in by_type(rows, "tax"):
        assert r["ChargeCategory"] == "Tax" and r["PricingQuantity"] == ""
        assert d(r["EffectiveCost"]) == d(r["BilledCost"])
    (correction,) = by_type(rows, "correction")
    assert correction["ChargeClass"] == "Correction" and d(correction["BilledCost"]) < 0
    assert correction["ChargePeriodStart"] < correction["BillingPeriodStart"]  # charge in an earlier, closed period
    (adjustment,) = by_type(rows, "adjustment")
    assert adjustment["ChargeCategory"] == "Adjustment"


def test_partly_covered_charge_is_a_separate_row(rows: list[dict[str, str]]) -> None:
    """FOCUS_ANALYSIS 6.11: the discounted and undiscounted portions of one resource are separate rows."""
    covered = {(r["ResourceId"], r["BillingPeriodStart"]) for r in by_type(rows, "usage_commitment_used")}
    uncovered = {(r["ResourceId"], r["BillingPeriodStart"]) for r in by_type(rows, "usage_partly_covered")}
    assert covered == uncovered


def test_allocation_and_duplicate_edge_cases(rows: list[dict[str, str]]) -> None:
    """FOCUS_ANALYSIS 6.12: untagged and shared usage, rows without ResourceId, equal-amount lines."""
    assert all(r["Tags"] == "" for r in by_type(rows, "usage_untagged"))
    assert all(r["ServiceCategory"] == "Networking" for r in by_type(rows, "usage_shared"))
    assert any(r["ResourceId"] == "" for r in rows)
    pair = by_type(rows, "usage_equal_amount")
    assert len(pair) == 2
    first, second = ({k: v for k, v in row.items() if k != "x_LineId"} for row in pair)
    assert first == second


def test_budgets_and_known_anomalies() -> None:
    """FOCUS_ANALYSIS 6.13: a budget for every department and month; injected anomalies listed."""
    with (SAMPLE_DIR / "budget.csv").open(newline="", encoding="utf-8") as fh:
        budget = list(csv.DictReader(fh))
    assert {(b["department"], b["month"]) for b in budget} == {
        (dep, m)
        for dep in ("AI", "Data", "Engineering", "Marketing", "SRE")
        for m in ("2026-08", "2026-09", "2026-10", "2026-11")
    }
    anomalies = json.loads((SAMPLE_DIR / "known_anomalies.json").read_text(encoding="utf-8"))
    assert [(a["type"], a["department"]) for a in anomalies["anomalies"]] == [
        ("budget_overrun", "Marketing"),
        ("daily_spike", "SRE"),
    ]
