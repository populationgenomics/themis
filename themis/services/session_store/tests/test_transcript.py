"""The web tier's transcript read over the rpc surface: what is new in a conversation, and the session's state."""

from __future__ import annotations

import dataclasses

import grpc
import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store import storage
from themis.services.session_store.tests import harness

_DocumentRead = session_store_pb2.ReadTranscriptRequest.DocumentRead
_SubmissionRead = session_store_pb2.ReadTranscriptRequest.SubmissionRead
_TaskRead = session_store_pb2.ReadTranscriptRequest.TaskRead


def _read(served: harness.Served, **request: object) -> session_store_pb2.ReadTranscriptResponse:
    transcript = session_store_pb2.ReadTranscriptRequest(**{'conversation_id': 1, **request})
    return served.stub.ReadTranscript(transcript, metadata=harness.web())


def _wanted(
    at: session_store_pb2.DocumentAddress, *, held: tuple[int, int] | None = None
) -> session_store_pb2.ReadTranscriptRequest.DocumentRead:
    """A read of the document at `at`, by a caller that holds document `held[0]` up to `held[1]`."""
    if held is None:
        return _DocumentRead(address=at)
    return _DocumentRead(address=at, held=_DocumentRead.Held(document_id=held[0], seq=held[1]))


def _seqs(state: session_store_pb2.DocumentState) -> tuple[int | None, list[int]]:
    return (state.base.seq if state.HasField('base') else None), [delta.seq for delta in state.deltas]


def test_an_analysis_without_a_session_row_reads_as_an_empty_session(served: harness.Served) -> None:
    assert harness.transcript(served) == harness.EMPTY_SESSION


def test_the_conversation_asked_for_is_returned_with_its_record(served: harness.Served) -> None:
    harness.commit(served, harness.conversation(1, record='{"root":true}'), epoch=harness.leased(served))

    assert _read(served, conversation_id=1).conversation == '{"root":true}'


def test_a_conversation_that_no_harness_has_created_is_unset(served: harness.Served) -> None:
    harness.leased(served)

    assert not _read(served, conversation_id=1).HasField('conversation')


def test_the_entries_of_the_conversation_are_returned_oldest_first(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.entry(2, conversation_id=1, record='"a"'),
        harness.entry(3, conversation_id=7, record='"b"'),
        harness.entry(4, conversation_id=1, record='"c"'),
        epoch=harness.leased(served),
    )

    response = _read(served, conversation_id=1)

    assert [(entry.record, entry.commit_seq) for entry in response.entries] == [('"a"', 1), ('"c"', 1)]
    assert not response.more_entries


def test_only_the_entries_behind_the_cursor_are_returned(served: harness.Served) -> None:
    harness.commit(
        served,
        *(harness.entry(entry_id, record=f'"{entry_id}"') for entry_id in (2, 3, 4)),
        epoch=harness.leased(served),
    )

    assert [entry.record for entry in _read(served, after_entry_id=2).entries] == ['"3"', '"4"']


def test_the_child_conversations_of_the_conversation_are_returned_behind_their_cursor(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.conversation(1, record='"root"'),
        harness.conversation(2, owner=(1, 20), record='"child-2"'),
        harness.conversation(3, owner=(1, 21), record='"child-3"'),
        harness.conversation(4, owner=(2, 22), record='"grandchild"'),
        epoch=harness.leased(served),
    )

    assert list(_read(served, conversation_id=1).children) == ['"child-2"', '"child-3"']
    assert list(_read(served, conversation_id=1, after_child_id=2).children) == ['"child-3"']


def test_a_document_that_the_caller_holds_nothing_of_is_returned_from_its_base(served: harness.Served) -> None:
    live = harness.address('pi.live', conversation_id=1)
    harness.commit(
        served,
        harness.document(2, live, record='"live"'),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        epoch=harness.leased(served),
        next_seq=3,
    )

    (state,) = _read(served, documents=[_wanted(live)]).documents

    assert state.record == '"live"'
    assert _seqs(state) == (1, [2])


def test_a_document_that_the_caller_holds_is_returned_as_the_deltas_it_lacks(served: harness.Served) -> None:
    live = harness.address('pi.live', conversation_id=1)
    harness.commit(
        served,
        harness.document(2, live),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        harness.revision(2, 3, harness.DELTA),
        epoch=harness.leased(served),
        next_seq=4,
    )

    (state,) = _read(served, documents=[_wanted(live, held=(2, 2))]).documents

    assert _seqs(state) == (None, [3])


