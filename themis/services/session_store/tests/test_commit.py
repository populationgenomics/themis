"""Commit over the rpc surface: its condition, its retry, and what it refuses of a change."""

from __future__ import annotations

import grpc
import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store.tests import harness

_LEASE = harness.SETTINGS.lease_duration


def _refusal(
    served: harness.Served,
    *changes: session_store_pb2.RowChange,
    epoch: int,
    commit_token: str | None = None,
    **commit: int,
) -> grpc.StatusCode:
    with pytest.raises(grpc.RpcError) as refused:
        harness.commit(served, *changes, epoch=epoch, commit_token=commit_token, **commit)
    return harness.code_of(refused.value)


def _task_records(served: harness.Served, status: str) -> list[str]:
    request = session_store_pb2.ScanTasksRequest(status=status, order=harness.ASCENDING, limit=1000)
    return list(served.stub.ScanTasks(request, metadata=harness.worker()).records)


def _revisions(served: harness.Served, document_id: int) -> list[int]:
    request = session_store_pb2.ReadDocumentRequest(id=document_id)
    state = served.stub.ReadDocument(request, metadata=harness.worker()).document
    return [revision.seq for revision in ([state.base] if state.HasField('base') else []) + list(state.deltas)]


def test_a_commit_stores_its_changes(served: harness.Served) -> None:
    epoch = harness.leased(served)

    harness.commit(served, harness.entry(2, record='{"entry":2}'), harness.entry(3, record='{"entry":3}'), epoch=epoch)

    assert harness.entry_records(served) == ['{"entry":2}', '{"entry":3}']


def test_a_commit_sets_the_counters_it_states(served: harness.Served) -> None:
    epoch = harness.leased(served)

    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1, next_seq=3, next_id=7)

    assert harness.counters(served) == (7, 3)


def test_a_commit_keeps_the_stored_id_counter_when_it_is_the_greater(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1, next_id=7)

    harness.commit(served, harness.entry(3, commit_seq=2), epoch=epoch, expected_next_seq=2, next_id=4)

    assert harness.counters(served) == (7, 3)


def test_a_retry_of_a_stored_commit_succeeds_and_stores_nothing_twice(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2), epoch=epoch, expected_next_seq=1, next_id=3, commit_token='commit-a')

    harness.commit(served, harness.entry(2), epoch=epoch, expected_next_seq=1, next_id=3, commit_token='commit-a')

    assert harness.entry_records(served) == ['{"entry":2}']
    assert harness.counters(served) == (3, 2)


def test_another_commit_over_the_sequence_numbers_of_the_last_one_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(
        served, harness.entry(2, record='"first"'), epoch=epoch, expected_next_seq=1, next_id=3, commit_token='commit-a'
    )

    code = _refusal(
        served, harness.entry(3, record='"other"'), epoch=epoch, expected_next_seq=1, next_id=4, commit_token='commit-b'
    )

    assert code is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == ['"first"']
    assert harness.counters(served) == (3, 2)


def test_a_storage_that_opened_before_a_late_commit_of_the_one_before_it_is_refused_the_same_sequence_numbers(
    served: harness.Served,
) -> None:
    # A harness opens its storage again under the epoch it has, after a release that was kept. The new
    # storage reads the counters, and then a request of the storage that was closed arrives.
    epoch = harness.leased(served)
    assert harness.counters(served) == (2, 1), 'the second storage opens on a session without a commit'
    harness.commit(
        served,
        harness.entry(2, record='"of the first storage"'),
        epoch=epoch,
        expected_next_seq=1,
        next_seq=2,
        next_id=3,
        commit_token='of-the-first-storage',
    )

    code = _refusal(
        served,
        harness.entry(2, record='"of the second storage"'),
        epoch=epoch,
        expected_next_seq=1,
        next_seq=2,
        next_id=3,
        commit_token='of-the-second-storage',
    )

    assert code is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == ['"of the first storage"']


def test_a_retry_of_a_commit_that_is_no_longer_the_last_one_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1, commit_token='commit-a')
    harness.commit(served, harness.entry(3, commit_seq=2), epoch=epoch, expected_next_seq=2, commit_token='commit-b')

    code = _refusal(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1, commit_token='commit-a')

    assert code is grpc.StatusCode.FAILED_PRECONDITION


