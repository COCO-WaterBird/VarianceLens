"""Scaffolding check for the variancelens package layout (NFR-001).

Keeps `pytest tests/unit` meaningful before the first REQ lands: with no tests
collected pytest exits with code 5 and CI would fail.
"""

from __future__ import annotations

import importlib

import pytest

SUBPACKAGES = ["ingest", "transform", "variance", "explain", "report"]


@pytest.mark.parametrize("name", ["variancelens", "variancelens.config"] + [f"variancelens.{s}" for s in SUBPACKAGES])
def test_package_modules_import(name: str) -> None:
    """NFR-001: every module of the target layout imports without credentials or network."""
    assert importlib.import_module(name).__name__ == name
