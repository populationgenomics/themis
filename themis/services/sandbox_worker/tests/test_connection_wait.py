"""A call that waits for its connection, and what its deadline says of a service that was not reached."""

from __future__ import annotations

import concurrent.futures
import threading
from collections.abc import Callable
from typing import override

import grpc
import pytest

from themis.rpc import auth_pb2, auth_pb2_grpc
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import connection_wait
from themis.services.sandbox_worker.tests import dataset_fakes, loopback_link

_REQUEST = auth_pb2.ResolveTokenRequest(session_token=dataset_fakes.SESSION_TOKEN)
# How long a test waits for something that is under way.
_WAIT_S = 10.0


def _call(channel: grpc.Channel, *, timeout: float, left_of: float | None = None) -> auth_pb2.SessionContext:
    """One call on `channel`, made as the worker's calls at the start are."""
    return connection_wait.call(
        auth_pb2_grpc.AuthStub(channel).ResolveSession,
        _REQUEST,
        channel=channel,
        service='the auth service',
        timeout=timeout,
        left_of=left_of,
    )


def _await_report(channel: grpc.Channel, state: grpc.ChannelConnectivity, *, try_to_connect: bool = False) -> None:
    """Return once gRPC has reported `channel` in `state` to a subscriber that begins here.

    gRPC reports to a channel's subscribers in the order they subscribed, so every earlier one has had that report.

    Args:
        channel: The channel.
        state: The state to wait for.
        try_to_connect: Whether to ask the channel for a connection. gRPC acts on that at the channel's next change
            of state, or after 0.2 s without one: asked of a channel that has a connection, it has the channel
            attempt a new one once the connection is lost.
    """
    reported = threading.Event()

    def note(now: grpc.ChannelConnectivity) -> None:
        if now is state:
            reported.set()

    channel.subscribe(note, try_to_connect=try_to_connect)
    try:
        assert reported.wait(timeout=_WAIT_S)
    finally:
        channel.unsubscribe(note)


class _ReportedFirst(grpc.UnaryUnaryClientInterceptor):
    """Holds a call back until gRPC has reported the channel in a state to the subscriber `call` made for it.

    A call's deadline begins when the call goes on to the channel, so the reports up to that state do not race it.
    """

    def __init__(self, channel: grpc.Channel, state: grpc.ChannelConnectivity, *, try_to_connect: bool = False) -> None:
        self._channel = channel
        self._state = state
        self._try_to_connect = try_to_connect

    @override
    def intercept_unary_unary[Request, Response](
        self,
        continuation: Callable[[grpc.ClientCallDetails, Request], Response],
        client_call_details: grpc.ClientCallDetails,
        request: Request,
    ) -> Response:
        _await_report(self._channel, self._state, try_to_connect=self._try_to_connect)
        return continuation(client_call_details, request)


def _once_reported(
    channel: grpc.Channel, state: grpc.ChannelConnectivity, *, try_to_connect: bool = False
) -> grpc.Channel:
    """`channel`, with each call on it held back as `_ReportedFirst` holds one."""
    return grpc.intercept_channel(channel, _ReportedFirst(channel, state, try_to_connect=try_to_connect))


def test_the_call_is_answered_by_a_service_that_its_channel_reaches_only_at_a_later_attempt() -> None:
    # The caller passes no flag: a call made through `call` waits for its connection.
    session = harness.family_session('f-7')
    server = dataset_fakes.auth_server(dataset_fakes.AuthService(session))
    with dataset_fakes.reached_late(server) as channel:
        assert _call(channel, timeout=_WAIT_S) == session


def test_a_bounded_wait_between_attempts_reaches_a_service_whose_first_attempts_to_connect_failed() -> None:
    # gRPC's own waits between two attempts start at a second and grow, so a channel's fourth attempt comes after
    # some five seconds, past this deadline. Bounded at a tenth of a second, the waits put it within half a second.
    session = harness.family_session('f-7')
    with (
        dataset_fakes.auth_server(dataset_fakes.AuthService(session)) as server,
        loopback_link.to(server, refusing=3) as link,
        grpc.insecure_channel(link.target, options=connection_wait.reconnecting_within(0.1)) as channel,
    ):
        assert _call(channel, timeout=3) == session


