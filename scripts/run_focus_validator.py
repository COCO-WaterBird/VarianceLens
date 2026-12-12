"""Run the FinOps Foundation focus-validator on a FOCUS CSV.

Runs inside the isolated validator venv (see requirements-validator.txt) and
from the package's own directory, because the validator opens its currency
code list with a path relative to the working directory.

Usage (with the validator venv's python):
    .venv-validator/bin/python scripts/run_focus_validator.py outputs/focus_export.csv
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    data_file = Path(argv[0]).resolve()
    import focus_validator  # noqa: F401  (must be installed in this interpreter)

    pkg_parent = Path(focus_validator.__file__).resolve().parents[1]   # .../site-packages
    exe = Path(sys.executable).with_name("focus-validator")
    cmd = [str(exe), "--data-file", str(data_file), "--validate-version", "1.0",
           "--override-file", str(ROOT / "config" / "focus_validator_overrides.yaml"),
           "--output-type", "console"]
    print("running:", " ".join(cmd), f"(cwd={pkg_parent})")
    return subprocess.call(cmd, cwd=pkg_parent)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
