"""REQ-002 / G-01: the FOCUS version of the billing file is detected and recorded (ADR 0001).

Expected ranges are worked out by hand from the FOCUS_Spec column pages
(tags v1.0 to v1.5; "Version Introduced" and feature level of each column),
not from the module's tables.
"""

from __future__ import annotations

import csv
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from variancelens.config import SAMPLE_DIR, Settings
from variancelens.ingest import focus_version
from variancelens.ingest.focus_version import column_range, detect
from variancelens.ingest.load import MANIFEST_TABLE, load_sample, loaded_focus_version
from variancelens.report.markdown import focus_version_text
from variancelens.report.monthly import build_report
from variancelens.transform.models import build_models
from variancelens.warehouse import DuckDBWarehouse

LOADED_AT = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)

# FOCUS 1.0 Mandatory columns (FOCUS_ANALYSIS.md section 2), ProviderName and PublisherName included.
MANDATORY_1_0 = [
    "BilledCost", "BillingAccountId", "BillingAccountName", "BillingCurrency", "BillingPeriodEnd",
    "BillingPeriodStart", "ChargeCategory", "ChargeClass", "ChargeDescription", "ChargePeriodEnd",
    "ChargePeriodStart", "ContractedCost", "EffectiveCost", "InvoiceIssuerName", "ListCost", "PricingQuantity",
    "PricingUnit", "ProviderName", "PublisherName", "ServiceCategory", "ServiceName",
]  # fmt: skip
WITHOUT_REMOVED = [c for c in MANDATORY_1_0 if c not in ("ProviderName", "PublisherName")]
NEW_MANDATORY_1_3 = ["HostProviderName", "ServiceProviderName"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (MANDATORY_1_0, ("1.0", "1.2")),  # 1.1 and 1.2 added no Mandatory column
        (MANDATORY_1_0 + ["RegionId", "Tags"], ("1.0", "1.2")),  # Conditional columns from 1.0
        (MANDATORY_1_0 + ["ServiceSubcategory"], ("1.1", "1.2")),
        (MANDATORY_1_0 + ["InvoiceId"], ("1.2", "1.2")),  # the committed sample's shape
        (MANDATORY_1_0 + NEW_MANDATORY_1_3, ("1.3", "1.3")),  # 1.3 keeps the deprecated ProviderName
        (MANDATORY_1_0 + NEW_MANDATORY_1_3 + ["AllocatedTags"], ("1.3", "1.3")),
        (WITHOUT_REMOVED + NEW_MANDATORY_1_3, ("1.3", "1.5")),  # 1.4 and 1.5 added no Mandatory column
        (WITHOUT_REMOVED + NEW_MANDATORY_1_3 + ["InvoiceDetailId"], ("1.4", "1.5")),
        (WITHOUT_REMOVED + NEW_MANDATORY_1_3 + ["PrincipalId"], ("1.5", "1.5")),
        (WITHOUT_REMOVED + ["ServiceProviderName"], ("1.3", "1.5")),  # HostProviderName missing: still 1.3+
        (MANDATORY_1_0 + ["x_PrincipalId", "x_LineId"], ("1.0", "1.2")),  # custom columns say nothing
    ],
)
def test_version_range_from_columns_ac_req_002_5(header: list[str], expected: tuple[str, str]) -> None:
    """AC-REQ-002-5: the columns give the lowest and highest FOCUS version they allow."""
    assert column_range(header) == expected


def test_removed_column_next_to_a_newer_one_is_refused_ac_req_002_5() -> None:
    """AC-REQ-002-5: ProviderName (removed in 1.4) with InvoiceDetailId (1.4) mixes versions."""
    with pytest.raises(ValueError, match=r"\['ProviderName', 'PublisherName'\] were removed in FOCUS 1.4.*1.4"):
        column_range(MANDATORY_1_0 + NEW_MANDATORY_1_3 + ["InvoiceDetailId"])