def test_a_commit_from_a_sequence_number_the_session_has_passed_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1)
    harness.commit(served, harness.entry(3, commit_seq=2), epoch=epoch, expected_next_seq=2)

    code = _refusal(served, harness.entry(4, commit_seq=1), epoch=epoch, expected_next_seq=1)

    assert code is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == ['{"entry":2}', '{"entry":3}']


def test_a_commit_from_a_sequence_number_the_session_has_not_reached_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)

    code = _refusal(served, harness.entry(2, commit_seq=5), epoch=epoch, expected_next_seq=5)

    assert code is grpc.StatusCode.FAILED_PRECONDITION


def test_a_commit_under_the_epoch_of_a_replaced_worker_is_refused(served: harness.Served) -> None:
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    code = _refusal(served, harness.entry(2), epoch=stale)

    assert code is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served) == []


def test_a_retry_under_the_epoch_of_a_replaced_worker_is_refused(served: harness.Served) -> None:
    stale = harness.leased(served, 'exec-1')
    harness.commit(served, harness.entry(2), epoch=stale, commit_token='commit-a')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    code = _refusal(served, harness.entry(2), epoch=stale, commit_token='commit-a')

    assert code is grpc.StatusCode.FAILED_PRECONDITION


def test_a_commit_under_an_expired_lease_that_nobody_took_over_is_stored(served: harness.Served) -> None:
    epoch = harness.leased(served)
    served.clock.advance(_LEASE)

    harness.commit(served, harness.entry(2), epoch=epoch)

    assert harness.entry_records(served) == ['{"entry":2}']


def test_a_commit_under_a_released_lease_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)

    assert _refusal(served, harness.entry(2), epoch=epoch) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_retry_of_a_stored_commit_succeeds_after_its_lease_was_released(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.commit(served, harness.entry(2), epoch=epoch, commit_token='commit-a')
    assert harness.release(served, epoch=epoch) == session_store_pb2.ReleaseLeaseResponse.RESULT_RELEASED

    harness.commit(served, harness.entry(2), epoch=epoch, commit_token='commit-a')

    assert harness.entry_records(served) == ['{"entry":2}']


def test_a_commit_for_an_analysis_without_a_session_row_is_refused(served: harness.Served) -> None:
    assert _refusal(served, harness.entry(2), epoch=1) is grpc.StatusCode.FAILED_PRECONDITION


def test_a_commit_with_a_refused_change_stores_none_of_its_changes(served: harness.Served) -> None:
    epoch = harness.leased(served)

    code = _refusal(served, harness.entry(2), harness.retirement(9, retired_seq=1), epoch=epoch)

    assert code is grpc.StatusCode.NOT_FOUND
    assert harness.entry_records(served) == []
    assert harness.counters(served) == (2, 1)


def test_an_insert_of_an_id_that_a_record_holds_already_exists(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1)

    code = _refusal(served, harness.entry(2, commit_seq=2), epoch=epoch, expected_next_seq=2)

    assert code is grpc.StatusCode.ALREADY_EXISTS


@pytest.mark.parametrize(
    'change',
    [harness.conversation(2), harness.task(2), harness.submission(2), harness.document(2, created_seq=2)],
    ids=['a-conversation', 'a-task', 'a-submission', 'a-document'],
)
def test_a_record_cannot_take_the_id_of_a_record_of_another_kind(
    served: harness.Served, change: session_store_pb2.RowChange
) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1)

    code = _refusal(served, change, epoch=epoch, expected_next_seq=2)

    assert code is grpc.StatusCode.ALREADY_EXISTS


def test_an_upsert_replaces_the_row_of_a_stored_task(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.task(2, status='running'), epoch=epoch, expected_next_seq=1)

    harness.commit(
        served, harness.task(2, status='done', record='{"task":2,"result":"ok"}'), epoch=epoch, expected_next_seq=2
    )

    assert _task_records(served, 'running') == []
    assert _task_records(served, 'done') == ['{"task":2,"result":"ok"}']


