# syntax=docker/dockerfile:1

# Multi-stage build of the session store gRPC service. Build context is the repo ROOT
# (deploy: `docker build -f themis/services/session_store/Dockerfile .`), so the committed
# themis/rpc stubs ship in the image. Dependencies come from the committed uv.lock via
# `uv sync --locked --group session_store`. Cloud Run injects $PORT; __main__ binds [::]:$PORT
# and serves gRPC over HTTP/2.
# A named stage rather than `COPY --from=<image>`: Dependabot updates images on FROM lines only.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv
FROM python:3.13.16-slim-trixie@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# The base image ships the standard library without bytecode, and PYTHONDONTWRITEBYTECODE stops a process caching
# its own; each image compiles its /app tree the same way after its last COPY.
RUN python -m compileall -q /usr/local/lib/python3.13

# build: install the locked session_store group into /app/.venv with a pinned uv. The root
# project is virtual (no [build-system]), so uv sync installs deps only.
FROM base AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --group session_store --python 3.13

FROM base AS runtime
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# No backend is baked in: the runtime requires the backend selector, its settings and the authorizer
# selector from whoever runs the image, and exits at startup without them. A baked fixture default
# would let a deploy that dropped the live override come up SERVING sessions that live in memory.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
COPY themis/rpc ./themis/rpc
# The vendored validate stubs that session_store_pb2 imports.
COPY buf ./buf
COPY themis/clients ./themis/clients
COPY themis/common/__init__.py themis/common/authored_status.py themis/common/sql.py themis/common/sql_pool.py \
    themis/common/trailer.py ./themis/common/
COPY themis/telemetry ./themis/telemetry
COPY themis/services/session_store ./themis/services/session_store
# -x skips the venv's site-packages, which uv compiled at install.
RUN python -m compileall -q -x /site-packages/ /app
# Import the entrypoint at build time, so a module the COPY set misses fails the build. The entrypoint
# defers the live backend's two modules, so they are imported here by name.
RUN python -c 'import themis.services.session_store.__main__, themis.services.session_store.cloudsql, themis.services.session_store.cloud_tasks'
# Serve unprivileged (defense-in-depth): the venv + copied trees are read-only at runtime,
# so no chown is needed.
RUN useradd --system --uid 10001 app
USER app
CMD ["python", "-m", "themis.services.session_store"]
