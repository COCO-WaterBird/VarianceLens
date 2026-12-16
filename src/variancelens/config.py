"""Settings and paths for VarianceLens.

Paths are constants here so no module builds its own. Settings come from the
environment; a ``.env`` file in the repository root is read first, and real
environment variables always win. Credentials are never settings: BigQuery
uses Application Default Credentials (``gcloud auth application-default
login`` locally, Workload Identity Federation in CI).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = ROOT / "sql"
SAMPLE_DIR = ROOT / "data" / "sample"
ENV_FILE = ROOT / ".env"
ALLOCATION_RULES_FILE = ROOT / "config" / "allocation_rules.yaml"
# Cloudability-format CSV import (REQ-019): column mapping of a MOCKED export shape.
CLOUDABILITY_IMPORT_FILE = ROOT / "config" / "cloudability_import.yaml"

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

# LLM commentary (REQ-012): prompt, evaluation cases, generated reports and run logs (outputs/ and runs/
# are git-ignored and uploaded as GitHub Actions artifacts).
PROMPTS_DIR = ROOT / "prompts"
COMMENTARY_PROMPT_FILE = PROMPTS_DIR / "variancelens_commentary.md"
EVALS_DIR = ROOT / "evals" / "cases"
OUTPUTS_DIR = ROOT / "outputs" / "variancelens"
RUNS_DIR = ROOT / "runs" / "variancelens"
# JSON output contracts (REQ-020): one JSON Schema per document VarianceLens writes or prints.
SCHEMAS_DIR = ROOT / "schemas" / "variancelens"
# Notifications (REQ-013): budget owner per department; delivered messages are logged to skip repeats.
OWNERS_FILE = ROOT / "config" / "owners.yaml"
SENT_LOG_NAME = "notifications.jsonl"
# Workflow step log (REQ-015): one line per command run; path overridable with VARIANCELENS_STEP_LOG.
STEP_LOG_NAME = "steps.jsonl"
# Retry policy for delivery steps (REQ-016).
DELIVERY_FILE = ROOT / "config" / "delivery.yaml"
# Deterministic local writers: no network, no key, no cost (CI, demos, failure drills).
OFFLINE_MODELS = ("offline", "offline-flaky", "offline-faulty")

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
    # LiteLLM model name (e.g. gemini/gemini-2.5-flash) or one of OFFLINE_MODELS. The provider's API key is
    # read by LiteLLM from its own variable (GEMINI_API_KEY, ...), never stored here.
    llm_model: str = "offline"
    llm_max_tokens_per_run: int = 20000
    llm_max_cost_usd_per_run: Decimal = Decimal("0.50")
    llm_max_output_tokens: int = 1500
    # Notifications (REQ-013). Nothing set = dry run. Same variable names as finops_reporter, so one .env
    # serves both. Webhook URLs and the SMTP password are secrets: kept out of repr, logs and files.
    slack_webhook_url: str | None = field(default=None, repr=False)
    alert_slack_webhook_url: str | None = field(default=None, repr=False)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = field(default=None, repr=False)
    email_from: str | None = None
    email_to: str | None = None

    @property
    def secrets(self) -> tuple[str, ...]:
        """Values that must never appear in a message, log line or file."""
        return tuple(s for s in (self.slack_webhook_url, self.alert_slack_webhook_url, self.smtp_password) if s)

    def __post_init__(self) -> None:
        if self.backend not in BACKENDS:
            raise ValueError(f"VARIANCELENS_BACKEND={self.backend!r} is not one of {', '.join(BACKENDS)}")
        if self.cost_metric not in COST_METRICS:
            raise ValueError(f"VARIANCELENS_COST_METRIC={self.cost_metric!r} is not one of {', '.join(COST_METRICS)}")
        if self.llm_max_tokens_per_run <= 0 or self.llm_max_output_tokens <= 0 or self.llm_max_cost_usd_per_run < 0:
            raise ValueError(
                "LLM_MAX_TOKENS_PER_RUN and LLM_MAX_OUTPUT_TOKENS must be > 0, LLM_MAX_COST_USD_PER_RUN >= 0"
            )
        if self.backend == "bigquery" and not self.gcp_project_id:
            raise ValueError(
                "VARIANCELENS_BACKEND=bigquery needs GCP_PROJECT_ID (the BigQuery sandbox project id). "
                "Set it in .env or the environment, then sign in with: gcloud auth application-default login"
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, env_file: Path | None = ENV_FILE) -> Settings:
        """Settings from ``environ`` (default: the process environment) over the values in ``env_file``."""
        get = _env_reader(environ, env_file)
        duckdb_path = Path(get("VARIANCELENS_DUCKDB_PATH") or DEFAULT_DUCKDB_PATH)
        return cls(
            backend=get("VARIANCELENS_BACKEND") or "duckdb",
            gcp_project_id=get("GCP_PROJECT_ID"),
            bq_dataset=get("BQ_DATASET") or DEFAULT_DATASET,
            bq_location=get("BQ_LOCATION") or "US",
            duckdb_path=duckdb_path if duckdb_path.is_absolute() else ROOT / duckdb_path,
            cost_metric=get("VARIANCELENS_COST_METRIC") or DEFAULT_COST_METRIC,
            llm_model=get("LLM_MODEL") or "offline",
            llm_max_tokens_per_run=_int(get("LLM_MAX_TOKENS_PER_RUN"), 20000, "LLM_MAX_TOKENS_PER_RUN"),
            llm_max_cost_usd_per_run=_decimal(get("LLM_MAX_COST_USD_PER_RUN"), "0.50", "LLM_MAX_COST_USD_PER_RUN"),
            llm_max_output_tokens=_int(get("LLM_MAX_OUTPUT_TOKENS"), 1500, "LLM_MAX_OUTPUT_TOKENS"),
            slack_webhook_url=get("SLACK_WEBHOOK_URL"),
            alert_slack_webhook_url=get("ALERT_SLACK_WEBHOOK_URL"),
            smtp_host=get("SMTP_HOST"),
            smtp_port=_int(get("SMTP_PORT"), 587, "SMTP_PORT"),
            smtp_user=get("SMTP_USER"),
            smtp_password=get("SMTP_PASSWORD"),
            email_from=get("EMAIL_FROM"),
            email_to=get("EMAIL_TO"),
        )


def _env_reader(environ: Mapping[str, str] | None, env_file: Path | None) -> Callable[[str], str | None]:
    """A lookup of ``environ`` (default: the process environment) over ``env_file``; blank means not set."""
    values: dict[str, str] = {}
    if env_file is not None and env_file.is_file():
        from dotenv import dotenv_values

        values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    values.update(os.environ if environ is None else environ)

    def get(name: str) -> str | None:
        value = (values.get(name) or "").strip()
        return value or None

    return get


def step_log_path(environ: Mapping[str, str] | None = None, env_file: Path | None = ENV_FILE) -> Path:
    """The workflow step log (REQ-015): ``VARIANCELENS_STEP_LOG``, default ``runs/variancelens/steps.jsonl``.

    Read on its own, not through ``Settings``, so a run that fails on a bad setting is still recorded.
    """
    path = Path(_env_reader(environ, env_file)("VARIANCELENS_STEP_LOG") or RUNS_DIR / STEP_LOG_NAME)
    return path if path.is_absolute() else ROOT / path


def _int(value: str | None, default: int, name: str) -> int:
    try:
        return default if value is None else int(value)
    except ValueError:
        raise ValueError(f"{name}={value!r} is not a whole number") from None


def _decimal(value: str | None, default: str, name: str) -> Decimal:
    try:
        return Decimal(default if value is None else value)
    except InvalidOperation:
        raise ValueError(f"{name}={value!r} is not a number") from None
