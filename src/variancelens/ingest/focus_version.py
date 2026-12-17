"""Which FOCUS version a cost-and-usage file follows (REQ-002, gap G-01; ADR 0001).

FOCUS makes ``FocusVersion`` Mandatory metadata in every version from 1.0,
in an object of the Schema collection, but leaves its delivery format open.
When a FOCUS metadata file is supplied next to the billing file, its
``FocusVersion`` is the version. Otherwise only a range can be read from the
columns:

* the lowest version is the newest one that introduced a column the file has
  (most later columns are Conditional, so a missing one proves nothing);
* the highest version is 1.3 when the file still has ProviderName or
  PublisherName (removed in 1.4), and 1.2 when it has neither of the 1.3
  Mandatory columns ServiceProviderName and HostProviderName and no other
  sign of 1.3+.

A declared version outside the range read from the columns, a version this
module does not know, or columns that contradict each other (a removed column
next to a newer one) stop the load: interpreting such a file would mean
guessing column semantics.

Column history from the FOCUS_Spec tags v1.0 to v1.5 (FOCUS_Spec commit
09d09ab for v1.5; every column page's "Version Introduced" and feature
level, column counts 43, 50, 57, 65, 65, 69).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

KNOWN_VERSIONS = ("1.0", "1.1", "1.2", "1.3", "1.4", "1.5")
LATEST = KNOWN_VERSIONS[-1]
METADATA_FILE = "focus_metadata.json"

# Cost and Usage columns introduced after 1.0, by version (FOCUS_Spec v1.5 column pages).
INTRODUCED = {
    "1.1": (
        "CapacityReservationId",
        "CapacityReservationStatus",
        "CommitmentDiscountQuantity",
        "CommitmentDiscountUnit",
        "ServiceSubcategory",
        "SkuMeter",
        "SkuPriceDetails",
    ),
    "1.2": (
        "BillingAccountType",
        "InvoiceId",
        "PricingCurrency",
        "PricingCurrencyContractedUnitPrice",
        "PricingCurrencyEffectiveCost",
        "PricingCurrencyListUnitPrice",
        "SubAccountType",
    ),
    "1.3": (
        "AllocatedMethodDetails",
        "AllocatedMethodId",
        "AllocatedResourceId",
        "AllocatedResourceName",
        "AllocatedTags",
        "ContractApplied",
        "HostProviderName",
        "ServiceProviderName",
    ),
    "1.4": ("CommitmentProgramEligibilityDetails", "InvoiceDetailId"),
    "1.5": ("AllocatedServiceName", "CredentialId", "PrincipalId", "RequesterDetails"),
}
MANDATORY_FROM_1_3 = ("HostProviderName", "ServiceProviderName")
REMOVED_IN_1_4 = ("ProviderName", "PublisherName")


@dataclass(frozen=True)
class FocusVersion:
    """The FOCUS version of one file: exact when declared or when the columns allow only one."""

    version: str | None
    minimum: str
    maximum: str
    source: str  # "metadata" or "columns"


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def column_range(header: list[str]) -> tuple[str, str]:
    """The lowest and highest FOCUS version the column names allow; ``ValueError`` if they contradict."""
    present = set(header)
    minimum = max(
        (version for version, columns in INTRODUCED.items() if present.intersection(columns)),
        key=_key,
        default="1.0",
    )
    maximum = LATEST
    removed = sorted(present.intersection(REMOVED_IN_1_4))
    if removed:
        maximum = "1.3"
    if _key(minimum) <= _key("1.2") and not present.intersection(MANDATORY_FROM_1_3):
        maximum = "1.2"
    if _key(minimum) > _key(maximum):
        newer = sorted(present.intersection(INTRODUCED[minimum]))
        raise ValueError(
            f"columns {removed} were removed in FOCUS 1.4 but {newer} arrived in FOCUS {minimum}: "
            "the file mixes FOCUS versions"
        )
    return minimum, maximum


def declared_version(metadata_path: Path, where: str) -> str | None:
    """``FocusVersion`` from a FOCUS metadata file, or ``None`` when there is no file."""
    if not metadata_path.is_file():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{where} is not valid JSON: {exc}") from None
    schemas = metadata.get("Schema") if isinstance(metadata, dict) else None
    if not isinstance(schemas, list) or not schemas:
        raise ValueError(f"{where} has no Schema list (FOCUS puts FocusVersion in an object of the Schema collection)")
    versions = {s.get("FocusVersion") for s in schemas if isinstance(s, dict)}
    if len(versions) != 1 or not isinstance(next(iter(versions)), str):
        raise ValueError(f"{where} must give one FocusVersion string for the file, found {sorted(map(str, versions))}")
    (version,) = versions
    if version not in KNOWN_VERSIONS:
        raise ValueError(
            f"{where} declares FOCUS {version!r}; known versions are {', '.join(KNOWN_VERSIONS)}. "
            "Read that version's changelog and extend variancelens/ingest/focus_version.py before loading it"
        )
    return version


def detect(header: list[str], metadata_path: Path, where: str) -> FocusVersion:
    """The FOCUS version of a file with these columns, using ``metadata_path`` when it exists."""
    minimum, maximum = column_range(header)
    declared = declared_version(metadata_path, where)
    if declared is None:
        return FocusVersion(minimum if minimum == maximum else None, minimum, maximum, "columns")
    if not _key(minimum) <= _key(declared) <= _key(maximum):
        raise ValueError(
            f"{where} declares FOCUS {declared}, but the billing file's columns allow only {minimum} to {maximum}"
        )
    return FocusVersion(declared, minimum, maximum, "metadata")
