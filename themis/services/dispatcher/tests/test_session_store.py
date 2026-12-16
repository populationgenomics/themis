"""The dispatcher's session store client, against the session store itself.

The service runs behind its auth interceptor over the in-memory storage, with the one Analysis and the
one resolving session token of the shared authorization fixture. The client's channel carries the
dispatcher's bearer, as the channel of the deployed dispatcher carries its ID token, and has the deployed
channel's options.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import Awaitable, Callable, Iterator

import grpc
import grpc.aio
import pytest

from themis.rpc import session_store_pb2, session_store_pb2_grpc
from themis.services.dispatcher import session_store
from themis.services.session_store import fixture
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store.tests import harness
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

_Decision = session_store_pb2.DecideWakeResponse.Decision


@contextlib.contextmanager
def _session_store() -> Iterator[tuple[str, harness.Served]]:
    """Serve the session store; yield its address and the handle a test arranges its sessions through."""
    clock = harness.Clock()
    wake_ups = harness.RecordedWakeUps()
    servicer = servicer_mod.Servicer(
        fixture.FixtureStorage(harness.ANALYSES), wake_ups, clock=clock, settings=harness.SETTINGS
    )
    with (
        in_process_grpc.serving_in_thread(
            lambda server: session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server),
            server_interceptors=auth_fixture.server_interceptors(),
        ) as target,
        grpc.insecure_channel(target) as arranging,
    ):
        stub = session_store_pb2_grpc.SessionStoreStub(arranging)
        yield target, harness.Served(stub=stub, clock=clock, wake_ups=wake_ups)


def _as_the_dispatcher[Result](
    target: str,
    call: Callable[[session_store.GrpcSessionStore], Awaitable[Result]],
    *,
    call_timeout: datetime.timedelta = session_store.CALL_TIMEOUT,
) -> Result:
    """Run `call` on the client over a channel to `target` that presents the dispatcher's bearer."""

    async def drive() -> Result:
        interceptors = [auth_fixture.InjectMetadata(auth_fixture.DISPATCHER)]
        async with (
            asyncio.timeout(10),
            grpc.aio.insecure_channel(
                target, options=session_store.CHANNEL_OPTIONS, interceptors=interceptors
            ) as channel,
        ):
            return await call(session_store.GrpcSessionStore(channel, call_timeout=call_timeout))

    return asyncio.run(drive())


class _UnavailableAtFirst:
    """The two rpcs of the dispatcher, each of which ends its first calls UNAVAILABLE, or never answers.

    Attributes:
        decisions: How many times the wake decision was asked for.
        lists: How many times a page was asked for.
    """

    def __init__(self, *, unavailable_calls: int, hanging: bool = False) -> None:
        self.decisions = 0
        self.lists = 0
        self._unavailable_calls = unavailable_calls
        self._hanging = hanging

    async def decide_wake(
        self, request: session_store_pb2.DecideWakeRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.DecideWakeResponse:
        del request
        self.decisions += 1
        if self._hanging:
            await asyncio.Event().wait()
        if self.decisions <= self._unavailable_calls:
            await context.abort(grpc.StatusCode.UNAVAILABLE, 'restarting')
        return session_store_pb2.DecideWakeResponse(decision=_Decision.DECISION_START)

    async def list_waiting_sessions(
        self, request: session_store_pb2.ListWaitingSessionsRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        del request
        self.lists += 1
        if self._hanging:
            await asyncio.Event().wait()
        if self.lists <= self._unavailable_calls:
            await context.abort(grpc.StatusCode.UNAVAILABLE, 'restarting')
        return session_store_pb2.ListWaitingSessionsResponse(
            sessions=[session_store_pb2.ListWaitingSessionsResponse.WaitingSession(session_id='sesn-41')]
        )

    def register(self, server: grpc.aio.Server) -> None:
        handlers = {
            'DecideWake': grpc.unary_unary_rpc_method_handler(
                self.decide_wake,
                request_deserializer=session_store_pb2.DecideWakeRequest.FromString,
                response_serializer=session_store_pb2.DecideWakeResponse.SerializeToString,
            ),
            'ListWaitingSessions': grpc.unary_unary_rpc_method_handler(
                self.list_waiting_sessions,
                request_deserializer=session_store_pb2.ListWaitingSessionsRequest.FromString,
                response_serializer=session_store_pb2.ListWaitingSessionsResponse.SerializeToString,
            ),
        }
        service = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore'].full_name
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(service, handlers),))


