"""Generate 12 months of synthetic billing history from the FOCUS sample.

What is real and what is synthetic
----------------------------------
* REAL (from the FinOps Foundation FOCUS 1.0 sample): the schema and the
  dimensions -- providers, billing/sub-accounts, services, service categories,
  regions, SKUs and the (messy) tag sets.
* SYNTHETIC (this script): every cost amount, the daily time series for
  2025-12 .. 2026-11, a Google Cloud billing export in GCP-native format
  (the FOCUS 1.0 sample has no GCP rows), the department budget, and five
  injected anomalies that serve as the "known answers" for testing.

The random seed is fixed, so the output is byte-for-byte reproducible.

Outputs
-------
data/synthetic/focus_billing.parquet     FOCUS-format daily cost lines (AWS, Azure, OCI)
data/synthetic/gcp_billing_export.parquet GCP standard-export format (flattened) daily lines
data/budget.csv                          department x month budget
data/synthetic/known_anomalies.json      ground truth for tests/test_known_anomalies.py

Usage: python scripts/synthesize_history.py [--sample data/raw/focus_sample_10000.csv]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finops_reporter import allocate  # noqa: E402
from finops_reporter.config import allocation_rules  # noqa: E402

SEED = 20261130
FIRST_MONTH = date(2025, 12, 1)
N_MONTHS = 12
REPORT_MONTH = "2026-11"
BUDGET_MONTHS = N_MONTHS + 1          # also budget the month after the last one

# Target share of total monthly spend (before anomalies). Gives a realistic
# mid-size company profile instead of whatever the anonymized sample implies.
TARGET_MONTHLY_TOTAL = 240_000.0
DEPARTMENT_SHARE = {
    "Data": 0.19, "Engineering": 0.17, "AI": 0.07, "SRE": 0.09,
    "Architecture": 0.06, "IT": 0.06, "Procurement": 0.04, "Design": 0.04,
    "Finance": 0.03, "Marketing": 0.03, "Shared": 0.07, "Unallocated": 0.025,
}
GCP_SHARE = 0.145  # rest of the total; AI's GCP project makes AI a top-5 department
MAX_TEMPLATES_PER_DEPT = 30

CATEGORY_WEIGHT = {
    "Compute": 3.0, "Databases": 2.5, "AI and Machine Learning": 3.0, "Analytics": 2.0,
    "Storage": 1.6, "Networking": 1.0, "Other": 0.8, "Web": 0.8, "Integration": 0.5,
    "Management and Governance": 0.6, "Security": 0.6, "Identity": 0.2,
}
# Department-specific service mix (multiplies CATEGORY_WEIGHT): Engineering
# runs a database-heavy estate, Data is storage-heavy.
DEPT_CATEGORY_TILT = {("Engineering", "Databases"): 6.0, ("Data", "Storage"): 2.0}
MONTHLY_GROWTH = {"Compute": 0.008, "AI and Machine Learning": 0.02, "Storage": 0.015,
                  "Analytics": 0.012, "Databases": 0.006}
DEFAULT_GROWTH = 0.005
WEEKEND_FACTOR = {"Compute": 0.78, "AI and Machine Learning": 0.7, "Analytics": 0.6,
                  "Databases": 0.92}
NOISE_SIGMA = 0.06

# Every FOCUS 1.0 column, in the order of the FinOps Foundation sample.
FOCUS_COLUMNS = [
    "AvailabilityZone", "BilledCost", "BillingAccountId", "BillingAccountName", "BillingCurrency",
    "BillingPeriodEnd", "BillingPeriodStart", "ChargeCategory", "ChargeClass", "ChargeDescription",
    "ChargeFrequency", "ChargePeriodEnd", "ChargePeriodStart", "CommitmentDiscountCategory",
    "CommitmentDiscountId", "CommitmentDiscountName", "CommitmentDiscountStatus",
    "CommitmentDiscountType", "ConsumedQuantity", "ConsumedUnit", "ContractedCost",
    "ContractedUnitPrice", "EffectiveCost", "InvoiceIssuerName", "ListCost", "ListUnitPrice",
    "PricingCategory", "PricingQuantity", "PricingUnit", "ProviderName", "PublisherName",
    "RegionId", "RegionName", "ResourceId", "ResourceName", "ResourceType", "ServiceCategory",
    "ServiceName", "SkuId", "SkuPriceId", "SubAccountId", "SubAccountName", "Tags",
]

# A synthetic Google Cloud estate, in GCP-native terms (projects + labels).
GCP_PROJECTS = [
    # project_id, project_name, labels, [(service, sku, category, weight, unit)]
    ("ml-training-prod", "ML Training Prod",
     {"business_unit": "SeattleAI", "environment": "prod", "application": "ForecastLM"},
     [("Vertex AI", "Custom Training: A100 GPU", "AI and Machine Learning", 5.0, "hour"),
      ("Compute Engine", "Nvidia L4 GPU running in Americas", "Compute", 2.0, "hour"),
      ("Cloud Storage", "Standard Storage US Multi-region", "Storage", 0.6, "gibibyte month")]),
    ("analytics-warehouse", "Analytics Warehouse",
     {"business_unit": "AustinData", "environment": "prod", "application": "Lakehouse"},
     [("BigQuery", "Analysis (on-demand)", "Analytics", 3.0, "tebibyte"),
      ("BigQuery", "Active Logical Storage", "Storage", 1.2, "gibibyte month"),
      ("Cloud Storage", "Standard Storage US Multi-region", "Storage", 0.8, "gibibyte month")]),
    ("web-platform-prod", "Web Platform Prod",
     {"business_unit": "DenverEngineering", "environment": "prod", "application": "Storefront"},
     [("Kubernetes Engine", "Autopilot Pod mCPU Requests", "Compute", 2.2, "hour"),
      ("Cloud SQL", "Cloud SQL for PostgreSQL: Enterprise vCPU", "Databases", 8.0, "hour"),
      ("Compute Engine", "E2 Instance Core running in Americas", "Compute", 1.0, "hour")]),
    ("marketing-site", "Marketing Site",
     {"cost_department": "Marketing", "environment": "prod"},
     [("Cloud Run", "CPU Allocation Time", "Compute", 0.5, "vCPU-second")]),
    ("shared-vpc-host", "Shared VPC Host", {},
     [("Networking", "Cloud NAT Gateway uptime", "Networking", 0.8, "hour"),
      ("Cloud Logging", "Log Volume", "Management and Governance", 0.4, "gibibyte")]),
    ("sandbox-legacy", "Sandbox Legacy", {},
     [("Compute Engine", "N1 Predefined Instance Core", "Compute", 0.25, "hour")]),
]
GCP_BILLING_ACCOUNT = "01A2B3-C4D5E6-F7A8B9"


@dataclass(frozen=True)
class Anomaly:
    id: str
    kind: str                 # over_budget | under_budget | unallocated | daily_spike
    department: str
    month: str
    description: str
    day: str | None = None


ANOMALIES = [
    Anomaly("A1_ai_training_spike", "over_budget", "AI", REPORT_MONTH,
            "Vertex AI training and GPU compute in project ml-training-prod ran at ~2.2x the "
            "usual level for the whole month (large model retraining)."),
    Anomaly("A2_data_storage_growth", "over_budget", "Data", REPORT_MONTH,
            "Storage-category spend for Data (S3/Blob/GCS/BigQuery storage) stepped up ~2.6x "
            "from 1 Nov (retention policy change)."),
    Anomaly("A3_engineering_db_decommission", "under_budget", "Engineering", REPORT_MONTH,
            "Engineering database spend (mainly Cloud SQL in web-platform-prod) dropped ~90% "
            "after a legacy cluster was decommissioned (favorable variance)."),
    Anomaly("A4_untagged_campaign_project", "unallocated", "Unallocated", REPORT_MONTH,
            "A new GCP project promo-campaign-2026 with no labels started spending in Nov, "
            "pushing unallocated cost above the 5% threshold."),
    Anomaly("A5_it_runaway_job", "daily_spike", "IT", REPORT_MONTH,
            "A runaway IT batch job on 2026-11-17 cost ~$9k in a single day.",
            day="2026-11-17"),
]


def month_starts() -> list[date]:
    out, d = [], FIRST_MONTH
    for _ in range(N_MONTHS):
        out.append(d)
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def stable_hash(*parts: object) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def normalize_tags(raw: object) -> str:
    """Keep the tag JSON as-is (messy keys included) but canonicalize ordering."""
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return "{}"
    try:
        tags = json.loads(raw)
    except (TypeError, ValueError):
        return "{}"
    return json.dumps(tags, sort_keys=True)


def rule_view(tags_json: str, cfg: dict) -> dict:
    """Extract normalized tag columns in Python, mirroring staging SQL."""
    tags = json.loads(tags_json)
    out = {}
    for key, variants in cfg["tag_keys"].items():
        val = None
        for v in variants:
            x = tags.get(v)
            if x is not None and str(x).strip() != "":
                val = str(x).strip()
                break
        out[allocate.tag_column(key)] = val
    return out


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #
def build_focus_templates(sample: pd.DataFrame, cfg: dict, rng: np.random.Generator) -> pd.DataFrame:
    df = sample[sample["ChargeCategory"] == "Usage"].copy()
    df["Tags"] = df["Tags"].map(normalize_tags)
    keys = ["ProviderName", "PublisherName", "InvoiceIssuerName", "BillingAccountId",
            "BillingAccountName", "SubAccountId", "SubAccountName", "ServiceName",
            "ServiceCategory", "RegionId", "RegionName", "Tags"]
    for k in keys:
        df[k] = df[k].fillna("")
    agg = (df.groupby(keys, as_index=False)
             .agg(n=("Id", "size"), SkuId=("SkuId", "first"), SkuPriceId=("SkuPriceId", "first"),
                  ResourceId=("ResourceId", "first"), ResourceName=("ResourceName", "first"),
                  ResourceType=("ResourceType", "first"),
                  ChargeDescription=("ChargeDescription", "first"),
                  PricingUnit=("PricingUnit", "first"), ConsumedUnit=("ConsumedUnit", "first")))
    rules = allocate.parse_rules(cfg)
    depts = []
    for rec in agg.to_dict("records"):
        row = {"provider_name": rec["ProviderName"], "sub_account_id": rec["SubAccountId"],
               "sub_account_name": rec["SubAccountName"], "service_name": rec["ServiceName"],
               "service_category": rec["ServiceCategory"], "charge_category": "Usage",
               "region_id": rec["RegionId"] or None}
        row.update(rule_view(rec["Tags"], cfg))
        depts.append(allocate.assign_department(row, rules, cfg["unallocated_label"])[0])
    agg["department"] = depts
    # Stratified pick: the most common line shapes of each department.
    agg = agg.sort_values(["department", "n", "ServiceName"], ascending=[True, False, True])
    picked = agg.groupby("department", group_keys=False).head(MAX_TEMPLATES_PER_DEPT).copy()
    picked["weight"] = [
        CATEGORY_WEIGHT.get(c, 0.8) * DEPT_CATEGORY_TILT.get((d, c), 1.0) * float(rng.lognormal(0.0, 0.9))
        for c, d in zip(picked["ServiceCategory"], picked["department"])
    ]
    # Scale weights so each department hits its target share of the FOCUS part.
    focus_total = TARGET_MONTHLY_TOTAL * (1 - GCP_SHARE)
    share_sum = sum(DEPARTMENT_SHARE[d] for d in picked["department"].unique())
    picked["monthly_base"] = 0.0
    for dept, g in picked.groupby("department"):
        target = focus_total * DEPARTMENT_SHARE[dept] / share_sum
        picked.loc[g.index, "monthly_base"] = g["weight"] / g["weight"].sum() * target
    picked["source"] = "focus"
    return picked.reset_index(drop=True)


def build_gcp_templates(rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    for pid, pname, labels, services in GCP_PROJECTS:
        for service, sku, category, weight, unit in services:
            rows.append({"project_id": pid, "project_name": pname,
                         "labels": json.dumps(labels, sort_keys=True), "service": service,
                         "sku": sku, "category": category, "unit": unit,
                         "weight": weight * float(rng.lognormal(0.0, 0.15))})
    df = pd.DataFrame(rows)
    df["monthly_base"] = df["weight"] / df["weight"].sum() * TARGET_MONTHLY_TOTAL * GCP_SHARE
    df["source"] = "gcp"
    return df


# --------------------------------------------------------------------------- #
# Time series
# --------------------------------------------------------------------------- #
def daily_multiplier(category: str, d: date, month_idx: int, rng: np.random.Generator) -> float:
    growth = (1 + MONTHLY_GROWTH.get(category, DEFAULT_GROWTH)) ** month_idx
    weekend = WEEKEND_FACTOR.get(category, 1.0) if d.weekday() >= 5 else 1.0
    holiday = 0.85 if (d.month == 12 and d.day >= 22) else 1.0
    noise = float(rng.lognormal(0.0, NOISE_SIGMA))
    return growth * weekend * holiday * noise


def anomaly_multiplier(source: str, rec: dict, dept: str, category: str, d: date) -> float:
    m = d.strftime("%Y-%m")
    if m != REPORT_MONTH:
        return 1.0
    # A1: AI retraining on GCP
    if source == "gcp" and rec["project_id"] == "ml-training-prod" and category in (
            "AI and Machine Learning", "Compute"):
        return 2.2
    # A2: Data storage step-up
    if dept == "Data" and category == "Storage":
        return 2.6
    # A3: Engineering database decommission
    if dept == "Engineering" and category == "Databases":
        return 0.1
    # A5: IT runaway job, one day
    if dept == "IT" and category == "Compute" and d == date(2026, 11, 17):
        return 22.0
    return 1.0


def generate(sample_path: Path, out_dir: Path, budget_path: Path) -> dict:
    rng = np.random.default_rng(SEED)
    cfg = allocation_rules()
    sample = pd.read_csv(sample_path, low_memory=False, na_values=["NULL"])
    focus_t = build_focus_templates(sample, cfg, rng)
    gcp_t = build_gcp_templates(rng)

    # Department of every GCP template (same rules as everything else).
    rules = allocate.parse_rules(cfg)
    gcp_depts = []
    for rec in gcp_t.to_dict("records"):
        row = {"provider_name": "Google Cloud", "sub_account_id": rec["project_id"],
               "sub_account_name": rec["project_name"], "service_name": rec["service"],
               "service_category": rec["category"], "charge_category": "Usage", "region_id": "us-central1"}
        row.update(rule_view(rec["labels"], cfg))
        gcp_depts.append(allocate.assign_department(row, rules, cfg["unallocated_label"])[0])
    gcp_t["department"] = gcp_depts

    # IT needs enough daily compute for the A5 spike to be visible but realistic.
    focus_rows, gcp_rows = [], []
    clean_month_dept: dict[tuple[str, str], float] = {}

    months = month_starts()
    for mi, m0 in enumerate(months):
        m1 = next_month(m0)
        days = [m0 + timedelta(days=i) for i in range((m1 - m0).days)]
        ndays = len(days)
        bp_start, bp_end = f"{m0} 00:00:00", f"{m1} 00:00:00"
        for rec in focus_t.to_dict("records"):
            cat, dept = rec["ServiceCategory"], rec["department"]
            for d in days:
                clean = rec["monthly_base"] / ndays * daily_multiplier(cat, d, mi, rng)
                cost = clean * anomaly_multiplier("focus", rec, dept, cat, d)
                key = (d.strftime("%Y-%m"), dept)
                clean_month_dept[key] = clean_month_dept.get(key, 0.0) + clean
                list_cost = cost * 1.18
                qty = round(cost * 10, 6)
                focus_rows.append({
                    "AvailabilityZone": None,
                    "BillingAccountId": rec["BillingAccountId"], "BillingAccountName": rec["BillingAccountName"],
                    "BillingCurrency": "USD", "BillingPeriodStart": bp_start, "BillingPeriodEnd": bp_end,
                    "ChargeCategory": "Usage", "ChargeClass": None, "ChargeDescription": rec["ChargeDescription"],
                    "ChargeFrequency": "Usage-Based",
                    "ChargePeriodStart": f"{d} 00:00:00", "ChargePeriodEnd": f"{d + timedelta(days=1)} 00:00:00",
                    "CommitmentDiscountCategory": None, "CommitmentDiscountId": None,
                    "CommitmentDiscountName": None, "CommitmentDiscountStatus": None,
                    "CommitmentDiscountType": None,
                    "ConsumedQuantity": qty, "ConsumedUnit": rec["ConsumedUnit"],
                    "ContractedCost": round(cost, 6), "ContractedUnitPrice": 0.1,
                    "BilledCost": round(cost, 6), "EffectiveCost": round(cost, 6),
                    "ListCost": round(list_cost, 6), "ListUnitPrice": 0.118,
                    "InvoiceIssuerName": rec["InvoiceIssuerName"], "ProviderName": rec["ProviderName"],
                    "PublisherName": rec["PublisherName"], "PricingCategory": "Standard",
                    "PricingQuantity": qty, "PricingUnit": rec["PricingUnit"],
                    "RegionId": rec["RegionId"] or None, "RegionName": rec["RegionName"] or None,
                    "ResourceId": rec["ResourceId"], "ResourceName": rec["ResourceName"],
                    "ResourceType": rec["ResourceType"], "ServiceCategory": cat, "ServiceName": rec["ServiceName"],
                    "SkuId": rec["SkuId"], "SkuPriceId": rec["SkuPriceId"], "SubAccountId": rec["SubAccountId"],
                    "SubAccountName": rec["SubAccountName"], "Tags": rec["Tags"],
                })
        for rec in gcp_t.to_dict("records"):
            cat, dept = rec["category"], rec["department"]
            for d in days:
                clean = rec["monthly_base"] / ndays * daily_multiplier(cat, d, mi, rng)
                cost = clean * anomaly_multiplier("gcp", rec, dept, cat, d)
                key = (d.strftime("%Y-%m"), dept)
                clean_month_dept[key] = clean_month_dept.get(key, 0.0) + clean
                gcp_rows.append(gcp_row(rec, d, m0, cost))
        # A4: new untagged project, only in the report month
        if m0.strftime("%Y-%m") == REPORT_MONTH:
            rec = {"project_id": "promo-campaign-2026", "project_name": "Promo Campaign 2026",
                   "labels": "{}", "service": "Compute Engine",
                   "sku": "C3 Instance Core running in Americas", "category": "Compute", "unit": "hour"}
            for d in days:
                if d >= date(2026, 11, 4):
                    gcp_rows.append(gcp_row(rec, d, m0, 16_000 / 27 * float(rng.lognormal(0, 0.05))))

    focus_df = pd.DataFrame(focus_rows, columns=FOCUS_COLUMNS)
    gcp_df = pd.DataFrame(gcp_rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    focus_df.to_parquet(out_dir / "focus_billing.parquet", index=False)
    gcp_df.to_parquet(out_dir / "gcp_billing_export.parquet", index=False)

    budget = build_budget(clean_month_dept, cfg, rng)
    budget.to_csv(budget_path, index=False)

    truth = {
        "seed": SEED, "report_month": REPORT_MONTH,
        "months": [m.strftime("%Y-%m") for m in months],
        "anomalies": [a.__dict__ for a in ANOMALIES],
    }
    (out_dir / "known_anomalies.json").write_text(json.dumps(truth, indent=2) + "\n")
    return {"focus_rows": len(focus_df), "gcp_rows": len(gcp_df),
            "focus_templates": len(focus_t), "gcp_templates": len(gcp_t),
            "budget_rows": len(budget)}


def gcp_row(rec: dict, d: date, m0: date, cost: float) -> dict:
    """One line of a Cloud Billing standard export, with nested fields flattened."""
    credits = -0.05 * cost if rec["category"] == "Compute" else 0.0   # sustained use discount
    return {
        "billing_account_id": GCP_BILLING_ACCOUNT,
        "invoice_month": m0.strftime("%Y%m"),
        "cost_type": "regular",
        "service_id": stable_hash("svc", rec["service"])[:14].upper(),
        "service_description": rec["service"],
        "sku_id": stable_hash("sku", rec["sku"])[:14].upper(),
        "sku_description": rec["sku"],
        "usage_start_time": pd.Timestamp(d),
        "usage_end_time": pd.Timestamp(d + timedelta(days=1)),
        "project_id": rec["project_id"],
        "project_name": rec["project_name"],
        "labels": rec["labels"],
        "location_region": "us-central1",
        "cost": round(cost, 6),
        "cost_at_list": round(cost * 1.12, 6),
        "credits_amount": round(credits, 6),
        "currency": "USD",
        "usage_amount": round(cost * 3.0, 6),
        "usage_unit": rec["unit"],
    }


def build_budget(clean_month_dept: dict, cfg: dict, rng: np.random.Generator) -> pd.DataFrame:
    """Budget = trailing 6-month mean of the anomaly-free allocated cost x (1 + 5..10%)."""
    pool = cfg["shared_costs"]["pool"]
    unalloc = cfg["unallocated_label"]
    months = sorted({m for m, _ in clean_month_dept})
    allocated: dict[tuple[str, str], float] = {}
    for m in months:
        direct = {d: v for (mm, d), v in clean_month_dept.items() if mm == m}
        shared = direct.get(pool, 0.0)
        base = sum(v for d, v in direct.items() if d not in (pool, unalloc))
        for d, v in direct.items():
            if d in (pool, unalloc):
                continue
            allocated[(m, d)] = v + shared * v / base
    trailing = months[-7:-1]                       # the 6 months before the report month
    rows = []
    budget_months = [m.strftime("%Y-%m") for m in month_starts()]
    budget_months.append(next_month(month_starts()[-1]).strftime("%Y-%m"))
    for dept in cfg["departments"]:
        vals = [allocated.get((m, dept), 0.0) for m in trailing]
        mean = float(np.mean(vals))
        uplift = float(rng.uniform(0.05, 0.10))
        amount = round(mean * (1 + uplift), -2)    # budgets are set in round hundreds
        for bm in budget_months:
            rows.append({"department": dept, "month": bm, "budget_usd": amount,
                         "uplift_pct": round(uplift * 100, 1)})
    return pd.DataFrame(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sample", default=str(ROOT / "data" / "raw" / "focus_sample_10000.csv"))
    ap.add_argument("--out", default=str(ROOT / "data" / "synthetic"))
    ap.add_argument("--budget", default=str(ROOT / "data" / "budget.csv"))
    args = ap.parse_args(argv)
    sample = Path(args.sample)
    if not sample.exists():
        print(f"missing {sample}; run: python scripts/download_sample.py --dataset sample-10000", file=sys.stderr)
        return 1
    stats = generate(sample, Path(args.out), Path(args.budget))
    for k, v in stats.items():
        print(f"{k}: {v:,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
