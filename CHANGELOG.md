# Changelog

One line per change or fix. Newest first.

## 2026-12-12

- Initial version: load -> staging -> allocation -> marts -> checks -> variance -> LLM commentary -> verification -> report -> notify, on DuckDB and BigQuery.
- Data: FOCUS 1.0 sample contains no GCP rows and anonymized amounts (~$101 total); amounts are synthetic and a GCP-native export is generated so the GCP -> FOCUS mapping is exercised. Documented in docs/data_dictionary.md.
- Fix: DuckDB rejects `DATE_ADD(x, INTERVAL -1 DAY)`; added the `add_days` dialect macro (check 06).
- Fix: anomaly A3 (Engineering database decommission) was too small to cross the 15% under-budget threshold; Engineering's main database moved to Cloud SQL in the synthetic GCP estate.
- Fix: focus-validator 1.0.0 needs `multimethod==1.10` and `sqlalchemy<2` (pinned in requirements-validator.txt), must run from its package directory (currency-code file path), and still uses pre-GA column names (5 rules overridden in config/focus_validator_overrides.yaml).
- Synthetic FOCUS export now carries all FOCUS 1.0 columns (validator flagged ChargeClass, CommitmentDiscount*, ListUnitPrice... as missing).
- Pipeline error alert now includes a recovery hint when a warehouse table is missing (runbook drill 1).