def test_an_upsert_replaces_the_row_of_a_stored_submission(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.submission(2, status='pending'), epoch=epoch, expected_next_seq=1)

    harness.commit(
        served, harness.submission(2, status='admitted', record='{"submission":2}'), epoch=epoch, expected_next_seq=2
    )

    request = session_store_pb2.ScanSubmissionsRequest(status='admitted', order=harness.ASCENDING, limit=10)
    assert list(served.stub.ScanSubmissions(request, metadata=harness.worker()).records) == ['{"submission":2}']
    pending = session_store_pb2.ScanSubmissionsRequest(status='pending', order=harness.ASCENDING, limit=10)
    assert list(served.stub.ScanSubmissions(pending, metadata=harness.worker()).records) == []


def test_a_document_at_an_address_whose_document_is_not_retired_already_exists(served: harness.Served) -> None:
    epoch = harness.leased(served)
    at = harness.address('pi.live', conversation_id=1)
    harness.commit(served, harness.document(2, at, created_seq=1), epoch=epoch, expected_next_seq=1)

    code = _refusal(served, harness.document(3, at, created_seq=2), epoch=epoch, expected_next_seq=2)

    assert code is grpc.StatusCode.ALREADY_EXISTS


def test_a_document_takes_an_address_whose_document_the_same_commit_retires(served: harness.Served) -> None:
    epoch = harness.leased(served)
    at = harness.address('pi.live', conversation_id=1)
    harness.commit(served, harness.document(2, at, created_seq=1), epoch=epoch, expected_next_seq=1)

    harness.commit(
        served,
        harness.retirement(2, retired_seq=2),
        harness.document(3, at, created_seq=2, record='{"document":3}'),
        epoch=epoch,
        expected_next_seq=2,
    )

    found = served.stub.FindDocument(session_store_pb2.FindDocumentRequest(address=at), metadata=harness.worker())
    assert found.record == '{"document":3}'


def test_a_document_that_is_inserted_retired_does_not_take_its_address(served: harness.Served) -> None:
    epoch = harness.leased(served)
    at = harness.address('pi.live', conversation_id=1)
    harness.commit(served, harness.document(2, at, created_seq=1), epoch=epoch, expected_next_seq=1)

    harness.commit(served, harness.document(3, at, created_seq=2, retired_seq=2), epoch=epoch, expected_next_seq=2)

    found = served.stub.FindDocument(session_store_pb2.FindDocumentRequest(address=at), metadata=harness.worker())
    assert found.record == '{"document":2}'


@pytest.mark.parametrize('retired_seq', [5, 7])
def test_a_new_document_that_is_retired_at_another_sequence_number_than_its_creation_is_invalid(
    served: harness.Served, retired_seq: int
) -> None:
    epoch = harness.leased(served)
    change = harness.document(2, created_seq=6, retired_seq=retired_seq)

    code = _refusal(served, change, epoch=epoch, expected_next_seq=5, next_seq=8)

    assert code is grpc.StatusCode.INVALID_ARGUMENT


def test_a_revision_of_a_retired_document_is_stored(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.document(2, created_seq=1), epoch=epoch, expected_next_seq=1)

    harness.commit(
        served,
        harness.retirement(2, retired_seq=2),
        harness.revision(2, 2, harness.BASE),
        epoch=epoch,
        expected_next_seq=2,
    )

    assert _revisions(served, 2) == [2]


@pytest.mark.parametrize('stored', [[], [harness.entry(2)]], ids=['no-record', 'a-record-of-another-kind'])
def test_deleting_the_revisions_of_an_id_that_no_document_has_deletes_nothing_and_the_commit_is_stored(
    served: harness.Served, stored: list[session_store_pb2.RowChange]
) -> None:
    epoch = harness.leased(served)

    harness.commit(
        served,
        *stored,
        session_store_pb2.RowChange(delete_document_revisions=2),
        harness.entry(3),
        epoch=epoch,
        next_id=4,
    )

    assert '{"entry":3}' in harness.entry_records(served)


def test_a_row_that_refers_to_a_conversation_the_session_does_not_hold_is_stored_as_it_is(
    served: harness.Served,
) -> None:
    epoch = harness.leased(served)

    harness.commit(served, harness.task(2, conversation_id=77, status='running'), epoch=epoch, next_id=3)

    assert _task_records(served, 'running') == ['{"task":2,"status":"running"}']


