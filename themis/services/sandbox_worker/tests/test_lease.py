"""The worker's writer lease: taking it, renewing and releasing it one call at a time, and its rpcs over gRPC.

`lease.take`, `lease.HeldLease` and `lease.renewing` run over `lease_fakes.FakeLeasePort`, and `renewing` is given
stand-ins for its pause and for the thread it renews on, so no time passes. `lease.SessionStoreLease` calls the
real session store servicer, served in this process behind the auth interceptor over its fixture storage. Those
tests arrange a session and read it back as the web tier does, through the session store's own test harness.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import datetime
import socket
import threading
from collections.abc import Callable, Iterator, Mapping
from typing import override

import grpc
import pytest

from themis.rpc import session_store_pb2, session_store_pb2_grpc
from themis.services.sandbox_worker import lease
from themis.services.sandbox_worker.tests import lease_fakes
from themis.services.session_store import fixture
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store.tests import harness
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

# How long a wait for something that a test has under way lasts before the test fails in place of hanging.
_WAIT_S = 10.0
# A bound on the pauses of one `renewing`, far above what any test here expects, so a loop that does not stop
# fails its test in place of spinning.
_MOST_PAUSES = 20
# What a status that no servicer wrote can say: the address that the caller failed to reach.
_TRANSPORT_TEXT = 'connection to 10.20.30.40:8443 was reset by the proxy'


def _held(port: lease.LeasePort) -> lease.HeldLease:
    """A held lease of epoch 7 through `port`."""
    return lease.HeldLease(port, lease.Grant(epoch=7, expires_at=lease_fakes.EXPIRES_AT))


def test_a_granted_take_gives_a_held_lease_of_the_grants_epoch() -> None:
    port = lease_fakes.FakeLeasePort(take=[lease.Grant(epoch=7, expires_at=lease_fakes.EXPIRES_AT)])

    held = lease.take(port, holder='exec-1', storage_format=3)

    assert isinstance(held, lease.HeldLease)
    assert held.epoch == 7
    assert port.calls == [lease_fakes.Take(holder='exec-1', storage_format=3)]


def test_a_lease_that_was_taken_is_renewed_through_the_port_it_was_taken_from() -> None:
    port = lease_fakes.FakeLeasePort(
        take=[lease.Grant(epoch=7, expires_at=lease_fakes.EXPIRES_AT)], renew=[lease_fakes.EXPIRES_AT]
    )
    held = lease.take(port, holder='exec-1', storage_format=3)
    assert isinstance(held, lease.HeldLease)

    held.renew(timeout=4.0)

    assert port.calls[1:] == [lease_fakes.Renew(epoch=7, timeout=4.0)]


@pytest.mark.parametrize('refusal', [lease.Refusal.HELD_ELSEWHERE, lease.Refusal.NO_WORK, lease.Refusal.STORAGE_FORMAT])
def test_a_take_that_is_not_granted_returns_the_refusal(refusal: lease.Refusal) -> None:
    port = lease_fakes.FakeLeasePort(take=[refusal])

    assert lease.take(port, holder='exec-1', storage_format=3) is refusal
    assert port.calls == [lease_fakes.Take(holder='exec-1', storage_format=3)]


def test_a_take_is_made_again_while_the_session_store_is_out_of_reach() -> None:
    port = lease_fakes.FakeLeasePort(
        take=[
            lease.StoreUnreachableError('first attempt'),
            lease.StoreUnreachableError('second attempt'),
            lease.Grant(epoch=7, expires_at=lease_fakes.EXPIRES_AT),
        ]
    )

    held = lease.take(port, holder='exec-1', storage_format=3)

    assert isinstance(held, lease.HeldLease)
    assert held.epoch == 7
    assert port.calls == [
        lease_fakes.Take(holder='exec-1', storage_format=3),
        lease_fakes.Take(holder='exec-1', storage_format=3),
        lease_fakes.Take(holder='exec-1', storage_format=3),
    ]


def test_a_take_gives_up_after_three_attempts_that_found_the_session_store_out_of_reach() -> None:
    third = lease.StoreUnreachableError('third attempt')
    port = lease_fakes.FakeLeasePort(
        take=[lease.StoreUnreachableError('first attempt'), lease.StoreUnreachableError('second attempt'), third]
    )

    with pytest.raises(lease.StoreUnreachableError) as unreached:
        lease.take(port, holder='exec-1', storage_format=3)

    assert unreached.value is third
    assert len(port.calls) == 3


def test_a_renewal_states_the_epoch_and_passes_its_timeout_on() -> None:
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT])
    held = _held(port)

    held.renew(timeout=4.0)

    assert port.calls == [lease_fakes.Renew(epoch=7, timeout=4.0)]


def test_a_renewal_without_a_timeout_of_its_own_gets_the_one_of_a_call() -> None:
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT])
    held = _held(port)

    held.renew()

    assert port.calls == [lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S)]


def test_a_renewal_that_is_granted_leaves_the_lease_held() -> None:
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT])
    held = _held(port)

    held.renew()

    assert held.lost is None
    assert held.released is False


def test_a_refused_renewal_marks_the_lease_lost() -> None:
    refusal = lease.LeaseLostError('the epoch is not that of the session')
    port = lease_fakes.FakeLeasePort(renew=[refusal])
    held = _held(port)

    with pytest.raises(lease.LeaseLostError) as lost:
        held.renew()

    assert lost.value is refusal
    assert held.lost is refusal


def test_a_renewal_of_a_lost_lease_raises_the_refusal_and_makes_no_call() -> None:
    refusal = lease.LeaseLostError('another worker took the lease')
    port = lease_fakes.FakeLeasePort(renew=[refusal])
    held = _held(port)
    with pytest.raises(lease.LeaseLostError):
        held.renew()

    with pytest.raises(lease.LeaseLostError) as again:
        held.renew()

    assert again.value is refusal
    assert port.calls == [lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S)]


def test_a_release_of_a_lost_lease_raises_the_refusal_and_makes_no_call() -> None:
    refusal = lease.LeaseLostError('another worker took the lease')
    port = lease_fakes.FakeLeasePort(renew=[refusal])
    held = _held(port)
    with pytest.raises(lease.LeaseLostError):
        held.renew()

    with pytest.raises(lease.LeaseLostError) as again:
        held.release(timer=None, workspace_not_saved=None)

    assert again.value is refusal
    assert port.calls == [lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S)]


def test_a_renewal_that_cannot_reach_the_session_store_raises_and_leaves_the_lease_held() -> None:
    unreached = lease.StoreUnreachableError('no answer')
    port = lease_fakes.FakeLeasePort(renew=[unreached])
    held = _held(port)

    with pytest.raises(lease.StoreUnreachableError) as raised:
        held.renew()

    assert raised.value is unreached
    assert held.lost is None
    assert held.released is False


def test_a_renewal_after_one_that_could_not_reach_the_session_store_is_made() -> None:
    port = lease_fakes.FakeLeasePort(renew=[lease.StoreUnreachableError('no answer'), lease_fakes.EXPIRES_AT])
    held = _held(port)
    with pytest.raises(lease.StoreUnreachableError):
        held.renew()

    held.renew()

    assert port.calls == [
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
    ]


def test_a_renewal_of_a_released_lease_makes_no_call() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    held.release(timer=None, workspace_not_saved=None)

    held.renew()

    assert port.calls == [lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)]
    assert held.lost is None


def test_a_release_that_the_session_store_makes_marks_the_lease_released() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)

    released = held.release(timer=None, workspace_not_saved=None)

    assert released is True
    assert held.released is True


def test_a_release_states_the_epoch_the_timer_and_why_the_workspace_was_not_saved() -> None:
    timer = datetime.datetime(2031, 5, 17, 11, 45, tzinfo=datetime.UTC)
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)

    held.release(timer=timer, workspace_not_saved='the last push failed (GitError)')

    assert port.calls == [
        lease_fakes.Release(epoch=7, timer=timer, workspace_not_saved='the last push failed (GitError)')
    ]


def test_a_second_release_of_a_released_lease_answers_released_and_makes_no_call() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    held.release(timer=None, workspace_not_saved=None)

    again = held.release(timer=None, workspace_not_saved=None)

    assert again is True
    assert port.calls == [lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)]


def test_a_release_that_the_session_store_keeps_the_lease_at_leaves_it_held() -> None:
    port = lease_fakes.FakeLeasePort(release=[False])
    held = _held(port)

    released = held.release(timer=None, workspace_not_saved=None)

    assert released is False
    assert held.released is False
    assert held.lost is None


def test_a_kept_lease_is_renewed_again() -> None:
    port = lease_fakes.FakeLeasePort(release=[False], renew=[lease_fakes.EXPIRES_AT])
    held = _held(port)
    held.release(timer=None, workspace_not_saved=None)

    held.renew()

    assert port.calls == [
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
    ]


def test_a_refused_release_marks_the_lease_lost() -> None:
    refusal = lease.LeaseLostError('another worker took the lease')
    port = lease_fakes.FakeLeasePort(release=[refusal])
    held = _held(port)

    with pytest.raises(lease.LeaseLostError) as lost:
        held.release(timer=None, workspace_not_saved=None)

    assert lost.value is refusal
    assert held.lost is refusal
    assert held.released is False


def test_a_release_is_made_again_while_the_session_store_is_out_of_reach() -> None:
    port = lease_fakes.FakeLeasePort(
        release=[lease.StoreUnreachableError('first attempt'), lease.StoreUnreachableError('second attempt'), True]
    )
    held = _held(port)

    released = held.release(timer=None, workspace_not_saved=None)

    assert released is True
    assert port.calls == [
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
    ]


def test_a_release_gives_up_after_three_attempts_and_the_lease_is_neither_released_nor_lost() -> None:
    third = lease.StoreUnreachableError('third attempt')
    port = lease_fakes.FakeLeasePort(
        release=[lease.StoreUnreachableError('first attempt'), lease.StoreUnreachableError('second attempt'), third]
    )
    held = _held(port)

    with pytest.raises(lease.StoreUnreachableError) as unreached:
        held.release(timer=None, workspace_not_saved=None)

    assert unreached.value is third
    assert len(port.calls) == 3
    assert held.released is False
    assert held.lost is None


def test_a_renewal_that_cannot_have_its_turn_within_its_timeout_cannot_tell_and_makes_no_call() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    in_the_port = port.hold('release')
    releasing = threading.Thread(target=held.release, kwargs={'timer': None, 'workspace_not_saved': None})
    releasing.start()
    assert in_the_port.reached.wait(_WAIT_S)

    with pytest.raises(lease.StoreUnreachableError, match='did not answer a call of the lease within'):
        held.renew(timeout=0.05)

    in_the_port.let_go()
    releasing.join(_WAIT_S)
    assert not releasing.is_alive()
    assert [type(call) for call in port.calls] == [lease_fakes.Release]


def test_a_renewal_that_starts_during_a_release_never_reaches_the_session_store() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    in_the_port = port.hold('release')
    renewal_started = threading.Event()
    raised: list[BaseException] = []

    def release() -> None:
        try:
            held.release(timer=None, workspace_not_saved=None)
        except BaseException as error:  # noqa: BLE001 - handed to the test's thread, which asserts on it
            raised.append(error)

    def renew() -> None:
        renewal_started.set()
        try:
            held.renew()
        except BaseException as error:  # noqa: BLE001 - handed to the test's thread, which asserts on it
            raised.append(error)

    releasing = threading.Thread(target=release)
    renewing = threading.Thread(target=renew)
    releasing.start()
    assert in_the_port.reached.wait(_WAIT_S)
    renewing.start()
    assert renewal_started.wait(_WAIT_S)
    in_the_port.let_go()
    releasing.join(_WAIT_S)
    renewing.join(_WAIT_S)

    assert not releasing.is_alive()
    assert not renewing.is_alive()
    assert raised == []
    # A renewal that had not waited for the release would have reached the port, which has no answer for one.
    assert port.calls == [lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)]
    assert held.released is True


class _Pauses:
    """Stands in for `asyncio.sleep` in `lease.renewing`: notes each pause and returns at once.

    Attributes:
        waited: The seconds of each pause, in order.
    """

    def __init__(self, during: Mapping[int, Callable[[], object]] | None = None) -> None:
        """Run `during[n]` inside the pause of number `n`, counted from 1."""
        self.waited: list[float] = []
        self._during = dict(during or {})

    async def __call__(self, seconds: float) -> None:
        self.waited.append(seconds)
        if len(self.waited) > _MOST_PAUSES:
            raise AssertionError(f'the renewing did not stop within {_MOST_PAUSES} pauses')
        action = self._during.get(len(self.waited))
        if action is not None:
            action()


async def _at_once(renewal: Callable[[], None]) -> None:
    """Stands in for `asyncio.to_thread` in `lease.renewing`: the renewal runs here, on the loop's thread."""
    renewal()


