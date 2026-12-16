"""The races the design depends on, each run in a fixed order against the database's own locks.

A test holds a lock from a connection of its own, starts the calls one after the other, and waits for
each to arrive at the lock before it starts the next, which a second connection sees in the server's
list of activity. Postgres serves the waiters of a row lock in the
order in which they arrived, so releasing the lock runs the calls in that order.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent import futures

import grpc
import pytest
import testcontainers.postgres

from themis.common import authored_status
from themis.rpc import session_store_pb2
from themis.services.session_store import storage
from themis.services.session_store.tests import conftest, harness

# Under the five seconds after which the pool's connections give a lock up (`sql_pool.STATEMENT_TIMEOUT_S`),
# so a call that never arrives at the lock fails its test here and not as a cancelled statement.
_WAIT_TIMEOUT_S = 4
_RESULT_TIMEOUT_S = 10
_RELEASED = session_store_pb2.ReleaseLeaseResponse.RESULT_RELEASED
_KEPT = session_store_pb2.ReleaseLeaseResponse.RESULT_KEPT_FOR_UNREAD_INBOUND
_Decision = session_store_pb2.DecideWakeResponse.Decision

_HOLD_THE_SESSION = 'SELECT 1 FROM session_store.sessions WHERE analysis_id = %s FOR UPDATE'
_WAITERS = "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s AND wait_event_type = 'Lock'"


def _hold_the_session(lock_holder: conftest.Admin) -> None:
    lock_holder.execute('BEGIN')
    lock_holder.execute(_HOLD_THE_SESSION, (harness.ANALYSIS_ID,))


def _wait_for_waiters(admin: conftest.Admin, count: int) -> None:
    """Return once `count` of the service's connections wait for a lock."""
    deadline = time.monotonic() + _WAIT_TIMEOUT_S
    while admin.execute(_WAITERS, (conftest.POOLED_APP,))[0][0] != count:
        if time.monotonic() >= deadline:
            raise TimeoutError(f'timed out waiting until {count} call(s) wait for a lock')
        time.sleep(0.02)


def _append(served: harness.Served, request_id: str) -> grpc.Future:
    request = session_store_pb2.AppendInboundRequest(request_id=request_id, message=harness.steer())
    return served.stub.AppendInbound.future(request, metadata=harness.web())


def _release(served: harness.Served, *, epoch: int) -> grpc.Future:
    request = session_store_pb2.ReleaseLeaseRequest(no_timer=harness.NO_TIMER)
    return served.stub.ReleaseLease.future(request, metadata=harness.worker(epoch))


def _take(served: harness.Served, holder: str) -> grpc.Future:
    request = session_store_pb2.TakeLeaseRequest(holder=holder, storage_format=1)
    return served.stub.TakeLease.future(request, metadata=harness.worker())


def _idle_worker(served: harness.Served) -> int:
    """A session whose worker has acknowledged its one message; the epoch of the worker's lease."""
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    return epoch


