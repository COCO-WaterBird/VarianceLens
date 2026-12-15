"""REQ-007 Cost Allocation: rules, mart_cost_allocated, mart_department_monthly.

The tiny fixture uses its own rule set so every value below is worked out by
hand; the committed config/allocation_rules.yaml is tested against the sample.
"""

from __future__ import annotations

import copy
import csv
import dataclasses
from decimal import Decimal
from pathlib import Path

import pytest

from variancelens.ingest.load import load_sample
from variancelens.transform.allocate import NO_RULE, RuleError, RuleSet, allocation_context, load_rules, parse_rules
from variancelens.transform.models import MODELS, build_models
from variancelens.transform.quality import run_checks
from variancelens.warehouse import BigQueryDialect, DuckDBWarehouse

RULES = {
    "version": "t1",
    "tag_keys": {"team": ["team", "Team"]},
    "departments": ["A", "B", "C"],
    "shared_costs": {"pool": "Shared"},
    "unallocated_label": "Unallocated",
    "rules": [
        {"name": "shared-network", "department": "Shared", "when": {"service_category": {"equals": "Networking"}}},
        {"name": "team-alpha", "department": "A", "when": {"tag.team": {"equals": "alpha"}}},
        {"name": "sub-b", "department": "B", "when": {"sub_account_name": {"equals": "Sub B"}}},
        # also matches Sub B lines, but comes after sub-b: never wins
        {"name": "sub-b-late", "department": "C", "when": {"sub_account_name": {"equals": "Sub B"}}},
        {"name": "sub-c", "department": "C", "when": {"sub_account_name": {"regex": "^Sub C"}}},
    ],
}

FOCUS_HEADER = [
    "x_LineId", "BillingCurrency", "BillingPeriodStart", "BillingPeriodEnd", "ChargeCategory",
    "ChargePeriodStart", "ChargePeriodEnd", "ProviderName", "ServiceCategory", "ServiceName",
    "SubAccountName", "Tags", "BilledCost", "EffectiveCost",
]  # fmt: skip
OCT = ["2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z"]
NOV = ["2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"]


def line(line_id: str, period: list[str], category: str, sub: str, tags: str, cost: str) -> list[str]:
    day = period[0][:10]
    service = "Cloud VPC" if category == "Networking" else "Compute Engine"
    return [line_id, "USD", *period, "Usage", f"{day}T00:00:00Z", f"{day}T01:00:00Z", "Google Cloud",
            category, service, sub, tags, cost, cost]  # fmt: skip


TINY = [
    # November: direct A 60 + 40 = 100, B 200, C 300; pool 90; unallocated 50
    line("N1", NOV, "Compute", "Sub A", '{"team":"alpha"}', "60.00"),
    line("N2", NOV, "Compute", "Sub B", '{"Team":"alpha"}', "40.00"),  # team-alpha and sub-b match: first wins
    line("N3", NOV, "Compute", "Sub B", "", "200.00"),  # sub-b and sub-b-late match: sub-b wins
    line("N4", NOV, "Compute", "Sub C-1", "", "300.00"),
    line("N5", NOV, "Networking", "Sub Shared", "", "90.00"),
    line("N6", NOV, "Compute", "Sub X", '{"team":"beta"}', "50.00"),  # no rule matches
    # October: a pool with nobody to receive it, and unallocated cost
    line("O1", OCT, "Networking", "Sub Shared", "", "30.00"),
    line("O2", OCT, "Compute", "Sub X", "", "20.00"),
]
# One GCP line in September: no tags, so Unallocated.
GCP_HEADER = ["billing_account_id", "invoice_month", "cost_type", "service_description",
              "usage_start_time", "usage_end_time", "cost", "credits_amount", "currency"]  # fmt: skip
GCP = [["BA-G", "202609", "regular", "BigQuery", "2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z", "10.00", "0", "USD"]]

# By hand. November: pool 90 over direct 100 / 200 / 300 (base 600) -> 15 / 30 / 45 (AC-REQ-007-3);
# Unallocated 50 gets nothing; month total 740 = 115 + 230 + 345 + 50.
# October: base 0, so the 30 pool stays as its own row. September: GCP 10 unallocated.
# (month, department): (lines, direct, shared, total) -- the same for BilledCost and EffectiveCost
EXPECTED_DEPARTMENTS = {
    ("2026-09", "Unallocated"): (1, "10.00", "0", "10.00"),
    ("2026-10", "Shared"): (1, "30.00", "0", "30.00"),
    ("2026-10", "Unallocated"): (1, "20.00", "0", "20.00"),
    ("2026-11", "A"): (2, "100.00", "15.00", "115.00"),
    ("2026-11", "B"): (1, "200.00", "30.00", "230.00"),
    ("2026-11", "C"): (1, "300.00", "45.00", "345.00"),
    ("2026-11", "Unallocated"): (1, "50.00", "0", "50.00"),
}


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def build_with(wh: DuckDBWarehouse, rules: RuleSet) -> None:
    models = tuple(
        dataclasses.replace(m, context=lambda w, r=rules: allocation_context(w, r))
        if m.context is allocation_context
        else m
        for m in MODELS
    )
    build_models(wh, models)


