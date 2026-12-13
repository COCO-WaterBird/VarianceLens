"""Allocation rules (REQ-007): ``config/allocation_rules.yaml`` -> SQL.

The ordered rules are compiled into two ``CASE`` expressions (department and
rule name) that ``sql/variancelens/marts/mart_cost_allocated.sql`` evaluates
for every staged line: the first rule whose conditions all match wins, and a
line no rule matches goes to the unallocated label. All amounts stay in SQL;
this module only validates the rules and writes the expressions.

``mart_department_monthly.sql`` then spreads the shared pool over departments
in proportion to their direct cost, per month, currency and cost metric.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..config import ALLOCATION_RULES_FILE
from ..warehouse import Dialect, Warehouse

# YAML field name -> stg_billing column
FIELDS = {
    "provider": "provider_name",
    "sub_account_id": "sub_account_id",
    "sub_account_name": "sub_account_name",
    "service_name": "service_name",
    "service_category": "service_category",
    "charge_category": "charge_category",
    "region_id": "region_id",
}
OPERATORS = ("equals", "in", "regex", "is_null")
NO_RULE = "(no rule matched)"


class RuleError(ValueError):
    """The allocation rules file is invalid; the message names the rule and the problem."""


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


@dataclass(frozen=True)
class RuleSet:
    version: str
    departments: tuple[str, ...]
    pool: str
    unallocated: str
    tag_keys: dict[str, tuple[str, ...]]
    rules: tuple[Rule, ...]


def tag_column(key: str) -> str:
    return "tag_" + re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")


def _condition(rule: str, field: str, spec: Any, tag_keys: dict[str, tuple[str, ...]]) -> Condition:
    if field.startswith("tag."):
        key = field[4:]
        if key not in tag_keys:
            raise RuleError(f"rule {rule!r}: tag field {field!r} is not declared under tag_keys")
        column = tag_column(key)
    elif field in FIELDS:
        column = FIELDS[field]
    else:
        raise RuleError(f"rule {rule!r}: unknown field {field!r}; allowed: {sorted(FIELDS)} or tag.<key>")
    if not isinstance(spec, dict) or len(spec) != 1:
        raise RuleError(f"rule {rule!r}: condition on {field!r} needs exactly one operator")
    ((op, value),) = spec.items()
    if op not in OPERATORS:
        raise RuleError(f"rule {rule!r}: unknown operator {op!r}; allowed: {list(OPERATORS)}")
    if op == "regex":
        try:
            re.compile(value)
        except (re.error, TypeError) as exc:
            raise RuleError(f"rule {rule!r}: bad regex {value!r}: {exc}") from exc
    if op == "in" and (not isinstance(value, list) or not value):
        raise RuleError(f"rule {rule!r}: 'in' needs a non-empty list")
    if op == "is_null" and not isinstance(value, bool):
        raise RuleError(f"rule {rule!r}: 'is_null' needs true or false")
    return Condition(column, op, value)


def parse_rules(cfg: dict[str, Any]) -> RuleSet:
    """Validate the parsed YAML and return the ordered rules."""
    if cfg.get("version") is None:
        raise RuleError("the rules file has no top-level version")
    departments = tuple(cfg.get("departments") or ())
    pool = (cfg.get("shared_costs") or {}).get("pool", "Shared")
    unallocated = cfg.get("unallocated_label", "Unallocated")
    if not departments:
        raise RuleError("no departments declared")
    if len(set(departments)) != len(departments):
        raise RuleError("a department is declared twice")
    if pool in departments or unallocated in departments or pool == unallocated:
        raise RuleError("the shared pool and the unallocated label must differ from each other and every department")
    tag_keys = {str(k): tuple(v) for k, v in (cfg.get("tag_keys") or {}).items()}

    rules: list[Rule] = []
    for i, raw in enumerate(cfg.get("rules") or []):
        name = raw.get("name") or f"rule_{i + 1}"
        if any(r.name == name for r in rules):
            raise RuleError(f"rule {name!r}: name used twice")
        department = raw.get("department")
        if department not in departments and department != pool:
            raise RuleError(f"rule {name!r}: department {department!r} is not declared under departments")
        when = raw.get("when") or {}
        if not when:
            raise RuleError(f"rule {name!r}: no conditions")
        rules.append(Rule(name, department, tuple(_condition(name, f, spec, tag_keys) for f, spec in when.items())))
    if not rules:
        raise RuleError("no rules declared")
    return RuleSet(str(cfg["version"]), departments, pool, unallocated, tag_keys, tuple(rules))


def load_rules(path: Path = ALLOCATION_RULES_FILE) -> RuleSet:
    with path.open(encoding="utf-8") as fh:
        return parse_rules(yaml.safe_load(fh) or {})


def _condition_sql(c: Condition, d: Dialect) -> str:
    if c.op == "equals":
        return f"{c.column} = {d.literal(c.value)}"
    if c.op == "in":
        return f"{c.column} IN ({', '.join(d.literal(v) for v in c.value)})"
    if c.op == "regex":
        return f"COALESCE({d.regex_match(c.column, c.value)}, FALSE)"  # a missing value never matches
    return f"{c.column} IS NULL" if c.value else f"{c.column} IS NOT NULL"


def compile_case(rules: RuleSet, dialect: Dialect, output: str = "department") -> str:
    """``CASE`` returning the department (``output='department'``) or the rule name (``'rule'``)."""
    lines = ["CASE"]
    for r in rules.rules:
        condition = " AND ".join(f"({_condition_sql(c, dialect)})" for c in r.conditions)
        lines.append(f"    WHEN {condition} THEN {dialect.literal(r.department if output == 'department' else r.name)}")
    lines.append(f"    ELSE {dialect.literal(rules.unallocated if output == 'department' else NO_RULE)}")
    lines.append("  END")
    return "\n".join(lines)


def tag_selects(rules: RuleSet, dialect: Dialect, tags_expr: str = "tags") -> list[str]:
    """``<expr> AS tag_<key>`` for every declared tag key; the first non-blank raw variant wins."""
    items = []
    for key, variants in rules.tag_keys.items():
        parts = [f"NULLIF(TRIM({dialect.json_str(tags_expr, v)}), '')" for v in variants]
        expr = parts[0] if len(parts) == 1 else f"COALESCE({', '.join(parts)})"
        items.append(f"{expr} AS {tag_column(key)}")
    return items


def template_vars(rules: RuleSet, dialect: Dialect) -> dict[str, Any]:
    """Template variables for the allocation marts."""
    return {
        "tag_selects": tag_selects(rules, dialect),
        "department_case": compile_case(rules, dialect, "department"),
        "rule_case": compile_case(rules, dialect, "rule"),
        "rules_version": rules.version,
        "pool": rules.pool,
        "unallocated": rules.unallocated,
    }


def allocation_context(wh: Warehouse, rules: RuleSet | None = None) -> dict[str, Any]:
    """Model context: the committed rules file unless ``rules`` is given."""
    return template_vars(rules or load_rules(), wh.dialect)