def test_a_held_lease_is_renewed_at_the_renewal_interval() -> None:
    port = lease_fakes.FakeLeasePort(
        renew=[lease_fakes.EXPIRES_AT, lease_fakes.EXPIRES_AT, lease.LeaseLostError('refused')]
    )
    held = _held(port)
    pauses = _Pauses()
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert pauses.waited == [lease.RENEW_INTERVAL_S, lease.RENEW_INTERVAL_S, lease.RENEW_INTERVAL_S]
    assert port.calls == [
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
    ]


def test_a_renewal_that_could_not_reach_the_session_store_is_made_again_sooner_and_the_interval_returns() -> None:
    port = lease_fakes.FakeLeasePort(
        renew=[lease.StoreUnreachableError('no answer'), lease_fakes.EXPIRES_AT, lease.LeaseLostError('refused')]
    )
    held = _held(port)
    pauses = _Pauses()
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert lease.RENEW_RETRY_S < lease.RENEW_INTERVAL_S
    assert pauses.waited == [lease.RENEW_INTERVAL_S, lease.RENEW_RETRY_S, lease.RENEW_INTERVAL_S]


def test_a_session_store_that_stays_out_of_reach_is_asked_again_at_the_retry_pause_each_time() -> None:
    port = lease_fakes.FakeLeasePort(
        renew=[
            lease.StoreUnreachableError('no answer'),
            lease.StoreUnreachableError('no answer'),
            lease.LeaseLostError('refused'),
        ]
    )
    held = _held(port)
    pauses = _Pauses()
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert pauses.waited == [lease.RENEW_INTERVAL_S, lease.RENEW_RETRY_S, lease.RENEW_RETRY_S]


