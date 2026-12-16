"""The harness's hatch as the harness uses it: its storage calls forwarded, and the worker's own service.

Every test dials the real hatch on its Unix socket with the generated stubs. The forwarded calls end at the real
session store behind its gate, or at an upstream that records what arrived. The tool calls run in guests that the
tests run by hand (`tool_call_fakes`).
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import dataclasses
import datetime
import json
import os
import pathlib
import queue
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from typing import cast, override

import grpc
import pytest
from google.protobuf import timestamp_pb2
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from opentelemetry.proto.common.v1 import common_pb2
from opentelemetry.proto.metrics.v1 import metrics_pb2
from opentelemetry.proto.resource.v1 import resource_pb2
from opentelemetry.proto.trace.v1 import trace_pb2
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import grpc as postern_grpc

from themis.clients.auth import claim as claim_mod
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.harness.rpc import harness_host_pb2, harness_host_pb2_grpc
from themis.rpc import auth_pb2, sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc
from themis.services.sandbox_worker import execution, harness_hatch, hatch, lease, telemetry_relay, tool_calls
from themis.services.sandbox_worker.tests import tool_call_fakes
from themis.services.session_store import fixture as store_fixture
from themis.services.session_store import servicer as store_servicer
from themis.services.session_store.tests import harness as store_harness
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

_UNREACHABLE = '127.0.0.1:1'
_SESSION_TOKEN = 'the-session-token'
# grpc carries a deadline as a coarse `grpc-timeout` header and rounds it up, so a servicer can read back
# marginally more than the client asked for.
_DEADLINE_TOLERANCE_S = 1.0
_SESSION_STORE = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore']
_DECLARED_BY_THE_SESSION_STORE = frozenset(
    f'/{_SESSION_STORE.full_name}/{method.name}' for method in _SESSION_STORE.methods
)
# The rpcs of the session store that the harness's hatch admits, and those it does not.
_FORWARDED = sorted(_DECLARED_BY_THE_SESSION_STORE & harness_hatch.HARNESS_METHODS)
_NOT_FORWARDED = sorted(_DECLARED_BY_THE_SESSION_STORE - harness_hatch.HARNESS_METHODS)
# What a client needs to take the largest message that the hatch sends.
_LARGE_MESSAGES = (
    ('grpc.max_receive_message_length', harness_hatch.MAX_MESSAGE_BYTES),
    ('grpc.max_send_message_length', harness_hatch.MAX_MESSAGE_BYTES),
)


def _no_launch(process: tool_call_fakes.Process) -> None:
    del process
    raise AssertionError('the scenario launches nothing in this guest')


def _never_idle(timer: datetime.datetime | None) -> bool:
    del timer
    raise AssertionError('the scenario does not end a run')


class _NoTelemetry(telemetry_relay.Sink):
    """The sink of a scenario that exports nothing."""

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        raise AssertionError('the scenario exports no telemetry')


class _RecordingSink(telemetry_relay.Sink):
    """A sink that keeps what it is given, or fails every export.

    Attributes:
        exported: The requests that were exported, in order.
        attempts: Every request that an export was tried for, failed ones included.
    """

    def __init__(self, *, failing: bool = False) -> None:
        self.exported: queue.Queue[telemetry_relay.Export] = queue.Queue()
        self.attempts: queue.Queue[telemetry_relay.Export] = queue.Queue()
        self._failing = failing

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        self.attempts.put(request)
        if self._failing:
            raise RuntimeError('the telemetry endpoint refused the request')
        self.exported.put(request)


class _Idle:
    """The exchange that ends a run, as a test scripts it.

    Attributes:
        timers: The timer of each call.
    """

    def __init__(self, *, released: bool = True, raises: Exception | None = None) -> None:
        self.timers: list[datetime.datetime | None] = []
        self._released = released
        self._raises = raises

    def __call__(self, timer: datetime.datetime | None) -> bool:
        self.timers.append(timer)
        if self._raises is not None:
            raise self._raises
        return self._released


_TRACE_RESOURCE = telemetry_relay.resource({'gcp.project_id': 'the-deployments-project', 'service.name': 'traces'})
_METRIC_RESOURCE = telemetry_relay.resource({'gcp.project_id': 'the-deployments-project', 'service.name': 'metrics'})


def _host(
    requests: pathlib.Path,
    *,
    shell: tool_call_fakes.Starter | None = None,
    files: tool_call_fakes.Starter | None = None,
    idle: Callable[[datetime.datetime | None], bool] = _never_idle,
    telemetry: telemetry_relay.Relay | None = None,
    session: otel_context.Context | None = None,
    calls: harness_hatch.HarnessCalls | None = None,
) -> tuple[harness_hatch.HarnessHost, tool_calls.ToolCalls]:
    """The worker's own service, and the tool calls it runs. What a test leaves out fails when it is used."""
    tools = tool_calls.ToolCalls(
        tool_call_fakes.guests(
            requests,
            shell=shell if shell is not None else tool_call_fakes.Starter(_no_launch),
            files=files if files is not None else tool_call_fakes.Starter(_no_launch),
        )
    )
    host = harness_hatch.HarnessHost(
        tools=tools,
        idle=idle,
        telemetry=telemetry if telemetry is not None else telemetry_relay.Relay(_NoTelemetry()),
        trace_resource=_TRACE_RESOURCE,
        metric_resource=_METRIC_RESOURCE,
        session=session if session is not None else otel_context.Context(),
        calls=calls if calls is not None else harness_hatch.HarnessCalls(time.monotonic),
    )
    return host, tools


