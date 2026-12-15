"""REQ-007 sharing modes and several shared pools (G-09): AC-REQ-007-5..8.

A fixture with its own rules: two pools, Platform (proportional to direct cost)
and Office (even split), over departments A, B and C. Every expected value is
worked out by hand in the comments; the committed rules file keeps its single
proportional pool (tests/unit/test_allocation.py, test_showback.py).
"""

from __future__ import annotations

import copy
import csv
import dataclasses
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from variancelens.ingest.load import load_sample
from variancelens.report.owners import OwnerError, load_owners
from variancelens.report.showback import render_showback, showback_facts
from variancelens.schemas import stamp, validator
from variancelens.transform.allocate import Pool, RuleError, allocation_context, load_rules, parse_rules
from variancelens.transform.models import MODELS, build_models
from variancelens.transform.quality import run_checks
from variancelens.warehouse import DuckDBWarehouse

RULES = {
    "version": "p1",
    "departments": ["A", "B", "C"],
    "shared_costs": {
        "pools": [
            {"name": "Platform", "method": "proportional_to_direct"},
            {"name": "Office", "method": "even"},
        ]
    },
    "unallocated_label": "Unallocated",
    "rules": [
        {"name": "platform-network", "department": "Platform", "when": {"service_category": {"equals": "Networking"}}},
        {"name": "office-security", "department": "Office", "when": {"service_category": {"equals": "Security"}}},
        {"name": "sub-a", "department": "A", "when": {"sub_account_name": {"equals": "Sub A"}}},
        {"name": "sub-b", "department": "B", "when": {"sub_account_name": {"equals": "Sub B"}}},
        {"name": "sub-c", "department": "C", "when": {"sub_account_name": {"equals": "Sub C"}}},
    ],
}

FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName",
    "SubAccountName", "BilledCost", "EffectiveCost",
]  # fmt: skip
SEP = ["2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z"]
OCT = ["2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"]
NOV = ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"]


def line(line_id: str, period: list[str], category: str, service: str, sub: str, cost: str) -> list[str]:
    day = period[0][:10]
    charge = "Credit" if cost.startswith("-") else "Usage"
    return [line_id, "USD", *period, charge, f"{day}T00:00:00Z", f"{day}T01:00:00Z", "Google Cloud",
            category, service, sub, cost, cost]  # fmt: skip


LINES = [
    # November: direct A 100, B 200, C 300; Platform 90 (VPC 60 + DNS 30); Office 30.
    line("N1", NOV, "Compute", "Compute Engine", "Sub A", "100.00"),
    line("N2", NOV, "Compute", "Compute Engine", "Sub B", "200.00"),
    line("N3", NOV, "Compute", "Compute Engine", "Sub C", "300.00"),
    line("N4", NOV, "Networking", "Cloud VPC", "Sub P", "60.00"),
    line("N5", NOV, "Networking", "Cloud DNS", "Sub P", "30.00"),
    line("N6", NOV, "Security", "Cloud Armor", "Sub O", "30.00"),
    # October: C has net credits (-50), so only A and B receive.
    line("O1", OCT, "Compute", "Compute Engine", "Sub A", "100.00"),
    line("O2", OCT, "Compute", "Compute Engine", "Sub B", "200.00"),
    line("O3", OCT, "Compute", "Compute Engine", "Sub C", "-50.00"),
    line("O4", OCT, "Networking", "Cloud VPC", "Sub P", "90.00"),
    line("O5", OCT, "Security", "Cloud Armor", "Sub O", "30.00"),
    # September: only a credit; nobody can receive the Platform pool.
    line("S1", SEP, "Networking", "Cloud VPC", "Sub P", "12.00"),
    line("S2", SEP, "Compute", "Compute Engine", "Sub C", "-5.00"),
]
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
GCP = [["BA-G", "202608", "regular", "BigQuery", "2026-08-01T00:00:00Z", "2026-09-01T00:00:00Z", "10.00", "0", "USD"]]

