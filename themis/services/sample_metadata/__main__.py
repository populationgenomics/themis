"""Server entrypoint: build the authorizer and the backend from the environment, and serve.

Every selector is required, with no silent default. The authorizer the auth interceptor resolves each
call through is `interceptor.authorizer_from_env`'s, seeded in fixture mode from
`THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS` and `THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS`.
`THEMIS_SAMPLE_METADATA_BACKEND` picks the registry: `metamist`, the site's Metamist at
`THEMIS_SAMPLE_METADATA_METAMIST_URL`, asked with an identity token for the audience
`THEMIS_SAMPLE_METADATA_METAMIST_AUDIENCE` about the registry project that
`THEMIS_SAMPLE_METADATA_REGISTRY_PROJECT_TEMPLATE` yields for a session's Project (see `metamist.py`);
or `fixture`, the in-memory one seeded from `THEMIS_SAMPLE_METADATA_FIXTURE` (see `fixture.py`). Each step
of a start is one log line with the time it took (`themis/telemetry/startup.py`).

The `metamist` backend is traced, at the ratio `THEMIS_TRACE_SAMPLE_RATIO` names
(`themis/telemetry/tracing.py`); the `fixture` backend never reads the ratio, records nothing and reaches
no cloud. On SIGTERM the server stops, giving in-flight calls a short grace, the spans still held are
exported, and what the backend held open is closed after that. `PORT` is the Cloud Run convention; a
`grpc.health.v1` health service reports SERVING alongside.

The server is built through `interceptor.gated_server` and no other way, so every rpc is behind the
auth interceptor (rpc-authorization.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os

import grpc.aio
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from themis.clients.auth import interceptor as interceptor_mod
from themis.rpc import sample_metadata_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist
from themis.services.sample_metadata import servicer as servicer_mod
from themis.telemetry import serving, startup, tracing

_FIXTURE_CONTEXTS_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS'
_FIXTURE_CALLERS_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS'
_BACKEND_VAR = 'THEMIS_SAMPLE_METADATA_BACKEND'
# The Cloud Run service's name, the one Cloud Trace lists the spans under.
SERVICE_NAME = 'themis-sample-metadata'


def build_authorizer() -> interceptor_mod.Authorizer:
    return interceptor_mod.authorizer_from_env(
        fixture_contexts_var=_FIXTURE_CONTEXTS_VAR, fixture_callers_var=_FIXTURE_CALLERS_VAR
    )


def build_backend(stack: contextlib.AsyncExitStack) -> backend_mod.SampleMetadataBackend:
    """The backend `THEMIS_SAMPLE_METADATA_BACKEND` names, or `SystemExit`.

    Args:
        stack: Owns whatever the backend holds open for as long as the server runs: the Metamist
            backend's HTTP client. It unwinds once the server has stopped, or on a startup failure.
    """
    kind = os.environ.get(_BACKEND_VAR)
    if kind is None:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "metamist" or "fixture")')
    if kind == 'metamist':
        return metamist.backend_from_env(stack)
    if kind == 'fixture':
        return fixture.backend_from_env()
    raise SystemExit(f'unsupported {_BACKEND_VAR} {kind!r} (expected "metamist" or "fixture")')


def install_tracing() -> None:
    """Install the trace pipeline for the `metamist` backend; the `fixture` backend runs untraced."""
    if os.environ.get(_BACKEND_VAR) == 'metamist':
        tracing.install_from_env(SERVICE_NAME)


def build_server(authorizer: interceptor_mod.Authorizer, servicer: servicer_mod.Servicer) -> grpc.aio.Server:
    """The gated server over `servicer`, each call traced."""
    server = interceptor_mod.gated_server(authorizer, observers=[tracing.server_interceptor()])
    sample_metadata_pb2_grpc.add_SampleMetadataServicer_to_server(servicer, server)
    return server


async def _serve(clock: startup.StartupClock) -> None:
    async with contextlib.AsyncExitStack() as stack:
        authorizer, backend = build_authorizer(), build_backend(stack)
        clock.step('authorizer and backend built')
        install_tracing()
        clock.step('tracing installed')
        try:
            server = build_server(authorizer, servicer_mod.Servicer(backend))  # pyright: ignore[reportAbstractUsage] — ListProjectFamilies and DescribeProjectFamily are declared ahead of their handlers
            # grpc_health ships no py.typed; `health.aio` is a runtime re-export pyright can't see.
            health_servicer = health.aio.HealthServicer()  # pyright: ignore[reportAttributeAccessIssue]
            await health_servicer.set('', health_pb2.HealthCheckResponse.SERVING)
            health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
            server.add_insecure_port(f'[::]:{os.environ.get("PORT", "8080")}')  # TLS terminated by Cloud Run
            await server.start()
            clock.step('server started')
            await serving.serve_until_stopped(server)
        finally:
            tracing.flush(serving.FLUSH_TIMEOUT)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger(startup.__name__).setLevel(logging.INFO)
    asyncio.run(_serve(startup.StartupClock()))


if __name__ == '__main__':
    main()
