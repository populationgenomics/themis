"""Documents over the rpc surface: finding one at an address, reading its revisions, and a commit's stored state."""

from __future__ import annotations

import dataclasses

import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store import storage
from themis.services.session_store.tests import harness

_ENTRY = session_store_pb2.RECORD_KIND_ENTRY
_DOCUMENT = session_store_pb2.RECORD_KIND_DOCUMENT


def _find(served: harness.Served, at: session_store_pb2.DocumentAddress, at_seq: int | None = None) -> str | None:
    request = session_store_pb2.FindDocumentRequest(address=at, at_seq=at_seq)
    response = served.stub.FindDocument(request, metadata=harness.worker())
    return response.record if response.HasField('record') else None


def _read(
    served: harness.Served, document_id: int, *, at_seq: int | None = None, held_seq: int | None = None
) -> session_store_pb2.DocumentState:
    request = session_store_pb2.ReadDocumentRequest(id=document_id, at_seq=at_seq, held_seq=held_seq)
    return served.stub.ReadDocument(request, metadata=harness.worker()).document


def _seqs(state: session_store_pb2.DocumentState) -> tuple[int | None, list[int]]:
    """The sequence number of the base returned, if one was, and those of the deltas."""
    return (state.base.seq if state.HasField('base') else None), [delta.seq for delta in state.deltas]


def _scan(served: harness.Served, scope: session_store_pb2.DocumentScope, **scan: object) -> list[str]:
    request = session_store_pb2.ScanDocumentsRequest(scope=scope, **{'limit': 1000, **scan})
    return list(served.stub.ScanDocuments(request, metadata=harness.worker()).records)


def _document_with_revisions(served: harness.Served) -> None:
    """Document 2 with a base at 1, deltas at 2 and 3, a base at 4 and a delta at 5."""
    harness.commit(
        served,
        harness.document(2, created_seq=1, record='{"document":2}'),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        harness.revision(2, 3, harness.DELTA),
        harness.revision(2, 4, harness.BASE),
        harness.revision(2, 5, harness.DELTA),
        epoch=harness.leased(served),
        expected_next_seq=1,
        next_seq=6,
    )


def _two_documents_at_one_address(served: harness.Served) -> session_store_pb2.DocumentAddress:
    """Document 2 from sequence number 1 to 3, and document 3 from 3 on, at the address returned."""
    at = harness.address('pi.live', conversation_id=1)
    epoch = harness.leased(served)
    harness.commit(served, harness.document(2, at, created_seq=1, record='"old"'), epoch=epoch, next_seq=3)
    harness.commit(
        served,
        harness.retirement(2, retired_seq=3, record='"old, retired"'),
        harness.document(3, at, created_seq=3, record='"new"'),
        epoch=epoch,
        expected_next_seq=3,
    )
    return at


def test_the_document_at_an_address_now_is_the_one_that_is_not_retired(served: harness.Served) -> None:
    at = _two_documents_at_one_address(served)

    assert _find(served, at) == '"new"'


@pytest.mark.parametrize(
    ('at_seq', 'record'),
    [(1, '"old, retired"'), (2, '"old, retired"'), (3, '"new"'), (9, '"new"')],
    ids=['at-its-creation', 'before-its-retirement', 'at-its-retirement', 'later'],
)
def test_the_document_at_an_address_at_a_commit_was_created_by_then_and_not_yet_retired(
    served: harness.Served, at_seq: int, record: str
) -> None:
    at = _two_documents_at_one_address(served)

    assert _find(served, at, at_seq) == record


def test_an_address_has_no_document_before_its_first_one_was_created(served: harness.Served) -> None:
    epoch = harness.leased(served)
    at = harness.address('pi.live', conversation_id=1)
    harness.commit(served, harness.entry(2, commit_seq=1), epoch=epoch, expected_next_seq=1)
    harness.commit(served, harness.document(3, at, created_seq=2), epoch=epoch, expected_next_seq=2)

    assert _find(served, at, 1) is None


@pytest.mark.parametrize(
    'other',
    [
        harness.address('pi.inbox', conversation_id=1),
        harness.address('pi.live', conversation_id=7),
        harness.address('pi.live', conversation_id=None),
        harness.address('pi.live', conversation_id=1, key='k'),
        session_store_pb2.DocumentAddress(kind='pi.live', scope=session_store_pb2.DocumentScope(task_id=1)),
    ],
    ids=['another-kind', 'another-conversation', 'the-session', 'a-key', 'a-task-with-the-conversations-id'],
)
def test_a_document_is_found_only_at_its_own_address(
    served: harness.Served, other: session_store_pb2.DocumentAddress
) -> None:
    harness.commit(
        served, harness.document(2, harness.address('pi.live', conversation_id=1)), epoch=harness.leased(served)
    )

    assert _find(served, other) is None


