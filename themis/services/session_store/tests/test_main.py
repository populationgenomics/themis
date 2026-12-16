"""The session store's entrypoint: the environment it requires, and the server it builds from it."""

from __future__ import annotations

import asyncio
import contextlib
import json
import queue
import threading
from collections import abc

import grpc
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc

from themis.rpc import sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc
from themis.services import session_store
from themis.services.session_store import __main__ as main_mod
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store import settings
from themis.services.session_store.tests import harness
from themis.telemetry import startup, tracing
from themis.testing import auth as auth_fixture
from themis.testing import gate

_SELF = sandbox_options_pb2.CALLING_AS_SELF
_WORKER_SESSION = sandbox_options_pb2.CALLING_AS_WORKER_SESSION

_LIVE_ENV = {
    'THEMIS_SQL_CONNECTION_NAME': 'example-project:australia-southeast1:themis',
    'THEMIS_SQL_DATABASE': 'themis',
    'THEMIS_DB_USER': 'themis-session-store@example-project.iam',
    'THEMIS_SESSION_STORE_WAKE_QUEUE': 'projects/example-project/locations/australia-southeast1/queues/themis-wake',
    'THEMIS_DISPATCHER_URL': 'https://themis-dispatcher-abc123-ts.a.run.app',
    'THEMIS_SESSION_STORE_WAKE_INVOKER_SA': 'themis-wake-invoker@example-project.iam.gserviceaccount.com',
}


def _fixture_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment of an offline run that holds the harness's first Analysis, bound to the token `tok`."""
    monkeypatch.setenv('PORT', '0')
    monkeypatch.setenv('THEMIS_AUTHORIZER_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_GCP_PROJECT', auth_fixture.PROJECT)
    monkeypatch.setenv(
        'THEMIS_SESSION_STORE_FIXTURE_CONTEXTS',
        json.dumps(
            {
                'tok': {
                    'analysis_id': harness.ANALYSIS_ID,
                    'project': {'id': 'proj-1'},
                    'data_scope': {},
                    'clinvar_mask': {},
                }
            }
        ),
    )
    monkeypatch.setenv(
        'THEMIS_SESSION_STORE_FIXTURE_CALLERS',
        json.dumps(
            {
                'sandbox-job': auth_fixture.SANDBOX_JOB_EMAIL,
                'web': auth_fixture.WEB_EMAIL,
                'dispatcher': auth_fixture.DISPATCHER_EMAIL,
            }
        ),
    )
    monkeypatch.setenv('THEMIS_SESSION_STORE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SESSION_STORE_FIXTURE', json.dumps({'analyses': {harness.ANALYSIS_ID: 'sesn-1'}}))
    monkeypatch.delenv(tracing.SAMPLE_RATIO_VAR, raising=False)


@contextlib.contextmanager
def _serving() -> abc.Iterator[grpc.Channel]:
    """Run `main_mod._running()` on a thread of its own; yield a channel to the server it starts."""
    started: queue.Queue[int | BaseException] = queue.Queue(maxsize=1)
    stopping: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    async def serve() -> None:
        async with main_mod._running(startup.StartupClock()) as (_server, port):
            stopped = asyncio.Event()
            stopping.append((asyncio.get_running_loop(), stopped))
            started.put(port)
            await stopped.wait()

    def run_thread() -> None:
        try:
            asyncio.run(serve())
        except BaseException as exc:
            if stopping:
                raise
            started.put(exc)

    thread = threading.Thread(target=run_thread, name='session-store-main-test', daemon=True)
    thread.start()
    outcome = started.get()
    if isinstance(outcome, BaseException):
        raise outcome
    try:
        with grpc.insecure_channel(f'127.0.0.1:{outcome}') as channel:
            yield channel
    finally:
        loop, stopped = stopping[0]
        if not loop.is_closed():
            loop.call_soon_threadsafe(stopped.set)
        thread.join(timeout=10)
        if thread.is_alive():
            raise RuntimeError('the session store server thread did not stop within 10s')


def _start() -> None:
    asyncio.run(main_mod._serve(startup.StartupClock()))


def test_the_server_reports_serving_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)

    with _serving() as channel:
        response = health_pb2_grpc.HealthStub(channel).Check(health_pb2.HealthCheckRequest())  # pyright: ignore[reportAttributeAccessIssue]

    assert response.status == health_pb2.HealthCheckResponse.SERVING


def test_the_server_refuses_a_call_without_a_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)

    with _serving() as channel, pytest.raises(grpc.RpcError) as refused:
        session_store_pb2_grpc.SessionStoreStub(channel).ReadCounters(session_store_pb2.ReadCountersRequest())

    assert harness.code_of(refused.value) is grpc.StatusCode.UNAUTHENTICATED


