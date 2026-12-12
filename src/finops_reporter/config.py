"""Paths and settings shared by every module.

Settings come from environment variables (see .env.example). Nothing secret is
ever read from a file in the repository.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
SYNTH_DIR = DATA_DIR / "synthetic"
SQL_DIR = ROOT / "sql"
PROMPTS_DIR = ROOT / "prompts"
OUTPUT_DIR = ROOT / "outputs"
RUNS_DIR = ROOT / "runs"


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def allocation_rules(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or CONFIG_DIR / "allocation_rules.yaml")


def thresholds(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or CONFIG_DIR / "thresholds.yaml")


def _load_dotenv() -> None:
    """Read a local .env (developer convenience). Never overrides real env vars."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass
class Settings:
    backend: str = "duckdb"                      # duckdb | bigquery
    gcp_project: str | None = None
    bq_location: str = "US"
    raw_dataset: str = "finops_raw"
    mart_dataset: str = "finops_mart"
    duckdb_path: Path = field(default_factory=lambda: DATA_DIR / "warehouse.duckdb")
    llm_model: str = "offline"                   # e.g. gemini/gemini-2.5-flash; "offline" = no API call
    llm_max_tokens_per_run: int = 20000
    llm_max_cost_usd_per_run: float = 0.50
    llm_max_output_tokens: int = 1500
    slack_webhook_url: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    email_from: str | None = None
    email_to: str | None = None
    alert_slack_webhook_url: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        _load_dotenv()
        e = os.environ.get
        return cls(
            backend=e("FINOPS_BACKEND", "duckdb"),
            gcp_project=e("GCP_PROJECT") or None,
            bq_location=e("BQ_LOCATION", "US"),
            raw_dataset=e("FINOPS_RAW_DATASET", "finops_raw"),
            mart_dataset=e("FINOPS_MART_DATASET", "finops_mart"),
            duckdb_path=Path(e("FINOPS_DUCKDB_PATH", str(DATA_DIR / "warehouse.duckdb"))),
            llm_model=e("LLM_MODEL", "offline"),
            llm_max_tokens_per_run=_int_env("LLM_MAX_TOKENS_PER_RUN", 20000),
            llm_max_cost_usd_per_run=_float_env("LLM_MAX_COST_USD_PER_RUN", 0.50),
            llm_max_output_tokens=_int_env("LLM_MAX_OUTPUT_TOKENS", 1500),
            slack_webhook_url=e("SLACK_WEBHOOK_URL") or None,
            smtp_host=e("SMTP_HOST") or None,
            smtp_port=_int_env("SMTP_PORT", 587),
            smtp_user=e("SMTP_USER") or None,
            smtp_password=e("SMTP_PASSWORD") or None,
            email_from=e("EMAIL_FROM") or None,
            email_to=e("EMAIL_TO") or None,
            alert_slack_webhook_url=e("ALERT_SLACK_WEBHOOK_URL") or e("SLACK_WEBHOOK_URL") or None,
        )
