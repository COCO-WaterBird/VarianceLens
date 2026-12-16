"""JSON output contracts (REQ-020): every document VarianceLens writes or prints names its schema and version.

The schemas are JSON Schema (Draft 2020-12) files in ``schemas/variancelens/``,
one per document, plus ``common.schema.json`` with shared definitions. The
version of each document is the ``const`` of ``schema_version`` in its schema
file, read here, so the code cannot stamp a version the schema does not
describe. Versioning: MAJOR.MINOR; a new optional field is a minor bump, a
removed, renamed or retyped field is a major bump.

Stamping happens where a document leaves the program (file or stdout). The
facts sent to the model are never stamped: the model sees exactly the facts.
Validation needs ``jsonschema`` (dev group); the stamping code does not.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from .config import SCHEMAS_DIR

DOCUMENTS = (
    "variance_facts",
    "report",
    "run",
    "showback",
    "ai_spend",
    "forecast",
    "rebuild_summary",
    "evals_summary",
    "llm_usage_record",
    "notify_summary",
    "notification",
    "step_record",
    "workflow_status",
)
SHARED = "common"


def schema_path(name: str) -> Path:
    if name not in (*DOCUMENTS, SHARED):
        raise ValueError(f"unknown schema {name!r}; known: {', '.join(DOCUMENTS)}")
    return SCHEMAS_DIR / f"{name}.schema.json"


@cache
def load_schema(name: str) -> dict[str, Any]:
    return json.loads(schema_path(name).read_text(encoding="utf-8"))


def schema_version(name: str) -> str:
    """The version of document ``name``, as its schema file declares it."""
    if name == SHARED:
        raise ValueError("the shared definitions have no version of their own")
    return load_schema(name)["properties"]["schema_version"]["const"]


def validator(name: str) -> Any:
    """A Draft 2020-12 validator for document ``name``, with every schema file registered (needs ``jsonschema``)."""
    try:
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource
    except ImportError as exc:  # base install: validation is for tests and consumers
        raise ImportError("validating needs jsonschema: uv sync (dev group) or pip install -e '.[dev]'") from exc
    registry = Registry().with_resources(
        (load_schema(n)["$id"], Resource.from_contents(load_schema(n))) for n in (*DOCUMENTS, SHARED)
    )
    return Draft202012Validator(
        load_schema(name), registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def stamp(name: str, document: dict[str, Any]) -> dict[str, Any]:
    """``document`` with ``schema`` and ``schema_version`` first (a new dict; the input is not changed)."""
    rest = {k: v for k, v in document.items() if k not in ("schema", "schema_version")}
    return {"schema": name, "schema_version": schema_version(name), **rest}
