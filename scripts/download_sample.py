"""Download FinOps Foundation FOCUS 1.0 sample billing data into data/raw/.

Two datasets:

gcp (default)
    The full official FOCUS 1.0 sample table (focus_data_table.csv.gz, about
    496 MB), checked against its published Git LFS SHA-256, then streamed
    through a CSV reader keeping only rows with ProviderName = 'Google Cloud'.
    Every original column and every value (dates, amounts, tags) is written
    unchanged to data/raw/focus_gcp/focus_gcp_billing.csv. This file is the
    default input of the pipeline (FINOPS_DATA_SOURCE=focus-gcp).

sample-10000 | sample-1000
    The small official samples (no Google Cloud rows). Only used as templates
    by scripts/synthesize_history.py for the synthetic demo.

Re-running is safe: a finished archive is re-hashed instead of downloaded
again, an interrupted download resumes, and the extract is rebuilt only when
missing or when --force is given. Nothing under data/raw/ is committed.

Source: https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data
License: CC BY 4.0 (see THIRD_PARTY.md).

Usage:
    python scripts/download_sample.py                         # full table -> GCP extract
    python scripts/download_sample.py --dataset sample-10000  # demo templates
    python scripts/download_sample.py --force                 # re-extract (re-hashes the archive)
    python scripts/download_sample.py --delete-archive        # CI: keep only the extract
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"

BASE = "https://raw.githubusercontent.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data/main/FOCUS-1.0/"
SMALL_FILES = {
    "sample-1000": "focus_sample.csv",
    "sample-10000": "focus_sample_10000.csv",
}

FULL_URL = ("https://media.githubusercontent.com/media/FinOps-Open-Cost-and-Usage-Spec/"
            "FOCUS-Sample-Data/main/FOCUS-1.0/focus_data_table.csv.gz")
FULL_SHA256 = "c198cda74cbde4b11b9be289815bda7e9ac62042f1d023ad9bc8fbf7bff1018c"
ARCHIVE_DIR = RAW_DIR / "focus_full"            # the downloaded archive, in its own folder
ARCHIVE = ARCHIVE_DIR / "focus_data_table.csv.gz"
GCP_DIR = RAW_DIR / "focus_gcp"
GCP_CSV = GCP_DIR / "focus_gcp_billing.csv"
GCP_MANIFEST = GCP_DIR / "extract_manifest.json"
PROVIDER = "Google Cloud"

# What the published file must yield (checked after every extract).
EXPECTED = {
    "rows": 115,
    "billing_currency": ["USD"],
    "billing_months": ["2024-03"],
    "charge_period_start_min": "2024-03-20T15:00",
    "charge_period_start_max": "2024-03-21T14:00",
    "billed_cost_sum": "3.108526",
    "effective_cost_sum": "0",
}

CHUNK = 1 << 20


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# Small samples (unchanged behavior)
# --------------------------------------------------------------------------- #
def download_small(dataset: str, force: bool = False) -> Path:
    name = SMALL_FILES[dataset]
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
            for chunk in resp.iter_content(chunk_size=CHUNK):
                fh.write(chunk)
        tmp.replace(dest)
    print(f"saved {dest} ({dest.stat().st_size:,} bytes)")
    return dest


# --------------------------------------------------------------------------- #
# Full table: download (resumable) + SHA-256
# --------------------------------------------------------------------------- #
def download_archive(url: str = FULL_URL, dest: Path = ARCHIVE, sha256: str = FULL_SHA256) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        print(f"archive present, checking SHA-256: {dest}")
        if _sha256(dest) == sha256:
            print("SHA-256 OK")
            return dest
        print("SHA-256 mismatch: downloading again")
        dest.unlink()

    part = dest.with_name(dest.name + ".part")
    offset = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    print(f"downloading {url}" + (f" (resuming at {offset:,} bytes)" if offset else ""))
    with requests.get(url, stream=True, timeout=(30, 300), headers=headers) as resp:
        if resp.status_code == 416:            # .part already complete
            pass
        else:
            resp.raise_for_status()
            if offset and resp.status_code != 206:
                print("server ignored the range request: starting over")
                offset = 0
            total = int(resp.headers.get("Content-Length", 0)) + offset
            done, next_report = offset, offset + 50 * CHUNK
            with part.open("ab" if offset else "wb") as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK):
                    fh.write(chunk)
                    done += len(chunk)
                    if done >= next_report:
                        print(f"  {done / CHUNK:,.0f} / {total / CHUNK:,.0f} MiB", flush=True)
                        next_report += 50 * CHUNK
    actual = _sha256(part)
    if actual != sha256:
        part.unlink()
        raise SystemExit(f"SHA-256 mismatch for {url}\n  expected {sha256}\n  got      {actual}\n"
                         "The partial file was deleted; rerun to download again.")
    part.replace(dest)
    print(f"saved {dest} ({dest.stat().st_size:,} bytes), SHA-256 OK")
    return dest


# --------------------------------------------------------------------------- #
# Streaming extract of one provider
# --------------------------------------------------------------------------- #
def _dec(value: str) -> Decimal:
    v = (value or "").strip()
    if v in ("", "NULL"):
        return Decimal(0)
    try:
        return Decimal(v)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {value!r}") from exc


def _minute(ts: str) -> str:
    """'2024-03-20T15:00:00Z' / '2024-03-20 15:00:00' -> '2024-03-20T15:00'."""
    return ts.strip().replace(" ", "T")[:16]


def extract_provider(archive: Path, out_csv: Path, provider: str = PROVIDER) -> dict:
    """Stream the gzip CSV and copy rows of one provider, values untouched."""
    csv.field_size_limit(2**31 - 1)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_csv.with_name(out_csv.name + ".part")
    rows_in = rows_out = 0
    billed = effective = Decimal(0)
    currencies, months, starts = set(), set(), []
    with gzip.open(archive, "rb") as raw, tmp.open("w", encoding="utf-8", newline="") as out:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        header = next(reader)
        col = {name: i for i, name in enumerate(header)}
        for needed in ("ProviderName", "BilledCost", "EffectiveCost", "BillingCurrency",
                       "BillingPeriodStart", "ChargePeriodStart"):
            if needed not in col:
                raise SystemExit(f"column {needed} not found in {archive}")
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(header)
        for row in reader:
            rows_in += 1
            if row[col["ProviderName"]] != provider:
                continue
            writer.writerow(row)
            rows_out += 1
            billed += _dec(row[col["BilledCost"]])
            effective += _dec(row[col["EffectiveCost"]])
            currencies.add(row[col["BillingCurrency"]])
            months.add(row[col["BillingPeriodStart"]].strip()[:7])
            starts.append(_minute(row[col["ChargePeriodStart"]]))
    tmp.replace(out_csv)
    return {
        "provider": provider,
        "rows_scanned": rows_in,
        "rows": rows_out,
        "columns": len(header),
        "billing_currency": sorted(currencies),
        "billing_months": sorted(months),
        "charge_period_start_min": min(starts) if starts else None,
        "charge_period_start_max": max(starts) if starts else None,
        "billed_cost_sum": str(billed.normalize()) if billed else "0",
        "effective_cost_sum": str(effective.normalize()) if effective else "0",
    }


def check_expected(stats: dict, expected: dict = EXPECTED) -> list[str]:
    problems = []
    for key, want in expected.items():
        got = stats.get(key)
        if key.endswith("_sum"):
            same = Decimal(str(got)) == Decimal(want)
        else:
            same = got == want
        if not same:
            problems.append(f"{key}: expected {want!r}, got {got!r}")
    return problems


def fetch_gcp(force: bool = False, delete_archive: bool = False) -> Path:
    if GCP_CSV.exists() and GCP_MANIFEST.exists() and not force:
        manifest = json.loads(GCP_MANIFEST.read_text(encoding="utf-8"))
        if manifest.get("extract_sha256") == _sha256(GCP_CSV):
            print(f"already present: {GCP_CSV} ({manifest['stats']['rows']} rows); use --force to rebuild")
            return GCP_CSV
        print("extract does not match its manifest: rebuilding")
    archive = download_archive()
    print(f"extracting ProviderName = '{PROVIDER}' rows (streaming)")
    stats = extract_provider(archive, GCP_CSV)
    manifest = {
        "source_url": FULL_URL,
        "source_sha256": FULL_SHA256,
        "source_license": "CC BY 4.0, FinOps Foundation FOCUS-Sample-Data",
        "filter": f"ProviderName = '{PROVIDER}'",
        "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extract_file": GCP_CSV.name,
        "extract_sha256": _sha256(GCP_CSV),
        "stats": stats,
    }
    GCP_MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats, indent=2))
    problems = check_expected(stats)
    if problems:
        raise SystemExit("extract does not match the published sample:\n  " + "\n  ".join(problems))
    print(f"saved {GCP_CSV}: {stats['rows']} rows, matches the published sample")
    if delete_archive:
        archive.unlink()
        print(f"deleted {archive} (--delete-archive)")
    return GCP_CSV


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", choices=["gcp", *sorted(SMALL_FILES)], default="gcp")
    ap.add_argument("--size", choices=["1000", "10000"],
                    help="deprecated alias for --dataset sample-<size>")
    ap.add_argument("--force", action="store_true", help="download or extract again")
    ap.add_argument("--delete-archive", action="store_true",
                    help="gcp: delete the 496 MB archive after a verified extract (CI)")
    args = ap.parse_args(argv)
    dataset = f"sample-{args.size}" if args.size else args.dataset
    if dataset == "gcp":
        fetch_gcp(args.force, args.delete_archive)
    else:
        download_small(dataset, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