def test_a_document_that_took_the_address_of_the_one_the_caller_holds_is_returned_from_its_base(
    served: harness.Served,
) -> None:
    live = harness.address('pi.live', conversation_id=1)
    epoch = harness.leased(served)
    harness.commit(
        served, harness.document(2, live), harness.revision(2, 1, harness.BASE), epoch=epoch, expected_next_seq=1
    )
    harness.commit(
        served,
        harness.retirement(2, retired_seq=2),
        harness.document(3, live, created_seq=2, record='"second"'),
        harness.revision(3, 2, harness.BASE),
        epoch=epoch,
        expected_next_seq=2,
    )

    (state,) = _read(served, documents=[_wanted(live, held=(2, 5))]).documents

    assert state.record == '"second"'
    assert _seqs(state) == (2, [])


def test_an_address_without_a_document_adds_nothing_to_the_reply(served: harness.Served) -> None:
    live = harness.address('pi.live', conversation_id=1)
    inbox = harness.address('pi.inbox', conversation_id=1)
    harness.commit(served, harness.document(2, live, record='"live"'), epoch=harness.leased(served))

    response = _read(served, documents=[_wanted(inbox), _wanted(live)])

    assert [state.record for state in response.documents] == ['"live"']


def test_each_document_of_a_read_is_returned_as_what_its_caller_lacks_of_it(served: harness.Served) -> None:
    live = harness.address('pi.live', conversation_id=1)
    halt = harness.address('themis.halt', conversation_id=None)
    inbox = harness.address('pi.inbox', conversation_id=1)
    harness.commit(
        served,
        harness.document(2, live, record='"live"'),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        harness.document(3, inbox, record='"inbox"'),
        harness.revision(3, 1, harness.BASE),
        harness.revision(3, 2, harness.DELTA),
        harness.revision(3, 3, harness.DELTA),
        epoch=harness.leased(served),
        next_seq=4,
    )

    # The caller holds all of the first document and the base of the third, and the second address has none.
    response = _read(served, documents=[_wanted(live, held=(2, 2)), _wanted(halt), _wanted(inbox, held=(3, 1))])

    assert [(state.record, _seqs(state), state.more) for state in response.documents] == [
        ('"live"', (None, []), False),
        ('"inbox"', (None, [2, 3]), False),
    ]


@pytest.mark.parametrize(('kind', 'key'), [('null', None), ('pi.live', 'null'), ('pi.live', 'a, "b" {c}')])
def test_a_document_is_found_at_an_address_whose_kind_or_key_is_text_that_sql_gives_a_meaning(
    served: harness.Served, kind: str, key: str | None
) -> None:
    at = harness.address(kind, conversation_id=1, key=key)
    harness.commit(served, harness.document(2, at, record='"found"'), epoch=harness.leased(served))

    response = _read(served, documents=[_wanted(at)])

    assert [state.record for state in response.documents] == ['"found"']


def test_an_address_that_a_read_names_twice_is_answered_twice(served: harness.Served) -> None:
    live = harness.address('pi.live', conversation_id=1)
    harness.commit(
        served,
        harness.document(2, live, record='"live"'),
        harness.revision(2, 1, harness.BASE),
        harness.revision(2, 2, harness.DELTA),
        epoch=harness.leased(served),
        next_seq=3,
    )

    response = _read(served, documents=[_wanted(live, held=(2, 1)), _wanted(live)])

    assert [_seqs(state) for state in response.documents] == [(None, [2]), (1, [2])]


def test_a_read_whose_caller_lacks_nothing_sends_as_many_statements_for_nine_documents_as_for_one(
    served_on_cloudsql: harness.Served, statements_sent: list[str]
) -> None:
    conversations = range(1, 10)
    harness.commit(
        served_on_cloudsql,
        *(harness.document(10 + n, harness.address('pi.live', conversation_id=n)) for n in conversations),
        *(harness.revision(10 + n, 1, harness.BASE) for n in conversations),
        epoch=harness.leased(served_on_cloudsql),
    )
    held = [_wanted(harness.address('pi.live', conversation_id=n), held=(10 + n, 1)) for n in conversations]

    statements_sent.clear()
    of_one = _read(served_on_cloudsql, documents=held[:1])
    for_one = len(statements_sent)
    statements_sent.clear()
    of_nine = _read(served_on_cloudsql, documents=held)
    for_nine = len(statements_sent)

    assert (len(of_one.documents), len(of_nine.documents)) == (1, 9)
    assert for_nine == for_one


def test_the_unread_inbound_messages_are_returned_oldest_first(served: harness.Served) -> None:
    harness.append(served, 'r-1', harness.steer('first'))
    harness.append(served, 'r-2', harness.steer('second'))

    unread = harness.transcript(served).unread_inbound

    assert [(message.request_id, message.message.steer.text) for message in unread] == [
        ('r-1', 'first'),
        ('r-2', 'second'),
    ]


