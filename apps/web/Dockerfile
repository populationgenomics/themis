# syntax=docker/dockerfile:1

# Multi-stage build of the Next.js `standalone` server, run on the Bun runtime.
# Build context is the repo ROOT (deploy: `docker build -f apps/web/Dockerfile .`): the app is a
# member of the Bun workspace there, which holds the lockfile and the install settings, and
# Dockerfile.dockerignore keeps the rest of the repository out of the context. CI builds the
# `themis/web` image; infra points the Cloud Run service at it. Cloud Run injects $PORT and expects
# the container to listen on it — Next's standalone server.js honours PORT and HOSTNAME.
# Same Bun as CI (.github/actions/setup-bun) and @types/bun.
FROM oven/bun:1.4.2@sha256:9114c058aeae42162ee16dd5084b95fe9473970bb6bcb5b232ab1630f0546895 AS base
ENV NEXT_TELEMETRY_DISABLED=1

# deps: install the workspace from the committed lockfile (bunfig.toml carries the age gate). The
# install reads every member's package.json, so each is copied before its sources.
FROM base AS deps
WORKDIR /repo
COPY package.json bun.lock bunfig.toml ./
COPY apps/web/package.json apps/web/package.json
COPY packages/session-storage/package.json packages/session-storage/package.json
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile

# build: compile the standalone output. The sources land beside the node_modules of the install.
FROM deps AS build
COPY apps/web apps/web
COPY packages/session-storage packages/session-storage
WORKDIR /repo/apps/web
RUN bun run build

# runtime: copy only the standalone server, static assets, and public/. The standalone output
# mirrors the workspace from its root, so the server and what it serves sit under apps/web.
FROM base AS runtime
WORKDIR /app
ENV NODE_ENV=production
COPY --from=build --chown=bun:bun /repo/apps/web/.next/standalone ./
COPY --from=build --chown=bun:bun /repo/apps/web/.next/static ./apps/web/.next/static
COPY --from=build --chown=bun:bun /repo/apps/web/public ./apps/web/public
USER bun
# PORT is not set here: Cloud Run injects it at runtime (and server.js defaults to
# 3000 for a local `docker run`). HOSTNAME binds all interfaces, required so the
# Cloud Run / LB front end can reach the server.
ENV HOSTNAME=0.0.0.0
CMD ["bun", "apps/web/server.js"]