def test_a_refused_renewal_is_told_once_and_ends_the_renewing() -> None:
    refusal = lease.LeaseLostError('another worker took the lease')
    port = lease_fakes.FakeLeasePort(renew=[refusal])
    held = _held(port)
    pauses = _Pauses()
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert told == [refusal]
    assert pauses.waited == [lease.RENEW_INTERVAL_S]
    assert port.calls == [lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S)]


def test_the_renewing_ends_once_the_lease_is_released_and_tells_of_no_loss() -> None:
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True])
    held = _held(port)
    pauses = _Pauses(during={2: lambda: held.release(timer=None, workspace_not_saved=None)})
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert pauses.waited == [lease.RENEW_INTERVAL_S, lease.RENEW_INTERVAL_S]
    assert told == []
    assert port.calls == [
        lease_fakes.Renew(epoch=7, timeout=lease.CALL_TIMEOUT_S),
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
    ]


def test_a_lease_that_is_released_before_the_renewing_starts_is_never_renewed() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    held.release(timer=None, workspace_not_saved=None)
    pauses = _Pauses()
    told: list[lease.LeaseLostError] = []

    asyncio.run(lease.renewing(held, lost=told.append, renew=_at_once, pause=pauses))

    assert pauses.waited == []
    assert port.calls == [lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)]


