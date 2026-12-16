"""The wake decision and the sweep's list over the rpc surface, on a clock the test holds."""

from __future__ import annotations

import dataclasses
import datetime

import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store import cloudsql, storage
from themis.services.session_store.tests import conftest, harness

_Decision = session_store_pb2.DecideWakeResponse.Decision
_START = _Decision.DECISION_START
_LEASE_LIVE = _Decision.DECISION_LEASE_LIVE
_NO_WORK = _Decision.DECISION_NO_WORK
_LIMIT_REACHED = _Decision.DECISION_START_LIMIT_REACHED
_PENDING = _Decision.DECISION_START_PENDING

_LEASE = harness.SETTINGS.lease_duration
_MINUTE = datetime.timedelta(minutes=1)


def _waiting(
    served: harness.Served, after_session_id: str | None = None
) -> session_store_pb2.ListWaitingSessionsResponse:
    request = session_store_pb2.ListWaitingSessionsRequest(after_session_id=after_session_id)
    return served.stub.ListWaitingSessions(request, metadata=harness.SWEEP)


def _waiting_since(served: harness.Served) -> dict[str, datetime.datetime]:
    return {
        session.session_id: session.waiting_since.ToDatetime(tzinfo=datetime.UTC)
        for session in _waiting(served).sessions
    }


def _started_three_times(served: harness.Served) -> None:
    """Answer "start" three times for a session with an unread message, five minutes apart, ending at 14:10."""
    harness.append(served, 'r-1')
    assert harness.decide(served) == _START
    for _ in range(2):
        served.clock.advance(5 * _MINUTE)
        assert harness.decide(served) == _START


def test_an_analysis_without_a_session_row_has_no_work(served: harness.Served) -> None:
    assert harness.decide(served) == _NO_WORK


