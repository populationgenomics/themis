"""The writer lease of the worker's session: taking it, keeping it, and giving it back.

See session-store.md §"One writer per Analysis" and sandbox-worker.md §"The lease is taken after the restore". The
session store grants one worker at a time the right to write an Analysis's session storage. The worker asks for
that lease after it has restored the workspace, renews it for as long as the harness runs, and releases it in the
exchange that ends a run. The grant carries an epoch, which the worker states on every writer-side call, its own
and the ones it forwards from the harness.

`LeasePort` is the session store as the worker's lease code sees it, and `SessionStoreLease` is the port over gRPC.
`HeldLease` is the lease of one execution once it was granted. It makes one call at a time, so a renewal can never
reach the session store after the release, and it knows when the lease is gone. `renewing` renews it at an
interval until it is released or lost.

A lease is lost when the session store refuses a renewal or a release: it expired, or another worker took it. The
session store does not renew an expired lease, also when nobody has taken over, so a refusal is final and the
worker ends its execution.
"""

from __future__ import annotations

import abc
import dataclasses
import datetime
import enum
import logging
import threading
from collections.abc import Awaitable, Callable
from typing import override

import grpc

from themis.clients.auth import claim as claim_mod
from themis.common import authored_status
from themis.rpc import sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc

# How often a held lease is renewed, and how soon a renewal that could not reach the session store is made again.
# The session store's lease lasts two minutes, which leaves a renewal at this interval one failure to repeat.
RENEW_INTERVAL_S = 60.0
RENEW_RETRY_S = 10.0
# How long one call to the session store may take. Each call waits for its connection within this.
CALL_TIMEOUT_S = 10.0
# How often a take or a release is made before a session store that cannot be reached counts as out of reach. The
# lease names its holder, so a repeated call is answered as the first was.
_ATTEMPTS = 3
# The longest reason the session store records.
_MAX_REASON = 4000

_logger = logging.getLogger(__name__)


class LeaseLostError(Exception):
    """The session store refused a call of the lease's holder: the lease expired, or another worker took it."""


class StoreUnreachableError(Exception):
    """A call to the session store failed without the session store's own answer. The message has no address."""


class Refusal(enum.Enum):
    """Why the session store did not grant the lease. Each ends the execution without a harness.

    Attributes:
        HELD_ELSEWHERE: Another execution holds a live lease on the session.
        NO_WORK: No lease is live and the session has no work: another worker has served the Analysis.
        STORAGE_FORMAT: A harness of a newer storage format has written the session, which this image's harness
            cannot open.
    """

    HELD_ELSEWHERE = 'held_elsewhere'
    NO_WORK = 'no_work'
    STORAGE_FORMAT = 'storage_format'


@dataclasses.dataclass(frozen=True)
class Grant:
    """A granted lease.

    Attributes:
        epoch: The epoch of the grant, which every writer-side call states.
        expires_at: When the lease expires unless it is renewed.
    """

    epoch: int
    expires_at: datetime.datetime


