"""Build the staging and marts layers in dependency order."""
from __future__ import annotations

import logging
from typing import Any

from . import allocate
from .config import allocation_rules
from .warehouse import Warehouse

log = logging.getLogger(__name__)

STAGING = [
    "staging/stg_focus_billing.sql",
    "staging/stg_gcp_billing.sql",
    "staging/stg_billing.sql",
]
MARTS = [
    "marts/mart_cost_allocated.sql",
    "marts/mart_department_monthly.sql",
    "marts/mart_budget_variance.sql",
    "marts/mart_variance_drivers.sql",
    "marts/mart_daily_anomalies.sql",
    "marts/mart_unallocated.sql",
    "marts/mart_service_monthly.sql",
    "marts/mart_llm_usage_monthly.sql",
]


def model_context(wh: Warehouse, cfg: dict[str, Any]) -> dict[str, Any]:
    d = wh.dialect
    return {
        "tag_select": allocate.tag_select_sql(cfg, d),
        "rules_version": str(cfg.get("version", "unversioned")),
        "department_case": allocate.compile_case(cfg, d, "department"),
        "rule_case": allocate.compile_case(cfg, d, "rule"),
        "pool": (cfg.get("shared_costs") or {}).get("pool", "Shared"),
        "unallocated": cfg.get("unallocated_label", "Unallocated"),
    }


def build_models(wh: Warehouse, cfg: dict[str, Any] | None = None) -> list[str]:
    cfg = cfg or allocation_rules()
    ctx = model_context(wh, cfg)
    wh.ensure_datasets()
    built = []
    for path in STAGING + MARTS:
        log.info("building %s", path)
        wh.run_file(path, **ctx)
        built.append(path)
    return built
