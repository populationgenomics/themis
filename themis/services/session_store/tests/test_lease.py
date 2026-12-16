"""The writer lease over the rpc surface: taking, renewing, releasing, and recording a failed start."""

from __future__ import annotations

import datetime

import grpc
import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store.tests import harness

_START_FAILED = session_store_pb2.WorkerOutcome.KIND_START_FAILED
_WORKSPACE_NOT_SAVED = session_store_pb2.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED
_RELEASED = session_store_pb2.ReleaseLeaseResponse.RESULT_RELEASED
_KEPT = session_store_pb2.ReleaseLeaseResponse.RESULT_KEPT_FOR_UNREAD_INBOUND
_START = session_store_pb2.DecideWakeResponse.DECISION_START
_PENDING = session_store_pb2.DecideWakeResponse.DECISION_START_PENDING
_LIMIT_REACHED = session_store_pb2.DecideWakeResponse.DECISION_START_LIMIT_REACHED
_LEASE = harness.SETTINGS.lease_duration


def _renew(served: harness.Served, *, epoch: int) -> datetime.datetime:
    response = served.stub.RenewLease(session_store_pb2.RenewLeaseRequest(), metadata=harness.worker(epoch))
    return response.expires_at.ToDatetime(tzinfo=datetime.UTC)


def _record_start_failure(served: harness.Served, holder: str, reason: str, *, final: bool = False) -> None:
    request = session_store_pb2.RecordStartFailureRequest(holder=holder, reason=reason, final=final)
    served.stub.RecordStartFailure(request, metadata=harness.worker())


def _idle_session(served: harness.Served) -> int:
    """A session whose one message is acknowledged and whose first worker still holds its lease; that epoch."""
    epoch = harness.leased(served, 'exec-1')
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    return epoch


def test_a_worker_is_granted_the_lease_of_a_session_with_an_unread_message(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    response = harness.take(served, 'exec-1')

    assert response.granted.epoch == 1
    assert response.granted.expires_at.ToDatetime(tzinfo=datetime.UTC) == harness.START + datetime.timedelta(minutes=2)


def test_an_analysis_without_a_session_row_has_no_work_for_a_worker(served: harness.Served) -> None:
    assert harness.take(served, 'exec-1').WhichOneof('outcome') == 'no_work'


def test_a_session_whose_lease_was_released_with_nothing_unread_has_no_work(served: harness.Served) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch)

    assert harness.take(served, 'exec-2').WhichOneof('outcome') == 'no_work'


def test_the_holder_of_a_live_lease_gets_the_grant_it_already_has(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    first = harness.take(served, 'exec-1')
    served.clock.advance(datetime.timedelta(seconds=30))

    again = harness.take(served, 'exec-1')

    assert again.granted == first.granted


def test_another_execution_is_told_that_a_live_lease_is_held_elsewhere(served: harness.Served) -> None:
    harness.leased(served, 'exec-1')

    assert harness.take(served, 'exec-2').WhichOneof('outcome') == 'held_elsewhere'


@pytest.mark.parametrize(
    ('after', 'outcome'),
    [(_LEASE - datetime.timedelta(seconds=1), 'held_elsewhere'), (_LEASE, 'granted')],
    ids=['a-second-before-the-expiry', 'at-the-expiry'],
)
def test_a_lease_is_live_until_its_expiry(served: harness.Served, after: datetime.timedelta, outcome: str) -> None:
    harness.leased(served, 'exec-1')
    served.clock.advance(after)

    assert harness.take(served, 'exec-2').WhichOneof('outcome') == outcome


def test_a_lease_that_expired_without_a_release_is_work_for_the_next_worker(served: harness.Served) -> None:
    _idle_session(served)
    served.clock.advance(_LEASE)

    assert harness.take(served, 'exec-2').granted.epoch == 2


@pytest.mark.parametrize(
    ('after', 'outcome'),
    [(datetime.timedelta(minutes=9), 'no_work'), (datetime.timedelta(minutes=10), 'granted')],
    ids=['before-the-timer', 'when-the-timer-is-due'],
)
def test_a_recorded_timer_is_work_once_it_is_due(
    served: harness.Served, after: datetime.timedelta, outcome: str
) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=10))
    served.clock.advance(after)

    assert harness.take(served, 'exec-2').WhichOneof('outcome') == outcome