def test_a_deadline_that_passes_without_a_connection_names_the_service_as_not_reached() -> None:
    with (
        grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel,
        pytest.raises(connection_wait.ServiceNotReachedError) as raised,
    ):
        _call(_once_reported(channel, grpc.ChannelConnectivity.TRANSIENT_FAILURE, try_to_connect=True), timeout=0.3)
    message = str(raised.value)
    assert 'the auth service could not be reached within 0.3 s' in message
    # Nothing listens there, so the channel's attempts to connect failed.
    assert grpc.ChannelConnectivity.TRANSIENT_FAILURE.name in message
    # gRPC's own status stays with the error as its cause.
    cause = raised.value.__cause__
    assert isinstance(cause, grpc.Call)
    assert cause.code() is grpc.StatusCode.DEADLINE_EXCEEDED


def test_a_call_that_had_the_rest_of_a_longer_deadline_states_both() -> None:
    # The seconds the call had are not the deadline of the step it belongs to, and the fault does not pass them
    # off as that.
    with (
        grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel,
        pytest.raises(connection_wait.ServiceNotReachedError) as raised,
    ):
        _call(
            _once_reported(channel, grpc.ChannelConnectivity.TRANSIENT_FAILURE, try_to_connect=True),
            timeout=0.3,
            left_of=5,
        )
    assert 'the auth service could not be reached within the 0.3 s that were left of 5.0 s' in str(raised.value)


def test_a_deadline_that_a_reached_service_runs_into_stays_grpcs_own_status() -> None:
    stalling = dataset_fakes.AuthService(harness.family_session('f-7'), stall_s=5)
    with dataset_fakes.serving_auth(stalling) as channel, pytest.raises(grpc.RpcError) as raised:
        # The channel connects after `call` has subscribed, as it does under a call that asks for the connection.
        _call(_once_reported(channel, grpc.ChannelConnectivity.READY, try_to_connect=True), timeout=0.2)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED


class _SeveredFirst(grpc.UnaryUnaryClientInterceptor):
    """Takes the channel's connection away before a call goes on to the channel."""

    def __init__(self, severable: dataset_fakes.Severable) -> None:
        self._severable = severable

    @override
    def intercept_unary_unary[Request, Response](
        self,
        continuation: Callable[[grpc.ClientCallDetails, Request], Response],
        client_call_details: grpc.ClientCallDetails,
        request: Request,
    ) -> Response:
        self._severable.sever(refusing=None)
        return continuation(client_call_details, request)


def test_a_connection_that_was_lost_before_the_call_was_made_is_not_one_the_call_had() -> None:
    # The channel is first reported READY, as it was before the loss. The reports after that are of a channel that
    # looks for a connection and gets none.
    service = dataset_fakes.AuthService(harness.family_session('f-7'))
    with dataset_fakes.severable(dataset_fakes.auth_server(service)) as severable:
        losing = grpc.intercept_channel(
            severable.channel,
            _SeveredFirst(severable),
            _ReportedFirst(severable.channel, grpc.ChannelConnectivity.TRANSIENT_FAILURE, try_to_connect=True),
        )
        with pytest.raises(connection_wait.ServiceNotReachedError, match='the auth service could not be reached'):
            _call(losing, timeout=0.3)
    assert service.calls == 0


def test_a_deadline_on_a_channel_that_had_its_connection_before_the_call_and_kept_it_stays_grpcs_own_status() -> None:
    # A further attempt at a call is made on such a channel. Its one report is READY, from before the call.
    service = dataset_fakes.AuthService(harness.family_session('f-7'))
    with dataset_fakes.serving_auth(service) as channel:
        _call(channel, timeout=_WAIT_S)
        # gRPC's reports can trail the call they began under: its last known state is the next call's first report.
        _await_report(channel, grpc.ChannelConnectivity.READY)
        service.stall_s = 5
        with pytest.raises(grpc.RpcError) as raised:
            _call(_once_reported(channel, grpc.ChannelConnectivity.READY), timeout=0.2)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED
    assert service.calls == 2


