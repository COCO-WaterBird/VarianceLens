# Cloudability-format example (MOCKED)

`cloudability_costs.csv` is a **mocked** Cloudability cost report export for
REQ-019. Everything in it is synthetic: the accounts, amounts and dates are
invented. Its column names are an assumed export shape. They were not taken
from or checked against a real Cloudability export, and VarianceLens has no
Cloudability API integration.

The file has 12 rows: 1 to 3 November 2026, Amazon Web Services and Microsoft
Azure. Totals: Cost (Unblended) $735.00, Cost (Amortized) $705.00. The
account names match the committed allocation rules: Atlas Orion goes to
Engineering, Horizon Eclipse to Data, Orion Zenith to SRE, and the VPC line to
the shared pool. The `Usage Family` column is not mapped, so it is not
imported.

To import it, copy `data/sample/` and this file into one directory, then
rebuild from that directory:

```bash
mkdir -p data/with_cloudability
cp data/sample/*.csv data/examples/cloudability/cloudability_costs.csv data/with_cloudability/
uv run python -m variancelens rebuild --sample-dir data/with_cloudability
```

A real export with other column names is imported by mapping them in
`config/cloudability_import.yaml`. The import and its assumptions:
`docs/data_dictionary.md` ("Cloudability-format import") and
`docs/runbook.md` section 18.
