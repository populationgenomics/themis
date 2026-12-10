"""Server entrypoint: build the authorizer and the backend from the environment, and serve.

Every selector is required, with no silent default. The authorizer the auth interceptor resolves each
call through is `interceptor.authorizer_from_env`'s, seeded in fixture mode from
`THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS` and `THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS`.
`THEMIS_SAMPLE_METADATA_BACKEND` picks the registry: `metamist`, the site's Metamist at
`THEMIS_SAMPLE_METADATA_METAMIST_URL`, asked with an identity token for the audience
`THEMIS_SAMPLE_METADATA_METAMIST_AUDIENCE` about the registry project that
`THEMIS_SAMPLE_METADATA_REGISTRY_PROJECT_TEMPLATE` yields for a session's Project (see `metamist.py`);
or `fixture`, the in-memory one seeded from `THEMIS_SAMPLE_METADATA_FIXTURE` (see `fixture.py`). The
same selector says where the phenotype ontology's term table is read from, once, before the server
starts: with `metamist` the pinned build in the bucket `THEMIS_RESOURCES_BUCKET` names, and with
`fixture` the file `THEMIS_SAMPLE_METADATA_FIXTURE_PHENOTYPE_TERMS` names. The service does not start
without the table: a read that fails, or that no attempt completes within its budget, ends the process
with one message that names the setting and the table. `SLOWEST_START_SECONDS` is how long a start may
take until it serves or ends that way, which is what a startup probe has to wait for. Each step of a start
is one log line with the time it took (`themis/telemetry/startup.py`).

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
import pathlib

import google.resumable_media
import grpc.aio
import requests
from google.api_core import exceptions as api_exceptions
from google.auth import exceptions as auth_exceptions
from google.cloud import storage
from google.cloud.storage import retry as storage_retry
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from themis.clients.auth import interceptor as interceptor_mod
from themis.family_data import phenotype_terms
from themis.rpc import sample_metadata_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist, phenotype_labels
from themis.services.sample_metadata import servicer as servicer_mod
from themis.telemetry import serving, startup, tracing

_FIXTURE_CONTEXTS_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS'
_FIXTURE_CALLERS_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS'
_BACKEND_VAR = 'THEMIS_SAMPLE_METADATA_BACKEND'
RESOURCES_BUCKET_VAR = 'THEMIS_RESOURCES_BUCKET'
FIXTURE_PHENOTYPE_TERMS_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE_PHENOTYPE_TERMS'
# The Cloud Run service's name, the one Cloud Trace lists the spans under.
SERVICE_NAME = 'themis-sample-metadata'

# One request for the term table waits this long to connect, and this long again for each read.
TERM_TABLE_REQUEST_TIMEOUT_SECONDS = 5
# No attempt at the term table begins later than this after the first one began.
TERM_TABLE_DOWNLOAD_BUDGET_SECONDS = 30
# The longest pause between two attempts, so the budget goes to attempts and not to one long pause.
_TERM_TABLE_MAX_PAUSE_SECONDS = 2
# The rest of a start: the imports, the backend, the table's decoding, and the exit that reports a failed read.
_START_BESIDE_THE_READ_SECONDS = 20
# An attempt that begins as the budget ends may wait once to connect and once more on a read that stalls.
SLOWEST_START_SECONDS = (
    TERM_TABLE_DOWNLOAD_BUDGET_SECONDS + 2 * TERM_TABLE_REQUEST_TIMEOUT_SECONDS + _START_BESIDE_THE_READ_SECONDS
)
# What a read of the term table raises when it does not complete: an answer that is no success or no attempt
# within the budget, no credential for the request, bytes that fail their checksum, a request that is not retried.
_TERM_TABLE_READ_ERRORS = (
    api_exceptions.GoogleAPIError,
    auth_exceptions.GoogleAuthError,
    google.resumable_media.DataCorruption,
    requests.RequestException,
)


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


def build_labels() -> phenotype_labels.PhenotypeLabels:
    """The labels of the pinned release of the phenotype ontology, or `SystemExit`.

    The term table is read once. With the `metamist` backend it is the pinned build's object in the
    bucket `THEMIS_RESOURCES_BUCKET` names; with the `fixture` backend it is the file
    `THEMIS_SAMPLE_METADATA_FIXTURE_PHENOTYPE_TERMS` names. Both are decoded the same way.
    """
    kind = os.environ.get(_BACKEND_VAR)
    if kind == 'metamist':
        resources_bucket = _require(RESOURCES_BUCKET_VAR)
        source = f'gs://{resources_bucket}/{phenotype_labels.TERM_TABLE_OBJECT}'
        data = _term_table_from_bucket(resources_bucket, source)
    elif kind == 'fixture':
        source = _require(FIXTURE_PHENOTYPE_TERMS_VAR)
        try:
            data = pathlib.Path(source).read_bytes()
        except OSError as e:
            raise SystemExit(f'{FIXTURE_PHENOTYPE_TERMS_VAR}: the term table cannot be read: {e}') from e
    else:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "metamist" or "fixture")')
    try:
        return phenotype_labels.PhenotypeLabels.from_bytes(data)
    except phenotype_terms.TableError as e:
        raise SystemExit(f'{source} is no term table: {e}') from e


def _term_table_from_bucket(resources_bucket: str, source: str) -> bytes:
    """The pinned term table's bytes, from the resources bucket, or `SystemExit`.

    An attempt that fails in a way the storage client retries is made again, for as long as
    `TERM_TABLE_DOWNLOAD_BUDGET_SECONDS` allows another to begin.

    Args:
        resources_bucket: The bucket's name.
        source: The table's `gs://` address, which a failure's message names.

    Raises:
        SystemExit: The service's account may not read the table, the bucket lacks it, no attempt completes
            within the budget, or the read fails in any other way. The message names the setting and the table.
    """
    # The client's own retry of a download bounds the pauses between attempts, not the time they take.
    within_budget = storage_retry.DEFAULT_RETRY.with_delay(maximum=_TERM_TABLE_MAX_PAUSE_SECONDS).with_timeout(
        TERM_TABLE_DOWNLOAD_BUDGET_SECONDS
    )
    try:
        with contextlib.closing(storage.Client()) as client:
            blob = client.bucket(resources_bucket).blob(phenotype_labels.TERM_TABLE_OBJECT)
            # The client is unannotated, so pyright reads `retry` as its default's type; None turns its retry off.
            return within_budget(blob.download_as_bytes)(
                timeout=TERM_TABLE_REQUEST_TIMEOUT_SECONDS,
                retry=None,  # pyright: ignore[reportArgumentType]
            )
    except _TERM_TABLE_READ_ERRORS as e:
        raise SystemExit(f'{RESOURCES_BUCKET_VAR}: the term table {source} cannot be read: {_read_failure(e)}') from e


def _read_failure(error: Exception) -> str:
    """Why a read of the term table did not complete, in words of this module's own.

    An error of the storage client or of its transport quotes the request and the answer, so nothing of its
    text is passed on: only what kind of error it is, and the status of an answer.
    """
    if isinstance(error, api_exceptions.NotFound):
        return 'the bucket lacks the pinned term table'
    if isinstance(error, api_exceptions.Forbidden):
        return "the service's account may not read it: its grant on the bucket is missing or has yet to take effect"
    if isinstance(error, api_exceptions.RetryError):
        return (
            f'no attempt completed within {TERM_TABLE_DOWNLOAD_BUDGET_SECONDS:g} s, '
            f'the last ending in {_error_kind(error.cause)}'
        )
    return f'the read ended in {_error_kind(error)}'


def _error_kind(error: Exception | None) -> str:
    """An error's class, with the status of the answer where the error is one."""
    if error is None:
        return 'no error'
    if isinstance(error, api_exceptions.GoogleAPICallError) and error.code is not None:
        return f'{type(error).__name__} (HTTP {int(error.code)})'
    return type(error).__name__


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'required environment variable {name} is unset or empty')
    return value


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
            labels = await asyncio.to_thread(build_labels)
            clock.step('term table read')
            server = build_server(authorizer, servicer_mod.Servicer(backend, labels))  # pyright: ignore[reportAbstractUsage] — ListProjectFamilies and DescribeProjectFamily are declared ahead of their handlers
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
