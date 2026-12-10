"""A call as a trace: its spans and their tree.

The server is the one the entrypoint builds (`__main__.build_server`), on a loopback port. The spans land in
the in-memory recorder.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Sequence

import grpc.aio
from opentelemetry import trace
from opentelemetry.instrumentation import grpc as grpc_instrumentation
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, auth_pb2_grpc, sample_metadata_pb2_grpc
from themis.services.auth import acl_holder
from themis.services.auth import backend as auth_backend
from themis.services.auth import servicer as auth_servicer_mod
from themis.services.auth.tests import harness as auth_harness
from themis.services.sample_metadata import __main__ as main_mod
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist
from themis.services.sample_metadata import servicer as servicer_mod
from themis.services.sample_metadata.tests import harness
from themis.services.sample_metadata.tests import metamist_fake as fake
from themis.telemetry import tracing
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

_LISTING = '/themis.rpc.sample_metadata.SampleMetadata/ListFamilyFileLocations'
_RESOLVE = '/themis.rpc.auth.Auth/ResolveSession'
# The Project of the auth harness's ACL that its tokens are bound to, and its name in the stand-in registry.
_PROJECT = 'asd'
_REGISTRY_PROJECT = 'asd-test'
_TRACER = trace.get_tracer(__name__)


def _resolving_to(session: auth_pb2.SessionContext) -> session_mod.SessionResolver:
    async def session_resolver(_session_token: str) -> auth_pb2.SessionContext:
        return session

    return session_resolver


@contextlib.asynccontextmanager
async def _served(
    backend: backend_mod.SampleMetadataBackend,
    session_resolver: session_mod.SessionResolver,
    *,
    interceptors: Sequence[grpc.aio.ClientInterceptor] | None = None,
) -> AsyncIterator[sample_metadata_pb2_grpc.SampleMetadataAsyncStub]:
    """A stub of the server the entrypoint builds over `backend`, its gate resolving through `session_resolver`."""
    authorizer = dataclasses.replace(auth_fixture.authorizer(), session_resolver=session_resolver)
    server = main_mod.build_server(authorizer, servicer_mod.Servicer(backend, harness.labels()))  # pyright: ignore[reportAbstractUsage] — ListProjectFamilies and DescribeProjectFamily are declared ahead of their handlers
    port = server.add_insecure_port('127.0.0.1:0')
    await server.start()
    try:
        async with grpc.aio.insecure_channel(f'127.0.0.1:{port}', interceptors=interceptors) as channel:
            yield sample_metadata_pb2_grpc.SampleMetadataStub(channel)
    finally:
        await server.stop(None)


@contextlib.asynccontextmanager
async def _auth_resolving(stored: auth_backend.StoredSession) -> AsyncIterator[session_mod.SessionResolver]:
    """A resolver through a served auth servicer, the server and the client traced as the deployed ones are."""
    backend = auth_harness.Backend({auth_harness.TOKEN: stored}, auth_harness.acl_version())
    acl = await acl_holder.AclHolder.load(
        backend.read_acl,
        read_timeout_seconds=auth_harness.READ_TIMEOUT_SECONDS,
        staleness_limit_seconds=auth_harness.STALENESS_LIMIT_SECONDS,
        clock=auth_harness.Clock(),
        outcomes=auth_harness.unrecorded(),
    )
    servicer = auth_servicer_mod.Servicer(backend, acl, operator=auth_harness.OPERATOR)
    async with in_process_grpc.serving(
        lambda server: auth_pb2_grpc.add_AuthServicer_to_server(servicer, server),
        interceptors=grpc_instrumentation.aio_client_interceptors(),
        server_interceptors=[tracing.server_interceptor()],
    ) as channel:
        yield session_mod._session_resolver_over_stub(auth_pb2_grpc.AuthStub(channel))


def _tree(spans: Sequence[sdk_trace.ReadableSpan]) -> set[tuple[str, trace.SpanKind, str | None]]:
    """Each span as its name, its kind and its parent's name."""
    names = {span.context.span_id: span.name for span in spans if span.context is not None}
    return {(span.name, span.kind, None if span.parent is None else names[span.parent.span_id]) for span in spans}


def test_a_listing_over_the_fixture_backend_is_a_server_span_over_the_gate_s_work(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    backend = fixture.backend_from_seed(harness.toy_seed(), source='test')

    async def run() -> None:
        resolver = _resolving_to(harness.family_session('f-7'))
        async with _served(backend, resolver) as stub:
            await harness.listing(harness.WORKER)(stub)

    asyncio.run(run())
    assert _tree(recorded_spans.get_finished_spans()) >= {
        (_LISTING, trace.SpanKind.SERVER, None),
        ('auth.verify_caller', trace.SpanKind.INTERNAL, _LISTING),
    }


def test_a_listing_is_one_trace_from_its_caller_to_the_registry_s_connection(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    stored = auth_backend.StoredSession(
        analysis_id=auth_harness.ANALYSIS_ID,
        project_id=_PROJECT,
        scope_family_ids=('7',),
        clinvar_mask=auth_pb2.ClinVarMask(),
    )
    registry = fake.Registry(families={_REGISTRY_PROJECT: [fake.family(7)]})
    registry.process_seconds = 0.012

    async def run(url: str) -> None:
        async with (
            fake.backend(url) as backend,
            _auth_resolving(stored) as resolver,
            _served(backend, resolver, interceptors=grpc_instrumentation.aio_client_interceptors()) as stub,
        ):
            with _TRACER.start_as_current_span('caller'):
                await harness.listing(harness.worker_in_session(auth_harness.TOKEN))(stub)

    with fake.serving(registry) as url:
        asyncio.run(run(url))
    spans = recorded_spans.get_finished_spans()
    assert len({span.context.trace_id for span in spans if span.context is not None}) == 1
    assert _tree(spans) >= {
        ('caller', trace.SpanKind.INTERNAL, None),
        (_LISTING, trace.SpanKind.CLIENT, 'caller'),
        (_LISTING, trace.SpanKind.SERVER, _LISTING),
        ('auth.verify_caller', trace.SpanKind.INTERNAL, _LISTING),
        (_RESOLVE, trace.SpanKind.CLIENT, _LISTING),
        (_RESOLVE, trace.SpanKind.SERVER, _RESOLVE),
        ('metamist.graphql', trace.SpanKind.INTERNAL, _LISTING),
        ('metamist.id_token', trace.SpanKind.INTERNAL, 'metamist.graphql'),
        ('metamist.connect_tcp', trace.SpanKind.INTERNAL, 'metamist.graphql'),
    }
    (request,) = [span for span in spans if span.name == 'metamist.graphql']
    attributes = dict(request.attributes or {})
    assert attributes['graphql.operation.name'] == 'FamilyFileRecords'
    assert attributes[metamist.PROCESS_TIME_ATTRIBUTE] == 12.0
