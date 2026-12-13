"""AC-REQ-003-4 (integration, manual): rebuild twice in a real BigQuery sandbox project.

Skipped unless VARIANCELENS_INTEGRATION=1. Needs VARIANCELENS_BACKEND=bigquery,
GCP_PROJECT_ID, optionally BQ_DATASET, and Application Default Credentials
(gcloud auth application-default login). Creates or replaces tables in that
dataset; it only reads data/sample/.

    VARIANCELENS_INTEGRATION=1 uv run pytest tests/integration -q
"""

from __future__ import annotations

import os

import pytest

from variancelens.config import Settings
from variancelens.pipeline import rebuild
from variancelens.warehouse import BigQueryWarehouse, connect

pytestmark = pytest.mark.skipif(
    os.environ.get("VARIANCELENS_INTEGRATION") != "1", reason="manual BigQuery test: set VARIANCELENS_INTEGRATION=1"
)


def test_rebuild_twice_in_bigquery_is_identical_ac_req_003_4() -> None:
    """AC-REQ-003-4: two rebuilds give identical table lists, row counts and cost totals."""
    settings = Settings.from_env()
    assert settings.backend == "bigquery", "set VARIANCELENS_BACKEND=bigquery"
    wh = connect(settings)
    assert isinstance(wh, BigQueryWarehouse)
    try:
        first = rebuild(wh)
        second = rebuild(wh)
    finally:
        wh.close()
    assert first.tables == second.tables
    assert first.totals == second.totals
    assert first.tables["stg_billing"] == 663
    assert not first.blocked
