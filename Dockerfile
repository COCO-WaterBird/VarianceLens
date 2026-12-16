# VarianceLens demo image (ENG-03, NFR-001, NFR-002).
#
# Runs `make demo` without make: rebuild every table from data/sample/ into a DuckDB file,
# then the 2026-11 report (offline model, verified commentary) and showback. No credentials
# and no .env are in the image (.dockerignore); BigQuery, real models and delivery stay outside
# the container. Built and run only in CI (`container` job in .github/workflows/ci.yml);
# locally: `docker compose run --rm variancelens` (docs/runbook.md section 19).
FROM python:3.11-slim-bookworm

# Same uv as the lockfile was written with; the binary only, no installer script.
COPY --from=ghcr.io/astral-sh/uv:0.8.23 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, from the lockfile only, so code changes reuse this layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

# Only what the commands read: code, SQL, config, prompts, schemas, eval cases and the committed sample.
COPY src/ src/
COPY sql/ sql/
COPY config/ config/
COPY prompts/ prompts/
COPY schemas/ schemas/
COPY evals/ evals/
COPY data/sample/ data/sample/
RUN uv sync --locked --no-dev

# Not root. outputs/ and runs/ are where the report and logs go (mounted by docker-compose.yml);
# the warehouse is a throwaway file in /tmp, rebuilt on every run.
RUN useradd --create-home --uid 10001 variancelens
RUN mkdir -p outputs runs
RUN chown variancelens:variancelens outputs runs
USER variancelens

ENV PATH=/app/.venv/bin:$PATH \
    HOME=/tmp \
    VARIANCELENS_BACKEND=duckdb \
    VARIANCELENS_DUCKDB_PATH=/tmp/demo_warehouse.duckdb \
    LLM_MODEL=offline

CMD ["sh", "-c", "python -m variancelens rebuild && python -m variancelens report --month 2026-11 && python -m variancelens showback --month 2026-11"]
