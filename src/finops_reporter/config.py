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
FOCUS_GCP_CSV = RAW_DIR / "focus_gcp" / "focus_gcp_billing.csv"


@dataclass(frozen=True)
class DataSource:
    """Which billing data the warehouse is loaded from. Shown on every report."""
    id: str
    label: str
    synthetic: bool
    prepare: str            # command that produces the input files

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "synthetic": self.synthetic}


DATA_SOURCES = {
    "focus-gcp": DataSource(
        "focus-gcp",
        "FinOps Foundation FOCUS 1.0 sample data, Google Cloud rows (real billing data, "
        "anonymized by the FinOps Foundation; CC BY 4.0)",
        False,
        "python scripts/download_sample.py"),
    "synthetic-demo": DataSource(
        "synthetic-demo",
        "Synthetic demo data: generated 12-month costs, budgets and injected anomalies "
        "(fixed seed; not real billing data)",
        True,
        "python scripts/download_sample.py --dataset sample-10000 && python scripts/synthesize_history.py"),
}
DEFAULT_DATA_SOURCE = "focus-gcp"


def data_source(source_id: str) -> DataSource:
    try:
        return DATA_SOURCES[source_id]
    except KeyError:
        raise ValueError(f"unknown data source {source_id!r} (expected one of {sorted(DATA_SOURCES)})") from None


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def allocation_rules(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or CONFIG_DIR / "allocation_rules.yaml")


def thresholds(path: Path | None = None) -> dict[str, Any]:
    return load_yaml(path or CONFIG_DIR / "thresholds.yaml")


def parse_dotenv_line(line: str) -> tuple[str, str] | None:
    """``KEY=value  # comment`` -> (KEY, value). Quoted values keep a '#'."""
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, value = line.split("=", 1)
    value = value.strip()
    if value[:1] in ('"', "'") and value[:1] in value[1:]:
        value = value[1:value.index(value[0], 1)]
    elif value.startswith("#"):          # empty value followed by a comment
        value = ""
    else:
        value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
    return key.strip(), value


def _load_dotenv() -> None:
    """Read a local .env (developer convenience). Never overrides real env vars."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        parsed = parse_dotenv_line(line)
        if parsed:
            os.environ.setdefault(*parsed)


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass
class Settings:
    data_source: str = DEFAULT_DATA_SOURCE       # focus-gcp | synthetic-demo
    budget_path: Path | None = None              # None: data/budget.csv for the demo, no budget for focus-gcp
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
            data_source=e("FINOPS_DATA_SOURCE") or DEFAULT_DATA_SOURCE,
            budget_path=Path(e("FINOPS_BUDGET_PATH")) if e("FINOPS_BUDGET_PATH") else None,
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