def test_a_worker_with_an_older_storage_format_than_the_recorded_one_is_refused(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    harness.take(served, 'exec-1', storage_format=3)
    served.clock.advance(_LEASE)

    with pytest.raises(grpc.RpcError) as refused:
        harness.take(served, 'exec-2', storage_format=2)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_grant_records_the_storage_format_of_a_newer_harness(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    harness.take(served, 'exec-1', storage_format=3)
    served.clock.advance(_LEASE)

    harness.take(served, 'exec-2', storage_format=4)

    assert harness.transcript(served).storage_format == 4


def test_a_grant_clears_the_failure_that_an_earlier_start_recorded(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    _record_start_failure(served, 'exec-1', 'the restore failed')

    harness.take(served, 'exec-2')

    assert not harness.transcript(served).HasField('last_outcome')


def test_a_renewal_extends_the_lease_from_the_time_of_the_call(served: harness.Served) -> None:
    epoch = harness.leased(served)
    served.clock.advance(datetime.timedelta(minutes=1))

    assert _renew(served, epoch=epoch) == harness.START + datetime.timedelta(minutes=3)


def test_a_renewed_lease_outlives_its_first_expiry(served: harness.Served) -> None:
    epoch = harness.leased(served, 'exec-1')
    served.clock.advance(datetime.timedelta(minutes=1))
    _renew(served, epoch=epoch)
    served.clock.advance(datetime.timedelta(minutes=1))

    assert harness.take(served, 'exec-2').WhichOneof('outcome') == 'held_elsewhere'


def test_a_renewal_after_the_expiry_is_refused_although_nobody_took_over(served: harness.Served) -> None:
    epoch = harness.leased(served)
    served.clock.advance(_LEASE)

    with pytest.raises(grpc.RpcError) as refused:
        _renew(served, epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_renewal_under_the_epoch_of_a_replaced_worker_is_refused(served: harness.Served) -> None:
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    with pytest.raises(grpc.RpcError) as refused:
        _renew(served, epoch=stale)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_renewal_of_a_released_lease_is_refused(served: harness.Served) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch)

    with pytest.raises(grpc.RpcError) as refused:
        _renew(served, epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_release_gives_the_lease_up(served: harness.Served) -> None:
    epoch = _idle_session(served)

    assert harness.release(served, epoch=epoch) == _RELEASED
    assert harness.transcript(served).lease_state == session_store_pb2.LEASE_STATE_RELEASED


def test_a_release_is_refused_while_an_inbound_message_is_unread(served: harness.Served) -> None:
    epoch = harness.leased(served, 'exec-1')

    assert harness.release(served, epoch=epoch) == _KEPT
    assert harness.transcript(served).lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_a_release_that_is_kept_records_nothing(served: harness.Served) -> None:
    epoch = harness.leased(served, 'exec-1')

    harness.release(served, epoch=epoch, workspace_not_saved_reason='the push failed')

    assert not harness.transcript(served).HasField('last_outcome')


def test_a_repeated_release_answers_released_whatever_has_arrived_since(served: harness.Served) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch)
    harness.append(served, 'r-2')

    assert harness.release(served, epoch=epoch) == _RELEASED


def test_a_release_under_the_epoch_of_a_replaced_worker_is_refused(served: harness.Served) -> None:
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    with pytest.raises(grpc.RpcError) as refused:
        harness.release(served, epoch=stale)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_release_with_a_timer_schedules_a_wake_up_for_the_settings_margin_after_that_time(
    served: harness.Served,
) -> None:
    epoch = _idle_session(served)
    served.wake_ups.enqueued.clear()

    harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=30))

    # `harness.SETTINGS` has a margin of five seconds.
    assert served.wake_ups.enqueued == [(harness.SESSION_ID, harness.START + datetime.timedelta(minutes=30, seconds=5))]


def test_a_timer_wake_up_delivered_two_seconds_before_its_scheduled_time_is_answered_start(
    served: harness.Served,
) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=30))

    # The wake-up is scheduled for 30 minutes and 5 seconds after the start.
    served.clock.advance(datetime.timedelta(minutes=30, seconds=3))

    assert harness.decide(served) == _START


def test_a_release_without_a_timer_schedules_no_wake_up(served: harness.Served) -> None:
    epoch = _idle_session(served)
    served.wake_ups.enqueued.clear()

    harness.release(served, epoch=epoch)

    assert served.wake_ups.enqueued == []


def test_a_repeated_release_schedules_the_wake_up_of_the_recorded_timer_again(served: harness.Served) -> None:
    epoch = _idle_session(served)
    timer_at = harness.START + datetime.timedelta(minutes=30)
    served.wake_ups.failing = True
    harness.release(served, epoch=epoch, timer_at=timer_at)
    served.wake_ups.failing = False
    served.wake_ups.enqueued.clear()

    harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=45))

    assert served.wake_ups.enqueued == [(harness.SESSION_ID, harness.START + datetime.timedelta(minutes=30, seconds=5))]


def test_a_repeated_release_records_nothing_of_what_it_carries(served: harness.Served) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=10))

    harness.release(served, epoch=epoch, workspace_not_saved_reason='the push failed')
    served.clock.advance(datetime.timedelta(minutes=10))

    assert not harness.transcript(served).HasField('last_outcome')
    # The timer of the first release is still recorded, so the session has work once it is due.
    assert harness.take(served, 'exec-2').WhichOneof('outcome') == 'granted'