def test_a_retirement_of_a_document_that_is_not_stored_is_not_found(served: harness.Served) -> None:
    epoch = harness.leased(served)

    assert _refusal(served, harness.retirement(2, retired_seq=1), epoch=epoch) is grpc.StatusCode.NOT_FOUND


def test_a_retirement_of_a_retired_document_is_not_found(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.document(2, created_seq=1), epoch=epoch, expected_next_seq=1)
    harness.commit(served, harness.retirement(2, retired_seq=2), epoch=epoch, expected_next_seq=2)

    code = _refusal(served, harness.retirement(2, retired_seq=3), epoch=epoch, expected_next_seq=3)

    assert code is grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize('stored', [[], [harness.entry(2)]], ids=['no-record', 'a-record-of-another-kind'])
def test_a_revision_of_a_document_that_is_not_stored_is_not_found(
    served: harness.Served, stored: list[session_store_pb2.RowChange]
) -> None:
    epoch = harness.leased(served)

    code = _refusal(served, *stored, harness.revision(2, 1, harness.BASE), epoch=epoch)

    assert code is grpc.StatusCode.NOT_FOUND


def test_two_revisions_of_a_document_at_one_sequence_number_already_exist(served: harness.Served) -> None:
    epoch = harness.leased(served)

    code = _refusal(
        served,
        harness.document(2, created_seq=1),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 1, harness.DELTA),
        epoch=epoch,
    )

    assert code is grpc.StatusCode.ALREADY_EXISTS


def test_deleting_a_documents_revisions_leaves_only_those_stored_after_it(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(
        served,
        harness.document(2, created_seq=1),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        epoch=epoch,
        expected_next_seq=1,
        next_seq=3,
    )

    harness.commit(
        served,
        session_store_pb2.RowChange(delete_document_revisions=2),
        harness.revision(2, 3, harness.BASE),
        epoch=epoch,
        expected_next_seq=3,
    )

    assert _revisions(served, 2) == [3]


@pytest.mark.parametrize(
    'change',
    [
        harness.entry(2, commit_seq=4),
        harness.entry(2, commit_seq=6),
        harness.document(2, created_seq=6),
        harness.document(2, created_seq=5, retired_seq=6),
        harness.retirement(2, retired_seq=4),
        harness.revision(2, 6, harness.BASE),
    ],
    ids=[
        'an-entry-below-the-range',
        'an-entry-above-the-range',
        'a-document-created-above-the-range',
        'a-document-retired-above-the-range',
        'a-retirement-below-the-range',
        'a-revision-above-the-range',
    ],
)
def test_a_change_with_a_sequence_number_outside_the_commit_is_invalid(
    served: harness.Served, change: session_store_pb2.RowChange
) -> None:
    epoch = harness.leased(served)

    code = _refusal(served, change, epoch=epoch, expected_next_seq=5, next_seq=6)

    assert code is grpc.StatusCode.INVALID_ARGUMENT


def test_a_change_outside_the_commit_is_invalid_under_the_epoch_of_a_replaced_worker_too(
    served: harness.Served,
) -> None:
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    code = _refusal(served, harness.entry(2, commit_seq=7), epoch=stale, expected_next_seq=5, next_seq=6)

    assert code is grpc.StatusCode.INVALID_ARGUMENT


def test_a_record_is_returned_as_the_text_that_was_stored(served: harness.Served) -> None:
    # Not canonical JSON, and with the escape of a NUL that jsonb would refuse: neither is parsed or rewritten.
    text = '{"b": 1,  "a":"\\u0000 \\ud83d", "b": 2}'
    epoch = harness.leased(served)

    harness.commit(served, harness.entry(2, record=text), epoch=epoch)

    assert harness.entry_records(served) == [text]


def test_a_request_with_a_nul_character_in_a_string_is_invalid(served: harness.Served) -> None:
    epoch = harness.leased(served)

    assert _refusal(served, harness.entry(2, record='{"a":"\x00"}'), epoch=epoch) is grpc.StatusCode.INVALID_ARGUMENT