@contextlib.contextmanager
def _hatch(
    host: harness_hatch.HarnessHost,
    session_store: grpc.Channel,
    *,
    session_token: str = _SESSION_TOKEN,
    lease_epoch: int = 1,
    options: tuple[tuple[str, int], ...] = (),
) -> Iterator[grpc.Channel]:
    """The harness's hatch, serving for the block: a channel to its socket, as the harness dials it."""
    # A socket's path has to fit ``sun_path``, which pytest's temporary paths leave no room for.
    directory = tempfile.mkdtemp(prefix='hatch-')
    door = harness_hatch.build_hatch(
        session_store_channel=session_store,
        session_token=session_token,
        lease_epoch=lease_epoch,
        host=host,
        socket_path=os.path.join(directory, 'h.sock'),
    )
    door.start()
    try:
        with grpc.insecure_channel(f'unix:{door.socket_path}', options=options) as channel:
            yield channel
    finally:
        door.close()
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def unreachable() -> Iterator[grpc.Channel]:
    """A channel to a session store that refuses every connection."""
    with grpc.insecure_channel(_UNREACHABLE) as channel:
        yield channel


def _failure(raised: pytest.ExceptionInfo[grpc.RpcError]) -> grpc.Call:
    """The failed call, for its status."""
    return cast('grpc.Call', raised.value)


# --- the storage calls, forwarded to the real session store ---


class _CallDetails(grpc.ClientCallDetails):
    """The details of a call, with the metadata that `_AsTheSandboxJob` gives it."""

    def __init__(self, details: grpc.ClientCallDetails, metadata: auth_fixture.Metadata) -> None:
        self.method = details.method
        self.timeout = details.timeout
        self.metadata = metadata
        self.credentials = details.credentials
        self.wait_for_ready = details.wait_for_ready
        self.compression = details.compression


class _AsTheSandboxJob(grpc.UnaryUnaryClientInterceptor):
    """Presents the sandbox job's account on every call, as the worker's channel does with its ID token."""

    @override
    def intercept_unary_unary[Request, Response](
        self,
        continuation: Callable[[grpc.ClientCallDetails, Request], Response],
        client_call_details: grpc.ClientCallDetails,
        request: Request,
    ) -> Response:
        metadata = (*auth_fixture.SANDBOX_JOB, *(client_call_details.metadata or ()))
        return continuation(_CallDetails(client_call_details, metadata), request)


_ANALYSIS_OF = {
    store_harness.TOKEN: store_harness.ANALYSIS_ID,
    store_harness.OTHER_TOKEN: store_harness.OTHER_ANALYSIS_ID,
}


async def _resolve(session_token: str) -> auth_pb2.SessionContext:
    if session_token not in _ANALYSIS_OF:
        raise session_mod.UnresolvedSessionError
    return auth_pb2.SessionContext(
        analysis_id=_ANALYSIS_OF[session_token],
        project=auth_pb2.ProjectGrant(id='proj'),
        data_scope=auth_pb2.DataScope(),
        clinvar_mask=auth_pb2.ClinVarMask(),
    )


@dataclasses.dataclass(frozen=True)
class _SessionStore:
    """The real session store as one test reaches it.

    Attributes:
        as_the_worker: A channel that presents the sandbox job's account, for the hatch to forward over.
        served: The same service for the test's own calls, which state their caller themselves.
    """

    as_the_worker: grpc.Channel
    served: store_harness.Served


@pytest.fixture
def session_store() -> Iterator[_SessionStore]:
    """The real servicer behind the auth interceptor, over a fixture storage that holds no session."""
    clock = store_harness.Clock()
    wake_ups = store_harness.RecordedWakeUps()
    servicer = store_servicer.Servicer(
        store_fixture.FixtureStorage(store_harness.ANALYSES), wake_ups, clock=clock, settings=store_harness.SETTINGS
    )
    authorizer = dataclasses.replace(auth_fixture.authorizer(), session_resolver=_resolve)
    with (
        in_process_grpc.serving_in_thread(
            lambda server: session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server),
            server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
        ) as target,
        grpc.insecure_channel(target) as channel,
    ):
        yield _SessionStore(
            as_the_worker=grpc.intercept_channel(channel, _AsTheSandboxJob()),
            served=store_harness.Served(
                stub=session_store_pb2_grpc.SessionStoreStub(channel), clock=clock, wake_ups=wake_ups
            ),
        )


def test_a_forwarded_read_reaches_the_session_of_the_workers_token(
    tmp_path: pathlib.Path, session_store: _SessionStore
) -> None:
    served = session_store.served
    # The session of the shared token is at other counters than the session that the hatch serves.
    shared_epoch = store_harness.leased(served)
    store_harness.commit(served, store_harness.entry(2), epoch=shared_epoch, next_id=7)
    other = store_harness.OTHER_TOKEN
    served.stub.AppendInbound(
        session_store_pb2.AppendInboundRequest(request_id='r-1', message=store_harness.steer()),
        metadata=store_harness.web(other),
    )
    granted = served.stub.TakeLease(
        session_store_pb2.TakeLeaseRequest(holder='exec-9', storage_format=1),
        metadata=store_harness.worker(token=other),
    ).granted
    served.stub.Commit(
        session_store_pb2.CommitRequest(
            expected_next_seq=1,
            next_seq=4,
            next_id=5,
            changes=[store_harness.entry(2, commit_seq=1)],
            commit_token='commit-of-the-other-session',
        ),
        metadata=store_harness.worker(granted.epoch, token=other),
    )
    host, _ = _host(tmp_path)

    with _hatch(host, session_store.as_the_worker, session_token=other, lease_epoch=granted.epoch) as channel:
        counters = session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(
            session_store_pb2.ReadCountersRequest()
        )

    assert (counters.next_id, counters.next_seq) == (5, 4)


