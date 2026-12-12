"""Print a quick profile of a FOCUS CSV: providers, months, sub-accounts, services, tags.

Usage: python scripts/profile_sample.py data/raw/focus_sample_10000.csv
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter

import pandas as pd


def main(path: str) -> None:
    df = pd.read_csv(path, low_memory=False, na_values=["NULL"])
    print("shape:", df.shape)
    print("\nproviders:\n", df.groupby("ProviderName")["EffectiveCost"].agg(["count", "sum"]))
    print("\nmonths:\n", df["ChargePeriodStart"].astype(str).str[:7].value_counts())
    print("\ncharge categories:\n", df["ChargeCategory"].value_counts(dropna=False))
    print("\nsub-accounts (top 25 by cost):\n",
          df.groupby(["ProviderName", "SubAccountName"])["EffectiveCost"].sum().sort_values(ascending=False).head(25))
    print("\nservices (top 25 by cost):\n",
          df.groupby(["ProviderName", "ServiceName", "ServiceCategory"])["EffectiveCost"].sum().sort_values(ascending=False).head(25))
    print("\ntotal EffectiveCost:", df["EffectiveCost"].sum(), " BilledCost:", df["BilledCost"].sum())
    keys: Counter = Counter()
    vals: Counter = Counter()
    tagged = 0
    for raw in df["Tags"].dropna():
        try:
            tags = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if tags:
            tagged += 1
        for k, v in tags.items():
            keys[k] += 1
            vals[(k, str(v))] += 1
    suffixes: Counter = Counter()
    for (k, v), n in vals.items():
        if k == "business_unit":
            m = re.search(r"[A-Z][a-z]*$|[A-Z]+$", v)
            suffixes[m.group(0) if m else v] += n
    print("business_unit suffixes:", suffixes.most_common())
    print(f"\nrows with tags: {tagged}/{len(df)}")
    print("tag keys:", keys.most_common(20))
    print("tag values:", vals.most_common(40))


if __name__ == "__main__":
    main(sys.argv[1])