def test_column_history_matches_the_spec_column_counts_ac_req_002_5() -> None:
    """AC-REQ-002-5: Cost and Usage column pages per tag are 43, 50, 57, 65, 65, 69 (FOCUS_Spec v1.0..v1.5)."""
    counts, total = [43], 43
    for version in focus_version.KNOWN_VERSIONS[1:]:
        total += len(focus_version.INTRODUCED[version])
        if version == "1.4":
            total -= len(focus_version.REMOVED_IN_1_4)
        counts.append(total)
    assert counts == [43, 50, 57, 65, 65, 69]


def metadata(tmp_path: Path, content: object) -> Path:
    path = tmp_path / focus_version.METADATA_FILE
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_declared_version_wins_ac_req_002_6(tmp_path: Path) -> None:
    """AC-REQ-002-6: FocusVersion from the metadata is the version when the columns allow it."""
    path = metadata(tmp_path, {"Schema": [{"SchemaId": "s1", "FocusVersion": "1.1"}]})
    found = detect(MANDATORY_1_0, path, "meta")
    assert (found.version, found.minimum, found.maximum, found.source) == ("1.1", "1.0", "1.2", "metadata")


def test_without_metadata_the_version_is_exact_only_for_a_single_version_range_ac_req_002_6(tmp_path: Path) -> None:
    """AC-REQ-002-6: no metadata file: the version is recorded only when the columns allow one version."""
    missing = tmp_path / focus_version.METADATA_FILE
    assert detect(MANDATORY_1_0 + ["InvoiceId"], missing, "meta").version == "1.2"
    ranged = detect(MANDATORY_1_0, missing, "meta")
    assert (ranged.version, ranged.minimum, ranged.maximum, ranged.source) == (None, "1.0", "1.2", "columns")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ({"Schema": [{"FocusVersion": "1.3"}]}, r"declares FOCUS 1.3, but .* columns allow only 1.0 to 1.2"),
        ({"Schema": [{"FocusVersion": "1.6"}]}, r"declares FOCUS '1.6'; known versions are 1.0, .*1.5"),
        ({"Schema": [{"FocusVersion": "1.0"}, {"FocusVersion": "1.1"}]}, r"one FocusVersion string.*'1.0', '1.1'"),
        ({"Schema": [{"SchemaId": "s1"}]}, r"one FocusVersion string.*'None'"),
        ({"FocusVersion": "1.0"}, r"no Schema list"),
        ("{not json", r"not valid JSON"),
    ],
)
def test_bad_or_contradicting_metadata_is_refused_ac_req_002_6(tmp_path: Path, content: object, message: str) -> None:
    """AC-REQ-002-6: a version outside the column range, unknown, ambiguous or missing stops detection."""
    with pytest.raises(ValueError, match=message):
        detect(MANDATORY_1_0, metadata(tmp_path, content), "meta")


@pytest.fixture()
def wh():
    warehouse = DuckDBWarehouse(":memory:")
    yield warehouse
    warehouse.close()


def manifest_versions(wh: DuckDBWarehouse) -> list[tuple]:
    return wh.query(
        "SELECT table_name, focus_version, focus_version_min, focus_version_max, focus_version_source "
        f"FROM variancelens.{MANIFEST_TABLE} ORDER BY table_name"
    )


def test_committed_sample_is_recorded_as_declared_focus_1_2_ac_req_002_6(wh: DuckDBWarehouse) -> None:
    """AC-REQ-002-6: data/sample/ declares 1.2 in focus_metadata.json; only the FOCUS file gets a version."""
    loaded = load_sample(wh, loaded_at=LOADED_AT)
    assert manifest_versions(wh) == [
        ("raw_budget", None, None, None, None),
        ("raw_focus_billing", "1.2", "1.2", "1.2", "metadata"),
        ("raw_gcp_billing_export", None, None, None, None),
    ]
    assert [t.focus_version.version if t.focus_version else None for t in loaded] == ["1.2", None, None]


def copy_sample(target: Path, *, drop: tuple[str, ...] = (), add: tuple[str, ...] = ()) -> Path:
    """The sample's CSVs (no metadata) with FOCUS columns dropped or added as empty columns."""
    target.mkdir(parents=True, exist_ok=True)
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copy(path, target / path.name)
    focus = target / "focus_billing.csv"
    with focus.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    header = [c for c in rows[0] if c not in drop] + list(add)
    with focus.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header, extrasaction="ignore", restval="")
        writer.writeheader()
        writer.writerows(rows)
    return target