def test_the_server_serves_the_seeded_analysis_to_each_of_its_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    web = (*auth_fixture.WEB, *auth_fixture.claim(_SELF, 'tok'))
    dispatcher = (*auth_fixture.DISPATCHER, *auth_fixture.claim(_SELF, 'tok'))
    worker = (*auth_fixture.SANDBOX_JOB, *auth_fixture.claim(_WORKER_SESSION, 'tok'))

    with _serving() as channel:
        stub = session_store_pb2_grpc.SessionStoreStub(channel)
        stub.AppendInbound(
            session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer()), metadata=web
        )
        decision = stub.DecideWake(session_store_pb2.DecideWakeRequest(), metadata=dispatcher).decision
        lease = stub.TakeLease(session_store_pb2.TakeLeaseRequest(holder='exec-1', storage_format=1), metadata=worker)

    assert decision == session_store_pb2.DecideWakeResponse.DECISION_START
    assert lease.granted.epoch == 1


def test_the_server_takes_a_commit_larger_than_grpcs_default_for_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    # 5 MiB, past gRPC's default of 4 MiB for a received message and within the service's own bound.
    _fixture_env(monkeypatch)
    web = (*auth_fixture.WEB, *auth_fixture.claim(_SELF, 'tok'))
    record = '"' + 'x' * (5 * 1024 * 1024) + '"'

    with _serving() as channel:
        stub = session_store_pb2_grpc.SessionStoreStub(channel)
        stub.AppendInbound(
            session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer()), metadata=web
        )
        worker = (*auth_fixture.SANDBOX_JOB, *auth_fixture.claim(_WORKER_SESSION, 'tok'))
        epoch = stub.TakeLease(
            session_store_pb2.TakeLeaseRequest(holder='exec-1', storage_format=1), metadata=worker
        ).granted.epoch
        stub.Commit(
            session_store_pb2.CommitRequest(
                expected_next_seq=1,
                next_seq=2,
                next_id=3,
                changes=[harness.entry(2, record=record)],
                commit_token='commit-a',
            ),
            metadata=(
                *auth_fixture.SANDBOX_JOB,
                *auth_fixture.claim(_WORKER_SESSION, 'tok', lease_epoch=epoch),
            ),
        )
        counters = stub.ReadCounters(session_store_pb2.ReadCountersRequest(), metadata=worker)

    assert counters.next_seq == 2


def test_the_server_refuses_a_request_past_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    worker = (*auth_fixture.SANDBOX_JOB, *auth_fixture.claim(_WORKER_SESSION, 'tok', lease_epoch=1))
    record = '"' + 'x' * settings.MAX_REQUEST_BYTES + '"'

    with _serving() as channel, pytest.raises(grpc.RpcError) as refused:
        session_store_pb2_grpc.SessionStoreStub(channel).Commit(
            session_store_pb2.CommitRequest(
                expected_next_seq=1,
                next_seq=2,
                next_id=3,
                changes=[harness.entry(2, record=record)],
                commit_token='commit-a',
            ),
            metadata=worker,
        )

    assert harness.code_of(refused.value) is grpc.StatusCode.RESOURCE_EXHAUSTED


def test_no_session_store_module_constructs_a_server() -> None:
    gate.assert_no_module_constructs_a_server(session_store)


def test_the_session_store_servicer_reads_no_call_metadata() -> None:
    gate.assert_servicer_reads_no_call_metadata(servicer_mod)


def test_the_backend_requires_a_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    monkeypatch.delenv('THEMIS_SESSION_STORE_BACKEND')

    with pytest.raises(SystemExit, match='THEMIS_SESSION_STORE_BACKEND'):
        _start()


def test_the_backend_rejects_an_unknown_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    monkeypatch.setenv('THEMIS_SESSION_STORE_BACKEND', 'memory')

    with pytest.raises(SystemExit, match='memory'):
        _start()


def test_the_fixture_backend_requires_its_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    monkeypatch.delenv('THEMIS_SESSION_STORE_FIXTURE')

    with pytest.raises(SystemExit, match='THEMIS_SESSION_STORE_FIXTURE'):
        _start()


def test_the_authorizer_requires_a_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture_env(monkeypatch)
    monkeypatch.delenv('THEMIS_AUTHORIZER_BACKEND')

    with pytest.raises(SystemExit, match='THEMIS_AUTHORIZER_BACKEND'):
        _start()


@pytest.mark.parametrize('missing', list(_LIVE_ENV))
def test_the_live_backend_requires_each_of_its_settings(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    # No setting is read after a client is built, so no credentials are needed to be told which one is missing.
    _fixture_env(monkeypatch)
    monkeypatch.setenv('THEMIS_SESSION_STORE_BACKEND', 'live')
    for name, value in _LIVE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(missing)

    with pytest.raises(SystemExit, match=missing):
        _start()