@pytest.mark.parametrize(
    'at',
    [
        harness.address('app.subagents', conversation_id=None),
        harness.address('app.notes', conversation_id=1, key='k'),
        session_store_pb2.DocumentAddress(kind='pi.task', scope=session_store_pb2.DocumentScope(task_id=44)),
    ],
    ids=['of-the-session', 'with-a-key', 'of-a-task'],
)
def test_a_document_is_found_at_an_address_of_each_shape(
    served: harness.Served, at: session_store_pb2.DocumentAddress
) -> None:
    harness.commit(served, harness.document(2, at, record='"found"'), epoch=harness.leased(served))

    assert _find(served, at) == '"found"'


def test_a_reader_that_holds_nothing_gets_the_newest_base_and_the_deltas_after_it(served: harness.Served) -> None:
    _document_with_revisions(served)

    state = _read(served, 2)

    assert _seqs(state) == (4, [5])
    assert state.record == '{"document":2}'
    assert not state.more


def test_a_reader_gets_the_deltas_after_what_it_holds_and_no_base(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(
        served,
        harness.document(2, created_seq=1),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        harness.revision(2, 3, harness.DELTA),
        epoch=epoch,
        next_seq=4,
    )

    assert _seqs(_read(served, 2, held_seq=2)) == (None, [3])


def test_a_reader_that_holds_everything_gets_no_revision(served: harness.Served) -> None:
    _document_with_revisions(served)

    state = _read(served, 2, held_seq=5)

    assert _seqs(state) == (None, [])
    assert state.record == '{"document":2}'


def test_a_reader_starts_over_from_a_base_that_is_newer_than_what_it_holds(served: harness.Served) -> None:
    _document_with_revisions(served)

    assert _seqs(_read(served, 2, held_seq=2)) == (4, [5])


@pytest.mark.parametrize(
    ('at_seq', 'held_seq', 'seqs'),
    [(3, None, (1, [2, 3])), (4, None, (4, [])), (3, 2, (None, [3])), (5, 3, (4, [5]))],
    ids=['before-the-second-base', 'at-the-second-base', 'holding-a-delta', 'holding-less-than-the-second-base'],
)
def test_a_read_as_of_a_commit_leaves_out_the_revisions_written_after_it(
    served: harness.Served, at_seq: int, held_seq: int | None, seqs: tuple[int | None, list[int]]
) -> None:
    _document_with_revisions(served)

    assert _seqs(_read(served, 2, at_seq=at_seq, held_seq=held_seq)) == seqs


def test_a_revision_is_returned_with_its_kind_version_and_content(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.document(2, created_seq=1),
        harness.revision(2, 1, harness.BASE, version=3, content='{"value": [1,  2]}'),
        epoch=harness.leased(served),
    )

    assert _read(served, 2).base == session_store_pb2.DocumentRevision(
        seq=1, kind=harness.BASE, version=3, content='{"value": [1,  2]}'
    )


def test_a_read_of_an_id_that_no_document_has_returns_no_document(served: harness.Served) -> None:
    harness.commit(served, harness.entry(2), epoch=harness.leased(served))

    response = served.stub.ReadDocument(session_store_pb2.ReadDocumentRequest(id=2), metadata=harness.worker())

    assert not response.HasField('document')


def test_a_long_chain_of_deltas_is_read_a_bounded_reply_at_a_time(store: storage.Storage) -> None:
    # Each revision's content is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    content = '"' + 'x' * 38 + '"'
    with harness.serving(store, settings) as served:
        harness.commit(
            served,
            harness.document(2, created_seq=1, record='{}'),
            harness.revision(2, 1, harness.BASE, content=content),
            *(harness.revision(2, seq, harness.DELTA, content=content) for seq in (2, 3, 4, 5)),
            epoch=harness.leased(served),
            next_seq=6,
        )

        first = _read(served, 2)
        second = _read(served, 2, held_seq=2)
        third = _read(served, 2, held_seq=4)

    assert (_seqs(first), first.more) == ((1, [2]), True)
    assert (_seqs(second), second.more) == ((None, [3, 4]), True)
    assert (_seqs(third), third.more) == ((None, [5]), False)


def test_a_revision_that_exceeds_the_bound_of_a_reply_by_itself_is_returned_alone(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        harness.commit(
            served,
            harness.document(2, created_seq=1, record='{}'),
            harness.revision(2, 1, harness.BASE, content='"' + 'x' * 200 + '"'),
            harness.revision(2, 2, harness.DELTA, content='"small"'),
            epoch=harness.leased(served),
            next_seq=3,
        )

        state = _read(served, 2)

    assert (_seqs(state), state.more) == ((1, []), True)


def test_documents_are_scanned_within_one_scope(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.document(2, harness.address('pi.live', conversation_id=1), record='2'),
        harness.document(3, harness.address('pi.inbox', conversation_id=1), record='3'),
        harness.document(4, harness.address('pi.live', conversation_id=7), record='4'),
        harness.document(5, harness.address('app.subagents', conversation_id=None), record='5'),
        epoch=harness.leased(served),
    )

    assert _scan(served, session_store_pb2.DocumentScope(conversation_id=1)) == ['2', '3']
    assert _scan(served, harness.SESSION_SCOPE) == ['5']


@pytest.mark.parametrize(
    ('scan', 'found'),
    [({'kind': 'app.notes'}, ['2', '4']), ({'after_id': 2}, ['3', '4']), ({'kind': 'app.notes', 'after_id': 2}, ['4'])],
    ids=['of-a-kind', 'behind-a-cursor', 'of-a-kind-behind-a-cursor'],
)
def test_a_document_scan_filters_by_kind_and_starts_behind_its_cursor(
    served: harness.Served, scan: dict[str, object], found: list[str]
) -> None:
    harness.commit(
        served,
        harness.document(2, harness.address('app.notes', key='a'), record='2'),
        harness.document(3, harness.address('pi.live'), record='3'),
        harness.document(4, harness.address('app.notes', key='b'), record='4'),
        epoch=harness.leased(served),
    )

    assert _scan(served, session_store_pb2.DocumentScope(conversation_id=1), **scan) == found


@pytest.mark.parametrize(
    ('at_seq', 'found'),
    [(None, ['"new"']), (2, ['"old, retired"']), (3, ['"new"'])],
    ids=['now', 'before-the-retirement', 'at-the-retirement'],
)
def test_a_document_scan_returns_the_documents_that_exist_at_its_point(
    served: harness.Served, at_seq: int | None, found: list[str]
) -> None:
    _two_documents_at_one_address(served)

    assert _scan(served, session_store_pb2.DocumentScope(conversation_id=1), at_seq=at_seq) == found


def test_the_state_for_a_commit_lists_the_ids_that_are_taken_with_their_kinds(served: harness.Served) -> None:
    harness.commit(served, harness.entry(2), harness.document(3), epoch=harness.leased(served))

    request = session_store_pb2.ReadCommitStateRequest(ids=[2, 3, 4])
    response = served.stub.ReadCommitState(request, metadata=harness.worker())

    assert [(taken.id, taken.kind) for taken in response.taken_ids] == [(2, _ENTRY), (3, _DOCUMENT)]


def test_the_state_for_a_commit_gives_each_stored_document_with_its_newest_version(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.document(2, harness.address('pi.live'), record='"live"'),
        harness.revision(2, 1, harness.BASE, version=1),
        harness.revision(2, 2, harness.DELTA, version=4),
        harness.document(3, harness.address('pi.inbox'), record='"inbox"'),
        epoch=harness.leased(served),
        next_seq=3,
    )

    request = session_store_pb2.ReadCommitStateRequest(document_ids=[3, 2, 9])
    response = served.stub.ReadCommitState(request, metadata=harness.worker())

    stored = session_store_pb2.ReadCommitStateResponse.StoredDocument
    assert list(response.documents) == [stored(record='"live"', latest_version=4), stored(record='"inbox"')]


def test_the_state_for_a_commit_gives_the_unretired_document_at_each_address(served: harness.Served) -> None:
    taken = _two_documents_at_one_address(served)
    free = harness.address('pi.inbox', conversation_id=1)

    request = session_store_pb2.ReadCommitStateRequest(addresses=[free, taken])
    response = served.stub.ReadCommitState(request, metadata=harness.worker())

    current = session_store_pb2.ReadCommitStateResponse.CurrentDocument
    assert list(response.current_documents) == [current(address=taken, document_id=3)]