# (month, department): (direct, shared, total), the same for both metrics.
# Nov: Platform 90 x 100|200|300 / 600 = 15|30|45; Office 30 / 3 = 10 each.
# Oct: Platform 90 x 100|200 / 300 = 30|60; Office 30 / 2 = 15 each; C (-50) gets nothing.
# Sep: no receiver, Platform 12 stays; C keeps its -5. Aug: GCP 10, no rule.
EXPECTED = {
    ("2026-08", "Unallocated"): ("10.00", "0", "10.00"),
    ("2026-09", "C"): ("-5.00", "0", "-5.00"),
    ("2026-09", "Platform"): ("12.00", "0", "12.00"),
    ("2026-10", "A"): ("100.00", "45.00", "145.00"),
    ("2026-10", "B"): ("200.00", "75.00", "275.00"),
    ("2026-10", "C"): ("-50.00", "0", "-50.00"),
    ("2026-11", "A"): ("100.00", "25.00", "125.00"),
    ("2026-11", "B"): ("200.00", "40.00", "240.00"),
    ("2026-11", "C"): ("300.00", "55.00", "355.00"),
}


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


@pytest.fixture()
def wh(tmp_path: Path):
    write_csv(tmp_path / "focus_billing.csv", FOCUS_HEADER, LINES)
    write_csv(tmp_path / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(tmp_path / "budget.csv", ["department", "month", "budget_usd"], [["A", "2026-11", "100.00"]])
    warehouse = DuckDBWarehouse(":memory:")
    load_sample(warehouse, tmp_path)
    rules = parse_rules(RULES)
    models = tuple(
        dataclasses.replace(m, context=lambda w, r=rules: allocation_context(w, r))
        if m.context is allocation_context
        else m
        for m in MODELS
    )
    build_models(warehouse, models)
    yield warehouse
    warehouse.close()


def departments(wh: DuckDBWarehouse, metric: str) -> dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]]:
    rows = wh.query(
        f"SELECT billing_month, department, direct_cost, shared_allocated, total_cost, is_unspread_pool "
        f"FROM {wh.table('mart_department_monthly')} WHERE cost_metric = '{metric}'"
    )
    return {(m, d): (direct, shared, total) for m, d, direct, shared, total, _ in rows}


