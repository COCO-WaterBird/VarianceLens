"""Build ``stg_billing``: every source as one FOCUS 1.2-shaped table (REQ-002).

The SQL is ``sql/variancelens/staging/stg_billing.sql``. It is rendered with
the columns the raw tables actually have, so a FOCUS file from another version
(for example 1.4+, without ProviderName) stages instead of failing. The
optional Cloudability-format source (REQ-019, mocked format) has fixed columns;
its provider and service-category maps come from
``config/cloudability_import.yaml``. The model registry (``models.py``) builds
it first; ``build_staging`` builds it alone.
"""

from __future__ import annotations

from typing import Any

from ..ingest import cloudability
from ..warehouse import Warehouse, optional_column

STAGING_SQL = "variancelens/staging/stg_billing.sql"
RAW_TABLES = ("raw_focus_billing", "raw_gcp_billing_export", cloudability.TABLE)


def staging_context(wh: Warehouse) -> dict[str, Any]:
    """Template helpers ``col`` and ``gcp_col`` for the columns the raw tables have, and the Cloudability maps."""
    columns = {table: wh.columns(table) for table in RAW_TABLES}
    missing = [table for table, cols in columns.items() if not cols]
    if missing:
        raise LookupError(f"raw tables not loaded: {missing}. Run ingestion first (variancelens.ingest.load_sample).")
    return {
        "col": optional_column(columns["raw_focus_billing"]),
        "gcp_col": optional_column(columns["raw_gcp_billing_export"]),
        **cloudability.staging_context(cloudability.load_config(), wh.dialect.literal),
    }


def render_staging(wh: Warehouse) -> str:
    return wh.render(STAGING_SQL, **staging_context(wh))


def build_staging(wh: Warehouse) -> None:
    """Create or replace ``stg_billing`` from the raw tables."""
    wh.execute(render_staging(wh))