def test_a_forwarded_commit_is_stored_in_the_session_under_the_epoch_of_the_workers_lease(
    tmp_path: pathlib.Path, session_store: _SessionStore
) -> None:
    served = session_store.served
    # The worker's lease is the session's second, so its epoch is one that no session starts with.
    store_harness.leased(served, 'exec-1')
    served.clock.advance(store_harness.SETTINGS.lease_duration)
    epoch = store_harness.take(served, 'exec-2').granted.epoch
    host, _ = _host(tmp_path)
    request = session_store_pb2.CommitRequest(
        expected_next_seq=1,
        next_seq=2,
        next_id=3,
        changes=[store_harness.entry(2, record='{"entry":2}')],
        commit_token='commit-a',
    )

    with _hatch(host, session_store.as_the_worker, session_token=store_harness.TOKEN, lease_epoch=epoch) as channel:
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(request)

    assert epoch == 2
    assert store_harness.entry_records(served) == ['{"entry":2}']


def test_a_commit_under_a_stale_epoch_is_refused_with_the_stores_details_and_its_mark(
    tmp_path: pathlib.Path, session_store: _SessionStore
) -> None:
    served = session_store.served
    stale = store_harness.leased(served, 'exec-1')
    served.clock.advance(store_harness.SETTINGS.lease_duration)
    store_harness.take(served, 'exec-2')
    host, _ = _host(tmp_path)
    request = session_store_pb2.CommitRequest(
        expected_next_seq=1, next_seq=2, next_id=3, changes=[store_harness.entry(2)], commit_token='commit-a'
    )

    with (
        _hatch(host, session_store.as_the_worker, session_token=store_harness.TOKEN, lease_epoch=stale) as channel,
        pytest.raises(grpc.RpcError) as raised,
    ):
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(request)

    assert stale == 1
    assert _failure(raised).code() is grpc.StatusCode.FAILED_PRECONDITION
    assert _failure(raised).details() == 'epoch 1 is not the epoch of the session: another writer has it'
    assert (authored_status.AUTHORED_METADATA, '1') in tuple(_failure(raised).trailing_metadata())
    assert store_harness.entry_records(served) == []


