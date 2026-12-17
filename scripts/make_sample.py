"""Generate the synthetic sample in data/sample/ (REQ-001).

Deterministic: a fixed seed and exact decimal arithmetic, so two runs write
byte-identical files and the committed files can be checked against a fresh
run. Every name is invented; the provider is labelled Google Cloud because the
MVP is GCP first. Nothing here is real billing data.

Files:

* focus_billing.csv - FOCUS 1.2 cost-and-usage columns plus two custom
  columns: x_LineId (a line identifier; FOCUS defines none) and x_RecordType
  (which record type of docs/benchmarking/FOCUS_ANALYSIS.md section 6 a row
  illustrates).
* gcp_billing_export.csv - a second, smaller billing account in the shape of
  the Google Cloud standard usage cost export, flattened (service.description
  -> service_description, labels -> JSON object, SUM(credits.amount) ->
  credits_amount). It exercises the GCP native -> FOCUS mapping, including
  credits.
* budget.csv - department x month budget in USD.
* known_anomalies.json - the injected anomalies, the expected answers for the
  variance and anomaly tests.
* focus_metadata.json - FOCUS metadata for focus_billing.csv: DataGenerator
  and one Schema object with the Mandatory SchemaId, FocusVersion (1.2) and
  CreationDate (FOCUS 1.2 metadata pages). The loader records FocusVersion
  (ADR 0001); no other field is read.

Usage: uv run python scripts/make_sample.py [--out data/sample]
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from pathlib import Path

SEED = 20261101
MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")
CURRENCY = "USD"
PROVIDER = "Google Cloud"
BILLING_ACCOUNT_ID = "BA-SAMPLE-0001"
BILLING_ACCOUNT_NAME = "Sample Billing Account"
REGION = ("us-central1", "Iowa")
CENT = Decimal("0.01")
ZERO = Decimal("0")

# Fixed values, so the file is byte-identical on every run; invented, not a real provider's metadata.
FOCUS_METADATA = {
    "DataGenerator": "VarianceLens synthetic sample",
    "Schema": [
        {
            "SchemaId": "variancelens-sample-focus-1.2",
            "FocusVersion": "1.2",
            "CreationDate": "2026-12-01T00:00:00Z",
        }
    ],
}

COLUMNS = [
    "BillingAccountId",
    "BillingAccountName",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargeCategory",
    "ChargeClass",
    "ChargeDescription",
    "ChargeFrequency",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "CommitmentDiscountId",
    "CommitmentDiscountStatus",
    "ConsumedQuantity",
    "ConsumedUnit",
    "ContractedCost",
    "ContractedUnitPrice",
    "BilledCost",
    "EffectiveCost",
    "InvoiceId",
    "InvoiceIssuerName",
    "ListCost",
    "ListUnitPrice",
    "PricingQuantity",
    "PricingUnit",
    "ProviderName",
    "PublisherName",
    "RegionId",
    "RegionName",
    "ResourceId",
    "ResourceName",
    "ServiceCategory",
    "ServiceName",
    "ServiceSubcategory",
    "SkuId",
    "SubAccountId",
    "SubAccountName",
    "Tags",
    "x_LineId",
    "x_RecordType",
]


# Daily usage per department: service, category, subcategory, sub-account, tags,
# unit, list and contracted unit price, base quantity, daily spread.
DAILY = {
    "AI": ("Vertex AI", "AI and Machine Learning", "Machine Learning", "proj-sample-ml", "Sample ML",
           {"business_unit": "NorthAI"}, "Hours", "0.80", "0.80", 40, 6),
    "Data": ("Cloud Storage", "Storage", "Object Storage", "proj-sample-data", "Sample Data",
             {"business_unit": "NorthData"}, "GiB-Days", "0.025", "0.020", 900, 60),
    "Engineering": ("Compute Engine", "Compute", "Virtual Machines", "proj-sample-eng", "Sample Engineering",
                    {"business_unit": "SouthEngineering"}, "Hours", "0.50", "0.50", 60, 8),
    "Marketing": ("Cloud Run", "Compute", "Containers", "proj-sample-web", "Sample Web",
                  {"cost_department": "Marketing"}, "Hours", "0.40", "0.40", 30, 4),
    "SRE": ("Compute Engine", "Compute", "Virtual Machines", "proj-sample-ops", "Sample Operations",
            {"business_unit": "NorthSRE"}, "Hours", "0.50", "0.50", 20, 3),
}

# Injected anomalies (the expected answers).
MARKETING_SURGE_FROM = date(2026, 11, 10)  # quantity x2 from this day to month end
SRE_SPIKE_DAY = date(2026, 11, 18)  # quantity x6 on this day

COMMITMENT_ID = "commitments/cud-sample-ai-01"
COMMITMENT_FEE = Decimal("300.00")  # billed every month, covers up to 600 hours at 0.50
COMMITMENT_USED_HOURS = {"2026-08": 500, "2026-09": 520, "2026-10": 480, "2026-11": 540}
COMMITMENT_LIST_PRICE = Decimal("0.50")
UNCOVERED_HOURS = 80  # the same VM's hours above the commitment: a separate, undiscounted row


GCP_COLUMNS = [
    "billing_account_id",
    "invoice_month",
    "cost_type",
    "service_id",
    "service_description",
    "sku_id",
    "sku_description",
    "usage_start_time",
    "usage_end_time",
    "project_id",
    "project_name",
    "labels",
    "location_region",
    "cost",
    "cost_at_list",
    "credits_amount",
    "currency",
    "usage_amount",
    "usage_unit",
]
GCP_BILLING_ACCOUNT_ID = "BA-SAMPLE-0002"
# service, service id, sku, project, labels, unit, base cost, credits as a share of cost (negative)
GCP_USAGE = (
    ("BigQuery", "SVC-BQ", "Analysis", ("proj-sample-analytics", "Sample Analytics"),
     {"business_unit": "NorthData"}, "TiB", 150, Decimal("-0.10")),
    ("Compute Engine", "SVC-CE", "N2 Instance Core", ("proj-sample-batch", "Sample Batch"),
     {"business_unit": "SouthEngineering"}, "Hours", 200, Decimal("-0.15")),
    ("Cloud Storage", "SVC-GCS", "Standard Storage", ("proj-sample-analytics", "Sample Analytics"),
     {"business_unit": "NorthData"}, "GiB-Months", 40, Decimal("0")),
)


def gcp_export(rng: random.Random) -> list[dict[str, str]]:
    """Monthly lines of the second account: usage with credits, tax, one adjustment."""
    rows = []

    def add(month: str, cost_type: str, service: str, service_id: str, sku: str, project: tuple[str, str] | None,
            labels: dict | None, cost: Decimal, credits: Decimal, usage_amount: Decimal | None, unit: str) -> None:
        start, end = month_bounds(month)
        rows.append({
            "billing_account_id": GCP_BILLING_ACCOUNT_ID,
            "invoice_month": month.replace("-", ""),
            "cost_type": cost_type,
            "service_id": service_id,
            "service_description": service,
            "sku_id": f"SKU-{service_id}-{sku.upper().replace(' ', '-')}",
            "sku_description": sku,
            "usage_start_time": iso(start),
            "usage_end_time": iso(end),
            "project_id": project[0] if project else "",
            "project_name": project[1] if project else "",
            "labels": json.dumps(labels, sort_keys=True, separators=(",", ":")) if labels else "",
            "location_region": REGION[0],
            "cost": money(cost),
            "cost_at_list": money(cost),
            "credits_amount": money(credits),
            "currency": CURRENCY,
            "usage_amount": "" if usage_amount is None else money(usage_amount),
            "usage_unit": unit,
        })

    for month in MONTHS:
        net = ZERO
        for service, service_id, sku, project, labels, unit, base, credit_share in GCP_USAGE:
            cost = Decimal(base + rng.randint(0, 20)).quantize(CENT)
            credits = (cost * credit_share).quantize(CENT, ROUND_HALF_UP)
            add(month, "regular", service, service_id, sku, project, labels, cost, credits,
                Decimal(rng.randint(10, 99)), unit)
            net += cost + credits
        tax = (net * Decimal("0.05")).quantize(CENT, ROUND_HALF_UP)
        add(month, "tax", "Tax", "SVC-TAX", "Sales tax", None, None, tax, ZERO, None, "")
    add("2026-11", "adjustment", "BigQuery", "SVC-BQ", "Analysis", ("proj-sample-analytics", "Sample Analytics"),
        {"business_unit": "NorthData"}, Decimal("-5.00"), ZERO, None, "")
    return rows


def money(value: Decimal) -> str:
    return format(value, "f")


def iso(day: date) -> str:
    return f"{day.isoformat()}T00:00:00Z"


def month_bounds(month: str) -> tuple[date, date]:
    year, mon = (int(p) for p in month.split("-"))
    start = date(year, mon, 1)
    return start, start + timedelta(days=monthrange(year, mon)[1])


class Writer:
    def __init__(self) -> None:
        self.rows: list[dict[str, str]] = []
        self.budget_base: dict[tuple[str, str], Decimal] = defaultdict(Decimal)

    def add(self, *, month: str, record_type: str, charge_start: date, charge_end: date,
            service: tuple[str, str, str], sub_account: tuple[str, str] | None, tags: dict | None,
            category: str = "Usage", charge_class: str = "", frequency: str = "Usage-Based",
            description: str = "", billed: Decimal, effective: Decimal, list_cost: Decimal,
            contracted: Decimal, list_price: Decimal | None = None, contracted_price: Decimal | None = None,
            pricing_qty: Decimal | None = None, consumed_qty: Decimal | None = None, unit: str = "",
            resource: tuple[str, str] | None = None, commitment_status: str = "",
            commitment_id: str = "", sku: str = "", budget_department: str | None = None,
            budget_amount: Decimal | None = None) -> None:
        billing_start, billing_end = month_bounds(month)
        line_id = f"L{len(self.rows) + 1:06d}"
        self.rows.append({
            "BillingAccountId": BILLING_ACCOUNT_ID,
            "BillingAccountName": BILLING_ACCOUNT_NAME,
            "BillingCurrency": CURRENCY,
            "BillingPeriodStart": iso(billing_start),
            "BillingPeriodEnd": iso(billing_end),
            "ChargeCategory": category,
            "ChargeClass": charge_class,
            "ChargeDescription": description or f"{service[0]} {record_type.replace('_', ' ')}",
            "ChargeFrequency": frequency,
            "ChargePeriodStart": iso(charge_start),
            "ChargePeriodEnd": iso(charge_end),
            "CommitmentDiscountId": commitment_id,
            "CommitmentDiscountStatus": commitment_status,
            "ConsumedQuantity": "" if consumed_qty is None else money(consumed_qty),
            "ConsumedUnit": unit if consumed_qty is not None else "",
            "ContractedCost": money(contracted),
            "ContractedUnitPrice": "" if contracted_price is None else money(contracted_price),
            "BilledCost": money(billed),
            "EffectiveCost": money(effective),
            "InvoiceId": f"INV-SAMPLE-{month.replace('-', '')}",
            "InvoiceIssuerName": PROVIDER,
            "ListCost": money(list_cost),
            "ListUnitPrice": "" if list_price is None else money(list_price),
            "PricingQuantity": "" if pricing_qty is None else money(pricing_qty),
            "PricingUnit": unit if pricing_qty is not None else "",
            "ProviderName": PROVIDER,
            "PublisherName": PROVIDER,
            "RegionId": REGION[0],
            "RegionName": REGION[1],
            "ResourceId": resource[0] if resource else "",
            "ResourceName": resource[1] if resource else "",
            "ServiceCategory": service[1],
            "ServiceName": service[0],
            "ServiceSubcategory": service[2],
            "SkuId": sku,
            "SubAccountId": sub_account[0] if sub_account else "",
            "SubAccountName": sub_account[1] if sub_account else "",
            "Tags": json.dumps(tags, sort_keys=True, separators=(",", ":")) if tags else "",
            "x_LineId": line_id,
            "x_RecordType": record_type,
        })
        if budget_department:
            self.budget_base[(budget_department, month)] += effective if budget_amount is None else budget_amount


def usage(w: Writer, month: str, day: date, department: str, qty: int, record_type: str,
          base_qty: int | None = None) -> None:
    service, cat, sub, acct_id, acct_name, tags, unit, lp, cp, *_ = DAILY[department]
    list_price, contracted_price = Decimal(lp), Decimal(cp)
    q = Decimal(qty)
    contracted = contracted_price * q
    base = contracted_price * Decimal(qty if base_qty is None else base_qty)
    w.add(month=month, record_type=record_type, charge_start=day, charge_end=day + timedelta(days=1),
          service=(service, cat, sub), sub_account=(acct_id, acct_name), tags=tags,
          billed=contracted, effective=contracted, list_cost=list_price * q, contracted=contracted,
          list_price=list_price, contracted_price=contracted_price, pricing_qty=q, consumed_qty=q, unit=unit,
          resource=(f"projects/{acct_id}/resources/{department.lower()}-main", f"{department.lower()}-main"),
          sku=f"SKU-{service.upper().replace(' ', '-')}", budget_department=department, budget_amount=base)


def generate(rng: random.Random) -> tuple[list[dict[str, str]], list[dict[str, str]], dict]:
    w = Writer()
    for month in MONTHS:
        start, end = month_bounds(month)
        # 1, 2 (Data uses a negotiated rate), 12: daily usage per department.
        day = start
        while day < end:
            for department, spec in DAILY.items():
                base_qty, spread = spec[9], spec[10]
                qty = base_qty + rng.randint(-spread, spread)
                record = "usage_negotiated" if spec[7] != spec[8] else "usage_on_demand"
                if department == "Marketing" and day >= MARKETING_SURGE_FROM:
                    usage(w, month, day, department, qty * 2, "usage_anomaly_surge", base_qty=qty)
                elif department == "SRE" and day == SRE_SPIKE_DAY:
                    usage(w, month, day, department, qty * 6, "usage_anomaly_spike", base_qty=qty)
                else:
                    usage(w, month, day, department, qty, record)
            day += timedelta(days=1)

        ce = ("Compute Engine", "Compute", "Virtual Machines")
        ml_acct = ("proj-sample-ml", "Sample ML")
        ai_tags = {"business_unit": "NorthAI"}
        vm = ("projects/proj-sample-ml/instances/train-01", "train-01")
        # 3, 4, 5, 6: commitment purchase, covered usage, unused remainder; EC sum = BC sum = fee.
        used_hours = Decimal(COMMITMENT_USED_HOURS[month])
        used_ec = used_hours * COMMITMENT_LIST_PRICE * COMMITMENT_FEE / (Decimal(600) * COMMITMENT_LIST_PRICE)
        used_ec = used_ec.quantize(CENT, ROUND_HALF_UP)
        unused_ec = COMMITMENT_FEE - used_ec
        w.add(month=month, record_type="commitment_purchase", charge_start=start, charge_end=end, service=ce,
              sub_account=ml_acct, tags=ai_tags, category="Purchase", frequency="Recurring",
              description="Committed use discount, monthly fee", billed=COMMITMENT_FEE, effective=ZERO,
              list_cost=COMMITMENT_FEE, contracted=COMMITMENT_FEE, pricing_qty=Decimal(1), unit="Commitment",
              commitment_id=COMMITMENT_ID, sku="SKU-CUD-FEE", budget_department="AI")
        covered_list = used_hours * COMMITMENT_LIST_PRICE
        w.add(month=month, record_type="usage_commitment_used", charge_start=start, charge_end=end, service=ce,
              sub_account=ml_acct, tags=ai_tags, billed=ZERO, effective=used_ec, list_cost=covered_list,
              contracted=covered_list, list_price=COMMITMENT_LIST_PRICE, contracted_price=COMMITMENT_LIST_PRICE,
              pricing_qty=used_hours, consumed_qty=used_hours, unit="Hours", resource=vm,
              commitment_status="Used", commitment_id=COMMITMENT_ID, sku="SKU-COMPUTE-ENGINE",
              budget_department="AI")
        w.add(month=month, record_type="commitment_unused", charge_start=start, charge_end=end, service=ce,
              sub_account=ml_acct, tags=ai_tags, description="Committed use discount, unused portion",
              billed=ZERO, effective=unused_ec, list_cost=ZERO, contracted=ZERO,
              commitment_status="Unused", commitment_id=COMMITMENT_ID, sku="SKU-CUD-FEE",
              budget_department="AI")
        # 11: the same VM's hours above the commitment, on demand, as a separate row.
        uncovered = Decimal(UNCOVERED_HOURS) * COMMITMENT_LIST_PRICE
        w.add(month=month, record_type="usage_partly_covered", charge_start=start, charge_end=end, service=ce,
              sub_account=ml_acct, tags=ai_tags, billed=uncovered, effective=uncovered, list_cost=uncovered,
              contracted=uncovered, list_price=COMMITMENT_LIST_PRICE, contracted_price=COMMITMENT_LIST_PRICE,
              pricing_qty=Decimal(UNCOVERED_HOURS), consumed_qty=Decimal(UNCOVERED_HOURS), unit="Hours",
              resource=vm, sku="SKU-COMPUTE-ENGINE", budget_department="AI")

        # 12: shared networking (no tags) and untagged usage in an unowned project.
        shared = Decimal(110 + rng.randint(0, 20))
        w.add(month=month, record_type="usage_shared", charge_start=start, charge_end=end,
              service=("Cloud Load Balancing", "Networking", "Load Balancing"),
              sub_account=("proj-sample-shared", "Sample Shared"), tags=None, billed=shared, effective=shared,
              list_cost=shared, contracted=shared, list_price=Decimal("1.00"), contracted_price=Decimal("1.00"),
              pricing_qty=shared, consumed_qty=shared, unit="Rule-Hours",
              resource=("projects/proj-sample-shared/lb/edge-01", "edge-01"), sku="SKU-LOAD-BALANCING")
        untagged = Decimal(40 + rng.randint(0, 10))
        w.add(month=month, record_type="usage_untagged", charge_start=start, charge_end=end, service=ce,
              sub_account=("proj-sample-sandbox", "Sample Sandbox"), tags=None, billed=untagged,
              effective=untagged, list_cost=untagged, contracted=untagged, list_price=Decimal("0.50"),
              contracted_price=Decimal("0.50"), pricing_qty=untagged * 2, consumed_qty=untagged * 2,
              unit="Hours", resource=None, sku="SKU-COMPUTE-ENGINE")

        # 7: credit, negative, all four costs equal.
        credit = Decimal("-25.00")
        w.add(month=month, record_type="credit", charge_start=start, charge_end=end, service=ce,
              sub_account=("proj-sample-eng", "Sample Engineering"), tags={"business_unit": "SouthEngineering"},
              category="Credit", frequency="One-Time", description="Promotional credit", billed=credit,
              effective=credit, list_cost=credit, contracted=credit, budget_department="Engineering")

        # 8: tax on the month's billed usage, no quantity, not tied to a sub-account.
        taxable = sum((Decimal(r["BilledCost"]) for r in w.rows
                       if r["BillingPeriodStart"] == iso(start) and r["ChargeCategory"] in ("Usage", "Purchase")),
                      ZERO)
        tax = (taxable * Decimal("0.05")).quantize(CENT, ROUND_HALF_UP)
        w.add(month=month, record_type="tax", charge_start=start, charge_end=end,
              service=("Tax", "Other", "Other"), sub_account=None, tags=None, category="Tax",
              frequency="Recurring", description="Sales tax", billed=tax, effective=tax, list_cost=tax,
              contracted=tax)

    # 9: correction in the 2026-10 billing period for a 2026-09 charge (closed period).
    w.add(month="2026-10", record_type="correction", charge_start=date(2026, 9, 20),
          charge_end=date(2026, 9, 21), service=("Compute Engine", "Compute", "Virtual Machines"),
          sub_account=("proj-sample-eng", "Sample Engineering"), tags={"business_unit": "SouthEngineering"},
          charge_class="Correction", frequency="One-Time", description="Refund for over-billed September usage",
          billed=Decimal("-40.00"), effective=Decimal("-40.00"), list_cost=Decimal("-40.00"),
          contracted=Decimal("-40.00"), resource=("projects/proj-sample-eng/resources/engineering-main",
                                                  "engineering-main"))
    # 10: adjustment (service-level credit) in 2026-11.
    w.add(month="2026-11", record_type="adjustment", charge_start=date(2026, 11, 1), charge_end=date(2026, 12, 1),
          service=("Cloud Storage", "Storage", "Object Storage"), sub_account=("proj-sample-data", "Sample Data"),
          tags={"business_unit": "NorthData"}, category="Adjustment", frequency="One-Time",
          description="Service level agreement adjustment", billed=Decimal("-15.00"), effective=Decimal("-15.00"),
          list_cost=Decimal("-15.00"), contracted=Decimal("-15.00"), budget_department="Data")
    # 12: two distinct lines that are equal in every column except x_LineId (must both be kept).
    for _ in range(2):
        w.add(month="2026-11", record_type="usage_equal_amount", charge_start=date(2026, 11, 5),
              charge_end=date(2026, 11, 6), service=("Cloud Storage", "Storage", "Object Storage"),
              sub_account=("proj-sample-data", "Sample Data"), tags={"business_unit": "NorthData"},
              billed=Decimal("18.00"), effective=Decimal("18.00"), list_cost=Decimal("18.00"),
              contracted=Decimal("18.00"), list_price=Decimal("0.020"), contracted_price=Decimal("0.020"),
              pricing_qty=Decimal(900), consumed_qty=Decimal(900), unit="GiB-Days",
              resource=("projects/proj-sample-data/buckets/archive", "archive"), sku="SKU-CLOUD-STORAGE",
              budget_department="Data")

    anomalies = {
        "seed": SEED,
        "anomalies": [
            {"type": "budget_overrun", "department": "Marketing", "month": "2026-11",
             "detail": f"Cloud Run quantity doubled from {MARKETING_SURGE_FROM.isoformat()} to month end"},
            {"type": "daily_spike", "department": "SRE", "date": SRE_SPIKE_DAY.isoformat(),
             "detail": "Compute Engine quantity x6 on one day"},
        ],
        "not_anomalies": [
            {"type": "correction", "department": "Engineering", "billing_month": "2026-10",
             "detail": "ChargeClass Correction for a 2026-09 charge: not a 2026-10 variance"},
        ],
    }
    return w.rows, w.budget_base, anomalies


# business_unit label of the GCP export -> department (the allocation rules match the suffix)
GCP_LABEL_DEPARTMENT = {"NorthData": "Data", "SouthEngineering": "Engineering"}


def budgets(budget_base: dict[tuple[str, str], Decimal], focus_rows: list[dict[str, str]],
            gcp_rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """13: budget = 105% of each department's expected monthly cost, mean over months, rounded up to 10.

    Expected cost = the department's baseline FOCUS cost (anomalies removed) + its GCP export usage net of
    credits + its proportional share of the month's shared pool (as the allocation spreads it). This is the
    plan the synthetic organisation would have written; only the injected anomalies should exceed it.
    """
    base = defaultdict(Decimal, budget_base)
    for row in gcp_rows:
        department = GCP_LABEL_DEPARTMENT.get(json.loads(row["labels"]).get("business_unit", "")) \
            if row["labels"] else None
        if department and row["cost_type"] == "regular":
            month = f"{row['invoice_month'][:4]}-{row['invoice_month'][4:]}"
            base[(department, month)] += Decimal(row["cost"]) + Decimal(row["credits_amount"])
    pool = defaultdict(Decimal)
    for row in focus_rows:
        if row["x_RecordType"] == "usage_shared":
            pool[row["BillingPeriodStart"][:7]] += Decimal(row["EffectiveCost"])
    for month in MONTHS:
        month_base = sum((base[(d, month)] for d in DAILY), ZERO)
        shares = {d: pool[month] * base[(d, month)] / month_base for d in DAILY}
        for department, share in shares.items():
            base[(department, month)] += share
    rows = []
    for department in sorted(DAILY):
        mean = sum(base[(department, m)] for m in MONTHS) / len(MONTHS)
        budget = (mean * Decimal("1.05") / 10).quantize(Decimal(1), ROUND_CEILING) * 10
        rows += [{"department": department, "month": m, "budget_usd": money(budget.quantize(CENT))} for m in MONTHS]
    return rows


def write(out_dir: Path) -> list[Path]:
    rows, budget_base, anomalies = generate(random.Random(SEED))
    gcp_rows = gcp_export(random.Random(SEED + 1))  # own stream: the FOCUS file does not change with it
    budget_rows = budgets(budget_base, rows, gcp_rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [out_dir / "focus_billing.csv", out_dir / "budget.csv", out_dir / "known_anomalies.json",
             out_dir / "gcp_billing_export.csv", out_dir / "focus_metadata.json"]
    with paths[0].open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with paths[3].open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=GCP_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(gcp_rows)
    with paths[1].open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["department", "month", "budget_usd"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(budget_rows)
    paths[2].write_text(json.dumps(anomalies, indent=2) + "\n", encoding="utf-8")
    paths[4].write_text(json.dumps(FOCUS_METADATA, indent=2) + "\n", encoding="utf-8")
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description="Write the synthetic sample data (deterministic).")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "data" / "sample")
    args = ap.parse_args()
    for path in write(args.out):
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
