"""Write output files so a failure never leaves a half-written report (REQ-016).

Every file of a set is first written in full to a temporary file in its own
folder; only then are they moved into place with ``os.replace`` (atomic on
the same file system). If any write fails, the temporary files are removed
and the previous outputs stay as they were. The moves themselves happen one
after the other, so a crash in that short window can still mix one new and
one old file of a pair; rerunning the command repairs it.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path


def _write_temp(temp: Path, text: str) -> None:
    with temp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())


def write_files_atomic(files: dict[Path, str]) -> None:
    """Write every ``path: text`` completely, or leave all of them untouched."""
    temps: list[tuple[Path, Path]] = []
    try:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
            temps.append((temp, path))  # before writing, so a half-written temp is removed too
            _write_temp(temp, text)
    except BaseException:
        for temp, _ in temps:
            temp.unlink(missing_ok=True)
        raise
    for temp, path in temps:
        os.replace(temp, path)