def test_a_session_with_an_unread_message_and_no_lease_is_started(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    assert harness.decide(served) == _START


def test_a_session_with_a_live_lease_is_not_started(served: harness.Served) -> None:
    harness.leased(served)
    harness.append(served, 'r-2')

    assert harness.decide(served) == _LEASE_LIVE


def test_a_session_whose_lease_was_released_with_nothing_unread_has_no_work(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)

    assert harness.decide(served) == _NO_WORK


def test_a_session_whose_lease_expired_without_a_release_is_started(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    served.clock.advance(_LEASE)

    assert harness.decide(served) == _START


@pytest.mark.parametrize(
    ('after', 'decision'), [(9 * _MINUTE, _NO_WORK), (10 * _MINUTE, _START)], ids=['before-the-timer', 'at-the-timer']
)
def test_a_session_with_a_recorded_timer_is_started_once_the_timer_is_due(
    served: harness.Served, after: datetime.timedelta, decision: session_store_pb2.DecideWakeResponse.Decision
) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch, timer_at=harness.START + 10 * _MINUTE)
    served.clock.advance(after)

    assert harness.decide(served) == decision


@pytest.mark.parametrize(
    ('after', 'decision'),
    [(datetime.timedelta(0), _PENDING), (datetime.timedelta(minutes=3, seconds=59), _PENDING), (4 * _MINUTE, _START)],
    ids=['at-once', 'a-second-before-the-allowance-ends', 'when-the-allowance-ends'],
)
def test_a_start_is_pending_for_the_start_allowance_after_it_was_answered(
    served: harness.Served, after: datetime.timedelta, decision: session_store_pb2.DecideWakeResponse.Decision
) -> None:
    harness.append(served, 'r-1')
    harness.decide(served)
    served.clock.advance(after)

    assert harness.decide(served) == decision


def test_a_grant_of_the_lease_ends_the_start_allowance(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    harness.decide(served)
    served.clock.advance(_MINUTE)
    harness.take(served, 'exec-1')
    served.clock.advance(_LEASE)

    # Three minutes after the first answer, which is inside its allowance of four.
    assert harness.decide(served) == _START


def test_the_starts_stop_at_the_limit_of_starts_without_progress(served: harness.Served) -> None:
    _started_three_times(served)
    served.clock.advance(5 * _MINUTE)

    assert harness.decide(served) == _LIMIT_REACHED


def test_a_session_at_the_start_limit_stays_there_on_later_decisions(served: harness.Served) -> None:
    _started_three_times(served)
    served.clock.advance(5 * _MINUTE)
    harness.decide(served)
    served.clock.advance(60 * _MINUTE)

    assert harness.decide(served) == _LIMIT_REACHED


def test_a_new_inbound_message_starts_the_count_of_starts_over(served: harness.Served) -> None:
    _started_three_times(served)
    served.clock.advance(5 * _MINUTE)
    harness.append(served, 'r-2')

    assert harness.decide(served) == _START


def test_a_commit_starts_the_count_of_starts_over(served: harness.Served) -> None:
    _started_three_times(served)
    epoch = harness.take(served, 'exec-3').granted.epoch
    harness.commit(served, harness.entry(2), epoch=epoch)
    served.clock.advance(_LEASE)

    assert harness.decide(served) == _START


def test_an_acknowledged_message_starts_the_count_of_starts_over(served: harness.Served) -> None:
    _started_three_times(served)
    epoch = harness.take(served, 'exec-3').granted.epoch
    harness.acknowledge(served, 'r-1', epoch=epoch)
    served.clock.advance(_LEASE)

    assert harness.decide(served) == _START


def test_a_lease_that_is_taken_without_progress_does_not_start_the_count_over(served: harness.Served) -> None:
    _started_three_times(served)
    harness.take(served, 'exec-3')
    served.clock.advance(_LEASE)

    assert harness.decide(served) == _LIMIT_REACHED


def test_the_decisions_for_a_start_that_fails_every_time(served: harness.Served) -> None:
    # The trace of docs/design/session-store.md, "Starts that keep failing": a limit of three starts, an
    # allowance of four minutes, and a sweep every five minutes after a steer at 14:12.
    served.clock.advance(12 * _MINUTE)
    harness.append(served, 'r-1')

    decisions = [harness.decide(served)]
    for minutes in (3, 5, 5, 5):
        served.clock.advance(minutes * _MINUTE)
        decisions.append(harness.decide(served))

    assert decisions == [_START, _PENDING, _START, _START, _LIMIT_REACHED]


def test_a_transcript_says_when_the_start_limit_is_reached(served: harness.Served) -> None:
    _started_three_times(served)
    served.clock.advance(5 * _MINUTE)

    assert harness.transcript(served).start_limit_reached


def test_a_transcript_does_not_report_the_start_limit_while_the_last_start_is_pending(served: harness.Served) -> None:
    _started_three_times(served)

    assert not harness.transcript(served).start_limit_reached


def test_a_session_with_an_unread_message_waits_since_the_message_was_appended(served: harness.Served) -> None:
    served.clock.advance(_MINUTE)
    harness.append(served, 'r-1')
    served.clock.advance(_MINUTE)
    harness.append(served, 'r-2')

    assert _waiting_since(served) == {harness.SESSION_ID: harness.START + _MINUTE}


def test_a_session_with_a_live_lease_does_not_wait(served: harness.Served) -> None:
    harness.leased(served)

    assert _waiting_since(served) == {}


def test_a_session_without_work_does_not_wait(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)

    assert _waiting_since(served) == {}


def test_a_session_whose_lease_expired_waits_since_the_expiry(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    served.clock.advance(_LEASE + _MINUTE)

    assert _waiting_since(served) == {harness.SESSION_ID: harness.START + _LEASE}


@pytest.mark.parametrize(
    ('after', 'waiting'),
    [(9 * _MINUTE, {}), (11 * _MINUTE, {harness.SESSION_ID: harness.START + 10 * _MINUTE})],
    ids=['before-the-timer', 'after-the-timer'],
)
def test_a_session_with_a_recorded_timer_waits_since_the_timer_was_due(
    served: harness.Served, after: datetime.timedelta, waiting: dict[str, datetime.datetime]
) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch, timer_at=harness.START + 10 * _MINUTE)
    served.clock.advance(after)

    assert _waiting_since(served) == waiting


def test_a_grant_clears_the_timer_that_the_session_waited_for(served: harness.Served) -> None:
    epoch = harness.leased(served, 'exec-1')
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch, timer_at=harness.START + 10 * _MINUTE)
    served.clock.advance(20 * _MINUTE)
    harness.take(served, 'exec-2')
    served.clock.advance(_LEASE + _MINUTE)

    # The second worker's lease expired at 14:22. The timer of 14:10 went with its grant.
    assert _waiting_since(served) == {harness.SESSION_ID: harness.START + 20 * _MINUTE + _LEASE}


def test_a_session_waits_since_the_earliest_of_its_reasons(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch, timer_at=harness.START + 10 * _MINUTE)
    served.clock.advance(20 * _MINUTE)
    harness.append(served, 'r-2')

    assert _waiting_since(served) == {harness.SESSION_ID: harness.START + 10 * _MINUTE}


def test_a_session_at_its_start_limit_is_listed_like_any_other(served: harness.Served) -> None:
    _started_three_times(served)
    served.clock.advance(5 * _MINUTE)
    harness.decide(served)

    assert list(_waiting_since(served)) == [harness.SESSION_ID]


def test_the_waiting_sessions_are_listed_in_ascending_order_of_session_id(served: harness.Served) -> None:
    for token in (harness.THIRD_TOKEN, harness.TOKEN, harness.OTHER_TOKEN):
        request = session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer())
        served.stub.AppendInbound(request, metadata=harness.web(token))

    listed = _waiting(served)

    # By code point, in which the capital letter of `sesn-Other` comes first.
    assert [session.session_id for session in listed.sessions] == ['sesn-Other', 'sesn-ana', 'sesn-third']
    assert not listed.more


def test_the_list_of_waiting_sessions_is_read_a_page_at_a_time(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, waiting_sessions_page=2)
    with harness.serving(store, settings) as served:
        for token in (harness.TOKEN, harness.OTHER_TOKEN, harness.THIRD_TOKEN):
            request = session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer())
            served.stub.AppendInbound(request, metadata=harness.web(token))

        first = _waiting(served)
        second = _waiting(served, after_session_id='sesn-ana')

    assert ([session.session_id for session in first.sessions], first.more) == (['sesn-Other', 'sesn-ana'], True)
    assert ([session.session_id for session in second.sessions], second.more) == (['sesn-third'], False)


def test_each_reason_to_wait_is_read_through_the_index_that_holds_only_its_rows(admin: conftest.Admin) -> None:
    # The tables of the test are too small for the planner to prefer an index. With sequential scans
    # priced out, the plan shows whether the statement is written so that each of the three indexes can
    # serve it, which is what lets the sweep's list skip the sessions that do not wait.
    statement, params = cloudsql.waiting_sessions_statement(harness.START, after_session_id=None, limit=501)
    admin.execute('BEGIN')
    admin.execute('SET LOCAL enable_seqscan = off')
    plan = '\n'.join(str(line) for (line,) in admin.execute(f'EXPLAIN {statement}', params))
    admin.execute('ROLLBACK')

    assert 'sessions_unreleased_lease' in plan
    assert 'sessions_timer' in plan
    assert 'inbound_messages_unread' in plan
