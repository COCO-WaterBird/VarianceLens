# VarianceLens developer commands. Python is managed with uv.
# Each recipe line runs one command.

LINT_PATHS = src/variancelens tests/unit

.PHONY: setup lint test rebuild demo evals

setup:
	uv sync

lint:
	uv run ruff check $(LINT_PATHS)
	uv run ruff format --check $(LINT_PATHS)

# Everything except tests/integration (those hit BigQuery and run manually).
test:
	uv run pytest -q --ignore=tests/integration

# Rebuild every table from data/sample/ in the configured warehouse (VARIANCELENS_BACKEND, GCP_PROJECT_ID, BQ_DATASET).
rebuild:
	uv run python -m variancelens rebuild

# Rebuild, then write the 2026-11 report with verified commentary (LLM_MODEL; offline by default) and the showback.
demo:
	uv run python -m variancelens rebuild
	uv run python -m variancelens report --month 2026-11
	uv run python -m variancelens showback --month 2026-11

# Score the commentary model (LLM_MODEL) on every case in evals/cases/.
evals:
	uv run python -m variancelens evals
