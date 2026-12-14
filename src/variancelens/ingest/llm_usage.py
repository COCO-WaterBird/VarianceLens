"""Load VarianceLens's own LLM usage log into the raw layer (REQ-011).

The log ``runs/variancelens/llm_usage.jsonl`` gets one JSON object per model
call from ``explain.llm.UsageTracker`` (REQ-012). It lives outside
``data/sample/`` and grows with every report, so ``make rebuild`` does not
load it; ``python -m variancelens ai-spend`` does, replacing ``raw_llm_usage``
as a whole with a load job (no streaming insert, no DML), like the sample.

Only the fields needed for spend analysis are loaded: no prompt text, no model
output, no input hash. Every line is checked first; a malformed line loads
nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa

from ..warehouse import Warehouse
from .load import DECIMAL_TYPE, TIMESTAMP_TYPE, _decimal, _timestamp

TABLE = "raw_llm_usage"
STATUSES = ("ok", "error", "refused_budget")
TEXT_FIELDS = ("run_id", "call_id", "report_month", "model", "prompt_name", "prompt_version", "status")
INT_FIELDS = ("attempt", "prompt_tokens", "completion_tokens", "total_tokens")


def read_usage_log(path: Path) -> pa.Table:
    """The log as a typed table; ``ValueError`` names the first bad line."""
    columns: dict[str, list] = {name: [] for name in (*TEXT_FIELDS, *INT_FIELDS, "called_at", "cost_usd")}
    with path.open(encoding="utf-8") as fh:
        for number, text in enumerate(fh, start=1):
            if not text.strip():
                continue
            where = f"{path.name} line {number}"
            try:
                record = json.loads(text)
            except json.JSONDecodeError:
                raise ValueError(f"{where}: not a JSON object") from None
            missing = [f for f in columns if f not in record]
            if missing:
                raise ValueError(f"{where}: missing {', '.join(missing)}")
            if record["status"] not in STATUSES:
                raise ValueError(f"{where}: status {record['status']!r} is not one of {', '.join(STATUSES)}")
            for name in TEXT_FIELDS:
                columns[name].append(str(record[name]))
            for name in INT_FIELDS:
                value = record[name]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{where}: {name} {value!r} is not a whole number >= 0")
                columns[name].append(value)
            columns["called_at"].append(_timestamp(str(record["called_at"]), f"{where}, called_at"))
            columns["cost_usd"].append(_decimal(str(record["cost_usd"]), f"{where}, cost_usd"))
    types = {
        **{name: pa.string() for name in TEXT_FIELDS},
        **{name: pa.int64() for name in INT_FIELDS},
        "called_at": TIMESTAMP_TYPE,
        "cost_usd": DECIMAL_TYPE,
    }
    return pa.table({name: pa.array(values, types[name]) for name, values in columns.items()})


def load_llm_usage(wh: Warehouse, path: Path) -> int | None:
    """Replace ``raw_llm_usage`` with the log; ``None`` (and no table change) when there is no log file."""
    if not path.is_file():
        return None
    return wh.replace_table(TABLE, read_usage_log(path))
