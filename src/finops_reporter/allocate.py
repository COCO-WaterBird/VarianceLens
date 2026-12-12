"""Allocation rules: config/allocation_rules.yaml -> SQL.

The rules are compiled into a single ``CASE`` expression that the marts layer
(sql/marts/mart_cost_allocated.sql) evaluates. That keeps every number in SQL
while the business mapping lives in a reviewable config file, the same split
Cloudability uses for Business Mappings.

``reference_allocate`` is an independent pandas implementation of the same
rules. It is used as a test oracle (SQL result must equal it) and by the
synthetic-data generator to calibrate department sizes; it is never used to
produce reported numbers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

import pandas as pd

from .warehouse import Dialect

# YAML field name -> staging column name
FIELDS = {
    "provider": "provider_name",
    "sub_account_id": "sub_account_id",
    "sub_account_name": "sub_account_name",
    "service_name": "service_name",
    "service_category": "service_category",
    "charge_category": "charge_category",
    "region_id": "region_id",
}
OPERATORS = {"equals", "in", "regex", "is_null"}


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Condition:
    column: str
    op: str
    value: Any


@dataclass(frozen=True)
class Rule:
    name: str
    department: str
    conditions: tuple[Condition, ...]


def tag_column(key: str) -> str:
    return "tag_" + re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")


def _column_for(field: str, tag_keys: dict[str, list[str]]) -> str:
    if field.startswith("tag."):
        key = field[4:]
        if key not in tag_keys:
            raise RuleError(f"tag field {field!r} is not declared under tag_keys")
        return tag_column(key)
    if field not in FIELDS:
        raise RuleError(f"unknown field {field!r}; allowed: {sorted(FIELDS)} or tag.<key>")
    return FIELDS[field]


def parse_rules(cfg: dict[str, Any]) -> list[Rule]:
    """Validate the config and return the ordered rule list."""
    departments = set(cfg.get("departments") or [])
    pool = (cfg.get("shared_costs") or {}).get("pool", "Shared")
    unallocated = cfg.get("unallocated_label", "Unallocated")
    tag_keys = cfg.get("tag_keys") or {}
    if not departments:
        raise RuleError("no departments declared")
    if unallocated in departments or pool in departments:
        raise RuleError("shared pool / unallocated label must not be a department")

    rules: list[Rule] = []
    seen: set[str] = set()
    for i, raw in enumerate(cfg.get("rules") or []):
        name = raw.get("name") or f"rule_{i + 1}"
        if name in seen:
            raise RuleError(f"duplicate rule name {name!r}")
        seen.add(name)
        dept = raw.get("department")
        if dept not in departments and dept != pool:
            raise RuleError(f"rule {name!r}: department {dept!r} is not declared")
        when = raw.get("when") or {}
        if not when:
            raise RuleError(f"rule {name!r} has no conditions")
        conds = []
        for field, spec in when.items():
            if not isinstance(spec, dict) or len(spec) != 1:
                raise RuleError(f"rule {name!r}: condition on {field!r} needs exactly one operator")
            (op, value), = spec.items()
            if op not in OPERATORS:
                raise RuleError(f"rule {name!r}: unknown operator {op!r}")
            if op == "regex":
                try:
                    re.compile(value)
                except re.error as exc:
                    raise RuleError(f"rule {name!r}: bad regex {value!r}: {exc}") from exc
            if op == "in" and (not isinstance(value, list) or not value):
                raise RuleError(f"rule {name!r}: 'in' needs a non-empty list")
            conds.append(Condition(_column_for(field, tag_keys), op, value))
        rules.append(Rule(name, dept, tuple(conds)))
    if not rules:
        raise RuleError("no rules declared")
    return rules


# --------------------------------------------------------------------------- #
# SQL compilation
# --------------------------------------------------------------------------- #
def _condition_sql(c: Condition, d: Dialect) -> str:
    col = c.column
    if c.op == "equals":
        return f"{col} = {d.literal(c.value)}"
    if c.op == "in":
        return f"{col} IN ({', '.join(d.literal(v) for v in c.value)})"
    if c.op == "regex":
        # NULL-safe: a missing tag never matches.
        return f"COALESCE({d.regex_match(col, c.value)}, FALSE)"
    if c.op == "is_null":
        return f"{col} IS NULL" if c.value else f"{col} IS NOT NULL"
    raise RuleError(c.op)  # pragma: no cover


def compile_case(cfg: dict[str, Any], dialect: Dialect, output: str = "department") -> str:
    """CASE expression returning the department (or rule name with output='rule')."""
    rules = parse_rules(cfg)
    unallocated = cfg.get("unallocated_label", "Unallocated")
    lines = ["CASE"]
    for r in rules:
        cond = " AND ".join(f"({_condition_sql(c, dialect)})" for c in r.conditions)
        value = r.department if output == "department" else r.name
        lines.append(f"    WHEN {cond} THEN {dialect.literal(value)}")
    default = unallocated if output == "department" else "(no rule matched)"
    lines.append(f"    ELSE {dialect.literal(default)}")
    lines.append("  END")
    return "\n".join(lines)


def tag_select_sql(cfg: dict[str, Any], dialect: Dialect, tags_expr: str = "tags") -> list[str]:
    """SELECT items that extract every normalized tag column from the JSON tags."""
    items = []
    for key, variants in (cfg.get("tag_keys") or {}).items():
        parts = [f"NULLIF(TRIM({dialect.json_str(tags_expr, v)}), '')" for v in variants]
        expr = parts[0] if len(parts) == 1 else f"COALESCE({', '.join(parts)})"
        items.append(f"{expr} AS {tag_column(key)}")
    return items


def tag_columns(cfg: dict[str, Any]) -> list[str]:
    return [tag_column(k) for k in (cfg.get("tag_keys") or {})]


# --------------------------------------------------------------------------- #
# Reference implementation (pandas) -- test oracle, never used for reporting
# --------------------------------------------------------------------------- #
def _match(c: Condition, value: Any) -> bool:
    if c.op == "is_null":
        is_null = value is None or (isinstance(value, float) and pd.isna(value))
        return is_null if c.value else not is_null
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return False
    if c.op == "equals":
        return value == c.value
    if c.op == "in":
        return value in c.value
    if c.op == "regex":
        return re.search(c.value, str(value)) is not None
    return False  # pragma: no cover


def assign_department(row: dict[str, Any], rules: Iterable[Rule], unallocated: str) -> tuple[str, str]:
    for r in rules:
        if all(_match(c, row.get(c.column)) for c in r.conditions):
            return r.department, r.name
    return unallocated, "(no rule matched)"


def reference_allocate(lines: pd.DataFrame, cfg: dict[str, Any],
                       cost_col: str = "effective_cost") -> pd.DataFrame:
    """Department x month totals including redistributed shared cost.

    ``lines`` needs a ``billing_month`` column, the cost column and every column
    the rules reference. Returns columns: billing_month, department, direct_cost,
    shared_allocated, total_cost.
    """
    rules = parse_rules(cfg)
    unallocated = cfg.get("unallocated_label", "Unallocated")
    pool = (cfg.get("shared_costs") or {}).get("pool", "Shared")
    records = lines.to_dict("records")
    depts = [assign_department(r, rules, unallocated)[0] for r in records]
    df = pd.DataFrame({"billing_month": lines["billing_month"].values,
                       "department": depts, "cost": lines[cost_col].astype(float).values})
    direct = df.groupby(["billing_month", "department"], as_index=False)["cost"].sum()
    out = []
    for month, g in direct.groupby("billing_month"):
        shared = g.loc[g.department == pool, "cost"].sum()
        targets = g[~g.department.isin([pool, unallocated])]
        base = targets["cost"].sum()
        for _, row in g.iterrows():
            if row.department == pool:
                continue
            alloc = 0.0
            if row.department != unallocated and base != 0:
                alloc = shared * row.cost / base
            out.append({"billing_month": month, "department": row.department,
                        "direct_cost": row.cost, "shared_allocated": alloc,
                        "total_cost": row.cost + alloc})
        if base == 0 and shared != 0:
            # Nothing to spread shared cost over: keep it visible as its own line.
            out.append({"billing_month": month, "department": pool, "direct_cost": shared,
                        "shared_allocated": 0.0, "total_cost": shared})
    return pd.DataFrame(out).sort_values(["billing_month", "department"]).reset_index(drop=True)
