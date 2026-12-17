# ADR 0001: How the FOCUS version of a billing file is determined

* Status: Accepted (2026-12-17)
* Requirement: REQ-002 (gap G-01); ING-04
* Code: `src/variancelens/ingest/focus_version.py`, `src/variancelens/ingest/load.py`
* Tests: `tests/unit/test_focus_versions.py` (AC-REQ-002-5, AC-REQ-002-6)

## Context

VarianceLens targets FOCUS 1.2 column semantics and reads 1.0 to 1.5 input
(FOCUS_ANALYSIS.md section 5). Column meanings change between versions
(ProviderName removed in 1.4, the Tax EffectiveCost rule, list and contracted
cost in 1.5), so every load should record which version the file follows.
REQ-002's build (2026-12-13) left this open because no verified rule existed.
The older plan (IMPLEMENTATION_PLAN.md, M2 item 1) proposed "the newest
column present gives the version": PrincipalId means 1.5, ..., none of them
means 1.0.

What the specification says (FOCUS_Spec tags v1.0 to v1.5; v1.5 at
`09d09ab07fbbb098eea09452222154c5d14eb407`):

1. `FocusVersion` is Mandatory metadata from 1.0: it MUST be provided, MUST
   match a published version and MUST match the version the dataset conforms
   to (`specification/metadata/schema/focusversion.md` at v1.0 and v1.2;
   `focus_version.md` at v1.3 to v1.5, lines 7-11, in an object of the Schema
   collection). The delivery format is not specified: data generators SHOULD
   make metadata available programmatically ("file, website, API, or table",
   `metadata_overview.md` at v1.5, lines 18-19).
2. The Cost and Usage column pages give each column's version introduced and
   feature level. Column counts per tag: 43, 50, 57, 65, 65, 69. Added:
   1.1 seven, 1.2 seven, 1.3 eight, 1.4 two, 1.5 four; removed: ProviderName
   and PublisherName in 1.4 (both marked DEPRECATED at v1.3).
3. Of the added columns, only HostProviderName and ServiceProviderName (1.3)
   are Mandatory. Every other column added after 1.0 is Conditional or
   Recommended, for example PrincipalId (1.5), InvoiceDetailId (1.4),
   InvoiceId (1.2) and ServiceSubcategory (1.1).

So the older plan's rule is wrong in general: a 1.5 file without PrincipalId
(Conditional) is valid 1.5, and the rule would call it 1.3 or 1.4. Columns
prove a lowest version, never an exact one, except where a Mandatory column
was added or removed.

## Decision

1. **Declared version first.** When `focus_metadata.json` lies next to
   `focus_billing.csv`, its `Schema` objects must carry one `FocusVersion`,
   and that is the file's version (`focus_version_source = metadata`). We
   chose a JSON file shaped like the specification's Schema collection
   because the specification leaves the format open; other fields are not
   read.
2. **Otherwise a range from the columns** (`source = columns`):
   * lowest = the newest version that introduced a column the file has
     (custom `x_` columns ignored);
   * highest = 1.3 when ProviderName or PublisherName is present; 1.2 when
     neither 1.3 Mandatory column is present and nothing else shows 1.3+;
     else 1.5.
   * `focus_version` is filled only when lowest = highest; the range is
     always recorded (`focus_version_min`, `focus_version_max`).
3. **Contradictions stop the load**, nothing is written: a declared version
   outside the column range, a version this code does not know (1.6 or
   later until someone reads its changelog and extends the table),
   unreadable metadata, or columns that exclude each other (ProviderName
   next to a 1.4 column).
4. The version is recorded in `raw_load_manifest`. The report JSON carries
   it as top-level `focus_version` and the Markdown header names it (ING-04,
   schema `report` 1.1). It stays out of the facts sent to the model: the
   model has no use for it, and a "1.2" in the commentary would be a number
   with no figure behind it.
5. `data/sample/` ships `focus_metadata.json` declaring 1.2; its columns
   allow exactly 1.2 (InvoiceId present; ProviderName present, no 1.3
   Mandatory column), so both paths agree on the sample.

## Consequences

* A provider export with metadata is recorded exactly; one without metadata
  is often recorded as a range (a 1.4 or 1.5 file without 1.4/1.5-only
  columns is "1.3 to 1.5"). That is the honest answer.
* A file missing one of the 1.3 Mandatory columns is not refused here;
  conformance is the focus-validator's job (G-08). Only version evidence
  that contradicts itself stops the load.
* Staging does not branch on the version yet: it already reads
  ServiceProviderName before ProviderName and turns absent columns into
  typed NULLs. Version-specific semantics (Tax EffectiveCost, 1.5 list and
  contracted cost) can now be keyed on the recorded version when needed.
* Each new FOCUS release needs `INTRODUCED`, `KNOWN_VERSIONS` and the
  removal rule updated from its column pages; the column-count test makes a
  partial update fail.

## Alternatives considered

* **Newest column present = version** (older plan): rejected, see Context.
* **Require metadata for every file**: rejected; programmatic metadata is
  only a SHOULD, so a file can legitimately arrive without one (whether
  current provider exports include it was not checked **[unverified]**).
* **A setting that states the version**: rejected; it describes the
  configuration, not the file, and cannot catch a mislabelled file.