def test_a_release_that_comes_behind_an_append_sees_the_message_and_keeps_the_lease(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    served = served_on_cloudsql
    epoch = _idle_worker(served)
    _hold_the_session(lock_holder)
    appended = _append(served, 'r-2')
    _wait_for_waiters(admin, 1)
    released = _release(served, epoch=epoch)
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    appended.result(timeout=_RESULT_TIMEOUT_S)
    assert released.result(timeout=_RESULT_TIMEOUT_S).result == _KEPT
    assert harness.transcript(served).lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_an_append_that_comes_behind_a_release_leaves_a_session_that_is_started(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    served = served_on_cloudsql
    epoch = _idle_worker(served)
    _hold_the_session(lock_holder)
    released = _release(served, epoch=epoch)
    _wait_for_waiters(admin, 1)
    appended = _append(served, 'r-2')
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    assert released.result(timeout=_RESULT_TIMEOUT_S).result == _RELEASED
    appended.result(timeout=_RESULT_TIMEOUT_S)
    assert harness.decide(served) == _Decision.DECISION_START


def test_of_two_takes_for_one_session_the_first_is_granted_and_the_second_finds_the_lease_held(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    served = served_on_cloudsql
    harness.append(served, 'r-1')
    _hold_the_session(lock_holder)
    first = _take(served, 'exec-1')
    _wait_for_waiters(admin, 1)
    second = _take(served, 'exec-2')
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    assert first.result(timeout=_RESULT_TIMEOUT_S).granted.epoch == 1
    assert second.result(timeout=_RESULT_TIMEOUT_S).WhichOneof('outcome') == 'held_elsewhere'


def test_of_two_decisions_for_one_session_only_the_first_answers_start(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    served = served_on_cloudsql
    harness.append(served, 'r-1')
    _hold_the_session(lock_holder)
    request = session_store_pb2.DecideWakeRequest()
    first = served.stub.DecideWake.future(request, metadata=harness.dispatcher())
    _wait_for_waiters(admin, 1)
    second = served.stub.DecideWake.future(request, metadata=harness.dispatcher())
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    assert first.result(timeout=_RESULT_TIMEOUT_S).decision == _Decision.DECISION_START
    assert second.result(timeout=_RESULT_TIMEOUT_S).decision == _Decision.DECISION_START_PENDING


def test_of_two_storages_that_commit_over_the_same_sequence_numbers_under_one_epoch_the_second_is_refused(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    # The first request is one of a storage that its harness has closed. The second storage opened before
    # that request arrived, so both read the same counters and state the same sequence numbers and ids.
    served = served_on_cloudsql
    epoch = harness.leased(served)
    _hold_the_session(lock_holder)
    first = served.stub.Commit.future(
        session_store_pb2.CommitRequest(
            expected_next_seq=1,
            next_seq=2,
            next_id=3,
            changes=[harness.entry(2, record='"of the first storage"')],
            commit_token='of-the-first-storage',
        ),
        metadata=harness.worker(epoch),
    )
    _wait_for_waiters(admin, 1)
    second = served.stub.Commit.future(
        session_store_pb2.CommitRequest(
            expected_next_seq=1,
            next_seq=2,
            next_id=3,
            changes=[harness.entry(2, record='"of the second storage"')],
            commit_token='of-the-second-storage',
        ),
        metadata=harness.worker(epoch),
    )
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    first.result(timeout=_RESULT_TIMEOUT_S)
    with pytest.raises(grpc.RpcError) as refused:
        second.result(timeout=_RESULT_TIMEOUT_S)
    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == ['"of the first storage"']
    assert harness.counters(served) == (3, 2)


def _stale_commit(served: harness.Served, *, epoch: int) -> grpc.Future:
    """A commit of one entry by the worker whose lease of `epoch` has run out."""
    request = session_store_pb2.CommitRequest(
        expected_next_seq=1,
        next_seq=2,
        next_id=3,
        changes=[harness.entry(2, record='"of the stale worker"')],
        commit_token='of-the-stale-worker',
    )
    return served.stub.Commit.future(request, metadata=harness.worker(epoch))


def test_a_stale_commit_that_comes_behind_a_take_of_the_lease_is_refused_and_stores_nothing(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    served = served_on_cloudsql
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(harness.SETTINGS.lease_duration)
    _hold_the_session(lock_holder)
    taken = _take(served, 'exec-2')
    _wait_for_waiters(admin, 1)
    committed = _stale_commit(served, epoch=stale)
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    assert taken.result(timeout=_RESULT_TIMEOUT_S).granted.epoch == 2
    with pytest.raises(grpc.RpcError) as refused:
        committed.result(timeout=_RESULT_TIMEOUT_S)
    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == []
    # The counters of a session without a commit.
    assert harness.counters(served) == (2, 1)


def test_a_stale_commit_that_comes_ahead_of_a_take_of_the_lease_is_stored_whole_before_the_grant(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    # The lease of the first worker has run out and nobody has taken it, so its epoch is still the session's.
    served = served_on_cloudsql
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(harness.SETTINGS.lease_duration)
    _hold_the_session(lock_holder)
    committed = _stale_commit(served, epoch=stale)
    _wait_for_waiters(admin, 1)
    taken = _take(served, 'exec-2')
    _wait_for_waiters(admin, 2)

    lock_holder.execute('COMMIT')

    committed.result(timeout=_RESULT_TIMEOUT_S)
    assert taken.result(timeout=_RESULT_TIMEOUT_S).granted.epoch == 2
    assert harness.entry_records(served) == ['"of the stale worker"']
    assert harness.counters(served) == (3, 2)


def test_a_transcript_read_shows_the_state_before_a_commit_that_lands_while_it_reads(
    served_on_cloudsql: harness.Served, admin: conftest.Admin, lock_holder: conftest.Admin
) -> None:
    # The read is held at the table of conversations, which it reaches after the entries and before the
    # documents, and which the commit does not touch.
    served = served_on_cloudsql
    live = harness.address('pi.live', conversation_id=1)
    epoch = harness.leased(served)
    harness.commit(
        served, harness.document(2, live), harness.revision(2, 1, harness.BASE), epoch=epoch, expected_next_seq=1
    )
    lock_holder.execute('BEGIN')
    lock_holder.execute('LOCK TABLE session_store.conversations IN ACCESS EXCLUSIVE MODE')
    wanted = session_store_pb2.ReadTranscriptRequest.DocumentRead(address=live)
    reading = served.stub.ReadTranscript.future(
        session_store_pb2.ReadTranscriptRequest(conversation_id=1, documents=[wanted]), metadata=harness.web()
    )
    _wait_for_waiters(admin, 1)
    harness.commit(
        served, harness.entry(3, commit_seq=2), harness.revision(2, 2, harness.DELTA), epoch=epoch, expected_next_seq=2
    )

    lock_holder.execute('COMMIT')

    response = reading.result(timeout=_RESULT_TIMEOUT_S)
    assert [entry.record for entry in response.entries] == []
    assert [delta.seq for delta in response.documents[0].deltas] == []


def _pooled_backends(admin: conftest.Admin) -> list[object]:
    """The server's process id for each connection the service's pool has open."""
    rows = admin.execute('SELECT pid FROM pg_stat_activity WHERE application_name = %s', (conftest.POOLED_APP,))
    return [pid for (pid,) in rows]


def test_a_call_whose_statement_the_database_cancels_is_unavailable_without_the_services_mark(
    session_store_postgres: testcontainers.postgres.PostgresContainer,
    admin: conftest.Admin,
    lock_holder: conftest.Admin,
) -> None:
    del admin  # depended on for the Analyses it stores
    with (
        conftest.cloudsql_storage_on(session_store_postgres, statement_timeout_s=1) as store,
        harness.serving(store) as served,
    ):
        harness.append(served, 'r-1')
        _hold_the_session(lock_holder)

        with pytest.raises(grpc.RpcError) as failed:
            harness.take(served, 'exec-1')

    lock_holder.execute('ROLLBACK')
    assert isinstance(failed.value, grpc.Call)
    assert (failed.value.code(), failed.value.details()) == (
        grpc.StatusCode.UNAVAILABLE,
        'the session storage did not answer',
    )
    assert not authored_status.authored(failed.value)


def test_a_connection_whose_transaction_the_database_cancelled_serves_the_next_call(
    session_store_postgres: testcontainers.postgres.PostgresContainer,
    admin: conftest.Admin,
    lock_holder: conftest.Admin,
) -> None:
    with (
        conftest.cloudsql_storage_on(session_store_postgres, pool_size=1, statement_timeout_s=1) as store,
        harness.serving(store) as served,
    ):
        harness.append(served, 'r-1')
        before = _pooled_backends(admin)
        _hold_the_session(lock_holder)
        with pytest.raises(grpc.RpcError) as failed:
            harness.take(served, 'exec-1')
        lock_holder.execute('ROLLBACK')

        granted = harness.take(served, 'exec-1')
        after = _pooled_backends(admin)

    assert harness.code_of(failed.value) is grpc.StatusCode.UNAVAILABLE
    assert granted.granted.epoch == 1
    assert len(before) == 1
    assert after == before


def test_a_refused_commit_leaves_nothing_on_its_connection_for_the_next_write(
    session_store_postgres: testcontainers.postgres.PostgresContainer, admin: conftest.Admin
) -> None:
    # One connection, so the write that follows the refused commit runs on the connection it used.
    del admin  # depended on for the Analyses it stores
    with (
        conftest.cloudsql_storage_on(session_store_postgres, pool_size=1) as store,
        harness.serving(store) as served,
    ):
        epoch = harness.leased(served)
        with pytest.raises(grpc.RpcError) as refused:
            harness.commit(served, harness.entry(2), harness.retirement(9, retired_seq=1), epoch=epoch)

        harness.commit(served, harness.entry(3), epoch=epoch)
        stored = harness.entry_records(served)

    assert harness.code_of(refused.value) is grpc.StatusCode.NOT_FOUND
    assert stored == ['{"entry":3}']


def test_a_transaction_whose_thread_stalls_gives_the_sessions_lock_up(
    session_store_postgres: testcontainers.postgres.PostgresContainer, admin: conftest.Admin
) -> None:
    # The server ends the stalled transaction's connection after 0.2 s, which frees the row lock that the
    # take waits for. Without that limit the take would be cancelled at the statement timeout of 5 s.
    del admin  # depended on for the Analyses it stores
    stalled, resume = threading.Event(), threading.Event()

    def stall(tx: storage.Transaction) -> None:
        del tx
        stalled.set()
        resume.wait(timeout=_RESULT_TIMEOUT_S)

    with (
        conftest.cloudsql_storage_on(session_store_postgres, idle_in_transaction_timeout_s=0.2) as store,
        harness.serving(store) as served,
        futures.ThreadPoolExecutor(max_workers=1) as executor,
    ):
        harness.append(served, 'r-1')
        writing = executor.submit(asyncio.run, store.write(harness.ANALYSIS_ID, stall, create_session=False))
        assert stalled.wait(timeout=_RESULT_TIMEOUT_S), 'the write never reached its work'

        granted = harness.take(served, 'exec-1')
        resume.set()
        with pytest.raises(storage.StorageFailedError):
            writing.result(timeout=_RESULT_TIMEOUT_S)

    assert granted.granted.epoch == 1