# --------------------------------------------------------------------------- AC-REQ-007-5, 6
@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_two_pools_split_by_their_own_method_ac_req_007_5_ac_req_007_6(wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-007-5/6: proportional and even pools by hand; only positive direct cost receives."""
    expected = {k: tuple(Decimal(v) for v in values) for k, values in EXPECTED.items()}
    assert departments(wh, metric) == expected
    unspread = wh.query(
        f"SELECT billing_month, department FROM {wh.table('mart_department_monthly')} "
        f"WHERE is_unspread_pool AND cost_metric = '{metric}'"
    )
    assert unspread == [("2026-09", "Platform")]


def test_breakdown_names_pool_and_method_ac_req_007_5(wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-5: VPC 60 and DNS 30 split 100:200:300; Office 30 split evenly."""
    rows = wh.query(
        f"SELECT department, pool, pool_method, pool_service_name, allocation_weight, allocation_base, shared_amount "
        f"FROM {wh.table('mart_shared_breakdown')} "
        f"WHERE billing_month = '2026-11' AND cost_metric = 'EffectiveCost' AND department = 'A' "
        f"ORDER BY pool, pool_service_name"
    )
    assert rows == [
        ("A", "Office", "even", "Cloud Armor", Decimal("1"), Decimal("3"), Decimal("10")),
        ("A", "Platform", "proportional_to_direct", "Cloud DNS", Decimal("100"), Decimal("600"), Decimal("5")),
        ("A", "Platform", "proportional_to_direct", "Cloud VPC", Decimal("100"), Decimal("600"), Decimal("10")),
    ]
    october_c = wh.query(
        f"SELECT COUNT(*) FROM {wh.table('mart_shared_breakdown')} WHERE billing_month = '2026-10' AND department = 'C'"
    )
    assert october_c == [(0,)]


def test_shared_pools_mart_ac_req_007_5_ac_req_007_6(wh: DuckDBWarehouse) -> None:
    rows = wh.query(
        f"SELECT billing_month, pool, pool_method, pool_line_count, pool_cost, receiver_count, allocation_base, "
        f"is_spread FROM {wh.table('mart_shared_pools')} WHERE cost_metric = 'BilledCost' ORDER BY billing_month, pool"
    )
    assert rows == [
        ("2026-09", "Platform", "proportional_to_direct", 1, Decimal("12"), 0, Decimal("0"), False),
        ("2026-10", "Office", "even", 1, Decimal("30"), 2, Decimal("2"), True),
        ("2026-10", "Platform", "proportional_to_direct", 1, Decimal("90"), 2, Decimal("300"), True),
        ("2026-11", "Office", "even", 1, Decimal("30"), 3, Decimal("3"), True),
        ("2026-11", "Platform", "proportional_to_direct", 2, Decimal("90"), 3, Decimal("600"), True),
    ]


@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_month_totals_are_preserved_ac_req_007_6(wh: DuckDBWarehouse, metric: str) -> None:
    """Spreading moves cost between rows, never adds or loses any: 370 in October, 720 in November."""
    totals = dict(
        wh.query(
            f"SELECT billing_month, SUM(total_cost) FROM {wh.table('mart_department_monthly')} "
            f"WHERE cost_metric = '{metric}' GROUP BY billing_month"
        )
    )
    assert totals == {"2026-08": Decimal("10"), "2026-09": Decimal("7"), "2026-10": Decimal("370"),
                      "2026-11": Decimal("720")}  # fmt: skip


def test_showback_names_each_pool_and_method_ac_req_007_5(wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-5 in the showback: pool and method per service and per received amount; schema 1.1 holds."""
    facts = showback_facts(wh, "2026-11")
    (billed,) = [s for s in facts["metrics"] if s["cost_metric"] == "BilledCost"]
    assert [(p["pool"], p["method"], p["service"], p["cost"]) for p in billed["shared_pool_services"]] == [
        ("Platform", "proportional_to_direct", "Cloud VPC", "60.00"),
        ("Office", "even", "Cloud Armor", "30.00"),
        ("Platform", "proportional_to_direct", "Cloud DNS", "30.00"),
    ]
    assert [(b["pool"], b["service"], b["amount"]) for b in billed["shared_breakdown"] if b["department"] == "A"] == [
        ("Office", "Cloud Armor", "10.00"),
        ("Platform", "Cloud VPC", "10.00"),
        ("Platform", "Cloud DNS", "5.00"),
    ]
    assert billed["unspread_shared_pools"] == [] and billed["unspread_shared_pool"] is None
    markdown = render_showback(facts)
    assert "Shared pool Office, spread evenly: Cloud Armor (Google Cloud) $30.00." in markdown
    assert (
        "Shared pool Platform, spread in proportion to direct cost: Cloud VPC (Google Cloud) $60.00, "
        "Cloud DNS (Google Cloud) $30.00." in markdown
    )
    assert "| A | Office | Google Cloud | Cloud Armor | $10.00 |" in markdown
    validator("showback").validate(stamp("showback", facts))

    september = showback_facts(wh, "2026-09")
    (sep,) = [s for s in september["metrics"] if s["cost_metric"] == "BilledCost"]
    assert [d["department"] for d in sep["unspread_shared_pools"]] == ["Platform"]
    assert sep["unspread_shared_pool"]["total_cost"] == "12.00"
    assert "Platform (not spread: no department to receive it)" in render_showback(september)


def test_every_pool_needs_a_budget_owner(tmp_path: Path) -> None:
    """notify names an owner for an unspread pool's row, so each pool needs one (REQ-013 with G-09)."""
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(RULES), encoding="utf-8")
    entry = {"name": "Budget Owner", "slack": "@owner", "email": "owner@example.com"}
    owners = {d: entry for d in ("A", "B", "C", "Unallocated", "Platform")}
    owners_path = tmp_path / "owners.yaml"
    owners_path.write_text(yaml.safe_dump({"version": 1, "owners": owners}), encoding="utf-8")
    with pytest.raises(OwnerError, match="no owner for Office"):
        load_owners(owners_path, rules_path)
    owners_path.write_text(yaml.safe_dump({"version": 1, "owners": {**owners, "Office": entry}}), encoding="utf-8")
    assert load_owners(owners_path, rules_path).of("Office").name == "Budget Owner"


# --------------------------------------------------------------------------- AC-REQ-007-7
def check(wh: DuckDBWarehouse, name: str):
    (result,) = [c for c in run_checks(wh) if c.check_name == name]
    return result


def test_pools_distributed_check_passes_on_the_fixture_ac_req_007_7(wh: DuckDBWarehouse) -> None:
    result = check(wh, "shared_pools_distributed")
    assert (result.passed, result.severity) == (True, "error")
    assert result.observed == "0 of 10 pool-months not fully distributed"
    assert check(wh, "shared_breakdown_reconciles").passed
    assert check(wh, "cost_reconciliation").passed


def test_pools_distributed_check_fails_naming_the_pool_ac_req_007_7(wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-7: one cent too much spread from Office is an error naming the pool."""
    wh.con.execute(
        f"UPDATE {wh.table('mart_shared_breakdown')} SET shared_amount = shared_amount + 0.01 "
        f"WHERE billing_month = '2026-11' AND cost_metric = 'BilledCost' AND department = 'A' AND pool = 'Office'"
    )
    result = check(wh, "shared_pools_distributed")
    assert (result.passed, result.severity) == (False, "error")
    assert result.observed == (
        "1 of 10 pool-months not fully distributed; largest: Office 2026-11 BilledCost difference 0.01"
    )


# --------------------------------------------------------------------------- AC-REQ-007-8
def test_shorthand_gives_one_pool() -> None:
    """AC-REQ-007-5: `pool` / `method` is a one-pool shorthand; the committed file uses it."""
    base = {k: v for k, v in RULES.items() if k != "shared_costs"}
    rules = [{**r, "department": "Shared"} if r["department"] in ("Platform", "Office") else r for r in RULES["rules"]]
    assert parse_rules({**base, "rules": rules, "shared_costs": {"pool": "Shared"}}).pools == (
        Pool("Shared", "proportional_to_direct"),
    )
    assert parse_rules({**base, "rules": rules, "shared_costs": {"pool": "Shared", "method": "even"}}).pools == (
        Pool("Shared", "even"),
    )
    assert parse_rules({**base, "rules": rules}).pools == (Pool("Shared", "proportional_to_direct"),)
    committed = load_rules()
    assert committed.pools == (Pool("Shared", "proportional_to_direct"),)
    assert committed.pool_names == ("Shared",)


def changed(change) -> dict:
    cfg = copy.deepcopy(RULES)
    change(cfg)
    return cfg


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c["shared_costs"]["pools"][1].update(method="weighted"), "pool 'Office': unknown method 'weighted'"),
        (lambda c: c["shared_costs"]["pools"][1].update(name="Platform"), "pool 'Platform': declared twice"),
        (lambda c: c["shared_costs"]["pools"][1].update(name="A"), "pool 'A': named like a department"),
        (lambda c: c["shared_costs"]["pools"][1].update(name="Unallocated"), "pool 'Unallocated': named like"),
        (lambda c: c["shared_costs"].update(pool="Shared"), "either 'pool' or 'pools'"),
        (lambda c: c["shared_costs"].update(pools=[]), "'pools' needs at least one pool"),
        (lambda c: c["shared_costs"]["pools"][0].pop("name"), "every pool needs a name"),
        (lambda c: c["rules"][1].update(department="Canteen"), "rule 'office-security': department 'Canteen'"),
    ],
)
def test_invalid_pools_raise_rule_error_ac_req_007_8(change, message: str) -> None:
    with pytest.raises(RuleError, match=message):
        parse_rules(changed(change))
