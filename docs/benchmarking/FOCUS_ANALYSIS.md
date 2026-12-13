# FOCUS analysis

Phase 3 of the benchmarking: the FOCUS specification read at source level,
the version VarianceLens should target, what `data/sample/` must contain, and
where the current data model departs from the spec. Read on 2026-12-12/13
through the GitHub API only (no clone, no download).

| | |
|---|---|
| Specification | https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec (default branch `working_draft`; nothing read at HEAD, all reads pinned to tags) |
| Latest release | tag `v1.5`, commit `09d09ab07fbbb098eea09452222154c5d14eb407`, published 2026-12-03 |
| Version 1.0 | tag `v1.0`, commit `f7f58a0a7e545258779839d4f2114819f278c6f3`, published 2024-06-14 |
| Licence | CC BY 4.0 (`license.md`), patent policy "W3C Mode" (S15/license.md#L1-L14, #L29-L30) |
| Validator | https://github.com/finopsfoundation/focus_validator, MIT, `v2.3.0` = commit `a1447352ba73cc652b8bd5213c2a8a67f8f05500` (2026-12-09) |
| Sample data | https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data, HEAD `adbdd17a132984d6e8583c149c236d2199c3f5bc`, only `FOCUS-1.0/` |

`S15` = `https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/blob/09d09ab07fbbb098eea09452222154c5d14eb407`,
`S10` = `https://github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec/blob/f7f58a0a7e545258779839d4f2114819f278c6f3`,
`V` = `https://github.com/finopsfoundation/focus_validator/blob/a1447352ba73cc652b8bd5213c2a8a67f8f05500`.
`C15` below is `S15/specification/datasets/cost_and_usage/columns`.

## 1. Versions and repository layout

| Tag | Published | Commit |
|---|---|---|
| v1.0 | 2024-06-14 | f7f58a0 |
| v1.1 | 2024-11-07 | 6108d40 |
| v1.2 | 2025-05-29 | 7296e31 |
| v1.3 | 2025-12-08 | c67b95b |
| v1.4 | 2026-06-04 | f1eeb30 |
| v1.5 | 2026-12-03 | 09d09ab |

* The repository never says "ratified"; the README calls the latest public
  release the "Stable release for general implementation"
  (S15/README.md#L23-L24). Changelog entries: S15/CHANGELOG.md#L7-L9 (1.5)
  down to #L809-L811 (1.0).
* v1.0 keeps columns in `specification/columns/*.md`; v1.5 has one folder per
  dataset (`cost_and_usage`, `billing_period`, `contract_commitment`,
  `invoice_detail`, `sku_price`) and shared format rules in
  `specification/attributes/`.
* Machine-readable requirements exist from 1.2 on
  (`specification/requirements_model/releases/{1.2,1.3,1.4,1.5}/`); **none for
  1.0 or 1.1**.

## 2. Billing data model and cost semantics

Only columns VarianceLens uses or should use. "1.0 -> 1.5" notes semantic
changes a consumer must handle.

| Column | Level, type (1.5) | Normative rules (1.5) | 1.0 -> 1.5 |
|---|---|---|---|
| BilledCost | Mandatory, Decimal, not null, in BillingCurrency | MUST reflect negotiated and commitment discounts; MUST NOT include the covered portion; 0 when fully covered; sum per InvoiceId and InvoiceIssuerName MUST match the invoice within the rounding tolerance (C15/billedcost.md#L13-L23, #L45-L54) | 1.0 only required the per-period sum to match the invoices (S10/specification/columns/billedcost.md#L5) |
| EffectiveCost | Mandatory, Decimal, not null | EC = BC for uncovered usage and for Tax and Credit; MAY differ for Adjustment; includes the applied share of the covering Purchase; **0 for a Purchase that covers related charges**; sum of EC over covering and covered rows = sum of BC (C15/effectivecost.md#L13-L26) | **Tax changed**: 1.0 derived Tax EC from the related charges' EC (S10/specification/columns/effectivecost.md#L10-L15); 1.5 requires EC = BC |
| ListCost | Mandatory, not null | provider list price; no negotiated terms or commitments; LC = BC for Credit; Tax derived; LC = ListUnitPrice x PricingQuantity when both present (C15/listcost.md#L13-L23) | Correction rows exempt from the formula in 1.0 (S10/.../listcost.md#L7-L12) |
| ContractedCost | Mandatory, not null | negotiated terms, no commitment effect; **equals ListCost when no negotiated terms apply**; CC = BC for Credit (C15/contractedcost.md#L13-L23) | wording only |
| BillingCurrency | Mandatory, String | national currency, CurrencyFormat (C15/billingcurrency.md#L9-L14) | "Currency Code Format" in 1.0 |
| BillingPeriodStart, ChargePeriodStart | Mandatory, Date/Time, not null | inclusive start (C15/billingperiodstart.md#L9-L12, C15/chargeperiodstart.md#L9-L12) | same |
| ServiceName | Mandatory, not null | exactly one ServiceCategory, else "Other"; ServiceSubcategory SHOULD (C15/servicename.md#L11-L19) | Subcategory added 1.1 |
| ResourceId | Conditional, nullable | null when the charge is not tied to a resource; **unique per resource within the provider, not per row**; for "Used" commitment rows the resource that received the discount (C15/resourceid.md#L11-L17, #L36-L39) | uniqueness SHOULD -> MUST in 1.2 (S15/CHANGELOG.md#L715-L716) |
| Tags | Conditional, JSON | serialized JSON object, unique keys, values number/string/boolean/null, never object or array (S15/specification/attributes/key_value_format.md#L9-L12); provider keys prefixed; user keys as in source (C15/tags.md#L11-L30) | 1.0 example is not valid JSON (trailing comma, S10/specification/columns/tags.md#L29-L34) |
| ChargeCategory | Mandatory | Usage, Purchase, Tax, Credit, Adjustment; any may be positive or negative "including refunds" (C15/chargecategory.md#L11-L29) | same values |
| ChargeClass | Mandatory, nullable | only value "Correction", for corrections to a closed billing period (C15/chargeclass.md#L9-L13) | 1.0: "previous billing period" |
| ConsumedQuantity | Conditional, Decimal | null when not Usage, no SkuPriceId, or status Unused; not null for Usage that is not a Correction (C15/consumedquantity.md#L9-L17) | same intent |
| PricingQuantity | Mandatory, nullable | null for Tax; not null for Usage or Purchase unless Correction (C15/pricingquantity.md#L9-L15) | 1.0 unit-price formula removed (S15/CHANGELOG.md#L25) |
| CommitmentDiscountStatus | Conditional | Used / Unused; null without CommitmentDiscountId (C15/commitmentdiscountstatus.md#L9-L22) | same |
| ProviderName -> ServiceProviderName | Mandatory | ProviderName deprecated in 1.3, **removed in 1.4** (S15/CHANGELOG.md#L274, #L449); ServiceProviderName from 1.3 (C15/serviceprovidername.md#L13-L17) | breaking for 1.0 consumers |

**Numeric precision:** the provider chooses precision; 1.5 requires one of
the allowed decimal precisions, no `+` sign, E-notation allowed
(S15/specification/attributes/numeric_format.md#L3, #L9-L39). Invoice
rounding tolerance: `MAX(100 x Subunit, SQRT(Rows) x 0.5 x Subunit)`
(S15/specification/appendix/rounding_variance_tolerance.md#L7-L19).

## 3. Rows, duplicates and identity

* Neither 1.0 nor 1.5 defines a row identifier or a row-uniqueness key (code
  search on the default branch found none; hits confirmed at v1.5).
* 1.5 DeliveryHandling: a dataset "MUST NOT require practitioners to
  deduplicate records within or across delivered dataset artifacts", and
  describes overwrite versus append delivery
  (S15/specification/attributes/delivery_handling.md#L11-L18, #L48-L52).
* One native record may become several FOCUS records; a link column such as
  `x_BillingEventId` is a SHOULD
  (S15/specification/attributes/dataset_completeness.md#L15, #L25-L27).
  Discounted and undiscounted portions MUST be separate rows
  (S15/specification/datasets/cost_and_usage/dataset.md#L189, #L196-L197).

**Consequence:** equal amounts never identify a duplicate, and ResourceId is
not a row key. Duplicate *ingestion* is detected at the delivery level (same
file or artifact loaded twice: file hash and manifest), and row-level
de-duplication applies only when the source provides a line identifier.

## 4. Validation and testing practice

* Requirements model rules have IDs `<Artifact>-<C|A|D>-<NNN>-<M|O|C>` with a
  dataset prefix (S15/specification/requirements_model/README.md#L105-L118),
  e.g. in S15/specification/requirements_model/releases/1.5/model_rules/datasets/cost_and_usage/columns/effectivecost.json:
  `CAU-EffectiveCost-C-003-M` not null (#L153-L174);
  `CAU-EffectiveCost-C-017-C` EC = BC when Tax or Credit, static (#L607-L650);
  `CAU-EffectiveCost-C-020-C` Purchase EC = 0, **dynamic, not machine-checkable** (#L707-L736).
* focus-validator v2.3.0: Python 3.12 (V/pyproject.toml#L1-L19); default
  `--validate-version` is 1.2 (V/focus_validator/main.py#L143); bundles only
  `model-1.2.0.1.json`, downloads other versions from spec releases
  (V/focus_validator/rules/spec_rules.py#L82-L170, #L289-L345); skips dynamic
  rules (V/README.md#L127-L131); scenario tests such as
  V/tests/scenarios/test_same_value.py#L1-L65; CI on three OSes
  (V/.github/workflows/unittest.yaml#L1-L42).
* The spec repository lints its Markdown and runs pytest on build
  (S15/specification/Makefile#L40-L75) and classifies every changelog entry as
  Compatible, Migration Compatible or Incompatible (S15/CHANGELOG.md#L5,
  #L13-L46).

## 5. Recommended FOCUS version

**Target FOCUS 1.2 column semantics for validation and for `data/sample/`;
read 1.0 input through a compatibility layer; accept 1.3+ files by mapping
`ServiceProviderName` (and, with no ProviderName, using it as the provider).**

* Validator v2 defaults to 1.2 and ships its model offline; there is no
  model for 1.0 or 1.1, so the project's pinned validator 1.0.0 (pre-GA names,
  5 overrides) cannot simply be upgraded for 1.0 data.
* The only official sample data is 1.0.
* The columns a variance tool needs are stable across 1.0-1.5 except the
  ProviderName removal and the Tax EffectiveCost rule.
* 1.5 is nine days old and validator support for model 1.5 was not confirmed.
  Revisit when 1.5 validation is confirmed (record in an ADR).

Where 1.2 and 1.5 differ for our columns (Tax EffectiveCost, BilledCost
commitment wording), the sample data follows the rule that is common to both
or is documented case by case in `docs/data_dictionary.md`.

## 6. What `data/sample/` should contain

Each record type, with the relationships the spec requires (1.5 text, paths
under `C15` unless noted). All names invented; amounts deterministic.

| # | Record type | Expected relationships |
|---|---|---|
| 1 | On-demand usage, no negotiated rate | EC = BC (effectivecost.md#L18); CC = LC (contractedcost.md#L20); LC = ListUnitPrice x PricingQuantity (listcost.md#L23) |
| 2 | Usage with a negotiated discount | BC = EC = CC < LC (billedcost.md#L17, contractedcost.md#L18, listcost.md#L19) |
| 3 | Usage covered by a commitment (status Used) | BC = 0 when fully covered (billedcost.md#L19); EC = applied share of the purchase (effectivecost.md#L22); LC, CC exclude the commitment (listcost.md#L20, contractedcost.md#L19); ResourceId set (resourceid.md#L17) |
| 4 | Commitment purchase (upfront, and recurring) | BC = amount invoiced in the period; **EC = 0** (effectivecost.md#L23); worked example S15/specification/appendix/commitment_discounts/aura_web_flexible_spend_plan_all_upfront_50pct.md#L19-L32 |
| 5 | Unused commitment | ChargeCategory Usage, status Unused, ConsumedQuantity null; BC = 0, EC > 0 (dataset.md#L188, commitmentdiscountstatus.md#L15, consumedquantity.md#L13, appendix #L30-L31) |
| 6 | Coverage invariant | sum EC over rows 3-5 = sum BC over rows 3-5 (effectivecost.md#L25) |
| 7 | Credit | EC = LC = CC = BC, negative (effectivecost.md#L20, listcost.md#L21, contractedcost.md#L21) |
| 8 | Tax | EC = BC; PricingQuantity null (effectivecost.md#L20, pricingquantity.md#L13) |
| 9 | Refund / correction to a closed period | negative amounts; ChargeClass "Correction"; pricing formulas and quantities may not apply (chargeclass.md#L11-L13, listcost.md#L17, pricingquantity.md#L14-L15) |
| 10 | Adjustment | EC may differ from BC (effectivecost.md#L21) |
| 11 | Partly discounted charge | two separate rows (dataset.md#L189) |
| 12 | Untagged and shared-service usage; rows without ResourceId; two different rows with equal amounts | exercises Unallocated, shared pools and duplicate handling |
| 13 | Budgets per department and month; at least 3 months; one injected anomaly per detector | exercises variance, MoM, anomalies |

## 7. VarianceLens against FOCUS

| Question | Finding | Evidence |
|---|---|---|
| Is the data model reasonable? | Yes for 1.0: staging keeps FOCUS names until renaming, carries BilledCost, EffectiveCost, ListCost and currency, keeps raw values unchanged | `sql/staging/stg_focus_billing.sql` |
| Field mapping errors? | **Yes, GCP native export:** `BilledCost = cost` (credits excluded) and `EffectiveCost = cost + credits`. FOCUS requires BC to reflect discounts and match the invoice, and EC = BC for Credit; credits therefore belong in both (as Credit rows or netted consistently). Today billed totals overstate the invoice and EC differs from BC for credit amounts | `sql/staging/stg_gcp_billing.sql` header; C15/billedcost.md#L17, C15/effectivecost.md#L20; also OpenCost treats GCP credits as part of net cost (OPENCOST_ANALYSIS.md §2) |
| | ServiceCategory for GCP native rows is a hard-coded list; unknown services become "Other", which FOCUS allows | `stg_gcp_billing.sql` |
| Mixed cost metrics? | Variance, allocation, anomalies and reconciliation all use EffectiveCost (consistent). Duplicate check 09 compares BilledCost. The prompt distinguishes the two. On the real GCP rows EC = 0 everywhere, so variance on EC is $0 | `sql/marts/*`, check 09, prompt rule 7 |
| Version incompatibilities? | 1.3+ files without ProviderName fail; Tax EffectiveCost rule differs 1.0 vs 1.5; ChargeClass meaning narrowed to closed periods | CURRENT_STATE §3 |
| Missing validation? | no checks for: EC = 0 on covering Purchases; EC = BC for Credit and Tax; CC = LC without negotiated terms; non-negative quantities where required; Tags format (JSON object, scalar values); ChargeClass values; CommitmentDiscountStatus consistency | `sql/checks/` |
| Missing tests? | synthetic FOCUS rows are all Usage with BC = EC = CC (`scripts/synthesize_history.py:320-328`): discounts, credits, commitments, tax, corrections and adjustments are never exercised | synthesize_history.py |
| Discounts, credits, commitments, adjustments handled? | Usage with negotiated discount: yes. Credits: yes in sums, mapped inconsistently for GCP native. Commitment purchases and unused commitments: summed as delivered, not tested. Corrections: not separated (ChargeClass unread). Adjustments: summed | above |
| Duplicates | staging drops rows equal on key columns **including amounts**; GCP native rows have no line id, so legitimate equal rows can be dropped. FOCUS says practitioners should not need to deduplicate | `sql/staging/stg_billing.sql`; S15/specification/attributes/delivery_handling.md#L48 |

## 8. Recommendations

Detailed rows, with complexity and acceptance criteria, are in
[GAP_ANALYSIS.md](GAP_ANALYSIS.md).

| # | Recommendation | Class | REQ |
|---|---|---|---|
| FO-1 | Target FOCUS 1.2 semantics; compatibility layer for 1.0 and 1.3+ (ServiceProviderName) | Adopt Directly | REQ-002 |
| FO-2 | Synthetic `data/sample/` covering the 13 record types in §6 | Adopt Directly (spec rules) | REQ-001, NFR-001 |
| FO-3 | Semantic checks from the requirements model (static rules only: EC = BC for Credit/Tax, CC = LC without negotiation, not-null rules, ChargeCategory and ChargeClass values, Tags format), named after the rule IDs | Adapt | REQ-005 |
| FO-4 | Fix GCP native mapping so credits are reflected in BilledCost and EffectiveCost consistently (Credit rows) | Adopt Directly | REQ-002 |
| FO-5 | Duplicate ingestion detected by file hash and line id, never by amounts | Adapt | REQ-005, REQ-016 |
| FO-6 | Corrections (ChargeClass) separated from current-period variance | Adopt Directly | REQ-009 |
| FO-7 | Upgrade focus-validator to 2.3.0 (Python 3.12, own virtualenv), validate the export as 1.2, retire the 5 overrides | Adopt Directly | REQ-002, NFR-001 |
| FO-8 | Exact decimal money types (spec numeric format is Decimal) | Adopt Directly | REQ-004 |
| FO-9 | Invoice rounding tolerance formula for invoice reconciliation | Reference Only (no invoices in MVP) | REQ-006 |
| FO-10 | Contract Commitment, Invoice Detail, SKU Price datasets | Skip for MVP | none |
| FO-11 | Changelog classification (Compatible / Migration Compatible / Incompatible) for config and prompt versions | Reference Only | NFR-004 |

## 9. Could not verify

* Formal ratification dates (only release dates and "Announced" months).
* Column texts of 1.1 to 1.4 (only 1.0 and 1.5 read, plus changelog).
* Whether focus-validator 2.3.0 validates against model 1.5 (not run).
* The recurring and no-upfront commitment appendix examples.
* The negative result for a row identifier relies on code search of the
  default branch plus reading the v1.5 files listed.
* That the suspected GCP mapping error shows up in a real export: the sandbox
  cannot receive one ("Not verified against live billing data").

---

## Superseded: first FOCUS summary (2026-12-12)

The first benchmark page, written from the spec website and release notes
before the source-level read. Kept for the Use Case Library list and the
version history notes.

## Benchmark: FOCUS specification

FOCUS (FinOps Open Cost and Usage Specification) is the data standard
VarianceLens reads. This page records what the specification says as of
2026-12-12, what VarianceLens uses today, and what that means for the product.

Items marked **[unverified]** could not be confirmed on a primary source.

### 1. Released versions

| Version | Ratified / tagged | Headline changes | Source |
|---|---|---|---|
| 1.0 | Jun 2024 | First GA. 43 columns: 21 Mandatory, 20 Conditional, 2 Recommended. | https://focus.finops.org/docs/specification/v1-0/columns/ |
| 1.1 | Nov 2024 | Adds CapacityReservationId/Status, CommitmentDiscountQuantity/Unit, ServiceSubcategory, SkuMeter, SkuPriceDetails. | https://focus.finops.org/docs/specification/v1-1/changelog/ |
| 1.2 | May 2025 | Adds BillingAccountType, SubAccountType, InvoiceId, PricingCurrency and PricingCurrency* cost/price columns. Explicit inclusive-start / exclusive-end periods. | https://focus.finops.org/docs/specification/v1-2/changelog/ |
| 1.3 | 5 Dec 2025 | New Contract Commitment dataset. Adds Allocated* columns (provider-side split cost allocation), ContractApplied, HostProviderName, ServiceProviderName. Deprecates ProviderName and PublisherName. Recency and dataset-instance metadata. | https://focus.finops.org/docs/specification/v1-3/changelog/ |
| 1.4 | 4 Jun 2026 | New Invoice Detail and Billing Period datasets. **Removes ProviderName and PublisherName.** Correction handling, dataset completeness and delivery handling attributes; Invoice Reconciliation feature. | https://focus.finops.org/docs/specification/v1-4/changelog/ |
| 1.5 (latest) | 3 Dec 2026 | Requester attribution (PrincipalId, CredentialId, RequesterDetails), AllocatedServiceName, AI Model Billing (token SKU properties). List vs contracted cost semantics changed; "consumption currency" replaces virtual currency. SKU Price dataset in preview. | https://www.finops.org/insights/introducing-focus-1-5/ |

The release page shows no years; years come from the announcements.
Column IDs for 1.3 to 1.5 were mapped from display names **[unverified per
column page]**.

### 2. Columns: what VarianceLens uses

FOCUS 1.0 Mandatory columns: BilledCost, BillingAccountId, BillingAccountName,
BillingCurrency, BillingPeriodStart, BillingPeriodEnd, ChargeCategory,
ChargeClass, ChargeDescription, ChargePeriodStart, ChargePeriodEnd,
ContractedCost, EffectiveCost, InvoiceIssuerName, ListCost, PricingQuantity,
PricingUnit, ProviderName, PublisherName, ServiceCategory, ServiceName.

| Group | Used by `sql/staging/stg_focus_billing.sql` | Not used |
|---|---|---|
| Identity | ProviderName, BillingAccountId, SubAccountId, SubAccountName, Id (sample) | BillingAccountName, InvoiceIssuerName, PublisherName |
| Service | ServiceName, ServiceCategory, SkuId | SkuPriceId, ResourceName, ResourceType, ServiceSubcategory (1.1) |
| Location | RegionId | RegionName, AvailabilityZone |
| Charge | ChargeCategory (case-insensitive), ChargePeriodStart | **ChargeClass**, ChargeDescription, ChargeFrequency, ChargePeriodEnd |
| Cost | BilledCost, EffectiveCost, ListCost, BillingCurrency | **ContractedCost**, ContractedUnitPrice, ListUnitPrice |
| Quantity | none | PricingQuantity, PricingUnit, ConsumedQuantity, ConsumedUnit |
| Commitments | none | CommitmentDiscount* |
| Tags | Tags (JSON) | |

#### What a FOCUS 1.0 consumer must handle in newer data

1. **ProviderName is gone in 1.4+.** Staging and the `provider` allocation
   field must fall back to ServiceProviderName (and keep HostProviderName).
2. **ChargeClass = 'Correction'** marks a correction to a *previous*
   billing period that lands in the current one. Treating it as current
   spend distorts month-over-month and budget variance.
3. **Allocated\* columns (1.3+)** mean the provider already split shared cost.
   Applying our shared-pool redistribution on top could double-allocate
   **[exact rules unverified]**.
4. **ServiceSubcategory (1.1+)** gives finer variance drivers than ServiceName.
5. **PricingCurrency (1.2) and consumption currency (1.5)**: BillingCurrency
   stays the money column; the pricing currency may be credits.
6. **InvoiceId (1.2) / Invoice Detail (1.4)** enable invoice reconciliation.
7. **ContractedCost / ListCost meaning changes in 1.5**, so "savings vs list"
   moves between versions; the report must say which version produced it.
8. **Mixed versions coexist**: providers adopt versions on their own schedule.

### 3. Cost metrics (normative, FOCUS 1.0 text)

| Metric | Meaning | Use in VarianceLens |
|---|---|---|
| BilledCost | Invoice basis; per-period sum MUST match the invoice; no amortization | cash / invoice view, budget-to-invoice checks |
| EffectiveCost | Amortized; a Purchase that covers future usage has EffectiveCost 0 and the amount is spread over covered usage | showback, chargeback, budget variance (default today) |
| ListCost | ListUnitPrice x PricingQuantity | savings vs list |
| ContractedCost | ContractedUnitPrice x PricingQuantity; equals ListCost without a negotiated rate | negotiated savings (not used yet) |

Credits have the same value in both views. Refunds keep their original
ChargeCategory. FOCUS does not prescribe a metric for allocation; choosing
EffectiveCost for showback and BilledCost for invoice checks is our inference
from the rules above.

**Real-data note:** the default `focus-gcp` sample has BilledCost 3.108526
and EffectiveCost 0. Variance on EffectiveCost alone would report $0, so the
report must state which metric drives each figure (it already prints both).

### 4. Use Case Library entries relevant to VarianceLens

Source: https://focus.finops.org/use-cases/ (69 use cases on v1.4 paths; the
grouping below is approximate).

| Area | Use cases | VarianceLens today |
|---|---|---|
| Budgeting | Compare billed cost per subaccount to budget; update budgets with billed costs / per application | department budget variance on EffectiveCost |
| Variance | Analyze service costs month over month; report application cost MoM | MoM per department, drivers per service |
| Allocation | Analyze tag coverage; identify resources with shared cost allocation; analyze cost by allocated resource | unallocated share; rule name per line; one shared pool |
| Corrections | Report corrections by subaccount for a previously invoiced period | not handled |
| Anomaly | Identify anomalous daily spending by subaccount / region / service | daily z-score per department only |
| Forecast | Forecast amortized cost MoM from historical trends | none |
| Unit economics | Calculate unit economics | none |
| Commitments | Coverage rate, unused commitments, effective savings rate | none |
| Invoice | Verify provider invoices; reconcile to Invoice Detail by InvoiceId | none |

### 5. Conformance tooling

* **focus-validator**: latest 2.3.0 (9 Dec 2026), supports FOCUS 1.4 and 1.5;
  2.0 rewrote it on the machine-readable requirements model.
  VarianceLens pins **1.0.0** (Jun 2024), two majors behind; the five rule
  overrides in `config/focus_validator_overrides.yaml` exist because 1.0.0
  uses pre-GA column names.
  https://github.com/finopsfoundation/focus_validator/releases
* **focus_converters** (AWS, GCP, Azure, OCI): active `dev` branch, no
  releases, supported FOCUS version not stated **[unverified]**.
* **FinOps Certified FOCUS Conformant**: per-version certification for data
  *generators* (Essential and Full tiers for 1.3). Not applicable to a
  consumer like VarianceLens, but a useful quality signal for input data.
  https://www.finops.org/certification-for-organizations/finops-certified-focus-v1-3-conformant/

### 6. Takeaways for VarianceLens

* Read FOCUS 1.0 to 1.5 through one version-aware staging layer; record the
  detected version in the load manifest and report.
* Handle ChargeClass corrections and show them separately.
* Respect provider-side Allocated* columns before applying our own sharing.
* Let the variance metric be configured (EffectiveCost or BilledCost) and
  label it on every figure.
* Upgrade the conformance check to focus-validator 2.x and retire overrides.
