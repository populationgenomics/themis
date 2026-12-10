# syntax=docker/dockerfile:1

# Multi-stage build of the weekly gene-disease reference-refresh job. Build context is the repo ROOT
# (deploy: `docker build -f themis/services/evidence/gene_disease/refresh.Dockerfile .`). Dependencies
# come from the committed uv.lock via `uv sync --locked --group gene_disease_refresh`: httpx2 drives the upstream
# fetches, google-cloud-storage the bucket writes and duckdb the snapshot's Parquet files (the serving deps ride
# along, unused by the job).
# The Cloud Run Job injects THEMIS_RESOURCES_BUCKET; a missing value fails loud at startup.
# A named stage rather than `COPY --from=<image>`: Dependabot updates images on FROM lines only.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv
FROM python:3.13.16-slim-trixie@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# The base image ships the standard library without bytecode, and PYTHONDONTWRITEBYTECODE stops a process caching
# its own; each image compiles its /app tree the same way after its last COPY.
RUN python -m compileall -q /usr/local/lib/python3.13

# build: install the locked gene_disease_refresh group into /app/.venv with a pinned uv. The root project is
# virtual (no [build-system]), so uv sync installs deps only.
FROM base AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --group gene_disease_refresh --python 3.13

FROM base AS runtime
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
# The job round-trips each fresh dump through the serving tree's own upstream parsers, which read the
# gene-disease validity classes from themis.svcv4 — those classes are keyed by the contract's enum,
# so the generated stubs are on the import path too.
COPY themis/rpc ./themis/rpc
COPY themis/evidence/models ./themis/evidence/models
COPY themis/svcv4 ./themis/svcv4
# The names the job writes a PanelApp Australia snapshot under, where the sandbox worker looks for one.
COPY themis/reference_data/__init__.py themis/reference_data/panelapp_australia_snapshot.py ./themis/reference_data/
COPY themis/services/evidence ./themis/services/evidence
# -x skips the venv's site-packages, which uv compiled at install.
RUN python -m compileall -q -x /site-packages/ /app
# Run unprivileged (defense-in-depth): the venv + copied trees are read-only at runtime, no chown.
RUN useradd --system --uid 10001 app
USER app
CMD ["python", "-m", "themis.services.evidence.gene_disease.refresh"]
