"""Shared fixtures.

``tiny_wh``: an in-memory DuckDB warehouse loaded with a handful of lines whose
allocation and variance can be worked out by hand (see EXPECTED below).

``synthetic_wh``: the full 12-month synthetic dataset, built once per session.
Skipped when data/synthetic/ has not been generated
(python scripts/download_sample.py && python scripts/synthesize_history.py).
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from finops_reporter.config import SYNTH_DIR, DATA_DIR
from finops_reporter.load import load_all
from finops_reporter.models import build_models
from finops_reporter.warehouse import DuckDBWarehouse


def _focus(provider, sub, service, category, tags, month, cost, day=15):
    start = pd.Timestamp(f"{month}-01")
    end = start + pd.offsets.MonthBegin(1)
    charge = start + pd.Timedelta(days=day - 1)
    return {
        "BillingAccountId": "BA1", "BillingAccountName": "Test", "BillingCurrency": "USD",
        "BillingPeriodStart": start, "BillingPeriodEnd": end, "ChargeCategory": "Usage",
        "ChargeDescription": "test", "ChargeFrequency": "Usage-Based",
        "ChargePeriodStart": charge, "ChargePeriodEnd": charge + pd.Timedelta(days=1),
        "ConsumedQuantity": 1.0, "ConsumedUnit": "Hours", "ContractedCost": cost, "BilledCost": cost,
        "EffectiveCost": cost, "ListCost": cost * 1.2, "InvoiceIssuerName": provider,
        "ProviderName": provider, "PublisherName": provider, "PricingUnit": "Hours",
        "RegionId": "us-east-1", "RegionName": "US East", "ResourceId": f"res-{sub}-{service}",
        "ServiceCategory": category, "ServiceName": service, "SkuId": "SKU1",
        "SubAccountId": f"id-{sub}", "SubAccountName": sub, "Tags": json.dumps(tags),
    }


def _gcp(project, labels, service, month, cost, credits):
    start = pd.Timestamp(f"{month}-10")
    return {
        "billing_account_id": "GCP-BA", "invoice_month": month.replace("-", ""), "cost_type": "regular",
        "service_id": "S1", "service_description": service, "sku_id": "K1", "sku_description": "Training",
        "usage_start_time": start, "usage_end_time": start + pd.Timedelta(days=1),
        "project_id": project, "project_name": project, "labels": json.dumps(labels),
        "location_region": "us-central1", "cost": cost, "cost_at_list": cost, "credits_amount": credits,
        "currency": "USD", "usage_amount": 1.0, "usage_unit": "hour",
    }


def tiny_frames():
    focus = []
    for month, ai, data, net, unk, eng in [("2026-10", 100, 200, 30, 10, 50),
                                           ("2026-11", 150, 200, 35, 20, 40)]:
        focus += [
            _focus("AWS", "Acct A", "Amazon Elastic Compute Cloud", "Compute", {"business_unit": "TempeAI"}, month, ai),
            _focus("AWS", "Acct A", "Amazon Simple Storage Service", "Storage", {"business_unit": "PeoriaData"}, month, data),
            _focus("AWS", "Acct A", "Amazon Virtual Private Cloud", "Networking", {}, month, net),
            _focus("AWS", "Mystery", "Amazon Elastic Compute Cloud", "Compute", {}, month, unk),
            # leading-space key " org" must be normalized
            _focus("Microsoft", "Az1", "Virtual Machines", "Compute", {" org": "trey"}, month, eng),
        ]
    gcp = [_gcp("ml", {"business_unit": "SeattleAI"}, "Vertex AI", "2026-10", 40, 0.0),
           _gcp("ml", {"business_unit": "SeattleAI"}, "Vertex AI", "2026-11", 60, -10.0)]
    budget = pd.DataFrame([
        {"department": d, "month": m, "budget_usd": b}
        for m in ("2026-10", "2026-11")
        for d, b in (("AI", 180.0), ("Data", 220.0), ("Engineering", 60.0), ("SRE", 10.0))
    ])
    return pd.DataFrame(focus), pd.DataFrame(gcp), budget


# Worked by hand. Nov direct: AI 150+50=200, Data 200, Engineering 40, Shared 35,
# Unallocated 20. Shared spread over 440: AI and Data get 35*200/440, Eng 35*40/440.
EXPECTED = {
    "2026-11": {"AI": 200 + 35 * 200 / 440, "Data": 200 + 35 * 200 / 440,
                "Engineering": 40 + 35 * 40 / 440, "Unallocated": 20.0},
    "2026-10": {"AI": 140 + 30 * 140 / 390, "Data": 200 + 30 * 200 / 390,
                "Engineering": 50 + 30 * 50 / 390, "Unallocated": 10.0},
}


@pytest.fixture()
def tiny_wh(tmp_path: Path):
    focus, gcp, budget = tiny_frames()
    focus.to_parquet(tmp_path / "focus_billing.parquet", index=False)
    gcp.to_parquet(tmp_path / "gcp_billing_export.parquet", index=False)
    budget.to_csv(tmp_path / "budget.csv", index=False)
    wh = DuckDBWarehouse(":memory:")
    load_all(wh, "synthetic-demo", synth_dir=tmp_path, budget_path=tmp_path / "budget.csv")
    build_models(wh)
    yield wh
    wh.close()


def synthetic_available() -> bool:
    return (SYNTH_DIR / "focus_billing.parquet").exists() and (SYNTH_DIR / "gcp_billing_export.parquet").exists()


@pytest.fixture(scope="session")
def synthetic_wh(tmp_path_factory):
    if not synthetic_available():
        pytest.skip("synthetic data not generated; run scripts/download_sample.py and scripts/synthesize_history.py")
    path = tmp_path_factory.mktemp("wh") / "synthetic.duckdb"
    wh = DuckDBWarehouse(path)
    load_all(wh, "synthetic-demo", synth_dir=SYNTH_DIR, budget_path=DATA_DIR / "budget.csv")
    build_models(wh)
    yield wh
    wh.close()


@pytest.fixture(scope="session")
def known_anomalies():
    path = SYNTH_DIR / "known_anomalies.json"
    if not path.exists():
        pytest.skip("known_anomalies.json not generated")
    return json.loads(path.read_text())