def test_the_renewing_hands_each_renewal_to_its_runner_and_calls_the_session_store_from_nowhere_else() -> None:
    port = lease_fakes.FakeLeasePort(release=[True])
    held = _held(port)
    pauses = _Pauses(during={2: lambda: held.release(timer=None, workspace_not_saved=None)})
    handed: list[Callable[[], None]] = []

    async def noted(renewal: Callable[[], None]) -> None:
        handed.append(renewal)

    told: list[lease.LeaseLostError] = []
    asyncio.run(lease.renewing(held, lost=told.append, renew=noted, pause=pauses))

    assert len(handed) == 2
    assert port.calls == [lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)]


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


@dataclasses.dataclass(frozen=True)
class _SessionStore:
    """The session store as one test reaches it.

    Attributes:
        port: The lease rpcs under test, over a channel that presents the worker's account, in the session of
            `harness.TOKEN`.
        served: The same service for the test's own calls, which state their caller themselves, with the clock
            and the wake-up queue that the service was built over.
    """

    port: lease.SessionStoreLease
    served: harness.Served


@pytest.fixture
def session_store() -> Iterator[_SessionStore]:
    """The real servicer behind the auth interceptor, over a fixture storage that holds no session."""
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
        grpc.insecure_channel(target) as channel,
    ):
        yield _SessionStore(
            port=lease.SessionStoreLease(
                grpc.intercept_channel(channel, _AsTheSandboxJob()), session_token=harness.TOKEN
            ),
            served=harness.Served(
                stub=session_store_pb2_grpc.SessionStoreStub(channel), clock=clock, wake_ups=wake_ups
            ),
        )


