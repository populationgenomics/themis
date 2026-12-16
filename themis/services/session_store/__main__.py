"""Server entrypoint: build the authorizer and the backend from the environment, and serve.

Every selector is required, with no silent default. `THEMIS_SESSION_STORE_BACKEND` picks the backend:

- `live`: the `session_store` schema in Cloud SQL, through the connector with IAM authentication
  (`THEMIS_SQL_CONNECTION_NAME`, `THEMIS_SQL_DATABASE`, `THEMIS_DB_USER`), and wake-ups as Cloud Tasks
  tasks on the queue `THEMIS_SESSION_STORE_WAKE_QUEUE` names, delivered to the dispatcher at
  `THEMIS_DISPATCHER_URL` under the invoker account `THEMIS_SESSION_STORE_WAKE_INVOKER_SA`.
- `fixture`: sessions in memory for the Analyses that `THEMIS_SESSION_STORE_FIXTURE` seeds (see
  `fixture.py`), with wake-ups logged and dropped.

The authorizer that the auth interceptor resolves each call through is `interceptor.authorizer_from_env`'s,
seeded in fixture mode from `THEMIS_SESSION_STORE_FIXTURE_CONTEXTS` and
`THEMIS_SESSION_STORE_FIXTURE_CALLERS`. The `live` backend is traced, at the ratio
`THEMIS_TRACE_SAMPLE_RATIO` names (`themis/telemetry/tracing.py`), and records each call's duration and
status as a metric; the `fixture` backend never reads the ratio, records nothing and reaches no cloud. On
SIGTERM the server stops and both are exported before the process ends. `PORT` is the Cloud Run
convention; a `grpc.health.v1` health service reports SERVING alongside.

The server receives requests of up to `settings.MAX_REQUEST_BYTES`. It is built through
`interceptor.gated_server` and no other way, so every rpc is behind the auth interceptor
(rpc-authorization.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections import abc

import grpc.aio
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from opentelemetry.sdk import metrics as sdk_metrics

from themis.clients.auth import interceptor as interceptor_mod
from themis.rpc import session_store_pb2_grpc
from themis.services.session_store import fixture, settings, storage
from themis.services.session_store import servicer as servicer_mod
from themis.telemetry import metrics as telemetry_metrics
from themis.telemetry import rpc_metrics, serving, startup, tracing

# The Cloud Run service's name, the one Cloud Trace lists the spans under and the metrics' `job` label.
SERVICE_NAME = 'themis-session-store'
BACKEND_VAR = 'THEMIS_SESSION_STORE_BACKEND'
WAKE_QUEUE_VAR = 'THEMIS_SESSION_STORE_WAKE_QUEUE'
WAKE_INVOKER_SA_VAR = 'THEMIS_SESSION_STORE_WAKE_INVOKER_SA'
DISPATCHER_URL_VAR = 'THEMIS_DISPATCHER_URL'
_FIXTURE_CONTEXTS_VAR = 'THEMIS_SESSION_STORE_FIXTURE_CONTEXTS'
_FIXTURE_CALLERS_VAR = 'THEMIS_SESSION_STORE_FIXTURE_CALLERS'

SERVER_OPTIONS = (('grpc.max_receive_message_length', settings.MAX_REQUEST_BYTES),)


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'required environment variable {name} is unset or empty')
    return value


def build_authorizer() -> interceptor_mod.Authorizer:
    return interceptor_mod.authorizer_from_env(
        fixture_contexts_var=_FIXTURE_CONTEXTS_VAR, fixture_callers_var=_FIXTURE_CALLERS_VAR
    )


def build_backend(stack: contextlib.ExitStack) -> tuple[storage.Storage, storage.WakeUpQueue]:
    """The storage and the wake-up queue that `THEMIS_SESSION_STORE_BACKEND` names, or `SystemExit`.

    Args:
        stack: Owns what the live backend holds open for as long as the server runs: the pooled
            connections and the Cloud Tasks client.
    """
    kind = os.environ.get(BACKEND_VAR)
    if kind is None:
        raise SystemExit(f'{BACKEND_VAR} is required (expected "live" or "fixture")')
    if kind == 'live':
        return _live_backend_from_env(stack)
    if kind == 'fixture':
        return fixture.storage_from_env(), fixture.DroppedWakeUps()
    raise SystemExit(f'unsupported {BACKEND_VAR} {kind!r} (expected "live" or "fixture")')


def _live_backend_from_env(stack: contextlib.ExitStack) -> tuple[storage.Storage, storage.WakeUpQueue]:
    # Deferred so the fixture path never loads the connector or the Cloud Tasks client.
    from google.cloud import tasks_v2  # noqa: PLC0415

    from themis.services.session_store import cloud_tasks, cloudsql  # noqa: PLC0415

    # Every setting is read before a client is built: building one needs credentials.
    connection_name = _require('THEMIS_SQL_CONNECTION_NAME')
    database = _require('THEMIS_SQL_DATABASE')
    db_user = _require('THEMIS_DB_USER')
    target = cloud_tasks.WakeTarget(
        queue_path=_require(WAKE_QUEUE_VAR),
        dispatcher_url=_require(DISPATCHER_URL_VAR),
        invoker_service_account_email=_require(WAKE_INVOKER_SA_VAR),
    )
    store = cloudsql.CloudSqlStorage(
        cloudsql.engine(connection_name=connection_name, database=database, db_user=db_user)
    )
    stack.callback(store.close)
    # No probe of the queue at startup: the enqueuer role grants creates and no read.
    client = stack.enter_context(tasks_v2.CloudTasksClient())
    return store, cloud_tasks.CloudTasksWakeUps(client, target)


def install_tracing() -> None:
    """Install the trace pipeline for the `live` backend; the `fixture` backend runs untraced."""
    if os.environ.get(BACKEND_VAR) == 'live':
        tracing.install_from_env(SERVICE_NAME)


def install_metrics() -> sdk_metrics.MeterProvider | None:
    """The meter provider for the `live` backend; the `fixture` backend records nothing."""
    if os.environ.get(BACKEND_VAR) == 'live':
        return telemetry_metrics.service_meter_provider(SERVICE_NAME)
    return None


@contextlib.asynccontextmanager
async def _running(clock: startup.StartupClock) -> abc.AsyncIterator[tuple[grpc.aio.Server, int]]:
    with contextlib.ExitStack() as stack:
        authorizer = build_authorizer()
        store, wake_ups = build_backend(stack)
        clock.step('backend built')
        install_tracing()
        meter_provider = install_metrics()
        meter = telemetry_metrics.service_meter(meter_provider)
        clock.step('telemetry installed')
        try:
            server = interceptor_mod.gated_server(
                authorizer,
                observers=[tracing.server_interceptor(), rpc_metrics.RpcMetrics(meter)],
                options=SERVER_OPTIONS,
            )
            servicer = servicer_mod.Servicer(store, wake_ups, clock=servicer_mod.utc_now, settings=settings.SERVICE)
            session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server)
            # grpc_health ships no py.typed; `health.aio` is a runtime re-export pyright can't see.
            health_servicer = health.aio.HealthServicer()  # pyright: ignore[reportAttributeAccessIssue]
            await health_servicer.set('', health_pb2.HealthCheckResponse.SERVING)
            health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
            port = server.add_insecure_port(f'[::]:{os.environ.get("PORT", "8080")}')  # TLS terminated by Cloud Run
            await server.start()
            clock.step('server started')
            try:
                yield server, port
            finally:
                await server.stop(None)
        finally:
            if meter_provider is not None:
                meter_provider.shutdown(timeout_millis=serving.FLUSH_TIMEOUT.total_seconds() * 1000)
            tracing.flush(serving.FLUSH_TIMEOUT)


async def _serve(clock: startup.StartupClock) -> None:
    async with _running(clock) as (server, _port):
        await serving.serve_until_stopped(server)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger(startup.__name__).setLevel(logging.INFO)
    asyncio.run(_serve(startup.StartupClock()))


if __name__ == '__main__':
    main()
