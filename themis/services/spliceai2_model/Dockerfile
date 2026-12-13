# syntax=docker/dockerfile:1

# Multi-stage build of the SpliceAI2 model gRPC service. Build context is the repo ROOT, so the committed
# themis/rpc stubs ship in the image, and the build takes a second context, named `weights`, that holds
# Illumina's two checkpoint files under the names themis/services/spliceai2_model/model.py gives them:
#   docker buildx build -f themis/services/spliceai2_model/Dockerfile --build-context weights=<directory> .
# Without that context the build fails, so no image without checkpoints is ever pushed. The `service` stage
# is everything but the checkpoints, and builds from the repo alone (`--target service`).
# Dependencies come from the committed uv.lock via `uv sync --locked --group spliceai2_model`, the same
# age-gated lock the rest of the repo uses. On Linux that group brings torch's CUDA libraries, so the base
# is the plain Python image: Cloud Run mounts the GPU's driver, and nothing else of NVIDIA's is needed.
# Cloud Run injects $PORT; __main__ binds [::]:$PORT and serves gRPC over HTTP/2.
# A named stage rather than `COPY --from=<image>`: Dependabot updates images on FROM lines only.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv
FROM python:3.13.16-slim-trixie@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# The base image ships the standard library without bytecode, and PYTHONDONTWRITEBYTECODE stops a process caching
# its own; each image compiles its /app tree the same way after its last COPY.
RUN python -m compileall -q /usr/local/lib/python3.13

# build: install the locked spliceai2_model group into /app/.venv with a pinned uv. The root
# project is virtual (no [build-system]), so uv sync installs deps only.
FROM base AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
# No cache mount: a fresh runner has nothing in it, and the CUDA wheels would lie on the build host twice.
RUN uv sync --locked --no-cache --group spliceai2_model --python 3.13

FROM base AS service
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# Nothing is baked in: the runtime requires the authorizer selector and the backend selector
# from whoever runs the image, and exits at startup without them.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
COPY themis/rpc ./themis/rpc
# The vendored validate stubs that spliceai2_model_pb2 imports for the rules on its messages.
COPY buf ./buf
COPY themis/clients/auth ./themis/clients/auth
COPY themis/clients/id_token.py ./themis/clients/id_token.py
COPY themis/common/__init__.py themis/common/authored_status.py themis/common/trailer.py ./themis/common/
# The loop that stops the server on SIGTERM, and the start-up clock.
COPY themis/telemetry/__init__.py themis/telemetry/serving.py themis/telemetry/startup.py ./themis/telemetry/
COPY themis/services/spliceai2_model ./themis/services/spliceai2_model
# -x skips the venv's site-packages, which uv compiled at install.
RUN python -m compileall -q -x /site-packages/ /app
# Import the entrypoint at build time, so a module the COPY set misses fails the build. The entrypoint defers
# its import of the one module that needs torch and spliceai2, so that module is imported here by name: a
# group without either fails the build.
RUN python -c 'import themis.services.spliceai2_model.__main__, themis.services.spliceai2_model.torch_model'
# Serve unprivileged (defense-in-depth): the venv + copied trees are read-only at runtime,
# so no chown is needed.
# /opt/spliceai2 is made here: a COPY --chmod also gives its mode to a directory it creates, and a directory
# without the execute bit cannot be entered.
RUN useradd --system --uid 10001 app && mkdir -p -m 0755 /opt/spliceai2
USER app
CMD ["python", "-m", "themis.services.spliceai2_model"]

FROM service AS runtime
# The checkpoints, where __main__ reads them (WEIGHTS_DIRECTORY), readable by the unprivileged user whatever
# mode the context's files have.
COPY --from=weights --chmod=0444 model-01.ckpt model-02.ckpt /opt/spliceai2/