def test_file_without_metadata_records_the_column_range_ac_req_002_5(wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-REQ-002-5: a 1.4-shaped file (no ProviderName / PublisherName, 1.3 Mandatory columns) loads as 1.3-1.5."""
    sample = copy_sample(
        tmp_path, drop=("ProviderName", "PublisherName"), add=("ServiceProviderName", "HostProviderName")
    )
    load_sample(wh, sample, loaded_at=LOADED_AT)
    assert manifest_versions(wh)[1] == ("raw_focus_billing", None, "1.3", "1.5", "columns")


def test_contradicting_metadata_loads_nothing_ac_req_002_6(wh: DuckDBWarehouse, tmp_path: Path) -> None:
    """AC-REQ-002-6: metadata declaring 1.4 for a file that still has ProviderName stops the load; no table."""
    sample = copy_sample(tmp_path)
    metadata(sample, {"Schema": [{"FocusVersion": "1.4"}]})
    with pytest.raises(ValueError, match=r"focus_billing.csv: .*declares FOCUS 1.4, but .* allow only 1.2 to 1.2"):
        load_sample(wh, sample, loaded_at=LOADED_AT)
    assert wh.table_names() == []


# --------------------------------------------------------------------------- ING-04
@pytest.mark.parametrize(
    ("recorded", "sentence"),
    [
        (
            {"version": "1.2", "minimum": "1.2", "maximum": "1.2", "source": "metadata"},
            "FOCUS version 1.2 (declared in `focus_metadata.json`).",
        ),
        (
            {"version": "1.2", "minimum": "1.2", "maximum": "1.2", "source": "columns"},
            "FOCUS version 1.2 (from the column names).",
        ),
        (
            {"version": None, "minimum": "1.3", "maximum": "1.5", "source": "columns"},
            "FOCUS version 1.3 to 1.5 (from the column names; no metadata file declares it).",
        ),
        (None, "FOCUS version: not recorded."),
    ],
)
def test_report_header_names_the_version_and_how_it_is_known_ing_04(recorded: dict | None, sentence: str) -> None:
    """ING-04: the header says the version, or the range, and whether it was declared or read from columns."""
    assert focus_version_text(recorded) == sentence


def test_report_records_the_loaded_version_outside_the_model_facts_ing_04(tmp_path: Path) -> None:
    """ING-04: report JSON and Markdown header show the manifest's version; the facts sent to the model do not."""
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, loaded_at=LOADED_AT)
    build_models(wh)
    run = build_report(wh, "2026-11", Settings(llm_model="offline"), out_dir=tmp_path, runs_dir=tmp_path / "runs")
    wh.close()

    report = json.loads(Path(run.json_path).read_text(encoding="utf-8"))
    assert report["focus_version"] == {"version": "1.2", "minimum": "1.2", "maximum": "1.2", "source": "metadata"}
    assert "focus_version" not in json.dumps(report["facts"])
    header = Path(run.markdown_path).read_text(encoding="utf-8").split("\n\n")[1]
    assert "FOCUS version 1.2 (declared in `focus_metadata.json`)." in header


def test_report_on_a_file_without_metadata_shows_the_range_ing_04(tmp_path: Path) -> None:
    """ING-04: a 1.4-shaped file without metadata is reported as FOCUS 1.3 to 1.5."""
    sample = copy_sample(
        tmp_path / "in", drop=("ProviderName", "PublisherName"), add=("ServiceProviderName", "HostProviderName")
    )
    wh = DuckDBWarehouse(":memory:")
    load_sample(wh, sample, loaded_at=LOADED_AT)
    build_models(wh)
    assert loaded_focus_version(wh) == {"version": None, "minimum": "1.3", "maximum": "1.5", "source": "columns"}
    run = build_report(wh, "2026-11", Settings(llm_model="offline"), out_dir=tmp_path, runs_dir=tmp_path / "runs")
    wh.close()
    assert "FOCUS version 1.3 to 1.5 (from the column names" in Path(run.markdown_path).read_text(encoding="utf-8")
