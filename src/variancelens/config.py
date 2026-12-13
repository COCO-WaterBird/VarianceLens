"""Settings and paths for VarianceLens.

Paths are constants here so no module builds its own. Settings come from the
environment; a ``.env`` file in the repository root is read first, and real
environment variables always win. Credentials are never settings: BigQuery
uses Application Default Credentials (``gcloud auth application-default
login`` locally, Workload Identity Federation in CI).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = ROOT / "sql"
SAMPLE_DIR = ROOT / "data" / "sample"
ENV_FILE = ROOT / ".env"
ALLOCATION_RULES_FILE = ROOT / "config" / "allocation_rules.yaml"

# One dataset (BigQuery) or schema (DuckDB); layers are table-name prefixes: raw_, stg_, mart_.
DEFAULT_DATASET = "variancelens"
# DuckDB names the database after the file stem; it must differ from the dataset (schema) name.
DEFAULT_DUCKDB_PATH = ROOT / "data" / "local_warehouse.duckdb"
BACKENDS = ("duckdb", "bigquery")

# Largest difference, in billing currency, at which two totals of one metric still reconcile.
RECONCILIATION_TOLERANCE = "0.01"

# FOCUS cost metrics a variance can be reported in; one at a time, never added together.
COST_METRICS = ("EffectiveCost", "BilledCost")
DEFAULT_COST_METRIC = "EffectiveCost"
VARIANCE_THRESHOLDS_FILE = ROOT / "config" / "variance_thresholds.yaml"

# The command that (re)creates data/sample/; named in every "file missing" error.
SAMPLE_COMMAND = "uv run python scripts/make_sample.py"


@dataclass(frozen=True)
class Settings:
    backend: str = "duckdb"
    gcp_project_id: str | None = None
    bq_dataset: str = DEFAULT_DATASET
    bq_location: str = "US"
    duckdb_path: Path = DEFAULT_DUCKDB_PATH
    cost_metric: str = DEFAULT_COST_METRIC

    def __post_init__(self) -> None:
        if self.backend not in BACKENDS:
            raise ValueError(f"VARIANCELENS_BACKEND={self.backend!r} is not one of {', '.join(BACKENDS)}")
        if self.cost_metric not in COST_METRICS:
            raise ValueError(f"VARIANCELENS_COST_METRIC={self.cost_metric!r} is not one of {', '.join(COST_METRICS)}")
        if self.backend == "bigquery" and not self.gcp_project_id:
            raise ValueError(
                "VARIANCELENS_BACKEND=bigquery needs GCP_PROJECT_ID (the BigQuery sandbox project id). "
                "Set it in .env or the environment, then sign in with: gcloud auth application-default login"
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, env_file: Path | None = ENV_FILE) -> Settings:
        """Settings from ``environ`` (default: the process environment) over the values in ``env_file``."""
        values: dict[str, str] = {}
        if env_file is not None and env_file.is_file():
            from dotenv import dotenv_values

            values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
        values.update(os.environ if environ is None else environ)

        def get(name: str) -> str | None:
            value = (values.get(name) or "").strip()
            return value or None

        duckdb_path = Path(get("VARIANCELENS_DUCKDB_PATH") or DEFAULT_DUCKDB_PATH)
        return cls(
            backend=get("VARIANCELENS_BACKEND") or "duckdb",
            gcp_project_id=get("GCP_PROJECT_ID"),
            bq_dataset=get("BQ_DATASET") or DEFAULT_DATASET,
            bq_location=get("BQ_LOCATION") or "US",
            duckdb_path=duckdb_path if duckdb_path.is_absolute() else ROOT / duckdb_path,
            cost_metric=get("VARIANCELENS_COST_METRIC") or DEFAULT_COST_METRIC,
        )
