"""The worker's reading of its own session: whether it resolves, and which data scope it states."""

from __future__ import annotations

import contextlib
import time

import grpc
import pytest

from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import connection_wait, session_scope
from themis.services.sandbox_worker.tests import dataset_fakes


def _resolve(answer: dataset_fakes.Answer) -> auth_pb2.SessionContext:
    with dataset_fakes.serving_auth(dataset_fakes.AuthService(answer)) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        return resolver.resolve(timeout=5, wait_for_ready=True)


def _late_auth_service(session: auth_pb2.SessionContext) -> contextlib.AbstractContextManager[grpc.Channel]:
    """A channel to an auth service that it reaches at its second attempt to connect, the first being refused."""
    return dataset_fakes.reached_late(dataset_fakes.auth_server(dataset_fakes.AuthService(session)))


def test_a_session_that_resolves_is_answered_as_the_auth_service_states_it() -> None:
    session = harness.family_session('f-7')
    assert _resolve(session) == session


def test_a_token_the_auth_service_refuses_does_not_resolve() -> None:
    with pytest.raises(session_mod.UnresolvedSessionError):
        _resolve(grpc.StatusCode.PERMISSION_DENIED)


def test_a_stored_record_the_auth_service_cannot_read_is_told_apart_from_a_refused_token() -> None:
    with pytest.raises(session_scope.MalformedSessionRecordError):
        _resolve(grpc.StatusCode.INTERNAL)


@pytest.mark.parametrize(
    'answer',
    [
        # The platform's refusal of the worker's own call, such as a missing right to invoke the service.
        dataset_fakes.Unmarked(grpc.StatusCode.PERMISSION_DENIED),
        dataset_fakes.Unmarked(grpc.StatusCode.INTERNAL),
        dataset_fakes.Unmarked(grpc.StatusCode.UNAUTHENTICATED),
        dataset_fakes.Unmarked(grpc.StatusCode.UNAVAILABLE),
        # The service's own word that it cannot answer now, as on a stale ACL.
        grpc.StatusCode.UNAVAILABLE,
    ],
    ids=['PERMISSION_DENIED', 'INTERNAL', 'UNAUTHENTICATED', 'UNAVAILABLE', 'UNAVAILABLE from the service'],
)
def test_a_status_that_is_not_the_services_own_verdict_is_a_fault(answer: dataset_fakes.Answer) -> None:
    with pytest.raises(grpc.RpcError) as raised:
        _resolve(answer)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is (answer.code if isinstance(answer, dataset_fakes.Unmarked) else answer)


def test_a_call_that_waits_for_its_connection_is_answered_by_a_service_reached_only_after_a_failed_attempt() -> None:
    session = harness.family_session('f-7')
    with _late_auth_service(session) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        assert resolver.resolve(timeout=10, wait_for_ready=True) == session


def test_a_call_that_does_not_wait_for_its_connection_fails_when_the_attempt_to_connect_does() -> None:
    # The deadline does not cover the connection: the call ends as soon as the attempt to connect has failed.
    started = time.monotonic()
    with _late_auth_service(harness.family_session('f-7')) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        with pytest.raises(grpc.RpcError) as raised:
            resolver.resolve(timeout=10, wait_for_ready=False)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.UNAVAILABLE
    assert time.monotonic() - started < 5


def test_an_auth_service_not_reached_within_the_deadline_is_a_fault_that_says_so() -> None:
    started = time.monotonic()
    with grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        with pytest.raises(connection_wait.ServiceNotReachedError, match='the auth service could not be reached'):
            resolver.resolve(timeout=0.3, wait_for_ready=True)
    # The call waited its deadline out, where one that does not wait fails at once.
    assert time.monotonic() - started >= 0.3


@pytest.mark.parametrize('wait_for_ready', [True, False], ids=['waiting for a connection', 'not waiting for one'])
def test_an_auth_service_that_stalls_is_a_fault_at_the_callers_deadline(wait_for_ready: bool) -> None:
    # Without the deadline the call would wait out the stall and then succeed. The service was reached, so the
    # fault is the deadline's own status and not that of a service out of reach.
    stalling = dataset_fakes.AuthService(harness.family_session('f-7'), stall_s=5)
    started = time.monotonic()
    with dataset_fakes.serving_auth(stalling) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        with pytest.raises(grpc.RpcError) as raised:
            resolver.resolve(timeout=0.2, wait_for_ready=wait_for_ready)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED
    assert time.monotonic() - started < stalling.stall_s


@pytest.mark.parametrize(
    ('session', 'family_ids'),
    [
        (harness.family_session('f-7'), ('f-7',)),
        (harness.family_session('f-8', 'f-7'), ('f-8', 'f-7')),
        (harness.empty_scope_session(), ()),
    ],
    ids=['one family', 'two families, in the order stated', 'the empty scope'],
)
def test_a_session_s_data_scope_is_the_families_it_lists(
    session: auth_pb2.SessionContext, family_ids: tuple[str, ...]
) -> None:
    assert session_scope.data_scope(session) == family_ids


def test_a_session_that_states_no_scope_is_not_read_as_the_empty_scope() -> None:
    with pytest.raises(session_scope.NoDataScopeError):
        session_scope.data_scope(harness.scopeless_session())