def test_a_release_whose_wake_up_is_not_enqueued_still_releases_the_lease(served: harness.Served) -> None:
    epoch = _idle_session(served)
    served.wake_ups.failing = True

    result = harness.release(served, epoch=epoch, timer_at=harness.START + datetime.timedelta(minutes=30))

    assert result == _RELEASED
    assert harness.transcript(served).lease_state == session_store_pb2.LEASE_STATE_RELEASED


def test_a_release_with_a_timer_that_no_timestamp_can_state_is_invalid(served: harness.Served) -> None:
    epoch = _idle_session(served)
    request = session_store_pb2.ReleaseLeaseRequest()
    request.earliest_timer_at.seconds = 10**15

    with pytest.raises(grpc.RpcError) as refused:
        served.stub.ReleaseLease(request, metadata=harness.worker(epoch))

    assert harness.code_of(refused.value) is grpc.StatusCode.INVALID_ARGUMENT
    assert harness.transcript(served).lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_a_release_records_that_the_workspace_was_not_saved(served: harness.Served) -> None:
    epoch = _idle_session(served)

    harness.release(served, epoch=epoch, workspace_not_saved_reason='the sheaf service was out of reach')

    assert harness.transcript(served).last_outcome == session_store_pb2.WorkerOutcome(
        kind=_WORKSPACE_NOT_SAVED, detail='the sheaf service was out of reach'
    )


def test_a_start_failure_is_recorded_for_a_session_that_has_work(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    _record_start_failure(served, 'exec-1', 'the restore failed')

    assert harness.transcript(served).last_outcome == session_store_pb2.WorkerOutcome(
        kind=_START_FAILED, detail='the restore failed'
    )


def test_a_start_failure_of_the_holder_of_the_live_lease_is_recorded(served: harness.Served) -> None:
    epoch = harness.leased(served, 'exec-1')
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    _record_start_failure(served, 'exec-1', 'the harness did not start')

    assert harness.transcript(served).last_outcome.detail == 'the harness did not start'


def test_a_start_failure_recorded_as_final_ends_the_starts_for_the_session_at_once(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    assert harness.decide(served) == _START

    _record_start_failure(served, 'exec-1', 'model access is not configured', final=True)

    # The one start that was answered is inside its allowance, and two more are within the limit of three.
    assert harness.decide(served) == _LIMIT_REACHED
    assert harness.transcript(served).start_limit_reached


def test_a_session_whose_start_failure_was_final_stays_without_a_start_on_later_decisions(
    served: harness.Served,
) -> None:
    harness.append(served, 'r-1')
    harness.decide(served)
    _record_start_failure(served, 'exec-1', 'model access is not configured', final=True)

    served.clock.advance(datetime.timedelta(hours=1))

    assert harness.decide(served) == _LIMIT_REACHED


def test_a_new_inbound_message_after_a_final_start_failure_is_answered_start_at_once(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    harness.decide(served)
    _record_start_failure(served, 'exec-1', 'model access is not configured', final=True)

    harness.append(served, 'r-2')

    assert harness.decide(served) == _START


def test_a_start_failure_that_is_not_final_leaves_the_next_start_to_the_allowance_and_the_count(
    served: harness.Served,
) -> None:
    harness.append(served, 'r-1')
    harness.decide(served)

    _record_start_failure(served, 'exec-1', 'the restore failed', final=False)

    assert harness.decide(served) == _PENDING
    served.clock.advance(datetime.timedelta(minutes=4))
    assert harness.decide(served) == _START


def test_a_final_start_failure_of_the_holder_of_the_live_lease_ends_the_starts_once_the_lease_expires(
    served: harness.Served,
) -> None:
    harness.leased(served, 'exec-1')

    _record_start_failure(served, 'exec-1', 'entry 2 of the list of models is unknown', final=True)
    served.clock.advance(datetime.timedelta(minutes=2))

    assert harness.decide(served) == _LIMIT_REACHED


def test_a_start_failure_is_refused_while_another_execution_holds_a_live_lease(served: harness.Served) -> None:
    harness.leased(served, 'exec-1')

    with pytest.raises(grpc.RpcError) as refused:
        _record_start_failure(served, 'exec-2', 'the restore failed')

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert not harness.transcript(served).HasField('last_outcome')


def test_a_start_failure_is_refused_when_another_worker_has_served_the_session(served: harness.Served) -> None:
    epoch = _idle_session(served)
    harness.release(served, epoch=epoch)

    with pytest.raises(grpc.RpcError) as refused:
        _record_start_failure(served, 'exec-2', 'the restore failed')

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_start_failure_for_an_analysis_without_a_session_row_is_not_found(served: harness.Served) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        _record_start_failure(served, 'exec-1', 'the restore failed')

    assert harness.code_of(refused.value) is grpc.StatusCode.NOT_FOUND