def _idle_session(served: harness.Served) -> int:
    """A session whose one message is acknowledged and whose worker `exec-1` holds its lease; that epoch."""
    epoch = harness.leased(served, 'exec-1')
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    return epoch


def test_the_port_is_granted_the_lease_of_a_session_with_an_unread_message(session_store: _SessionStore) -> None:
    harness.append(session_store.served, 'r-1')

    answer = session_store.port.take(holder='exec-1', storage_format=1)

    assert answer == lease.Grant(epoch=1, expires_at=harness.START + datetime.timedelta(minutes=2))


def test_the_port_reports_a_live_lease_of_another_execution_as_held_elsewhere(session_store: _SessionStore) -> None:
    harness.leased(session_store.served, 'exec-1')

    answer = session_store.port.take(holder='exec-2', storage_format=1)

    assert answer is lease.Refusal.HELD_ELSEWHERE


def test_the_port_reports_a_session_without_work(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)
    harness.release(session_store.served, epoch=epoch)

    answer = session_store.port.take(holder='exec-2', storage_format=1)

    assert answer is lease.Refusal.NO_WORK


def test_the_port_reports_a_storage_format_that_a_newer_harness_has_passed(session_store: _SessionStore) -> None:
    harness.append(session_store.served, 'r-1')
    harness.take(session_store.served, 'exec-1', storage_format=3)
    session_store.served.clock.advance(datetime.timedelta(minutes=2))

    answer = session_store.port.take(holder='exec-2', storage_format=2)

    assert answer is lease.Refusal.STORAGE_FORMAT


def test_the_port_states_the_storage_format_of_its_harness_with_the_take(session_store: _SessionStore) -> None:
    harness.append(session_store.served, 'r-1')

    session_store.port.take(holder='exec-1', storage_format=4)

    assert harness.transcript(session_store.served).storage_format == 4


def test_a_renewal_through_the_port_extends_the_lease_and_returns_the_new_expiry(
    session_store: _SessionStore,
) -> None:
    epoch = harness.leased(session_store.served, 'exec-1')
    session_store.served.clock.advance(datetime.timedelta(minutes=1))

    expires_at = session_store.port.renew(epoch, timeout=_WAIT_S)

    assert expires_at == harness.START + datetime.timedelta(minutes=3)
    session_store.served.clock.advance(datetime.timedelta(minutes=1, seconds=30))
    assert harness.transcript(session_store.served).lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_a_renewal_under_the_epoch_of_a_replaced_worker_is_a_lost_lease(session_store: _SessionStore) -> None:
    stale = harness.leased(session_store.served, 'exec-1')
    session_store.served.clock.advance(datetime.timedelta(minutes=2))
    harness.take(session_store.served, 'exec-2')

    with pytest.raises(lease.LeaseLostError, match='epoch 1'):
        session_store.port.renew(stale, timeout=_WAIT_S)


def test_a_renewal_after_the_expiry_is_a_lost_lease_although_nobody_took_over(session_store: _SessionStore) -> None:
    epoch = harness.leased(session_store.served, 'exec-1')
    session_store.served.clock.advance(datetime.timedelta(minutes=2))

    with pytest.raises(lease.LeaseLostError):
        session_store.port.renew(epoch, timeout=_WAIT_S)