def test_a_failure_without_the_mark_reaches_the_harness_as_its_bare_code(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(session_store_pb2.ReadCountersRequest())

    assert _failure(raised).code() is grpc.StatusCode.UNAVAILABLE
    # grpc's own text for the refused connection names the address that the worker dialled.
    assert _failure(raised).details() == 'UNAVAILABLE'
    assert not authored_status.authored(_failure(raised))


# --- the storage calls, as they arrive upstream ---


@dataclasses.dataclass(frozen=True)
class _Arrived:
    """One call as it arrived upstream.

    Attributes:
        method: The rpc's full path.
        claim: The caller's claim.
        metadata: Every pair of the call's metadata, in the order of arrival, a key that repeats included.
        remaining: The seconds that the call's deadline left it on arrival.
        request_bytes: The length of the serialized request.
    """

    method: str
    claim: auth_pb2.CallerClaim
    metadata: tuple[tuple[str, str | bytes], ...]
    remaining: float
    request_bytes: int

    def values(self, key: str) -> list[str | bytes]:
        """Every value that the call's metadata holds for `key`."""
        return [value for name, value in self.metadata if name == key]


class _Upstream(grpc.GenericRpcHandler):
    """Stands in for the session store where a test reads what a forwarded call carried.

    It answers every unary rpc with an empty message. A call without a claim fails.

    Attributes:
        arrived: Every call, in order.
    """

    def __init__(self) -> None:
        self.arrived: list[_Arrived] = []

    @override
    def service(self, handler_call_details: grpc.HandlerCallDetails) -> grpc.RpcMethodHandler:
        method = handler_call_details.method

        def answer(request: bytes, context: grpc.ServicerContext) -> bytes:
            pairs = tuple((key, value) for key, value in context.invocation_metadata())
            claim = auth_pb2.CallerClaim.FromString(cast('bytes', dict(pairs)[claim_mod.CLAIM_METADATA]))
            self.arrived.append(_Arrived(method, claim, pairs, context.time_remaining(), len(request)))
            return b''

        return grpc.unary_unary_rpc_method_handler(answer)


@dataclasses.dataclass(frozen=True)
class _RecordingStore:
    """A recording upstream and a channel to it with the options of the worker's channel to the session store."""

    upstream: _Upstream
    channel: grpc.Channel


@pytest.fixture
def recording_store() -> Iterator[_RecordingStore]:
    upstream = _Upstream()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    server = grpc.server(pool, options=_LARGE_MESSAGES)
    server.add_generic_rpc_handlers((upstream,))
    port = server.add_insecure_port('127.0.0.1:0')
    server.start()
    try:
        with grpc.insecure_channel(f'127.0.0.1:{port}', options=harness_hatch.SESSION_STORE_CHANNEL_OPTIONS) as channel:
            yield _RecordingStore(upstream, channel)
    finally:
        server.stop(0).wait()
        pool.shutdown(wait=False)


def test_the_hatch_forwards_rpcs_of_the_session_store() -> None:
    # The parametrised tests over `_FORWARDED` pass vacuously over an empty list.
    assert _FORWARDED


@pytest.mark.parametrize('method', _FORWARDED)
def test_every_storage_rpc_on_the_list_arrives_upstream_as_itself_under_the_workers_claim(
    tmp_path: pathlib.Path, recording_store: _RecordingStore, method: str
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, recording_store.channel, session_token='the-session-token', lease_epoch=7) as channel:
        channel.unary_unary(method)(b'', timeout=10)

    (arrived,) = recording_store.upstream.arrived
    assert arrived.method == method
    assert arrived.claim == auth_pb2.CallerClaim(
        calling_as=sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token='the-session-token', lease_epoch=7
    )


def test_a_claim_and_a_session_token_that_the_harness_sends_do_not_reach_the_session_store(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    host, _ = _host(tmp_path)
    forged = auth_pb2.CallerClaim(
        calling_as=sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token='another-session-token', lease_epoch=99
    )
    sent = (
        ('x-themis-claim-bin', forged.SerializeToString()),
        ('x-themis-session-token', 'another-session-token'),
    )

    with _hatch(host, recording_store.channel, session_token='the-session-token', lease_epoch=7) as channel:
        session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(
            session_store_pb2.ReadCountersRequest(), metadata=sent
        )

    (arrived,) = recording_store.upstream.arrived
    workers = auth_pb2.CallerClaim(
        calling_as=sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token='the-session-token', lease_epoch=7
    )
    assert arrived.values('x-themis-claim-bin') == [workers.SerializeToString()]
    assert arrived.values('x-themis-session-token') == ['the-session-token']


def test_a_forwarded_call_without_a_deadline_gets_the_hatchs_ceiling(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, recording_store.channel) as channel:
        session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(session_store_pb2.ReadCountersRequest())

    (arrived,) = recording_store.upstream.arrived
    # An uncapped call arrives with the rest of an int64 of nanoseconds, and a spent deadline with nothing.
    assert 30 < arrived.remaining <= 60 + _DEADLINE_TOLERANCE_S


def test_a_forwarded_call_keeps_a_deadline_shorter_than_the_ceiling(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, recording_store.channel) as channel:
        session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(
            session_store_pb2.ReadCountersRequest(), timeout=20
        )

    (arrived,) = recording_store.upstream.arrived
    assert 10 < arrived.remaining <= 20 + _DEADLINE_TOLERANCE_S


def test_the_session_store_has_rpcs_that_the_hatch_does_not_forward() -> None:
    # The parametrised tests over `_NOT_FORWARDED` pass vacuously over an empty list.
    assert _NOT_FORWARDED


@pytest.mark.parametrize('method', _NOT_FORWARDED)
def test_the_hatch_refuses_the_lease_rpcs_and_the_rpcs_of_the_web_tier_and_the_dispatcher(
    tmp_path: pathlib.Path, recording_store: _RecordingStore, method: str
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, recording_store.channel) as channel, pytest.raises(grpc.RpcError) as raised:
        channel.unary_unary(method)(b'', timeout=10)

    assert _failure(raised).code() is grpc.StatusCode.PERMISSION_DENIED
    assert recording_store.upstream.arrived == []


@pytest.mark.parametrize('method', _NOT_FORWARDED)
def test_the_forwarder_itself_passes_on_no_rpc_that_is_off_the_list(
    recording_store: _RecordingStore, method: str
) -> None:
    # A hatch that admits every rpc of the session store, so that only the forwarder can refuse one.
    door = postern_grpc.GrpcHatch(allowlist=_DECLARED_BY_THE_SESSION_STORE)
    door.add_servicer(
        session_store_pb2_grpc.add_SessionStoreServicer_to_server,
        harness_hatch.SessionStoreForwarder(
            recording_store.channel,
            session_token=_SESSION_TOKEN,
            lease_epoch=1,
            calls=harness_hatch.HarnessCalls(time.monotonic),
        ),
    )
    door.start()
    try:
        with grpc.insecure_channel(f'unix:{door.socket_path}') as channel, pytest.raises(grpc.RpcError) as raised:
            channel.unary_unary(method)(b'', timeout=10)
    finally:
        door.close()

    assert _failure(raised).code() is grpc.StatusCode.PERMISSION_DENIED
    assert recording_store.upstream.arrived == []


def _commit_of(record_bytes: int) -> session_store_pb2.CommitRequest:
    """A commit of one entry whose record has `record_bytes` bytes."""
    return session_store_pb2.CommitRequest(
        commit_token='token-of-the-test',
        expected_next_seq=1,
        next_seq=2,
        next_id=3,
        changes=[store_harness.entry(2, record='x' * record_bytes)],
    )


def test_a_commit_under_the_hatchs_request_limit_crosses_the_hatch(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    host, _ = _host(tmp_path)
    request = _commit_of(harness_hatch.REQUEST_LIMIT_BYTES - 1024)

    with _hatch(host, recording_store.channel, options=_LARGE_MESSAGES) as channel:
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(request)

    (arrived,) = recording_store.upstream.arrived
    assert arrived.request_bytes == request.ByteSize()


def test_a_commit_over_the_hatchs_request_limit_is_refused_before_it_is_forwarded(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    host, _ = _host(tmp_path)
    request = _commit_of(harness_hatch.REQUEST_LIMIT_BYTES + 1024)

    with (
        _hatch(host, recording_store.channel, options=_LARGE_MESSAGES) as channel,
        pytest.raises(grpc.RpcError) as raised,
    ):
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(request)

    assert _failure(raised).code() is grpc.StatusCode.RESOURCE_EXHAUSTED
    assert recording_store.upstream.arrived == []


# --- the two hatches ---


def test_the_agents_hatch_has_rpcs() -> None:
    # The parametrised test over the agent's list passes vacuously over an empty one.
    assert hatch.GUEST_METHODS


@pytest.mark.parametrize('method', sorted(hatch.GUEST_METHODS))
def test_the_harnesss_hatch_refuses_every_rpc_of_the_agents_hatch(
    tmp_path: pathlib.Path, unreachable: grpc.Channel, method: str
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        channel.unary_unary(method)(b'', timeout=10)

    assert _failure(raised).code() is grpc.StatusCode.PERMISSION_DENIED


# --- HarnessHost.RunTool ---


def _shell_call(command: str, *, trace_context: Mapping[str, str] | None = None) -> harness_host_pb2.RunToolRequest:
    arguments = json.dumps({'command': command, 'intent': 'run a command of the test'})
    return harness_host_pb2.RunToolRequest(
        tool='shell', call_id='c-17', arguments=arguments, trace_context=trace_context
    )


def test_a_tool_that_the_worker_does_not_run_is_not_found(tmp_path: pathlib.Path, unreachable: grpc.Channel) -> None:
    host, _ = _host(tmp_path)
    request = harness_host_pb2.RunToolRequest(tool='bash', call_id='c-17', arguments='{"command": "ls"}')

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(request))

    assert _failure(raised).code() is grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize('arguments', ['{"command": ', '["ls", "scratch"]', '"ls scratch"'])
def test_arguments_that_are_not_the_json_text_of_an_object_are_an_invalid_argument(
    tmp_path: pathlib.Path, unreachable: grpc.Channel, arguments: str
) -> None:
    shell = tool_call_fakes.Starter()
    host, _ = _host(tmp_path, shell=shell)
    request = harness_host_pb2.RunToolRequest(tool='shell', call_id='c-17', arguments=arguments)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(request))

    assert _failure(raised).code() is grpc.StatusCode.INVALID_ARGUMENT
    assert shell.argvs == []


def test_a_tool_call_streams_the_commands_output_and_then_its_result(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    shell = tool_call_fakes.Starter(
        lambda process: tool_call_fakes.shim_answers(process, 'scored 4 of 4\n', pieces=[b'scored 4 of 4\n'])
    )
    host, _ = _host(tmp_path, shell=shell)

    with _hatch(host, unreachable) as channel:
        messages = list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('python3 score.py')))

    assert messages == [
        harness_host_pb2.RunToolResponse(output=harness_host_pb2.ToolOutput(data=b'scored 4 of 4\n')),
        harness_host_pb2.RunToolResponse(
            result=harness_host_pb2.ToolResult(
                content=[harness_host_pb2.ToolContent(text='scored 4 of 4\n')], is_error=False
            )
        ),
    ]
    assert shell.argvs == [[*tool_call_fakes.SHIM, '120', 'python3 score.py']]


def _answers_done(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_answers(process, 'done')


def test_the_trace_context_of_a_request_is_the_parent_of_the_calls_span(
    tmp_path: pathlib.Path,
    unreachable: grpc.Channel,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    host, _ = _host(tmp_path, shell=tool_call_fakes.Starter(_answers_done))
    sent = {'traceparent': '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01'}

    with _hatch(host, unreachable) as channel:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('ls', trace_context=sent)))

    (call_span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'execute_tool shell']
    assert call_span.parent is not None
    assert call_span.parent.trace_id == 0x0AF7651916CD43DD8448EB211C80319C
    assert call_span.parent.span_id == 0xB7AD6B7169203331


@pytest.mark.parametrize('sent', [{}, {'traceparent': 'no trace parent'}])
def test_a_call_without_a_trace_context_is_a_span_under_the_sessions(
    tmp_path: pathlib.Path,
    unreachable: grpc.Channel,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    sent: dict[str, str],
) -> None:
    session_span = trace.get_tracer('the-worker').start_span('sandbox session')
    host, _ = _host(
        tmp_path, shell=tool_call_fakes.Starter(_answers_done), session=trace.set_span_in_context(session_span)
    )

    with _hatch(host, unreachable) as channel:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('ls', trace_context=sent)))

    (call_span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'execute_tool shell']
    assert call_span.parent is not None
    assert call_span.parent.span_id == session_span.get_span_context().span_id


