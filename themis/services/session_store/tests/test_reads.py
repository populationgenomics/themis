"""The typed reads of conversations, entries, tasks and submissions over the rpc surface."""

from __future__ import annotations

import dataclasses

import grpc
import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store import storage
from themis.services.session_store.tests import harness

_CONVERSATION = session_store_pb2.RECORD_KIND_CONVERSATION
_TASK = session_store_pb2.RECORD_KIND_TASK
_SUBMISSION = session_store_pb2.RECORD_KIND_SUBMISSION


def _stored(served: harness.Served, *changes: session_store_pb2.RowChange) -> None:
    """Store `changes` as the first commit of a session with a worker."""
    harness.commit(served, *changes, epoch=harness.leased(served))


def _read(served: harness.Served, kind: session_store_pb2.RecordKind, record_id: int) -> str | None:
    request = session_store_pb2.ReadRecordRequest(kind=kind, id=record_id)
    response = served.stub.ReadRecord(request, metadata=harness.worker())
    return response.record if response.HasField('record') else None


def _entries(served: harness.Served, **scan: object) -> session_store_pb2.ScanEntriesResponse:
    request = session_store_pb2.ScanEntriesRequest(**{'order': harness.ASCENDING, 'limit': 1000, **scan})
    return served.stub.ScanEntries(request, metadata=harness.worker())


def _entry_records(served: harness.Served, **scan: object) -> list[str]:
    return [entry.record for entry in _entries(served, **scan).entries]


def _tasks(served: harness.Served, **scan: object) -> session_store_pb2.RecordPage:
    request = session_store_pb2.ScanTasksRequest(**{'order': harness.ASCENDING, 'limit': 1000, **scan})
    return served.stub.ScanTasks(request, metadata=harness.worker())


def _submissions(served: harness.Served, **scan: object) -> list[str]:
    request = session_store_pb2.ScanSubmissionsRequest(**{'order': harness.ASCENDING, 'limit': 1000, **scan})
    return list(served.stub.ScanSubmissions(request, metadata=harness.worker()).records)


def _conversations(served: harness.Served, **scan: object) -> list[str]:
    request = session_store_pb2.ScanConversationsRequest(**{'order': harness.ASCENDING, 'limit': 1000, **scan})
    return list(served.stub.ScanConversations(request, metadata=harness.worker()).records)