class _ClosingUnderACall(auth_pb2_grpc.AuthServicer):
    """An auth service that holds its first call, and closes its connections in good order under the next.

    The close tells a channel to send no further call on its connection, and lets the calls under way go on. The
    service answers neither call until it is released.

    A server drops a connection it has closed in good order once no call is left on it, and its own deadline for a
    call ends that call. With the second call alone on the connection, the server would drop it at that deadline,
    and a caller whose own deadline came no sooner would get UNAVAILABLE. The first call keeps the connection.

    Attributes:
        calls: How often `ResolveSession` was called.
        holding: Set once the service has its first call.
        released: Set to have the service answer the calls it holds.
    """

    def __init__(self, server: grpc.Server) -> None:
        self.calls = 0
        self.holding = threading.Event()
        self.released = threading.Event()
        self._server = server

    @override
    def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.ServicerContext
    ) -> auth_pb2.SessionContext:
        self.calls += 1
        if self.calls == 1:
            self.holding.set()
        else:
            self._server.stop(grace=_WAIT_S)
        self.released.wait(timeout=_WAIT_S)
        return harness.family_session('f-7')

    @override
    def GetAccess(
        self, request: auth_pb2.GetAccessRequest, context: grpc.ServicerContext
    ) -> auth_pb2.GetAccessResponse:
        context.abort(grpc.StatusCode.UNIMPLEMENTED, 'the worker never asks what a person may reach')


def test_a_deadline_under_a_call_whose_connection_the_service_closed_in_good_order_stays_grpcs_own_status() -> None:
    # The channel is reported READY and then IDLE, and attempts no connection: its call is with the service.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as threads:
        server = grpc.server(threads)
        service = _ClosingUnderACall(server)
        auth_pb2_grpc.add_AuthServicer_to_server(service, server)
        port = server.add_insecure_port('127.0.0.1:0')
        server.start()
        try:
            with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
                kept = auth_pb2_grpc.AuthStub(channel).ResolveSession.future(_REQUEST, timeout=_WAIT_S)
                assert service.holding.wait(timeout=_WAIT_S)
                with pytest.raises(grpc.RpcError) as raised:
                    # Held back, the call reaches the service, and the service closes, after the report of READY.
                    _call(_once_reported(channel, grpc.ChannelConnectivity.READY), timeout=0.3)
                kept.cancel()
        finally:
            service.released.set()
            server.stop(grace=None).wait(timeout=_WAIT_S)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED
    assert service.calls == 2


def test_a_status_the_service_sends_is_raised_as_it_is() -> None:
    unavailable = dataset_fakes.AuthService(grpc.StatusCode.UNAVAILABLE)
    with dataset_fakes.serving_auth(unavailable) as channel, pytest.raises(grpc.RpcError) as raised:
        _call(channel, timeout=5)
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.UNAVAILABLE
    assert raised.value.details() == 'as the auth service says'


def test_a_deadline_that_passes_before_the_channel_reported_a_state_stays_grpcs_own_status() -> None:
    # gRPC reports to a channel's subscribers one after the other, on one thread. A subscriber that does not
    # return keeps every report from the ones after it, so the call ends with nothing known of its channel.
    held, release = threading.Event(), threading.Event()

    def hold(_state: grpc.ChannelConnectivity) -> None:
        held.set()
        release.wait(timeout=_WAIT_S)

    with grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel:
        channel.subscribe(hold)
        try:
            assert held.wait(timeout=_WAIT_S)
            with pytest.raises(grpc.RpcError) as raised:
                _call(channel, timeout=0.2)
        finally:
            release.set()
    assert isinstance(raised.value, grpc.Call)
    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED
