# syntax=docker/dockerfile:1

# Multi-stage build of the dispatcher service. Build context is the repo ROOT
# (deploy: `docker build -f themis/services/dispatcher/Dockerfile .`). Dependencies come from the
# committed uv.lock via `uv sync --locked --group dispatcher` — the same age-gated lock the rest of
# the repo uses. Unlike the gRPC services this serves HTTP/1.1 (a wake-up from the session store's queue
# and the scheduler's sweep); Cloud Run injects $PORT and __main__ binds it. The image has no fixture
# mode — every required value comes from the deploy and a missing one fails loud at startup.
# A named stage rather than `COPY --from=<image>`: Dependabot updates images on FROM lines only.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv
FROM python:3.13.16-slim-trixie@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# The base image ships the standard library without bytecode, and PYTHONDONTWRITEBYTECODE stops a process caching
# its own; each image compiles its /app tree the same way after its last COPY.
RUN python -m compileall -q /usr/local/lib/python3.13

FROM base AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --group dispatcher --python 3.13

FROM base AS runtime
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
COPY themis/rpc ./themis/rpc
# The vendored validate stubs that session_store_pb2 imports.
COPY buf ./buf
# The session token's derivation, the claim a call to the session store carries, and the ID token it
# presents; the rest of themis/clients has no consumer here.
COPY themis/clients/auth ./themis/clients/auth
COPY themis/clients/id_token.py ./themis/clients/id_token.py
COPY themis/common/__init__.py themis/common/authored_status.py themis/common/trailer.py ./themis/common/
COPY themis/telemetry ./themis/telemetry
COPY themis/services/dispatcher ./themis/services/dispatcher
# -x skips the venv's site-packages, which uv compiled at install.
RUN python -m compileall -q -x /site-packages/ /app
# Import the entrypoint at build time, so a module the COPY set misses fails the build.
RUN python -c 'import themis.services.dispatcher.__main__'
# Serve unprivileged (defense-in-depth): the venv + copied trees are read-only at runtime,
# so no chown is needed.
RUN useradd --system --uid 10001 app
USER app
CMD ["python", "-m", "themis.services.dispatcher"]