@pytest.fixture()
def tiny_wh(tmp_path: Path):
    write_csv(tmp_path / "focus_billing.csv", FOCUS_HEADER, TINY)
    write_csv(tmp_path / "gcp_billing_export.csv", GCP_HEADER, GCP)
    write_csv(tmp_path / "budget.csv", ["department", "month", "budget_usd"], [["A", "2026-11", "100.00"]])
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, tmp_path)
    build_with(wh, parse_rules(RULES))
    yield wh
    wh.close()


@pytest.fixture(scope="module")
def sample_wh():
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh)
    build_models(wh)
    yield wh
    wh.close()


def test_first_matching_rule_wins_and_every_line_has_one_department_ac_req_007_1(tiny_wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-1: two rules match N2 and N3; the first wins. Each line: one department, rule and version."""
    rows = tiny_wh.query(
        f"SELECT line_id, department, allocation_rule, rules_version FROM {tiny_wh.table('mart_cost_allocated')} "
        f"WHERE source_system = 'FOCUS' ORDER BY line_id"
    )
    assert rows == [
        ("N1", "A", "team-alpha", "t1"),
        ("N2", "A", "team-alpha", "t1"),
        ("N3", "B", "sub-b", "t1"),
        ("N4", "C", "sub-c", "t1"),
        ("N5", "Shared", "shared-network", "t1"),
        ("N6", "Unallocated", NO_RULE, "t1"),
        ("O1", "Shared", "shared-network", "t1"),
        ("O2", "Unallocated", NO_RULE, "t1"),
    ]
    staged = tiny_wh.query(f"SELECT COUNT(*) FROM {tiny_wh.table('stg_billing')}")[0][0]
    allocated = tiny_wh.query(
        f"SELECT COUNT(*), COUNT(department), COUNT(allocation_rule), COUNT(rules_version) "
        f"FROM {tiny_wh.table('mart_cost_allocated')}"
    )[0]
    assert allocated == (staged, staged, staged, staged) == (9, 9, 9, 9)


def department_rows(wh: DuckDBWarehouse, metric: str) -> dict[tuple[str, str], tuple[int, Decimal, Decimal, Decimal]]:
    rows = wh.query(
        f"SELECT billing_month, department, line_count, direct_cost, shared_allocated, total_cost "
        f"FROM {wh.table('mart_department_monthly')} WHERE cost_metric = '{metric}'"
    )
    return {(m, d): (n, direct, shared, total) for m, d, n, direct, shared, total in rows}


@pytest.mark.parametrize("metric", ["BilledCost", "EffectiveCost"])
def test_department_month_totals_by_hand_ac_req_004_2(tiny_wh: DuckDBWarehouse, metric: str) -> None:
    """AC-REQ-004-2 (and AC-REQ-007-3): department-month totals equal the hand calculation, per metric."""
    expected = {k: (n, Decimal(a), Decimal(b), Decimal(c)) for k, (n, a, b, c) in EXPECTED_DEPARTMENTS.items()}
    assert department_rows(tiny_wh, metric) == expected


def test_shared_pool_split_in_proportion_to_direct_cost_ac_req_007_3(tiny_wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-3: a $90 pool over direct $100, $200, $300 gives $15, $30, $45."""
    rows = department_rows(tiny_wh, "EffectiveCost")
    assert [rows[("2026-11", d)][2] for d in ("A", "B", "C")] == [Decimal("15"), Decimal("30"), Decimal("45")]
    assert ("2026-11", "Shared") not in rows  # spread completely


def test_unallocated_gets_no_shared_cost_and_reports_its_share_ac_req_007_2(tiny_wh: DuckDBWarehouse) -> None:
    """AC-REQ-007-2: an unmatched line is Unallocated, receives no shared cost, and its share of total is shown."""
    rows = tiny_wh.query(
        f"SELECT shared_allocated, share_of_month_total, is_unallocated "
        f"FROM {tiny_wh.table('mart_department_monthly')} "
        f"WHERE billing_month = '2026-11' AND department = 'Unallocated' AND cost_metric = 'EffectiveCost'"
    )
    ((shared, share, is_unallocated),) = rows
    assert shared == 0 and is_unallocated is True
    assert round(share, 4) == Decimal("0.0676")  # 50 / 740


def test_pool_without_receivers_is_kept_as_its_own_row(tiny_wh: DuckDBWarehouse) -> None:
    rows = tiny_wh.query(
        f"SELECT department, total_cost, is_unspread_pool FROM {tiny_wh.table('mart_department_monthly')} "
        f"WHERE billing_month = '2026-10' AND cost_metric = 'BilledCost' ORDER BY department"
    )
    assert rows == [("Shared", Decimal("30.00"), True), ("Unallocated", Decimal("20.00"), False)]


def bad(change) -> dict:
    cfg = copy.deepcopy(RULES)
    change(cfg)
    return cfg


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: c["rules"][2].update(department="Z"), "rule 'sub-b': department 'Z' is not declared"),
        (lambda c: c["rules"][4].update(when={"account": {"equals": "x"}}), "rule 'sub-c': unknown field 'account'"),
        (lambda c: c["rules"][1].update(when={"tag.owner": {"equals": "x"}}), "rule 'team-alpha': tag field"),
        (lambda c: c["rules"][1].update(when={"service_name": {"like": "x"}}), "rule 'team-alpha': unknown operator"),
        (lambda c: c["rules"][4].update(when={"sub_account_name": {"regex": "("}}), "rule 'sub-c': bad regex"),
        (lambda c: c["rules"][3].update(name="sub-b"), "rule 'sub-b': name used twice"),
        (lambda c: c.pop("version"), "no top-level version"),
        (lambda c: c["departments"].append("Unallocated"), "must differ"),
    ],
)
def test_invalid_rules_raise_rule_error_naming_the_rule_ac_req_007_4(change, message: str) -> None:
    """AC-REQ-007-4: an unknown department or field raises RuleError naming the rule."""
    with pytest.raises(RuleError, match=message.replace("(", r"\(")):
        parse_rules(bad(change))


