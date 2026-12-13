"""Settings: data sources and the .env reader."""
from __future__ import annotations

import pytest

from finops_reporter.config import DATA_SOURCES, DEFAULT_DATA_SOURCE, ROOT, Settings, data_source, \
    parse_dotenv_line


def test_default_source_is_the_real_focus_sample():
    assert DEFAULT_DATA_SOURCE == "focus-gcp"
    assert Settings().data_source == "focus-gcp"
    assert DATA_SOURCES["focus-gcp"].synthetic is False
    assert DATA_SOURCES["synthetic-demo"].synthetic is True


def test_unknown_source_is_rejected():
    with pytest.raises(ValueError, match="unknown data source"):
        data_source("real")


def test_env_selects_source_and_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("FINOPS_DATA_SOURCE", "synthetic-demo")
    monkeypatch.setenv("FINOPS_BUDGET_PATH", str(tmp_path / "b.csv"))
    s = Settings.from_env()
    assert s.data_source == "synthetic-demo" and s.budget_path == tmp_path / "b.csv"


@pytest.mark.parametrize("line, expected", [
    ("FINOPS_BACKEND=duckdb                 # duckdb | bigquery", ("FINOPS_BACKEND", "duckdb")),
    ("GCP_PROJECT=                          # BigQuery project id", ("GCP_PROJECT", "")),
    ('EMAIL_FROM="Finance #1 <a@example.com>"  # quoted keeps #', ("EMAIL_FROM", "Finance #1 <a@example.com>")),
    ("URL=https://example.com/a#b", ("URL", "https://example.com/a#b")),
    ("# just a comment", None),
    ("", None),
])
def test_dotenv_line_drops_inline_comments(line, expected):
    assert parse_dotenv_line(line) == expected


def test_env_example_values_parse_cleanly():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        parsed = parse_dotenv_line(line)
        if parsed:
            assert "#" not in parsed[1], line
