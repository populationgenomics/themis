"""The writer lease: who may write a session, and the state of a session that the lease decides.

Each function runs inside one write of the session's storage (`storage.Storage.write`), so it reads the
row under its lock and its change is stored with the decision. Design:
docs/design/session-store.md, "One writer per Analysis" and "How a worker exits".
"""

from __future__ import annotations

import dataclasses
import datetime

import grpc
from google.protobuf import timestamp_pb2

from themis.rpc import session_store_pb2
from themis.services.session_store import errors, storage
from themis.services.session_store import settings as settings_mod

_RELEASED = session_store_pb2.ReleaseLeaseResponse.RESULT_RELEASED
_KEPT = session_store_pb2.ReleaseLeaseResponse.RESULT_KEPT_FOR_UNREAD_INBOUND


def is_live(session: storage.SessionRow, now: datetime.datetime) -> bool:
    """Whether a worker holds an unexpired lease on the session."""
    return session.lease is not None and session.lease.expires_at is not None and session.lease.expires_at > now


def state(session: storage.SessionRow | None, now: datetime.datetime) -> session_store_pb2.LeaseState:
    """The state of the session's newest lease at `now`, as a reader of the session is told it."""
    if session is None or session.lease is None:
        return session_store_pb2.LEASE_STATE_NOT_GRANTED
    if session.lease.expires_at is None:
        return session_store_pb2.LEASE_STATE_RELEASED
    return session_store_pb2.LEASE_STATE_LIVE if is_live(session, now) else session_store_pb2.LEASE_STATE_EXPIRED


def has_work(session: storage.SessionRow, now: datetime.datetime, *, unread_inbound: bool) -> bool:
    """Whether the session needs a worker, which matters while no lease on it is live.

    It does when an inbound message is unread, when its lease expired without a release, or when its
    recorded timer is due.
    """
    expires_at = session.lease.expires_at if session.lease is not None else None
    lease_expired = expires_at is not None and expires_at <= now
    timer_due = session.timer_at is not None and session.timer_at <= now
    return unread_inbound or lease_expired or timer_due


def held_by(session: storage.SessionRow | None, epoch: int) -> storage.Lease | None:
    """The session's lease when `epoch` is its epoch and its holder has not released it, else None."""
    if session is None or session.lease is None or session.lease.epoch != epoch:
        return None
    return session.lease if session.lease.expires_at is not None else None


def timestamp(moment: datetime.datetime) -> timestamp_pb2.Timestamp:
    """`moment` as the contract carries a time."""
    stamp = timestamp_pb2.Timestamp()
    stamp.FromDatetime(moment)
    return stamp


def take(
    tx: storage.Transaction,
    request: session_store_pb2.TakeLeaseRequest,
    *,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> session_store_pb2.TakeLeaseResponse:
    """Grant the lease to the asking execution, or say why not.

    Raises:
        errors.RefusedError: FAILED_PRECONDITION when a lease on the session was granted to a higher
            storage format than the request's.
    """
    session = tx.session()
    if session is None:
        return session_store_pb2.TakeLeaseResponse(no_work=session_store_pb2.NoWork())
    if request.storage_format < session.storage_format:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'the session was granted to storage format {session.storage_format}, and this worker reads and '
            f'writes format {request.storage_format}',
        )
    lease = session.lease
    if lease is not None and lease.expires_at is not None and lease.expires_at > now:
        if lease.holder != request.holder:
            return session_store_pb2.TakeLeaseResponse(held_elsewhere=session_store_pb2.LeaseHeldElsewhere())
        return session_store_pb2.TakeLeaseResponse(
            granted=session_store_pb2.LeaseGrant(epoch=lease.epoch, expires_at=timestamp(lease.expires_at))
        )
    if not has_work(session, now, unread_inbound=tx.has_unread_inbound()):
        return session_store_pb2.TakeLeaseResponse(no_work=session_store_pb2.NoWork())
    expires_at = now + settings.lease_duration
    granted = storage.Lease(
        epoch=(lease.epoch if lease is not None else 0) + 1, holder=request.holder, expires_at=expires_at
    )
    tx.update_session(
        dataclasses.replace(
            session,
            lease=granted,
            storage_format=request.storage_format,
            timer_at=None,
            outcome=None,
            start_answered_at=None,
        )
    )
    return session_store_pb2.TakeLeaseResponse(
        granted=session_store_pb2.LeaseGrant(epoch=granted.epoch, expires_at=timestamp(expires_at))
    )


def renew(
    tx: storage.Transaction, *, epoch: int, now: datetime.datetime, settings: settings_mod.Settings
) -> session_store_pb2.RenewLeaseResponse:
    """Extend the lease that `epoch` holds.

    Raises:
        errors.RefusedError: FAILED_PRECONDITION when `epoch` is not the session's, when the lease was
            released, and when it has expired.
    """
    session = tx.session()
    lease = held_by(session, epoch)
    if session is None or lease is None:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION, f'epoch {epoch} holds no lease on the session: it cannot be renewed'
        )
    if not is_live(session, now):
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'the lease of epoch {epoch} has expired, and an expired lease is not renewed',
        )
    expires_at = now + settings.lease_duration
    tx.update_session(dataclasses.replace(session, lease=dataclasses.replace(lease, expires_at=expires_at)))
    return session_store_pb2.RenewLeaseResponse(expires_at=timestamp(expires_at))


