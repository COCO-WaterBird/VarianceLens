"""Allocation: every line allocated exactly once, totals preserved, rules behave."""
from __future__ import annotations

import copy

import pandas as pd
import pytest

from finops_reporter import allocate
from finops_reporter.config import allocation_rules
from finops_reporter.warehouse import BigQueryDialect, DuckDBDialect

from conftest import EXPECTED


def dept_totals(wh, month):
    df = wh.query_df(f"SELECT department, total_cost FROM finops_mart.mart_department_monthly "
                     f"WHERE billing_month = '{month}'")
    return dict(zip(df.department, df.total_cost))


@pytest.mark.parametrize("month", ["2026-10", "2026-11"])
def test_allocation_matches_hand_calculation(tiny_wh, month):
    got = dept_totals(tiny_wh, month)
    assert set(got) == set(EXPECTED[month])          # Shared pool is gone after redistribution
    for dept, value in EXPECTED[month].items():
        assert got[dept] == pytest.approx(value, abs=1e-6), dept


def test_total_preserved_after_allocation(tiny_wh):
    stg = tiny_wh.query_df("SELECT billing_month, SUM(effective_cost) AS c FROM finops_mart.stg_billing GROUP BY 1")
    dept = tiny_wh.query_df("SELECT billing_month, SUM(total_cost) AS c FROM finops_mart.mart_department_monthly GROUP BY 1")
    m = stg.merge(dept, on="billing_month", suffixes=("_stg", "_dept"))
    assert len(m) == 2
    assert (m.c_stg - m.c_dept).abs().max() < 0.01


def test_each_line_allocated_exactly_once(tiny_wh):
    n_stg = tiny_wh.query_df("SELECT COUNT(*) AS n FROM finops_mart.stg_billing").n[0]
    n_alloc = tiny_wh.query_df("SELECT SUM(line_count) AS n FROM finops_mart.mart_cost_allocated").n[0]
    assert n_stg == n_alloc == 12


def test_unallocated_gets_no_shared_cost(tiny_wh):
    df = tiny_wh.query_df("SELECT shared_allocated FROM finops_mart.mart_department_monthly "
                          "WHERE department = 'Unallocated'")
    assert (df.shared_allocated == 0).all()


def test_gcp_effective_cost_includes_credits(tiny_wh):
    df = tiny_wh.query_df("SELECT effective_cost, billed_cost FROM finops_mart.stg_billing "
                          "WHERE source_system = 'GCP_NATIVE' AND billing_month = '2026-11'")
    assert df.effective_cost[0] == pytest.approx(50.0)
    assert df.billed_cost[0] == pytest.approx(60.0)


def test_messy_tag_key_is_normalized(tiny_wh):
    df = tiny_wh.query_df("SELECT DISTINCT department, allocation_rule FROM finops_mart.mart_cost_allocated "
                          "WHERE provider_name = 'Microsoft'")
    assert df.department.tolist() == ["Engineering"]
    assert df.allocation_rule.tolist() == ["org-trey-is-engineering"]


def test_sql_matches_reference_implementation(tiny_wh):
    cfg = allocation_rules()
    lines = tiny_wh.query_df("SELECT * FROM finops_mart.stg_billing")
    ref = allocate.reference_allocate(lines, cfg)
    sql = tiny_wh.query_df("SELECT billing_month, department, total_cost FROM finops_mart.mart_department_monthly")
    merged = ref.merge(sql, on=["billing_month", "department"], suffixes=("_ref", "_sql"), how="outer")
    assert merged.isna().sum().sum() == 0
    assert (merged.total_cost_ref - merged.total_cost_sql).abs().max() < 1e-6


def test_sql_matches_reference_on_synthetic(synthetic_wh):
    cfg = allocation_rules()
    lines = synthetic_wh.query_df("SELECT * FROM finops_mart.stg_billing WHERE billing_month IN ('2026-10', '2026-11')")
    ref = allocate.reference_allocate(lines, cfg)
    sql = synthetic_wh.query_df("SELECT billing_month, department, total_cost FROM finops_mart.mart_department_monthly "
                                "WHERE billing_month IN ('2026-10', '2026-11')")
    merged = ref.merge(sql, on=["billing_month", "department"], suffixes=("_ref", "_sql"))
    assert len(merged) == len(ref) == len(sql)
    assert (merged.total_cost_ref - merged.total_cost_sql).abs().max() < 0.01


# --------------------------------------------------------------------------- #
# Rule validation and compilation
# --------------------------------------------------------------------------- #
def test_first_matching_rule_wins():
    cfg = allocation_rules()
    rules = allocate.parse_rules(cfg)
    # Networking is shared even if it carries a business_unit tag (rule 1 comes first)
    row = {"service_category": "Networking", "tag_business_unit": "TempeAI"}
    assert allocate.assign_department(row, rules, "Unallocated") == ("Shared", "shared-platform-services")
    row = {"service_category": "Compute", "tag_business_unit": "TempeAI"}
    assert allocate.assign_department(row, rules, "Unallocated")[0] == "AI"
    assert allocate.assign_department({"service_category": "Compute"}, rules, "Unallocated")[0] == "Unallocated"


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c["rules"].append({"name": "x", "department": "Nope", "when": {"provider": {"equals": "AWS"}}}),
     "not declared"),
    (lambda c: c["rules"].append({"name": "x", "department": "AI", "when": {"colour": {"equals": "red"}}}),
     "unknown field"),
    (lambda c: c["rules"].append({"name": "x", "department": "AI", "when": {"provider": {"like": "A%"}}}),
     "unknown operator"),
    (lambda c: c["rules"].append({"name": "x", "department": "AI", "when": {"provider": {"regex": "("}}}),
     "bad regex"),
    (lambda c: c["rules"].append({"name": "bu-ai", "department": "AI", "when": {"provider": {"equals": "AWS"}}}),
     "duplicate"),
    (lambda c: c["rules"].append({"name": "x", "department": "AI", "when": {"tag.colour": {"equals": "red"}}}),
     "tag_keys"),
])
def test_invalid_rules_are_rejected(mutate, message):
    cfg = copy.deepcopy(allocation_rules())
    mutate(cfg)
    with pytest.raises(allocate.RuleError, match=message):
        allocate.parse_rules(cfg)


def test_compile_case_dialects():
    cfg = allocation_rules()
    duck = allocate.compile_case(cfg, DuckDBDialect())
    bq = allocate.compile_case(cfg, BigQueryDialect())
    assert "regexp_matches(tag_business_unit, 'AI$')" in duck
    assert "REGEXP_CONTAINS(tag_business_unit, 'AI$')" in bq
    assert duck.count("WHEN") == len(cfg["rules"])
    assert "ELSE 'Unallocated'" in duck


def test_string_literals_are_escaped():
    assert DuckDBDialect().literal("O'Brien") == "'O''Brien'"
    assert BigQueryDialect().literal("O'Brien") == "'O\\'Brien'"


def test_reference_keeps_shared_when_nothing_to_spread():
    cfg = allocation_rules()
    lines = pd.DataFrame([{"billing_month": "2026-11", "effective_cost": 10.0, "service_category": "Networking"}])
    out = allocate.reference_allocate(lines, cfg)
    assert out.department.tolist() == ["Shared"]
    assert out.total_cost.sum() == pytest.approx(10.0)