def test_a_release_through_the_port_is_kept_while_an_inbound_message_is_unread(session_store: _SessionStore) -> None:
    epoch = harness.leased(session_store.served, 'exec-1')

    released = session_store.port.release(epoch, timer=None, workspace_not_saved=None)

    assert released is False
    assert harness.transcript(session_store.served).lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_a_release_through_the_port_gives_the_lease_up_when_nothing_is_unread(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)

    released = session_store.port.release(epoch, timer=None, workspace_not_saved=None)

    assert released is True
    assert harness.transcript(session_store.served).lease_state == session_store_pb2.LEASE_STATE_RELEASED


def test_a_release_without_a_timer_schedules_no_wake_up(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)
    session_store.served.wake_ups.enqueued.clear()

    session_store.port.release(epoch, timer=None, workspace_not_saved=None)

    assert session_store.served.wake_ups.enqueued == []


def test_a_release_with_a_timer_has_the_session_store_record_it(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)
    session_store.served.wake_ups.enqueued.clear()

    session_store.port.release(epoch, timer=harness.START + datetime.timedelta(minutes=30), workspace_not_saved=None)

    # The service schedules the wake-up its margin after the timer, which is five seconds in `harness.SETTINGS`.
    assert session_store.served.wake_ups.enqueued == [
        (harness.SESSION_ID, harness.START + datetime.timedelta(minutes=30, seconds=5))
    ]


def test_a_release_records_why_the_workspace_was_not_saved(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)

    session_store.port.release(epoch, timer=None, workspace_not_saved='the last push failed (GitError)')

    assert harness.transcript(session_store.served).last_outcome == session_store_pb2.WorkerOutcome(
        kind=session_store_pb2.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED, detail='the last push failed (GitError)'
    )


def test_a_release_after_a_push_that_landed_records_no_outcome(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)

    session_store.port.release(epoch, timer=None, workspace_not_saved=None)

    assert not harness.transcript(session_store.served).HasField('last_outcome')


def test_a_release_cuts_a_reason_to_the_length_the_session_store_records(session_store: _SessionStore) -> None:
    epoch = _idle_session(session_store.served)

    released = session_store.port.release(epoch, timer=None, workspace_not_saved='n' * 4001)

    assert released is True
    assert harness.transcript(session_store.served).last_outcome.detail == 'n' * 4000


def test_a_release_under_the_epoch_of_a_replaced_worker_is_a_lost_lease(session_store: _SessionStore) -> None:
    stale = harness.leased(session_store.served, 'exec-1')
    session_store.served.clock.advance(datetime.timedelta(minutes=2))
    harness.take(session_store.served, 'exec-2')

    with pytest.raises(lease.LeaseLostError, match='epoch 1'):
        session_store.port.release(stale, timer=None, workspace_not_saved=None)


def test_a_failed_start_is_recorded_through_the_port(session_store: _SessionStore) -> None:
    harness.append(session_store.served, 'r-1')

    session_store.port.record_start_failure(holder='exec-1', reason='the restore failed', final=False)

    assert harness.transcript(session_store.served).last_outcome == session_store_pb2.WorkerOutcome(
        kind=session_store_pb2.WorkerOutcome.KIND_START_FAILED, detail='the restore failed'
    )


def test_a_failed_start_recorded_as_final_through_the_port_ends_the_starts_for_the_session(
    session_store: _SessionStore,
) -> None:
    harness.append(session_store.served, 'r-1')

    session_store.port.record_start_failure(holder='exec-1', reason='model access is not configured', final=True)

    assert harness.transcript(session_store.served).start_limit_reached


def test_a_failed_start_that_is_not_final_leaves_the_session_below_its_start_limit(
    session_store: _SessionStore,
) -> None:
    harness.append(session_store.served, 'r-1')

    session_store.port.record_start_failure(holder='exec-1', reason='the restore failed', final=False)

    assert not harness.transcript(session_store.served).start_limit_reached


def test_the_record_of_a_failed_start_is_cut_to_the_length_the_session_store_records(
    session_store: _SessionStore,
) -> None:
    harness.append(session_store.served, 'r-1')

    session_store.port.record_start_failure(holder='exec-1', reason='n' * 4001, final=False)

    assert harness.transcript(session_store.served).last_outcome.detail == 'n' * 4000


def test_the_record_of_a_failed_start_is_refused_while_another_execution_holds_a_live_lease(
    session_store: _SessionStore,
) -> None:
    harness.leased(session_store.served, 'exec-1')

    with pytest.raises(lease.LeaseLostError):
        session_store.port.record_start_failure(holder='exec-2', reason='the restore failed', final=False)

    assert not harness.transcript(session_store.served).HasField('last_outcome')