def test_an_unread_message_whose_request_id_has_a_submission_is_left_out(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.append(served, 'r-19')
    harness.append(served, 'r-20')

    harness.commit(served, harness.submission(2, request_id='r-19'), epoch=epoch)

    assert [message.request_id for message in harness.transcript(served).unread_inbound] == ['kickoff-1', 'r-20']


def test_a_message_acknowledged_as_failed_is_returned_with_its_reason(served: harness.Served) -> None:
    epoch = harness.leased(served)
    request = session_store_pb2.AckInboundRequest(
        request_id='kickoff-1', failed=session_store_pb2.AckInboundRequest.Failed(reason='the catalogue lacks model-a')
    )
    served.stub.AckInbound(request, metadata=harness.worker(epoch))

    (failed,) = harness.transcript(served).failed_inbound

    assert (failed.inbound.request_id, failed.inbound.message, failed.reason) == (
        'kickoff-1',
        harness.kickoff(),
        'the catalogue lacks model-a',
    )


def test_the_newest_failed_messages_are_returned_oldest_first(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, failed_inbound_shown=2)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id)
            request = session_store_pb2.AckInboundRequest(
                request_id=request_id, failed=session_store_pb2.AckInboundRequest.Failed(reason='no')
            )
            served.stub.AckInbound(request, metadata=harness.worker(epoch))

        failed = harness.transcript(served).failed_inbound

    assert [message.inbound.request_id for message in failed] == ['r-2', 'r-3']


def _acknowledge_as_failed(served: harness.Served, request_id: str, *, epoch: int) -> None:
    request = session_store_pb2.AckInboundRequest(
        request_id=request_id, failed=session_store_pb2.AckInboundRequest.Failed(reason='no')
    )
    served.stub.AckInbound(request, metadata=harness.worker(epoch))


def test_a_failed_kickoff_is_returned_also_where_newer_failed_messages_fill_the_bound(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, failed_inbound_shown=2)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        _acknowledge_as_failed(served, 'kickoff-1', epoch=epoch)
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id)
            _acknowledge_as_failed(served, request_id, epoch=epoch)

        failed = harness.transcript(served).failed_inbound

    assert [message.inbound.request_id for message in failed] == ['kickoff-1', 'r-2', 'r-3']


def test_a_failed_kickoff_among_the_newest_failed_messages_is_returned_once(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, failed_inbound_shown=2)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        _acknowledge_as_failed(served, 'kickoff-1', epoch=epoch)
        harness.append(served, 'r-1')
        _acknowledge_as_failed(served, 'r-1', epoch=epoch)

        failed = harness.transcript(served).failed_inbound

    assert [message.inbound.request_id for message in failed] == ['kickoff-1', 'r-1']


def test_a_delivered_message_is_neither_unread_nor_failed(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    response = harness.transcript(served)

    assert (list(response.unread_inbound), list(response.failed_inbound)) == ([], [])


def test_a_session_with_a_worker_reads_as_having_a_live_lease(served: harness.Served) -> None:
    harness.leased(served)

    response = harness.transcript(served)

    assert response.lease_state == session_store_pb2.LEASE_STATE_LIVE


def test_a_session_whose_worker_died_reads_as_having_a_lease_that_expired(served: harness.Served) -> None:
    harness.leased(served)
    served.clock.advance(harness.SETTINGS.lease_duration)

    response = harness.transcript(served)

    assert response.lease_state == session_store_pb2.LEASE_STATE_EXPIRED


def test_a_session_whose_worker_released_its_lease_reads_as_released_also_after_the_expiry_time(
    served: harness.Served,
) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)
    served.clock.advance(harness.SETTINGS.lease_duration)

    response = harness.transcript(served)

    assert response.lease_state == session_store_pb2.LEASE_STATE_RELEASED


def test_a_session_that_no_worker_has_served_reads_as_having_no_lease_granted(served: harness.Served) -> None:
    harness.append(served, 'kickoff-1', harness.kickoff())

    response = harness.transcript(served)

    assert response.lease_state == session_store_pb2.LEASE_STATE_NOT_GRANTED


def test_a_read_that_asks_for_no_submissions_returns_none(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.conversation(1), harness.submission(2, status='done'), epoch=epoch, next_id=3)

    response = _read(served)

    assert (list(response.submissions), response.more_submissions) == ([], False)