def test_a_session_without_a_record_has_the_counters_of_an_empty_storage(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    assert harness.counters(served) == (2, 1)


def test_the_counters_of_an_analysis_without_a_session_row_are_not_found(served: harness.Served) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        harness.counters(served)

    assert harness.code_of(refused.value) is grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize(
    ('kind', 'change', 'record'),
    [
        (_CONVERSATION, harness.conversation(2, record='{"conversation":2}'), '{"conversation":2}'),
        (_TASK, harness.task(2, record='{"task":2}'), '{"task":2}'),
        (_SUBMISSION, harness.submission(2, record='{"submission":2}'), '{"submission":2}'),
    ],
    ids=['a-conversation', 'a-task', 'a-submission'],
)
def test_a_record_is_read_by_its_kind_and_id(
    served: harness.Served, kind: session_store_pb2.RecordKind, change: session_store_pb2.RowChange, record: str
) -> None:
    _stored(served, change)

    assert _read(served, kind, 2) == record


def test_a_read_of_an_id_that_no_record_has_returns_no_record(served: harness.Served) -> None:
    _stored(served, harness.task(2))

    assert _read(served, _TASK, 3) is None


def test_a_read_of_an_id_that_a_record_of_another_kind_has_returns_no_record(served: harness.Served) -> None:
    _stored(served, harness.task(2))

    assert _read(served, _CONVERSATION, 2) is None


def test_entries_are_scanned_within_one_conversation(served: harness.Served) -> None:
    _stored(
        served,
        harness.entry(2, conversation_id=1, record='"a"'),
        harness.entry(3, conversation_id=7, record='"b"'),
        harness.entry(4, conversation_id=1, record='"c"'),
    )

    assert _entry_records(served, conversation_id=1) == ['"a"', '"c"']


def test_entries_of_any_conversation_are_scanned_when_none_is_given(served: harness.Served) -> None:
    _stored(
        served, harness.entry(2, conversation_id=1, record='"a"'), harness.entry(3, conversation_id=7, record='"b"')
    )

    assert _entry_records(served) == ['"a"', '"b"']


def test_entries_are_scanned_within_an_id_range_that_includes_both_ends(served: harness.Served) -> None:
    _stored(served, *(harness.entry(entry_id, record=f'"{entry_id}"') for entry_id in (2, 3, 4, 5, 6)))

    assert _entry_records(served, min_id=3, max_id=5) == ['"3"', '"4"', '"5"']


def test_a_range_of_one_id_reads_an_entry_by_its_id(served: harness.Served) -> None:
    _stored(
        served, harness.entry(2, conversation_id=1, record='"a"'), harness.entry(3, conversation_id=7, record='"b"')
    )

    assert _entry_records(served, min_id=3, max_id=3) == ['"b"']


def test_a_descending_scan_returns_the_newest_entry_first(served: harness.Served) -> None:
    _stored(served, *(harness.entry(entry_id, record=f'"{entry_id}"') for entry_id in (2, 3, 4)))

    assert _entry_records(served, order=harness.DESCENDING) == ['"4"', '"3"', '"2"']


def test_a_descending_scan_of_head_markers_with_a_limit_of_one_finds_the_latest_head_marker(
    served: harness.Served,
) -> None:
    _stored(
        served,
        harness.entry(2, record='"first"'),
        harness.entry(3, head=2, record='"marker-3"'),
        harness.entry(4, head=3, record='"marker-4"'),
        harness.entry(5, record='"last"'),
    )

    found = _entries(served, conversation_id=1, head_markers_only=True, order=harness.DESCENDING, limit=1)

    assert [entry.record for entry in found.entries] == ['"marker-4"']


def test_an_entry_is_returned_with_the_sequence_number_of_its_commit(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1)
    harness.commit(served, harness.entry(3, commit_seq=2), epoch=epoch, expected_next_seq=2)

    assert [entry.commit_seq for entry in _entries(served).entries] == [1, 2]


def test_a_scan_returns_at_most_its_limit_and_says_that_more_match(served: harness.Served) -> None:
    _stored(served, *(harness.entry(entry_id, record=f'"{entry_id}"') for entry_id in (2, 3, 4)))

    page = _entries(served, limit=2)

    assert [entry.record for entry in page.entries] == ['"2"', '"3"']
    assert page.more


def test_a_scan_that_returns_every_match_says_that_no_more_match(served: harness.Served) -> None:
    _stored(served, *(harness.entry(entry_id, record=f'"{entry_id}"') for entry_id in (2, 3, 4)))

    assert not _entries(served, limit=3).more


def test_a_page_holds_the_records_that_fit_the_bound_of_a_reply(store: storage.Storage) -> None:
    # Each record is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        _stored(served, *(harness.entry(entry_id, record=f'"{entry_id}{"x" * 37}"') for entry_id in (2, 3, 4)))

        page = _entries(served, limit=3)

    assert [entry.record[:2] for entry in page.entries] == ['"2', '"3']
    assert page.more


def test_a_page_holds_its_first_record_although_it_exceeds_the_bound_of_a_reply(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        _stored(served, harness.entry(2, record=f'"{"x" * 200}"'), harness.entry(3, record='"small"'))

        page = _entries(served, limit=3)

    assert [len(entry.record) for entry in page.entries] == [202]
    assert page.more


def test_the_bound_of_a_reply_counts_bytes(store: storage.Storage) -> None:
    # 30 characters of 3 bytes each: two such records pass a bound of 100 counted in characters, and not in bytes.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        _stored(served, harness.entry(2, record=f'"{"€" * 30}"'), harness.entry(3, record=f'"{"€" * 30}"'))

        page = _entries(served, limit=3)

    assert len(page.entries) == 1


@pytest.mark.parametrize(
    ('scan', 'found'),
    [
        ({}, ['2', '3', '4', '5']),
        ({'conversation_id': 7}, ['3', '5']),
        ({'kind': 'tool'}, ['4', '5']),
        ({'status': 'done'}, ['2', '5']),
        ({'abort_requested': True}, ['3']),
        ({'abort_requested': False}, ['2', '4', '5']),
        ({'background': True}, ['4']),
        ({'background': False}, ['2', '3', '5']),
        ({'conversation_id': 7, 'status': 'done', 'kind': 'tool'}, ['5']),
        ({'conversation_id': 1, 'status': 'done', 'kind': 'tool'}, []),
    ],
    ids=[
        'no-filter',
        'a-conversation',
        'a-kind',
        'a-status',
        'abort-requested',
        'abort-not-requested',
        'in-the-background',
        'not-in-the-background',
        'three-filters-that-one-task-passes',
        'three-filters-that-no-task-passes',
    ],
)
def test_a_task_scan_returns_the_tasks_that_pass_every_filter(
    served: harness.Served, scan: dict[str, object], found: list[str]
) -> None:
    _stored(
        served,
        harness.task(2, conversation_id=1, kind='turn', status='done', record='2'),
        harness.task(3, conversation_id=7, kind='turn', status='running', abort_requested=True, record='3'),
        harness.task(4, conversation_id=1, kind='tool', status='running', background=True, record='4'),
        harness.task(5, conversation_id=7, kind='tool', status='done', record='5'),
    )

    assert list(_tasks(served, **scan).records) == found


@pytest.mark.parametrize(
    ('order', 'after_id', 'found'),
    [
        (harness.ASCENDING, 3, ['4', '5']),
        (harness.DESCENDING, 4, ['3', '2']),
        (harness.DESCENDING, None, ['5', '4', '3', '2']),
    ],
    ids=['ascending-behind-an-id', 'descending-behind-an-id', 'descending-from-the-newest'],
)
def test_a_scan_starts_behind_its_cursor_in_its_direction(
    served: harness.Served, order: session_store_pb2.ScanOrder, after_id: int | None, found: list[str]
) -> None:
    _stored(served, *(harness.task(task_id, record=str(task_id)) for task_id in (2, 3, 4, 5)))

    assert list(_tasks(served, order=order, after_id=after_id).records) == found


@pytest.mark.parametrize(
    ('scan', 'found'),
    [
        ({}, ['2', '3', '4']),
        ({'conversation_id': 7}, ['3']),
        ({'status': 'admitted'}, ['3', '4']),
        ({'request_id': 'r-19'}, ['2', '3']),
        ({'conversation_id': 1, 'request_id': 'r-19'}, ['2']),
    ],
    ids=['no-filter', 'a-conversation', 'a-status', 'a-request-id', 'a-conversation-and-a-request-id'],
)
def test_a_submission_scan_returns_the_submissions_that_pass_every_filter(
    served: harness.Served, scan: dict[str, object], found: list[str]
) -> None:
    _stored(
        served,
        harness.submission(2, conversation_id=1, request_id='r-19', status='pending', record='2'),
        harness.submission(3, conversation_id=7, request_id='r-19', status='admitted', record='3'),
        harness.submission(4, conversation_id=1, status='admitted', record='4'),
    )

    assert _submissions(served, **scan) == found


@pytest.mark.parametrize(
    ('scan', 'found'),
    [
        ({}, ['1', '2', '3', '4']),
        ({'owner_conversation_id': 1}, ['2', '3']),
        ({'owner_task_id': 21}, ['3']),
        ({'owner_conversation_id': 2}, ['4']),
        ({'owner_conversation_id': 1, 'order': harness.DESCENDING}, ['3', '2']),
        ({'owner_conversation_id': 1, 'after_id': 2}, ['3']),
    ],
    ids=[
        'no-filter',
        'owned-by-a-conversation',
        'owned-by-a-task',
        'owned-by-a-child-conversation',
        'newest-first',
        'behind-a-cursor',
    ],
)
def test_a_conversation_scan_returns_the_conversations_of_an_owner(
    served: harness.Served, scan: dict[str, object], found: list[str]
) -> None:
    _stored(
        served,
        harness.conversation(1, record='1'),
        harness.conversation(2, owner=(1, 20), record='2'),
        harness.conversation(3, owner=(1, 21), record='3'),
        harness.conversation(4, owner=(2, 22), record='4'),
    )

    assert _conversations(served, **scan) == found