def test_a_harness_that_cancels_the_rpc_has_the_calls_launch_killed(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    host, tools = _host(tmp_path, shell=shell)

    with _hatch(host, unreachable) as channel:
        call = harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('sleep 1000'))
        process = shell.launch(0)
        cast('grpc.Call', call).cancel()

        assert process.killed.wait(tool_call_fakes.WAIT_S)
        assert tools.wait_closed(tool_call_fakes.WAIT_S)


def test_a_call_that_arrives_while_the_execution_ends_is_unavailable(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    shell = tool_call_fakes.Starter()
    host, tools = _host(tmp_path, shell=shell)
    tools.shut()

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('ls')))

    assert _failure(raised).code() is grpc.StatusCode.UNAVAILABLE
    assert shell.argvs == []


def test_a_call_that_the_end_of_the_execution_cuts_off_is_unavailable(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    host, tools = _host(tmp_path, shell=shell)

    with _hatch(host, unreachable) as channel:
        call = harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('sleep 1000'))
        shell.launch(0)
        tools.shut()
        with pytest.raises(grpc.RpcError) as raised:
            list(call)

    assert _failure(raised).code() is grpc.StatusCode.UNAVAILABLE


def test_a_call_during_the_exchange_that_ends_a_run_is_a_failed_precondition(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    shell = tool_call_fakes.Starter()
    host, tools = _host(tmp_path, shell=shell)
    assert tools.begin_idle(tool_call_fakes.WAIT_S)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('ls')))

    assert _failure(raised).code() is grpc.StatusCode.FAILED_PRECONDITION
    assert shell.argvs == []


