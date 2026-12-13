"""Settings and paths for VarianceLens.

Paths are constants here so no module builds its own. Environment settings
(GCP_PROJECT_ID, BQ_DATASET, LLM settings) are added with the REQ that needs
them (next: REQ-003).
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = ROOT / "sql"
SAMPLE_DIR = ROOT / "data" / "sample"

# One dataset (BigQuery) or schema (DuckDB); layers are table-name prefixes: raw_, stg_, mart_.
DEFAULT_DATASET = "variancelens"

# The command that (re)creates data/sample/; named in every "file missing" error.
SAMPLE_COMMAND = "uv run python scripts/make_sample.py"