@dataclasses.dataclass(frozen=True)
class Release:
    """How a release ended, and the wake-up to schedule for it.

    Attributes:
        response: The answer to the caller.
        wake_up: The session id and the time to deliver a wake-up at when the lease is released with a
            recorded timer: the margin of the settings after that timer. None otherwise.
    """

    response: session_store_pb2.ReleaseLeaseResponse
    wake_up: tuple[str, datetime.datetime] | None


def release(
    tx: storage.Transaction,
    request: session_store_pb2.ReleaseLeaseRequest,
    *,
    epoch: int,
    settings: settings_mod.Settings,
) -> Release:
    """Give up the lease that `epoch` holds, unless an inbound message is unread.

    A repeat of a release that `epoch` already made changes nothing and names the recorded timer again,
    so a wake-up that the first call did not schedule is scheduled by the second.

    Raises:
        errors.RefusedError: FAILED_PRECONDITION when `epoch` is not the session's. INVALID_ARGUMENT
            when the reported timer is no time that can be stored.
    """
    timer_at = _reported_timer(request)
    session = tx.session()
    if session is None or session.lease is None or session.lease.epoch != epoch:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'epoch {epoch} is not the epoch of the session: another worker has taken the lease',
        )
    released = session_store_pb2.ReleaseLeaseResponse(result=_RELEASED)
    if session.lease.expires_at is None:
        return Release(released, _timer_wake_up(tx, session.timer_at, settings))
    if tx.has_unread_inbound():
        return Release(session_store_pb2.ReleaseLeaseResponse(result=_KEPT), None)
    outcome = session.outcome
    if request.HasField('workspace_not_saved_reason'):
        outcome = storage.Outcome(
            session_store_pb2.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED, request.workspace_not_saved_reason
        )
    tx.update_session(
        dataclasses.replace(
            session, lease=dataclasses.replace(session.lease, expires_at=None), timer_at=timer_at, outcome=outcome
        )
    )
    return Release(released, _timer_wake_up(tx, timer_at, settings))


def _reported_timer(request: session_store_pb2.ReleaseLeaseRequest) -> datetime.datetime | None:
    """The earliest timer a release reports, or None when it reports that no task sleeps.

    Raises:
        errors.RefusedError: INVALID_ARGUMENT when the timer is outside the years 1 to 9999, which is
            all a timestamp of the contract and a column of the database hold.
    """
    if not request.HasField('earliest_timer_at'):
        return None
    try:
        return request.earliest_timer_at.ToDatetime(tzinfo=datetime.UTC)
    except (ValueError, OverflowError) as e:
        raise errors.RefusedError(
            grpc.StatusCode.INVALID_ARGUMENT, 'earliest_timer_at is outside the years 1 to 9999'
        ) from e


def _timer_wake_up(
    tx: storage.Transaction, timer_at: datetime.datetime | None, settings: settings_mod.Settings
) -> tuple[str, datetime.datetime] | None:
    return None if timer_at is None else (tx.session_id(), timer_at + settings.timer_wake_up_margin)


def record_start_failure(
    tx: storage.Transaction,
    request: session_store_pb2.RecordStartFailureRequest,
    *,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> session_store_pb2.RecordStartFailureResponse:
    """Record why an execution ends before its harness ran.

    A failure that the worker reports as final also ends the starts for the session: the count of starts
    without progress is set to the limit, and the start allowance ends, because the execution it was
    given to is over. The wake decision then answers "start limit reached" until a new inbound message
    sets the count back.

    Raises:
        errors.RefusedError: NOT_FOUND when the Analysis has no session row. FAILED_PRECONDITION while
            another execution holds a live lease, and from a caller without the lease when the session
            has no work.
    """
    session = tx.session()
    if session is None:
        raise errors.RefusedError(grpc.StatusCode.NOT_FOUND, 'the Analysis has no session')
    if is_live(session, now):
        if session.lease is None or session.lease.holder != request.holder:
            raise errors.RefusedError(
                grpc.StatusCode.FAILED_PRECONDITION, 'another execution holds a live lease on the session'
            )
    elif not has_work(session, now, unread_inbound=tx.has_unread_inbound()):
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            'the session has no work: another worker has served the Analysis since this execution was started',
        )
    session = dataclasses.replace(
        session, outcome=storage.Outcome(session_store_pb2.WorkerOutcome.KIND_START_FAILED, request.reason)
    )
    if request.final:
        session = dataclasses.replace(
            session,
            starts_without_progress=max(session.starts_without_progress, settings.start_limit),
            start_answered_at=None,
        )
    tx.update_session(session)
    return session_store_pb2.RecordStartFailureResponse()