@contextlib.contextmanager
def _unavailable_at_first(calls: int, *, hanging: bool = False) -> Iterator[tuple[str, _UnavailableAtFirst]]:
    """Serve a session store that ends the first `calls` calls of each rpc UNAVAILABLE, or never answers."""
    servicer = _UnavailableAtFirst(unavailable_calls=calls, hanging=hanging)
    with in_process_grpc.serving_in_thread(servicer.register) as target:
        yield target, servicer


def test_the_decision_for_a_session_with_an_unread_message_is_start() -> None:
    with _session_store() as (target, served):
        harness.append(served, 'r-1')

        decision = _as_the_dispatcher(target, lambda store: store.decide_wake(harness.TOKEN))

    assert decision == _Decision.DECISION_START


def test_the_decision_for_a_session_without_work_is_no_work() -> None:
    with _session_store() as (target, _):
        decision = _as_the_dispatcher(target, lambda store: store.decide_wake(harness.TOKEN))

    assert decision == _Decision.DECISION_NO_WORK


def test_a_token_that_resolves_to_no_session_fails_the_decision() -> None:
    with _session_store() as (target, _), pytest.raises(session_store.SessionStoreError, match='PERMISSION_DENIED'):
        _as_the_dispatcher(target, lambda store: store.decide_wake('a-token-of-no-session'))


def test_the_list_holds_a_waiting_session_and_the_time_it_has_waited_since() -> None:
    with _session_store() as (target, served):
        harness.append(served, 'r-1')

        page = _as_the_dispatcher(target, lambda store: store.list_waiting_sessions(after_session_id=None))

    assert [
        (session.session_id, session.waiting_since.ToDatetime(tzinfo=datetime.UTC)) for session in page.sessions
    ] == [(harness.SESSION_ID, harness.START)]
    assert page.more is False


def test_the_list_reads_on_from_the_session_id_it_is_given() -> None:
    with _session_store() as (target, served):
        harness.append(served, 'r-1')

        page = _as_the_dispatcher(
            target, lambda store: store.list_waiting_sessions(after_session_id=harness.SESSION_ID)
        )

    assert list(page.sessions) == []


def test_a_list_that_ends_unavailable_is_asked_for_again() -> None:
    with _unavailable_at_first(calls=1) as (target, servicer):
        page = _as_the_dispatcher(target, lambda store: store.list_waiting_sessions(after_session_id=None))

    assert [session.session_id for session in page.sessions] == ['sesn-41']
    assert servicer.lists == 2


def test_a_list_that_stays_unavailable_fails_after_three_attempts() -> None:
    with (
        _unavailable_at_first(calls=5) as (target, servicer),
        pytest.raises(session_store.SessionStoreError, match='ListWaitingSessions ended UNAVAILABLE'),
    ):
        _as_the_dispatcher(target, lambda store: store.list_waiting_sessions(after_session_id=None))

    assert servicer.lists == 3


def test_a_decision_that_ends_unavailable_fails_and_is_not_asked_for_again() -> None:
    with (
        _unavailable_at_first(calls=1) as (target, servicer),
        pytest.raises(session_store.SessionStoreError, match='DecideWake ended UNAVAILABLE'),
    ):
        _as_the_dispatcher(target, lambda store: store.decide_wake('token-of-sesn-41'))

    assert servicer.decisions == 1


@pytest.mark.parametrize(
    ('call', 'rpc'),
    [
        pytest.param(lambda store: store.decide_wake('token-of-sesn-41'), 'DecideWake', id='decision'),
        pytest.param(
            lambda store: store.list_waiting_sessions(after_session_id=None), 'ListWaitingSessions', id='list'
        ),
    ],
)
def test_a_call_the_session_store_does_not_answer_fails_at_its_deadline(
    call: Callable[[session_store.GrpcSessionStore], Awaitable[object]], rpc: str
) -> None:
    with (
        _unavailable_at_first(calls=0, hanging=True) as (target, _),
        pytest.raises(session_store.SessionStoreError, match=f'{rpc} ended DEADLINE_EXCEEDED'),
    ):
        _as_the_dispatcher(target, call, call_timeout=datetime.timedelta(milliseconds=50))


def test_a_channel_to_anything_but_an_https_url_is_refused() -> None:
    with pytest.raises(ValueError, match='https://'):
        session_store.channel('http://themis-session-store.example')
