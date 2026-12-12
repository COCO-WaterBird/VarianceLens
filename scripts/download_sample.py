"""Download the FinOps Foundation FOCUS 1.0 sample billing data into data/raw/.

Source: https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data
License: CC BY 4.0 (see THIRD_PARTY.md).

Usage:
    python scripts/download_sample.py            # 10,000-row sample (default)
    python scripts/download_sample.py --size 1000
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

BASE = "https://raw.githubusercontent.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data/main/FOCUS-1.0/"
FILES = {
    "1000": "focus_sample.csv",
    "10000": "focus_sample_10000.csv",
}
RAW_DIR = Path(__file__).resolve().parents[1] / "data" / "raw"


def download(size: str, force: bool = False) -> Path:
    name = FILES[size]
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    dest = RAW_DIR / name
    if dest.exists() and not force:
        print(f"already present: {dest}")
        return dest
    url = BASE + name
    print(f"downloading {url}")
    with requests.get(url, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        tmp = dest.with_suffix(".part")
        with tmp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
        tmp.replace(dest)
    print(f"saved {dest} ({dest.stat().st_size:,} bytes)")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--size", choices=sorted(FILES), default="10000")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    download(args.size, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
