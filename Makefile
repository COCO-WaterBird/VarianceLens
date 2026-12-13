# VarianceLens developer commands. Python is managed with uv.
# Each recipe line runs one command.

LINT_PATHS = src/variancelens tests/unit

.PHONY: setup lint test rebuild demo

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

demo:
	@echo "make demo is not implemented yet (REQ-012): it will rebuild and write a verified report." >&2
	@exit 1