def test_committed_rules_file_loads() -> None:
    rules = load_rules()
    assert rules.version == "4"
    assert rules.pool_names == ("Shared",) and rules.unallocated == "Unallocated"
    assert {"AI", "Data", "Engineering", "Marketing", "SRE"} <= set(rules.departments)


def test_bigquery_rendering_uses_bigquery_functions() -> None:
    d = BigQueryDialect()
    assert d.regex_match("x", "AI$") == "REGEXP_CONTAINS(x, 'AI$')"
    assert d.json_str("tags", " org") == "JSON_VALUE(tags, '$.\" org\"')"


def test_sample_allocation_with_committed_rules(sample_wh: DuckDBWarehouse) -> None:
    """The sample's record types land where the generator meant them to (scripts/make_sample.py)."""
    rows = sample_wh.query(
        f"SELECT department, allocation_rule, COUNT(*) FROM {sample_wh.table('mart_cost_allocated')} "
        f"WHERE billing_month = '2026-11' GROUP BY department, allocation_rule ORDER BY department, allocation_rule"
    )
    assert [(d, r) for d, r, _ in rows] == [
        ("AI", "bu-ai"),
        ("Data", "bu-data"),
        ("Engineering", "bu-engineering"),
        ("Marketing", "cost-department-marketing"),
        ("SRE", "bu-sre"),
        ("Shared", "shared-platform-services"),
        ("Unallocated", NO_RULE),
    ]
    # Unallocated in 2026-11: the untagged usage line, the FOCUS tax line and the GCP tax line.
    unallocated = sample_wh.query(
        f"SELECT source_system, charge_category FROM {sample_wh.table('mart_cost_allocated')} "
        f"WHERE billing_month = '2026-11' AND department = 'Unallocated' ORDER BY source_system, charge_category"
    )
    assert unallocated == [("FOCUS", "Tax"), ("FOCUS", "Usage"), ("GCP_NATIVE", "Tax")]
    # Department totals add up to the month total of each metric, within the 0.01 tolerance.
    for metric, column in (("BilledCost", "billed_cost"), ("EffectiveCost", "effective_cost")):
        dept_total = sample_wh.query(
            f"SELECT SUM(total_cost) FROM {sample_wh.table('mart_department_monthly')} "
            f"WHERE billing_month = '2026-11' AND cost_metric = '{metric}'"
        )[0][0]
        staged = sample_wh.query(
            f"SELECT SUM({column}) FROM {sample_wh.table('stg_billing')} WHERE billing_month = '2026-11'"
        )[0][0]
        assert abs(dept_total - staged) < Decimal("0.01")


def test_budget_coverage_warns_for_department_without_budget(tiny_wh: DuckDBWarehouse) -> None:
    (check,) = [c for c in run_checks(tiny_wh) if c.check_name == "budget_coverage"]
    assert (check.passed, check.severity) == (False, "warn")
    # only 2026-11 has a budget row (A); B and C have cost there and no budget
    assert check.observed == "2 department-months with cost and no budget: B 2026-11, C 2026-11"


def test_sample_budget_covers_every_department(sample_wh: DuckDBWarehouse) -> None:
    (check,) = [c for c in run_checks(sample_wh) if c.check_name == "budget_coverage"]
    assert check.passed, check.observed
    assert check.observed == "0 department-months with cost and no budget"