class LeasePort(abc.ABC):
    """The session store's lease rpcs for one session, which the worker's session token names."""

    @abc.abstractmethod
    def take(self, *, holder: str, storage_format: int) -> Grant | Refusal:
        """Ask to become the writer of the session.

        Args:
            holder: The identity of this execution. A repeated call from the holder of a live lease gets the
                grant it has.
            storage_format: The storage format that this image's harness reads and writes.

        Raises:
            StoreUnreachableError: The call failed without the session store's own answer.
        """

    @abc.abstractmethod
    def renew(self, epoch: int, *, timeout: float) -> datetime.datetime:
        """Extend the lease of `epoch`, within `timeout` seconds, and return its new expiry.

        Raises:
            LeaseLostError: The session store refused: the epoch is not the session's, or the lease was released
                or has expired.
            StoreUnreachableError: The call failed without the session store's own answer.
        """

    @abc.abstractmethod
    def release(self, epoch: int, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        """Give up the lease of `epoch`, unless an inbound message is unread.

        Args:
            epoch: The epoch of the lease.
            timer: The earliest time at which a sleeping task of the session is due, as the harness reported
                it, or None where no task sleeps.
            workspace_not_saved: Why the worker's last push of the workspace failed, or None where it landed.

        Returns:
            Whether the lease is released. False where the session store kept it for an unread inbound message.

        Raises:
            LeaseLostError: The session store refused: another worker has taken the lease.
            StoreUnreachableError: The call failed without the session store's own answer.
        """

    @abc.abstractmethod
    def record_start_failure(self, *, holder: str, reason: str, final: bool) -> None:
        """Record why this execution ends before its harness ran.

        Args:
            holder: The identity of this execution.
            reason: Why the start failed, in words for a curator and an operator.
            final: Whether an execution that is started again would fail in the same way. The session store
                then starts none until a new inbound message arrives.

        Raises:
            LeaseLostError: The session store refused the record: another execution holds a live lease, or has
                served the Analysis since this one was started.
            StoreUnreachableError: The call failed without the session store's own answer.
        """


def _refused(error: grpc.RpcError) -> bool:
    """Whether `error` is the session store's own FAILED_PRECONDITION, which carries the mark of a servicer."""
    return (
        isinstance(error, grpc.Call)
        and error.code() is grpc.StatusCode.FAILED_PRECONDITION
        and authored_status.authored(error)
    )


def _unreachable(rpc: str, error: grpc.RpcError) -> StoreUnreachableError:
    # The status's own text can name the address the call was sent to, so only its code is passed on.
    code = error.code().name if isinstance(error, grpc.Call) else type(error).__name__
    return StoreUnreachableError(f'the session store did not answer {rpc} ({code})')


class SessionStoreLease(LeasePort):
    """The lease rpcs over a channel to the session store, as the worker in its session."""

    def __init__(self, channel: grpc.Channel, *, session_token: str) -> None:
        """Call over `channel`, which presents the worker's identity, in the session that `session_token` names."""
        self._stub = session_store_pb2_grpc.SessionStoreStub(channel)
        self._session_token = session_token

    def _metadata(self, epoch: int | None = None) -> claim_mod.Metadata:
        return claim_mod.metadata_for(
            sandbox_options_pb2.CALLING_AS_WORKER_SESSION, self._session_token, lease_epoch=epoch
        )

    @override
    def take(self, *, holder: str, storage_format: int) -> Grant | Refusal:
        request = session_store_pb2.TakeLeaseRequest(holder=holder, storage_format=storage_format)
        try:
            response = self._stub.TakeLease(
                request, metadata=self._metadata(), timeout=CALL_TIMEOUT_S, wait_for_ready=True
            )
        except grpc.RpcError as error:
            if _refused(error):
                return Refusal.STORAGE_FORMAT
            raise _unreachable('TakeLease', error) from error
        outcome = response.WhichOneof('outcome')
        if outcome == 'granted':
            return Grant(response.granted.epoch, response.granted.expires_at.ToDatetime(tzinfo=datetime.UTC))
        return Refusal.HELD_ELSEWHERE if outcome == 'held_elsewhere' else Refusal.NO_WORK

    @override
    def renew(self, epoch: int, *, timeout: float) -> datetime.datetime:
        try:
            response = self._stub.RenewLease(
                session_store_pb2.RenewLeaseRequest(),
                metadata=self._metadata(epoch),
                timeout=timeout,
                wait_for_ready=True,
            )
        except grpc.RpcError as error:
            if _refused(error):
                raise LeaseLostError(f'the session store refused to renew the lease of epoch {epoch}') from error
            raise _unreachable('RenewLease', error) from error
        return response.expires_at.ToDatetime(tzinfo=datetime.UTC)

    @override
    def release(self, epoch: int, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        request = session_store_pb2.ReleaseLeaseRequest()
        if timer is None:
            request.no_timer.SetInParent()
        else:
            request.earliest_timer_at.FromDatetime(timer)
        if workspace_not_saved is not None:
            request.workspace_not_saved_reason = workspace_not_saved[:_MAX_REASON]
        try:
            response = self._stub.ReleaseLease(
                request, metadata=self._metadata(epoch), timeout=CALL_TIMEOUT_S, wait_for_ready=True
            )
        except grpc.RpcError as error:
            if _refused(error):
                raise LeaseLostError(f'the session store refused the release of the lease of epoch {epoch}') from error
            raise _unreachable('ReleaseLease', error) from error
        return response.result == session_store_pb2.ReleaseLeaseResponse.RESULT_RELEASED

    @override
    def record_start_failure(self, *, holder: str, reason: str, final: bool) -> None:
        request = session_store_pb2.RecordStartFailureRequest(holder=holder, reason=reason[:_MAX_REASON], final=final)
        try:
            self._stub.RecordStartFailure(
                request, metadata=self._metadata(), timeout=CALL_TIMEOUT_S, wait_for_ready=True
            )
        except grpc.RpcError as error:
            if _refused(error):
                raise LeaseLostError('the session store refused the record of a failed start') from error
            raise _unreachable('RecordStartFailure', error) from error


def _repeated[Answer](call: Callable[[], Answer]) -> Answer:
    """The answer of `call`, made again while the session store cannot be reached, `_ATTEMPTS` times at most.

    Raises:
        StoreUnreachableError: The last attempt failed as the ones before it.
    """
    for _ in range(_ATTEMPTS - 1):
        try:
            return call()
        except StoreUnreachableError as error:
            _logger.warning('%s; asking again', error)
    return call()


def take(port: LeasePort, *, holder: str, storage_format: int) -> HeldLease | Refusal:
    """Ask for the lease, and hold it where it is granted. Blocking.

    Raises:
        StoreUnreachableError: The session store could not be reached in `_ATTEMPTS` attempts.
    """
    answer = _repeated(lambda: port.take(holder=holder, storage_format=storage_format))
    return answer if isinstance(answer, Refusal) else HeldLease(port, answer)


class HeldLease:
    """The lease of one execution from its grant: its epoch, and whether the worker still holds it.

    Every method is safe from any thread, and the calls to the session store are made one at a time. A renewal
    that waits behind a release finds the lease released and makes no call.

    Attributes:
        epoch: The epoch of the grant.
    """

    def __init__(self, port: LeasePort, grant: Grant) -> None:
        """Hold the lease that `grant` states, through `port`."""
        self._port = port
        self.epoch = grant.epoch
        self._calling = threading.Lock()
        self._released = False
        self._lost: LeaseLostError | None = None

    @property
    def released(self) -> bool:
        """Whether the session store has released the lease at the worker's request."""
        return self._released

    @property
    def lost(self) -> LeaseLostError | None:
        """The refusal that told the worker the lease is gone, or None while none has."""
        return self._lost

    def renew(self, *, timeout: float = CALL_TIMEOUT_S) -> None:
        """Extend the lease. A lease that was released is left alone. Blocking.

        The wait for the call's turn and the call itself each take `timeout` seconds at most.

        A renewal that the session store grants also shows that the worker holds the lease at that moment.

        Raises:
            LeaseLostError: The session store refused, now or at an earlier call.
            StoreUnreachableError: The session store could not be reached. The lease may still be held.
        """
        # Another call of the lease can be under way, for as long as the session store takes to answer it.
        if not self._calling.acquire(timeout=timeout):
            raise StoreUnreachableError(f'the session store did not answer a call of the lease within {timeout:g} s')
        try:
            if self._lost is not None:
                raise self._lost
            if self._released:
                return
            try:
                self._port.renew(self.epoch, timeout=timeout)
            except LeaseLostError as error:
                self._lost = error
                raise
        finally:
            self._calling.release()

    def confirm(self) -> None:
        """Renew the lease to know that the worker holds it, asking again while the session store is out of reach.

        Raises:
            LeaseLostError: The session store refused, now or at an earlier call.
            StoreUnreachableError: The session store could not be reached in `_ATTEMPTS` attempts.
        """
        _repeated(self.renew)

    def release(self, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        """Ask the session store to release the lease. Blocking.

        Returns:
            Whether the lease is released. False where the session store kept it for an unread inbound message,
            and the worker goes on holding and renewing it.

        Raises:
            LeaseLostError: The session store refused, now or at an earlier call.
            StoreUnreachableError: The session store could not be reached in `_ATTEMPTS` attempts. Whether the
                lease is released is then not known.
        """
        with self._calling:
            if self._lost is not None:
                raise self._lost
            if self._released:
                return True
            try:
                self._released = _repeated(
                    lambda: self._port.release(self.epoch, timer=timer, workspace_not_saved=workspace_not_saved)
                )
            except LeaseLostError as error:
                self._lost = error
                raise
            return self._released


async def renewing(
    held: HeldLease,
    *,
    lost: Callable[[LeaseLostError], object],
    renew: Callable[[Callable[[], None]], Awaitable[None]],
    pause: Callable[[float], Awaitable[None]],
) -> None:
    """Renew `held` every `RENEW_INTERVAL_S` until it is released or lost.

    A renewal that cannot reach the session store is made again after `RENEW_RETRY_S`. The session store decides
    when the lease is gone: it refuses the first renewal that reaches it after the expiry.

    Args:
        held: The lease to renew.
        lost: Told of the refusal that ends the renewing.
        renew: Runs one blocking renewal off the event loop, as `asyncio.to_thread` does.
        pause: Waits the given seconds, as `asyncio.sleep` does.
    """
    wait = RENEW_INTERVAL_S
    while not held.released:
        await pause(wait)
        try:
            await renew(held.renew)
        except LeaseLostError as error:
            lost(error)
            return
        except StoreUnreachableError as error:
            _logger.warning('%s; the lease is renewed again in %g s', error, RENEW_RETRY_S)
            wait = RENEW_RETRY_S
        else:
            wait = RENEW_INTERVAL_S
