"""Build ``stg_billing``: every source as one FOCUS 1.2-shaped table (REQ-002).

The SQL is ``sql/variancelens/staging/stg_billing.sql``. It is rendered with
the columns the raw tables actually have, so a FOCUS file from another version
(for example 1.4+, without ProviderName) stages instead of failing.
"""

from __future__ import annotations

from ..warehouse import DuckDBWarehouse, optional_column

STAGING_SQL = "variancelens/staging/stg_billing.sql"
RAW_TABLES = ("raw_focus_billing", "raw_gcp_billing_export")


def render_staging(wh: DuckDBWarehouse) -> str:
    columns = {table: wh.columns(table) for table in RAW_TABLES}
    missing = [table for table, cols in columns.items() if not cols]
    if missing:
        raise LookupError(f"raw tables not loaded: {missing}. Run ingestion first (variancelens.ingest.load_sample).")
    return wh.render(
        STAGING_SQL,
        col=optional_column(columns["raw_focus_billing"]),
        gcp_col=optional_column(columns["raw_gcp_billing_export"]),
    )


def build_staging(wh: DuckDBWarehouse) -> None:
    """Create or replace ``stg_billing`` from the raw tables."""
    wh.execute(render_staging(wh))