def test_the_submissions_of_the_conversation_are_returned_oldest_first_as_they_are_stored_now(
    served: harness.Served,
) -> None:
    epoch = harness.leased(served)
    harness.commit(
        served,
        harness.conversation(1),
        harness.conversation(2),
        harness.submission(3, status='queued'),
        harness.submission(4, conversation_id=2, status='done'),
        harness.submission(5, status='placed'),
        epoch=epoch,
        next_id=6,
    )
    harness.commit(
        served,
        harness.submission(3, status='unanswered', record='{"submission":3,"reason":"aborted"}'),
        epoch=epoch,
        expected_next_seq=2,
        next_id=6,
    )

    response = _read(served, submissions=_SubmissionRead())

    assert list(response.submissions) == [
        '{"submission":3,"reason":"aborted"}',
        '{"submission":5,"status":"placed"}',
    ]
    assert not response.more_submissions


def test_only_the_submissions_behind_the_cursor_are_returned(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(
        served,
        harness.conversation(1),
        harness.submission(2, status='done'),
        harness.submission(3, status='queued'),
        epoch=epoch,
        next_id=4,
    )

    response = _read(served, submissions=_SubmissionRead(after_id=2))

    assert list(response.submissions) == ['{"submission":3,"status":"queued"}']


def test_a_reply_stops_short_of_the_submissions_that_exceed_its_bound(store: storage.Storage) -> None:
    # Each record is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        harness.acknowledge(served, 'kickoff-1', epoch=epoch)
        harness.commit(
            served,
            *(harness.submission(n, status='done', record=f'"{n}{"x" * 37}"') for n in (2, 3, 4)),
            epoch=epoch,
        )

        first = _read(served, submissions=_SubmissionRead())
        second = _read(served, submissions=_SubmissionRead(after_id=3))

    assert ([record[:2] for record in first.submissions], first.more_submissions) == (['"2', '"3'], True)
    assert ([record[:2] for record in second.submissions], second.more_submissions) == (['"4'], False)


def test_a_read_that_asks_for_no_tasks_returns_none(served: harness.Served) -> None:
    harness.commit(served, harness.task(2, kind='reporter', status='sleeping'), epoch=harness.leased(served), next_id=3)

    assert list(_read(served).tasks) == []


def test_the_tasks_of_the_kind_in_one_of_the_statuses_are_returned_oldest_first(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.task(2, kind='reporter', status='sleeping'),
        harness.task(3, kind='generation', status='running'),
        harness.task(4, kind='reporter', status='terminal'),
        harness.task(5, kind='reporter', status='pending'),
        epoch=harness.leased(served),
        next_id=6,
    )

    response = _read(served, tasks=_TaskRead(kind='reporter', statuses=['pending', 'sleeping']))

    assert list(response.tasks) == ['{"task":2,"status":"sleeping"}', '{"task":5,"status":"pending"}']


def test_a_task_of_another_conversation_than_the_one_read_is_returned(served: harness.Served) -> None:
    harness.commit(
        served,
        harness.conversation(1),
        harness.conversation(7),
        harness.task(8, conversation_id=7, kind='reporter', status='sleeping'),
        epoch=harness.leased(served),
        next_id=9,
    )

    response = _read(served, conversation_id=1, tasks=_TaskRead(kind='reporter', statuses=['sleeping']))

    assert list(response.tasks) == ['{"task":8,"status":"sleeping"}']


def test_a_task_is_returned_as_it_is_stored_now(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.commit(served, harness.task(2, kind='reporter', status='sleeping'), epoch=epoch, next_id=3)
    harness.commit(
        served, harness.task(2, kind='reporter', status='terminal'), epoch=epoch, expected_next_seq=2, next_id=3
    )

    sleeping = _read(served, tasks=_TaskRead(kind='reporter', statuses=['sleeping']))
    terminal = _read(served, tasks=_TaskRead(kind='reporter', statuses=['terminal']))

    assert list(sleeping.tasks) == []
    assert list(terminal.tasks) == ['{"task":2,"status":"terminal"}']


def test_a_read_of_tasks_with_an_empty_kind_is_invalid(served: harness.Served) -> None:
    harness.leased(served)

    with pytest.raises(grpc.RpcError) as refused:
        _read(served, tasks=_TaskRead(kind='', statuses=['sleeping']))

    assert harness.code_of(refused.value) is grpc.StatusCode.INVALID_ARGUMENT
    details = refused.value.details()
    assert details is not None
    assert 'tasks.kind' in details


def test_the_tasks_are_returned_whole_where_they_exceed_the_bound_of_a_reply(store: storage.Storage) -> None:
    # Each record is 40 bytes, so the three exceed a bound of 100.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        harness.commit(
            served,
            *(harness.task(n, kind='reporter', status='sleeping', record=f'"{n}{"x" * 37}"') for n in (2, 3, 4)),
            epoch=harness.leased(served),
            next_id=5,
        )

        response = _read(served, tasks=_TaskRead(kind='reporter', statuses=['sleeping']))

    assert [record[:2] for record in response.tasks] == ['"2', '"3', '"4']


def test_a_reply_stops_short_of_the_entries_that_exceed_its_bound(store: storage.Storage) -> None:
    # Each record is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        harness.acknowledge(served, 'kickoff-1', epoch=epoch)
        harness.commit(
            served, *(harness.entry(entry_id, record=f'"{entry_id}{"x" * 37}"') for entry_id in (2, 3, 4)), epoch=epoch
        )

        first = _read(served)
        second = _read(served, after_entry_id=3)

    assert ([entry.record[:2] for entry in first.entries], first.more_entries) == (['"2', '"3'], True)
    assert ([entry.record[:2] for entry in second.entries], second.more_entries) == (['"4'], False)


def test_a_document_that_a_reply_has_no_room_left_for_says_that_more_exists(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    live = harness.address('pi.live', conversation_id=1)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        harness.acknowledge(served, 'kickoff-1', epoch=epoch)
        harness.commit(
            served,
            harness.entry(2, record=f'"{"x" * 98}"'),
            harness.document(3, live, record='{}'),
            harness.revision(3, 1, harness.BASE, content='"base"'),
            epoch=epoch,
        )

        with_the_entry = _read(served, documents=[_wanted(live)])
        behind_the_entry = _read(served, after_entry_id=2, documents=[_wanted(live)])

    assert (_seqs(with_the_entry.documents[0]), with_the_entry.documents[0].more) == ((None, []), True)
    assert (_seqs(behind_the_entry.documents[0]), behind_the_entry.documents[0].more) == ((1, []), False)


def test_a_reply_stops_short_of_the_child_conversations_that_exceed_its_bound(store: storage.Storage) -> None:
    # Each record is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        harness.acknowledge(served, 'kickoff-1', epoch=epoch)
        harness.commit(
            served,
            *(harness.conversation(child, owner=(1, 20 + child), record=f'"{child}{"x" * 37}"') for child in (2, 3, 4)),
            epoch=epoch,
        )

        first = _read(served)
        second = _read(served, after_child_id=3)

    assert ([child[:2] for child in first.children], first.more_children) == (['"2', '"3'], True)
    assert ([child[:2] for child in second.children], second.more_children) == (['"4'], False)


def test_a_reply_whose_only_part_is_a_document_returns_a_revision_that_exceeds_its_bound(
    store: storage.Storage,
) -> None:
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    live = harness.address('pi.live', conversation_id=1)
    with harness.serving(store, settings) as served:
        epoch = harness.leased(served)
        harness.acknowledge(served, 'kickoff-1', epoch=epoch)
        harness.commit(
            served,
            harness.document(2, live, record='{}'),
            harness.revision(2, 1, harness.BASE, content='"' + 'x' * 200 + '"'),
            epoch=epoch,
        )

        (state,) = _read(served, documents=[_wanted(live)]).documents

    assert (_seqs(state), state.more) == ((1, []), False)


def test_a_reply_says_that_its_bound_left_unread_messages_out(store: storage.Storage) -> None:
    # Each text is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id, harness.steer('x' * 40))

        response = _read(served)

    assert [message.request_id for message in response.unread_inbound] == ['r-1', 'r-2']
    assert response.more_unread_inbound


def test_a_reply_that_holds_every_unread_message_says_that_none_was_left_out(served: harness.Served) -> None:
    harness.append(served, 'r-1')
    harness.append(served, 'r-2')

    response = _read(served)

    assert [message.request_id for message in response.unread_inbound] == ['r-1', 'r-2']
    assert not response.more_unread_inbound


def test_the_unread_messages_and_the_entries_each_have_the_bound_of_a_reply(
    store: storage.Storage,
) -> None:
    # Each entry is 40 bytes, so a reply of 100 holds two, whatever the three texts of 20 bytes add up to.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id, harness.steer('x' * 20))
        epoch = harness.take(served).granted.epoch
        harness.commit(
            served, *(harness.entry(entry_id, record=f'"{entry_id}{"x" * 37}"') for entry_id in (2, 3, 4)), epoch=epoch
        )

        response = _read(served)

    assert [message.request_id for message in response.unread_inbound] == ['r-1', 'r-2', 'r-3']
    assert ([entry.record[:2] for entry in response.entries], response.more_entries) == (['"2', '"3'], True)