def test_a_result_with_the_largest_image_crosses_the_hatch_to_a_client_with_the_raised_limit(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    largest = b'p' * tool_calls.RESULT_IMAGE_LIMIT_BYTES
    source = {'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(largest).decode('ascii')}
    files = tool_call_fakes.Starter(
        lambda process: tool_call_fakes.file_tool_answers(process, {'content': [{'type': 'image', 'source': source}]})
    )
    host, _ = _host(tmp_path, files=files)
    request = harness_host_pb2.RunToolRequest(
        tool='read', call_id='c-17', arguments='{"file_path": "/workspace/scan.png"}'
    )
    raised_limit = (('grpc.max_receive_message_length', harness_hatch.MAX_MESSAGE_BYTES),)

    with _hatch(host, unreachable, options=raised_limit) as channel:
        (message,) = list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(request))

    # More than gRPC's default limit of 4 MiB for a message, which a client without the option refuses.
    assert message.ByteSize() > 4 * 1024 * 1024
    assert message.result.content[0].image.data == largest


# --- HarnessHost.Idle ---


@pytest.mark.parametrize(
    ('released', 'answer'),
    [
        (True, harness_host_pb2.IdleResponse.ANSWER_STOP),
        (False, harness_host_pb2.IdleResponse.ANSWER_CONTINUE),
    ],
)
def test_idle_answers_stop_for_a_released_lease_and_continue_for_one_that_was_kept(
    tmp_path: pathlib.Path,
    unreachable: grpc.Channel,
    *,
    released: bool,
    answer: harness_host_pb2.IdleResponse.Answer,
) -> None:
    host, _ = _host(tmp_path, idle=_Idle(released=released))

    with _hatch(host, unreachable) as channel:
        response = harness_host_pb2_grpc.HarnessHostStub(channel).Idle(harness_host_pb2.IdleRequest())

    assert response.answer == answer


def test_the_timer_of_an_idle_request_reaches_the_exchange_as_a_time_in_utc(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    idle = _Idle()
    host, _ = _host(tmp_path, idle=idle)
    # 2031-05-17T09:30:00Z
    request = harness_host_pb2.IdleRequest(earliest_timer_at=timestamp_pb2.Timestamp(seconds=1_936_776_600))

    with _hatch(host, unreachable) as channel:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(request)

    (timer,) = idle.timers
    assert timer == datetime.datetime(2031, 5, 17, 9, 30, tzinfo=datetime.UTC)
    assert timer is not None
    assert timer.utcoffset() == datetime.timedelta(0)


def test_an_idle_request_without_a_timer_reaches_the_exchange_with_none(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    idle = _Idle()
    host, _ = _host(tmp_path, idle=idle)

    with _hatch(host, unreachable) as channel:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(harness_host_pb2.IdleRequest())

    assert idle.timers == [None]


def test_a_timer_past_the_year_9999_is_an_invalid_argument_and_ends_no_run(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    idle = _Idle()
    host, _ = _host(tmp_path, idle=idle)
    # 10000-01-01T00:00:00Z
    request = harness_host_pb2.IdleRequest(earliest_timer_at=timestamp_pb2.Timestamp(seconds=253_402_300_800))

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(request)

    assert _failure(raised).code() is grpc.StatusCode.INVALID_ARGUMENT
    assert idle.timers == []


@pytest.mark.parametrize(
    ('error', 'code', 'told'),
    [
        (lease.LeaseLostError(), grpc.StatusCode.FAILED_PRECONDITION, 'the worker no longer holds the lease'),
        (execution.CallsOpenError(), grpc.StatusCode.ABORTED, 'a tool call is still open'),
        (
            execution.ExecutionEndingError(),
            grpc.StatusCode.UNAVAILABLE,
            'the execution is ending without a release of the lease',
        ),
        (
            lease.StoreUnreachableError('ReleaseLease was not answered'),
            grpc.StatusCode.UNAVAILABLE,
            'the execution is ending without a release of the lease',
        ),
    ],
)
def test_an_exchange_that_does_not_end_the_run_ends_idle_with_its_status(
    tmp_path: pathlib.Path, unreachable: grpc.Channel, error: Exception, code: grpc.StatusCode, told: str
) -> None:
    host, _ = _host(tmp_path, idle=_Idle(raises=error))

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(harness_host_pb2.IdleRequest())

    assert _failure(raised).code() is code
    assert told in (_failure(raised).details() or '')


# --- HarnessHost.ExportTelemetry ---

_SCHEMA = 'https://opentelemetry.io/schemas/1.30.0'
# The resource that a harness with a fault states: another project than the deployment's, an attribute that the
# worker's resource does not have, and a count of dropped attributes.
_ANOTHER = resource_pb2.Resource(
    attributes=telemetry_relay.resource(
        {'gcp.project_id': 'another-project', 'host.name': 'a-host-of-its-own', 'service.name': 'a-name-of-its-own'}
    ).attributes,
    dropped_attributes_count=3,
)


def _traces(resource: resource_pb2.Resource, *, schema_url: str) -> trace_service_pb2.ExportTraceServiceRequest:
    """A trace export request of two entries, each under `resource`."""
    model = trace_pb2.Span(name='model request', trace_id=b'\x01' * 16, span_id=b'\x02' * 8)
    tool = trace_pb2.Span(name='tool call', trace_id=b'\x01' * 16, span_id=b'\x03' * 8)
    scope = common_pb2.InstrumentationScope(name='pi')
    return trace_service_pb2.ExportTraceServiceRequest(
        resource_spans=[
            trace_pb2.ResourceSpans(
                resource=resource,
                scope_spans=[trace_pb2.ScopeSpans(scope=scope, spans=[model])],
                schema_url=schema_url,
            ),
            trace_pb2.ResourceSpans(
                resource=resource,
                scope_spans=[trace_pb2.ScopeSpans(scope=scope, spans=[tool])],
                schema_url=schema_url,
            ),
        ]
    )


def _metrics(resource: resource_pb2.Resource, *, schema_url: str) -> metrics_service_pb2.ExportMetricsServiceRequest:
    """A metrics export request of two entries, each under `resource`."""
    point = metrics_pb2.NumberDataPoint(as_int=41, time_unix_nano=1_900_000_000_000_000_000)
    tokens = metrics_pb2.Metric(name='tokens', sum=metrics_pb2.Sum(data_points=[point]))
    requests = metrics_pb2.Metric(name='requests', sum=metrics_pb2.Sum(data_points=[point]))
    scope = common_pb2.InstrumentationScope(name='pi-ai')
    return metrics_service_pb2.ExportMetricsServiceRequest(
        resource_metrics=[
            metrics_pb2.ResourceMetrics(
                resource=resource,
                scope_metrics=[metrics_pb2.ScopeMetrics(scope=scope, metrics=[tokens])],
                schema_url=schema_url,
            ),
            metrics_pb2.ResourceMetrics(
                resource=resource,
                scope_metrics=[metrics_pb2.ScopeMetrics(scope=scope, metrics=[requests])],
                schema_url=schema_url,
            ),
        ]
    )


@contextlib.contextmanager
def _relaying(sink: telemetry_relay.Sink) -> Iterator[telemetry_relay.Relay]:
    """A relay that exports to `sink` for the block."""
    relay = telemetry_relay.Relay(sink)
    relay.start()
    try:
        yield relay
    finally:
        relay.close(tool_call_fakes.WAIT_S)


def test_exported_traces_reach_the_sink_under_the_workers_trace_resource_on_every_entry(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    sink = _RecordingSink()
    sent = _traces(_ANOTHER, schema_url=_SCHEMA)

    with _relaying(sink) as relay:
        host, _ = _host(tmp_path, telemetry=relay)
        with _hatch(host, unreachable) as channel:
            harness_host_pb2_grpc.HarnessHostStub(channel).ExportTelemetry(
                harness_host_pb2.ExportTelemetryRequest(traces=sent.SerializeToString())
            )
        exported = sink.exported.get(timeout=tool_call_fakes.WAIT_S)

    assert exported == _traces(_TRACE_RESOURCE, schema_url='')


def test_exported_metrics_reach_the_sink_under_the_workers_metric_resource_on_every_entry(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    sink = _RecordingSink()
    sent = _metrics(_ANOTHER, schema_url=_SCHEMA)

    with _relaying(sink) as relay:
        host, _ = _host(tmp_path, telemetry=relay)
        with _hatch(host, unreachable) as channel:
            harness_host_pb2_grpc.HarnessHostStub(channel).ExportTelemetry(
                harness_host_pb2.ExportTelemetryRequest(metrics=sent.SerializeToString())
            )
        exported = sink.exported.get(timeout=tool_call_fakes.WAIT_S)

    assert exported == _metrics(_METRIC_RESOURCE, schema_url='')


@pytest.mark.parametrize(
    'request_',
    [
        # A length-delimited field that says it holds five bytes, with three behind it.
        harness_host_pb2.ExportTelemetryRequest(traces=b'\x0a\x05abc'),
        harness_host_pb2.ExportTelemetryRequest(metrics=b'\x0a\x05abc'),
        harness_host_pb2.ExportTelemetryRequest(),
    ],
    ids=['traces', 'metrics', 'neither'],
)
def test_an_export_whose_bytes_do_not_decode_is_an_invalid_argument(
    tmp_path: pathlib.Path, unreachable: grpc.Channel, request_: harness_host_pb2.ExportTelemetryRequest
) -> None:
    host, _ = _host(tmp_path)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        harness_host_pb2_grpc.HarnessHostStub(channel).ExportTelemetry(request_)

    assert _failure(raised).code() is grpc.StatusCode.INVALID_ARGUMENT


def test_an_export_larger_than_the_worker_exports_is_resource_exhausted(
    tmp_path: pathlib.Path, unreachable: grpc.Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Far under gRPC's own limit for a message, whose refusal has the same code and comes before the servicer.
    monkeypatch.setattr(telemetry_relay, 'MAX_REQUEST_BYTES', 1024)
    host, _ = _host(tmp_path)

    with _hatch(host, unreachable) as channel, pytest.raises(grpc.RpcError) as raised:
        harness_host_pb2_grpc.HarnessHostStub(channel).ExportTelemetry(
            harness_host_pb2.ExportTelemetryRequest(traces=b'\x00' * 1025)
        )

    assert _failure(raised).code() is grpc.StatusCode.RESOURCE_EXHAUSTED
    assert 'the worker exports' in (_failure(raised).details() or '')


def test_a_sink_that_fails_an_export_fails_no_rpc_of_the_harness(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    sink = _RecordingSink(failing=True)
    request = harness_host_pb2.ExportTelemetryRequest(traces=_traces(_ANOTHER, schema_url=_SCHEMA).SerializeToString())

    with _relaying(sink) as relay:
        host, _ = _host(tmp_path, telemetry=relay)
        with _hatch(host, unreachable) as channel:
            stub = harness_host_pb2_grpc.HarnessHostStub(channel)
            first = stub.ExportTelemetry(request)
            # The first export has failed in the sink by the time the second request is sent.
            sink.attempts.get(timeout=tool_call_fakes.WAIT_S)
            second = stub.ExportTelemetry(request)
            sink.attempts.get(timeout=tool_call_fakes.WAIT_S)

    assert (first, second) == (
        harness_host_pb2.ExportTelemetryResponse(),
        harness_host_pb2.ExportTelemetryResponse(),
    )


# --- The watch on a harness that calls its hatch no more ---


class _Clock:
    """The seconds of a monotonic clock as a test sets them."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize('method', _FORWARDED)
def test_the_silence_of_the_harness_is_counted_from_its_last_forwarded_storage_call(
    tmp_path: pathlib.Path, recording_store: _RecordingStore, method: str
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    host, _ = _host(tmp_path, calls=calls)

    with _hatch(host, recording_store.channel) as channel:
        clock.now = 1040.0
        channel.unary_unary(method)(b'', timeout=10)
        clock.now = 1100.0

        assert calls.silent_for() == 60.0


def test_the_silence_of_the_harness_is_counted_from_its_last_tool_call(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    host, _ = _host(tmp_path, shell=tool_call_fakes.Starter(_answers_done), calls=calls)

    with _hatch(host, unreachable) as channel:
        clock.now = 1040.0
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('true')))
        clock.now = 1100.0

        assert calls.silent_for() == 60.0


def test_an_export_of_telemetry_ends_no_silence_of_the_harness(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    # The harness exports on a timer of its own, which goes on beside a loop that hangs.
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    sent = _traces(_ANOTHER, schema_url=_SCHEMA)

    with _relaying(_RecordingSink()) as relay:
        host, _ = _host(tmp_path, telemetry=relay, calls=calls)
        with _hatch(host, unreachable) as channel:
            clock.now = 1040.0
            harness_host_pb2_grpc.HarnessHostStub(channel).ExportTelemetry(
                harness_host_pb2.ExportTelemetryRequest(traces=sent.SerializeToString())
            )
            clock.now = 1100.0

            assert calls.silent_for() == 100.0


def test_the_harness_is_not_silent_while_the_worker_answers_an_idle_and_the_silence_is_counted_from_the_answer(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    during: list[float] = []

    def a_long_push(timer: datetime.datetime | None) -> bool:
        del timer
        clock.now = 1900.0
        during.append(calls.silent_for())
        return False

    host, _ = _host(tmp_path, idle=a_long_push, calls=calls)

    with _hatch(host, unreachable) as channel:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(harness_host_pb2.IdleRequest())
        clock.now = 1920.0

        assert during == [0.0]
        assert calls.silent_for() == 20.0


def test_the_watch_on_the_harness_returns_once_no_call_has_arrived_for_the_bound() -> None:
    clock = _Clock(0.0)
    calls = harness_hatch.HarnessCalls(clock)
    paused: list[float] = []

    async def pause(seconds: float) -> None:
        paused.append(seconds)
        if len(paused) == 1:
            # A call arrives 200 s into the first wait.
            clock.now += 200.0
            calls.arrived()
            clock.now += seconds - 200.0
        else:
            clock.now += seconds

    cause = asyncio.run(harness_hatch.unresponsive(calls, silent_after=300.0, stalled_after=9000.0, pause=pause))

    # The wait after the call is for what is left of the bound, counted from the call.
    assert paused == [300.0, 200.0]
    assert isinstance(cause, execution.HarnessSilentError)
    assert cause.seconds == 300.0
    assert clock.now == 500.0


# --- The watch on a run that advances no more under a harness that still calls ---


def test_the_stall_of_a_run_is_counted_from_the_last_commit_that_the_session_store_took(
    tmp_path: pathlib.Path, recording_store: _RecordingStore
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    host, _ = _host(tmp_path, calls=calls)

    with _hatch(host, recording_store.channel) as channel:
        clock.now = 1040.0
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(session_store_pb2.CommitRequest())
        clock.now = 1100.0

        assert calls.stalled_for() == 60.0


@pytest.mark.parametrize('method', [method for method in _FORWARDED if not method.endswith('/Commit')])
def test_a_forwarded_storage_call_that_is_no_commit_is_no_advance_of_the_run(
    tmp_path: pathlib.Path, recording_store: _RecordingStore, method: str
) -> None:
    # The loop asks for inbound messages every second, under a run that may have stopped.
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    host, _ = _host(tmp_path, calls=calls)

    with _hatch(host, recording_store.channel) as channel:
        clock.now = 1040.0
        channel.unary_unary(method)(b'', timeout=10)
        clock.now = 1100.0

        assert calls.stalled_for() == 100.0


def test_a_commit_that_the_session_store_did_not_take_is_no_advance_of_the_run(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    host, _ = _host(tmp_path, calls=calls)

    with _hatch(host, unreachable) as channel:
        clock.now = 1040.0
        with pytest.raises(grpc.RpcError):
            session_store_pb2_grpc.SessionStoreStub(channel).Commit(session_store_pb2.CommitRequest(), timeout=10)
        clock.now = 1100.0

        assert calls.stalled_for() == 100.0


def test_a_run_is_not_stalled_while_a_tool_call_is_open_and_the_stall_is_counted_from_the_calls_end(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    during: list[float] = []

    def a_long_command(process: tool_call_fakes.Process) -> None:
        clock.now = 2800.0
        during.append(calls.stalled_for())
        tool_call_fakes.shim_answers(process, 'done')

    host, _ = _host(tmp_path, shell=tool_call_fakes.Starter(a_long_command), calls=calls)

    with _hatch(host, unreachable) as channel:
        list(harness_host_pb2_grpc.HarnessHostStub(channel).RunTool(_shell_call('true')))
        clock.now = 2820.0

        assert during == [0.0]
        assert calls.stalled_for() == 20.0


def test_a_run_is_not_stalled_while_the_worker_answers_an_idle_and_the_stall_is_counted_from_the_answer(
    tmp_path: pathlib.Path, unreachable: grpc.Channel
) -> None:
    clock = _Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)
    during: list[float] = []

    def a_long_push(timer: datetime.datetime | None) -> bool:
        del timer
        clock.now = 1900.0
        during.append(calls.stalled_for())
        return False

    host, _ = _host(tmp_path, idle=a_long_push, calls=calls)

    with _hatch(host, unreachable) as channel:
        harness_host_pb2_grpc.HarnessHostStub(channel).Idle(harness_host_pb2.IdleRequest())
        clock.now = 1920.0

        assert during == [0.0]
        assert calls.stalled_for() == 20.0


def test_the_watch_returns_once_the_run_of_a_harness_that_still_calls_has_not_advanced_for_the_bound() -> None:
    clock = _Clock(0.0)
    calls = harness_hatch.HarnessCalls(clock)
    paused: list[float] = []

    async def pause(seconds: float) -> None:
        # The loop of the harness goes on asking for inbound messages, and the run commits once, 100 s in.
        paused.append(seconds)
        clock.now += seconds
        calls.arrived()
        if len(paused) == 1:
            calls.advanced()

    cause = asyncio.run(harness_hatch.unresponsive(calls, silent_after=300.0, stalled_after=900.0, pause=pause))

    assert paused == [300.0, 300.0, 300.0, 300.0]
    assert isinstance(cause, execution.RunStalledError)
    assert cause.seconds == 900.0
    assert clock.now == 1200.0


def test_the_watch_counts_no_stall_while_a_tool_call_is_open_for_longer_than_the_bound() -> None:
    clock = _Clock(0.0)
    calls = harness_hatch.HarnessCalls(clock)
    opened = contextlib.ExitStack()
    opened.enter_context(calls.working())

    async def pause(seconds: float) -> None:
        # The loop of the harness goes on asking for inbound messages, and a command that was open from the start
        # ends after 1800 s.
        clock.now += seconds
        calls.arrived()
        if clock.now == 1800.0:
            opened.close()

    cause = asyncio.run(harness_hatch.unresponsive(calls, silent_after=300.0, stalled_after=900.0, pause=pause))

    assert isinstance(cause, execution.RunStalledError)
    assert clock.now == 2700.0