def _take(port: lease.SessionStoreLease) -> object:
    return port.take(holder='exec-1', storage_format=1)


def _renew(port: lease.SessionStoreLease) -> object:
    # Read at the call: a test that waits a timeout out shortens it, and every other test keeps the generous one.
    return port.renew(1, timeout=lease.CALL_TIMEOUT_S)


def _release(port: lease.SessionStoreLease) -> object:
    return port.release(1, timer=None, workspace_not_saved=None)


def _record_start_failure(port: lease.SessionStoreLease) -> object:
    return port.record_start_failure(holder='exec-1', reason='the restore failed', final=False)


@pytest.mark.parametrize(
    ('call', 'message'),
    [
        (_take, 'the session store did not answer TakeLease (DEADLINE_EXCEEDED)'),
        (_renew, 'the session store did not answer RenewLease (DEADLINE_EXCEEDED)'),
        (_release, 'the session store did not answer ReleaseLease (DEADLINE_EXCEEDED)'),
        (_record_start_failure, 'the session store did not answer RecordStartFailure (DEADLINE_EXCEEDED)'),
    ],
    ids=['take', 'renew', 'release', 'record_start_failure'],
)
def test_a_session_store_that_nothing_listens_for_is_out_of_reach_and_the_error_names_no_address(
    monkeypatch: pytest.MonkeyPatch, call: Callable[[lease.SessionStoreLease], object], message: str
) -> None:
    # Each call waits for its connection for as long as its timeout allows, so the timeout is what the test takes.
    monkeypatch.setattr(lease, 'CALL_TIMEOUT_S', 0.3)
    with socket.socket() as bound:
        # Bound and never listening, so a connection to the port is refused and no other process gets the port.
        bound.bind(('127.0.0.1', 0))
        target = f'127.0.0.1:{bound.getsockname()[1]}'
        with grpc.insecure_channel(target) as channel:
            port = lease.SessionStoreLease(channel, session_token=harness.TOKEN)

            with pytest.raises(lease.StoreUnreachableError) as unreached:
                call(port)

    assert str(unreached.value) == message
    assert target not in str(unreached.value)


class _TransportStatus(grpc.GenericRpcHandler):
    """Ends every rpc FAILED_PRECONDITION with a text of its own and without the mark of a servicer."""

    @override
    def service(self, handler_call_details: grpc.HandlerCallDetails) -> grpc.RpcMethodHandler[bytes, bytes]:
        del handler_call_details
        return grpc.unary_unary_rpc_method_handler(self._end)

    @staticmethod
    def _end(request: bytes, context: grpc.ServicerContext) -> bytes:
        del request
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, _TRANSPORT_TEXT)


@contextlib.contextmanager
def _answering_with_a_transport_status() -> Iterator[grpc.Channel]:
    """A channel to a server that answers as `_TransportStatus` does."""
    server = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=2), handlers=[_TransportStatus()])
    port = server.add_insecure_port('127.0.0.1:0')
    server.start()
    try:
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            yield channel
    finally:
        server.stop(None).wait(_WAIT_S)


@pytest.mark.parametrize(
    ('call', 'message'),
    [
        (_take, 'the session store did not answer TakeLease (FAILED_PRECONDITION)'),
        (_renew, 'the session store did not answer RenewLease (FAILED_PRECONDITION)'),
        (_release, 'the session store did not answer ReleaseLease (FAILED_PRECONDITION)'),
        (_record_start_failure, 'the session store did not answer RecordStartFailure (FAILED_PRECONDITION)'),
    ],
    ids=['take', 'renew', 'release', 'record_start_failure'],
)
def test_a_failed_precondition_without_the_mark_of_the_servicer_is_no_refusal_and_its_text_is_left_out(
    call: Callable[[lease.SessionStoreLease], object], message: str
) -> None:
    with _answering_with_a_transport_status() as channel:
        port = lease.SessionStoreLease(channel, session_token=harness.TOKEN)

        with pytest.raises(lease.StoreUnreachableError) as unreached:
            call(port)

    assert str(unreached.value) == message
