"""The rules on the session store's request messages, as protovalidate reads them in Python.

The service fails a request that breaks a rule with INVALID_ARGUMENT. The shapes rule out most invalid
requests already: a row change is one of a ``oneof``, an inbound message is a kickoff, a steer or an
interrupt. These tests cover what the shapes leave to a rule.
"""

from __future__ import annotations

import protovalidate
import pytest
from google.protobuf import descriptor, timestamp_pb2
from google.protobuf import message as message_mod

from themis.rpc import session_store_pb2

_ASCENDING = session_store_pb2.SCAN_ORDER_ASCENDING
_SESSION_SCOPE = session_store_pb2.DocumentScope(session=session_store_pb2.DocumentScope.Session())
_SESSION_STORE = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore']
# The largest integer a JavaScript number holds exactly, and the bound of every id and sequence number.
_MAX_ID = 2**53 - 1
# The largest value of a Postgres `integer` column.
_MAX_INTEGER = 2**31 - 1


def _entry_change(*, entry_id: int = 101, commit_seq: int = 412) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        insert_entry=session_store_pb2.EntryRow(
            id=entry_id, conversation_id=1, commit_seq=commit_seq, record='{"id":101}'
        )
    )


def _revision_change(*, version: int) -> session_store_pb2.RowChange:
    revision = session_store_pb2.DocumentRevision(
        seq=412, kind=session_store_pb2.DocumentRevision.KIND_BASE, version=version, content='{}'
    )
    return session_store_pb2.RowChange(
        insert_document_revision=session_store_pb2.DocumentRevisionRow(document_id=55, revision=revision)
    )


_ENTRY_CHANGE = _entry_change()


def _violated_rules(message: message_mod.Message) -> list[str]:
    return [violation.proto.rule_id for violation in protovalidate.collect_violations(message)]


def _commit(
    *,
    expected_next_seq: int = 412,
    next_seq: int = 413,
    next_id: int = 102,
    changes: tuple[session_store_pb2.RowChange, ...] = (_ENTRY_CHANGE,),
    commit_token: str = 'commit-412',  # noqa: S107 — names a commit, and is no credential
) -> session_store_pb2.CommitRequest:
    return session_store_pb2.CommitRequest(
        expected_next_seq=expected_next_seq,
        next_seq=next_seq,
        next_id=next_id,
        changes=changes,
        commit_token=commit_token,
    )


@pytest.mark.parametrize('method', list(_SESSION_STORE.methods), ids=[method.name for method in _SESSION_STORE.methods])
def test_no_request_has_a_field_for_the_lease_epoch(method: descriptor.MethodDescriptor) -> None:
    # The epoch travels in the worker's claim. A request field for it would be one that the harness fills.
    assert [name for name in method.input_type.fields_by_name if 'epoch' in name] == []


def test_a_commit_of_one_change_that_advances_the_sequence_breaks_no_rule() -> None:
    assert _violated_rules(_commit(expected_next_seq=412, next_seq=413)) == []


@pytest.mark.parametrize('next_seq', [412, 411])
def test_a_commit_that_does_not_advance_the_sequence_is_rejected(next_seq: int) -> None:
    assert _violated_rules(_commit(expected_next_seq=412, next_seq=next_seq)) == ['commit.next_seq_after_expected']


def test_a_commit_without_a_change_is_rejected() -> None:
    assert _violated_rules(_commit(changes=())) == ['repeated.min_items']


def test_a_commit_without_a_token_is_rejected() -> None:
    assert _violated_rules(_commit(commit_token='')) == ['string.min_len']


def test_a_commit_token_of_64_bytes_breaks_no_rule() -> None:
    assert _violated_rules(_commit(commit_token='t' * 64)) == []


def _document_change(*, created_seq: int, retired_seq: int | None) -> session_store_pb2.RowChange:
    address = session_store_pb2.DocumentAddress(kind='pi.live', scope=_SESSION_SCOPE)
    return session_store_pb2.RowChange(
        insert_document=session_store_pb2.DocumentRow(
            id=55, address=address, created_seq=created_seq, retired_seq=retired_seq, record='{"id":55}'
        )
    )


@pytest.mark.parametrize('retired_seq', [None, 412])
def test_a_document_that_is_not_retired_or_retired_by_the_commit_that_creates_it_breaks_no_rule(
    retired_seq: int | None,
) -> None:
    assert _violated_rules(_commit(changes=(_document_change(created_seq=412, retired_seq=retired_seq),))) == []


@pytest.mark.parametrize('retired_seq', [411, 413])
def test_a_new_document_that_is_retired_at_another_sequence_number_than_its_creation_is_rejected(
    retired_seq: int,
) -> None:
    change = _document_change(created_seq=412, retired_seq=retired_seq)
    assert _violated_rules(_commit(next_seq=414, changes=(change,))) == ['document_row.retired_in_creating_commit']


@pytest.mark.parametrize('commit_token', ['t' * 65, 'é' * 33], ids=['65-bytes', '66-bytes-in-33-characters'])
def test_a_commit_token_longer_than_its_bound_is_rejected(commit_token: str) -> None:
    assert _violated_rules(_commit(commit_token=commit_token)) == ['string.max_bytes']


def test_a_change_that_states_no_row_is_rejected() -> None:
    assert _violated_rules(_commit(changes=(session_store_pb2.RowChange(),))) == ['required']


def test_an_entry_with_the_largest_id_and_the_counter_one_above_it_break_no_rule() -> None:
    commit = _commit(next_id=_MAX_ID + 1, changes=(_entry_change(entry_id=_MAX_ID),))
    assert _violated_rules(commit) == []


def test_an_id_above_the_largest_exact_integer_is_rejected() -> None:
    assert _violated_rules(_commit(changes=(_entry_change(entry_id=_MAX_ID + 1),))) == ['uint64.lte']


def test_an_id_counter_more_than_one_above_the_largest_id_is_rejected() -> None:
    assert _violated_rules(_commit(next_id=_MAX_ID + 2)) == ['uint64.lte']


@pytest.mark.parametrize('commit_seq', [0, _MAX_ID + 1])
def test_a_sequence_number_outside_its_bounds_is_rejected(commit_seq: int) -> None:
    assert _violated_rules(_commit(changes=(_entry_change(commit_seq=commit_seq),))) == ['uint64.gte_lte']


def test_an_id_to_read_above_the_largest_exact_integer_is_rejected() -> None:
    request = session_store_pb2.ReadRecordRequest(kind=session_store_pb2.RECORD_KIND_TASK, id=_MAX_ID + 1)
    assert _violated_rules(request) == ['uint64.lte']


def test_an_id_to_check_above_the_largest_exact_integer_is_rejected() -> None:
    assert _violated_rules(session_store_pb2.ReadCommitStateRequest(ids=[7, _MAX_ID + 1])) == ['uint64.lte']


def test_a_document_version_that_fits_an_integer_column_breaks_no_rule() -> None:
    assert _violated_rules(_commit(changes=(_revision_change(version=_MAX_INTEGER),))) == []


def test_a_document_version_above_an_integer_column_is_rejected() -> None:
    assert _violated_rules(_commit(changes=(_revision_change(version=_MAX_INTEGER + 1),))) == ['uint32.lte']


@pytest.mark.parametrize(
    'kind',
    [
        session_store_pb2.RECORD_KIND_CONVERSATION,
        session_store_pb2.RECORD_KIND_TASK,
        session_store_pb2.RECORD_KIND_SUBMISSION,
    ],
)
def test_a_conversation_a_task_or_a_submission_is_read_by_id(kind: session_store_pb2.RecordKind) -> None:
    assert _violated_rules(session_store_pb2.ReadRecordRequest(kind=kind, id=7)) == []


@pytest.mark.parametrize(
    'kind',
    [
        session_store_pb2.RECORD_KIND_UNSPECIFIED,
        session_store_pb2.RECORD_KIND_ENTRY,
        session_store_pb2.RECORD_KIND_DOCUMENT,
    ],
)
def test_a_record_read_of_a_kind_with_a_read_of_its_own_is_rejected(kind: session_store_pb2.RecordKind) -> None:
    assert _violated_rules(session_store_pb2.ReadRecordRequest(kind=kind, id=7)) == ['enum.in']


@pytest.mark.parametrize('limit', [1, 1000])
def test_a_scan_limit_within_its_bounds_breaks_no_rule(limit: int) -> None:
    assert _violated_rules(session_store_pb2.ScanTasksRequest(order=_ASCENDING, limit=limit)) == []


@pytest.mark.parametrize('limit', [0, 1001])
def test_a_scan_limit_outside_its_bounds_is_rejected(limit: int) -> None:
    assert _violated_rules(session_store_pb2.ScanTasksRequest(order=_ASCENDING, limit=limit)) == ['uint32.gte_lte']


def test_a_scan_without_an_order_is_rejected() -> None:
    request = session_store_pb2.ScanTasksRequest(order=session_store_pb2.SCAN_ORDER_UNSPECIFIED, limit=256)
    assert _violated_rules(request) == ['enum.not_in']


@pytest.mark.parametrize(
    'scope',
    [
        _SESSION_SCOPE,
        session_store_pb2.DocumentScope(conversation_id=1),
        session_store_pb2.DocumentScope(task_id=44),
    ],
    ids=['the-session', 'a-conversation', 'a-task'],
)
def test_a_document_address_in_one_of_the_three_scopes_breaks_no_rule(scope: session_store_pb2.DocumentScope) -> None:
    address = session_store_pb2.DocumentAddress(kind='pi.live', scope=scope)
    assert _violated_rules(session_store_pb2.FindDocumentRequest(address=address)) == []


@pytest.mark.parametrize('scope', [None, session_store_pb2.DocumentScope()], ids=['no-scope', 'an-empty-scope'])
def test_a_document_address_without_a_scope_is_rejected(scope: session_store_pb2.DocumentScope | None) -> None:
    address = session_store_pb2.DocumentAddress(kind='pi.live', scope=scope)
    assert _violated_rules(session_store_pb2.FindDocumentRequest(address=address)) == ['required']


def test_a_lease_request_without_a_holder_is_rejected() -> None:
    assert _violated_rules(session_store_pb2.TakeLeaseRequest(holder='', storage_format=3)) == ['string.min_len']


@pytest.mark.parametrize('storage_format', [0, _MAX_INTEGER + 1])
def test_a_lease_request_with_a_storage_format_outside_its_bounds_is_rejected(storage_format: int) -> None:
    request = session_store_pb2.TakeLeaseRequest(holder='exec-7', storage_format=storage_format)
    assert _violated_rules(request) == ['uint32.gte_lte']


@pytest.mark.parametrize(
    ('address', 'rule'),
    [
        (session_store_pb2.DocumentAddress(kind='k' * 256, scope=_SESSION_SCOPE, key='é' * 512), None),
        (session_store_pb2.DocumentAddress(kind='k' * 257, scope=_SESSION_SCOPE), 'string.max_bytes'),
        (session_store_pb2.DocumentAddress(kind='app.notes', scope=_SESSION_SCOPE, key='é' * 513), 'string.max_bytes'),
    ],
    ids=['a-kind-and-a-key-at-their-bounds', 'a-kind-of-257-bytes', 'a-key-of-1026-bytes-in-513-characters'],
)
def test_a_document_address_is_bounded_in_bytes(address: session_store_pb2.DocumentAddress, rule: str | None) -> None:
    violated = _violated_rules(session_store_pb2.FindDocumentRequest(address=address))
    assert violated == ([] if rule is None else [rule])


def test_a_task_status_longer_than_its_bound_is_rejected() -> None:
    request = session_store_pb2.ScanTasksRequest(order=_ASCENDING, limit=256, status='s' * 65)
    assert _violated_rules(request) == ['string.max_bytes']


def test_a_request_id_longer_than_its_bound_is_rejected() -> None:
    message = session_store_pb2.InboundMessage(interrupt=session_store_pb2.InboundMessage.Interrupt())
    request = session_store_pb2.AppendInboundRequest(request_id='r' * 513, message=message)
    assert _violated_rules(request) == ['string.max_bytes']


def test_a_start_failure_without_a_reason_is_rejected() -> None:
    request = session_store_pb2.RecordStartFailureRequest(holder='exec-7', reason='')
    assert _violated_rules(request) == ['string.min_len']


_NO_TIMER = session_store_pb2.ReleaseLeaseRequest.NoTimer()


@pytest.mark.parametrize(
    'request_',
    [
        session_store_pb2.ReleaseLeaseRequest(no_timer=_NO_TIMER),
        session_store_pb2.ReleaseLeaseRequest(earliest_timer_at=timestamp_pb2.Timestamp(seconds=1_800_000_000)),
    ],
    ids=['no-timer', 'the-earliest-timer'],
)
def test_a_release_that_says_whether_a_task_sleeps_breaks_no_rule(
    request_: session_store_pb2.ReleaseLeaseRequest,
) -> None:
    assert _violated_rules(request_) == []


def test_a_release_that_does_not_say_whether_a_task_sleeps_is_rejected() -> None:
    assert _violated_rules(session_store_pb2.ReleaseLeaseRequest()) == ['required']


def test_a_release_that_gives_an_empty_reason_for_an_unsaved_workspace_is_rejected() -> None:
    request = session_store_pb2.ReleaseLeaseRequest(no_timer=_NO_TIMER, workspace_not_saved_reason='')
    assert _violated_rules(request) == ['string.min_len']


@pytest.mark.parametrize(
    'message',
    [
        session_store_pb2.InboundMessage(
            kickoff=session_store_pb2.InboundMessage.Kickoff(text='Assess the variant.', model_id='model-a')
        ),
        session_store_pb2.InboundMessage(steer=session_store_pb2.InboundMessage.Steer(text='Check the father too.')),
        session_store_pb2.InboundMessage(interrupt=session_store_pb2.InboundMessage.Interrupt()),
    ],
    ids=['a-kickoff', 'a-steer', 'an-interrupt'],
)
def test_each_kind_of_inbound_message_breaks_no_rule(message: session_store_pb2.InboundMessage) -> None:
    assert _violated_rules(session_store_pb2.AppendInboundRequest(request_id='r-19', message=message)) == []


@pytest.mark.parametrize(
    ('message', 'rule'),
    [
        (None, 'required'),
        (session_store_pb2.InboundMessage(), 'required'),
        (
            session_store_pb2.InboundMessage(kickoff=session_store_pb2.InboundMessage.Kickoff(text='Assess it.')),
            'string.min_len',
        ),
        (session_store_pb2.InboundMessage(steer=session_store_pb2.InboundMessage.Steer(text='')), 'string.min_len'),
    ],
    ids=['no-message', 'a-message-of-no-kind', 'a-kickoff-without-a-model', 'a-steer-without-text'],
)
def test_an_incomplete_inbound_message_is_rejected(message: session_store_pb2.InboundMessage | None, rule: str) -> None:
    assert _violated_rules(session_store_pb2.AppendInboundRequest(request_id='r-19', message=message)) == [rule]


def test_an_acknowledgement_without_a_result_is_rejected() -> None:
    assert _violated_rules(session_store_pb2.AckInboundRequest(request_id='r-19')) == ['required']


def test_a_failed_acknowledgement_without_a_reason_is_rejected() -> None:
    request = session_store_pb2.AckInboundRequest(
        request_id='r-19', failed=session_store_pb2.AckInboundRequest.Failed(reason='')
    )
    assert _violated_rules(request) == ['string.min_len']


def _document_read(
    *, kind: str = 'pi.live', held_seq: int | None = None
) -> session_store_pb2.ReadTranscriptRequest.DocumentRead:
    held = None
    if held_seq is not None:
        held = session_store_pb2.ReadTranscriptRequest.DocumentRead.Held(document_id=55, seq=held_seq)
    address = session_store_pb2.DocumentAddress(kind=kind, scope=session_store_pb2.DocumentScope(conversation_id=1))
    return session_store_pb2.ReadTranscriptRequest.DocumentRead(address=address, held=held)


@pytest.mark.parametrize('held_seq', [None, 412], ids=['holding-nothing', 'holding-up-to-a-commit'])
def test_a_transcript_read_of_a_document_breaks_no_rule(held_seq: int | None) -> None:
    request = session_store_pb2.ReadTranscriptRequest(conversation_id=1, documents=[_document_read(held_seq=held_seq)])
    assert _violated_rules(request) == []


def test_a_transcript_read_that_holds_a_document_up_to_no_commit_is_rejected() -> None:
    request = session_store_pb2.ReadTranscriptRequest(conversation_id=1, documents=[_document_read(held_seq=0)])
    assert _violated_rules(request) == ['uint64.gte_lte']


def test_a_transcript_read_of_a_document_without_an_address_is_rejected() -> None:
    documents = [session_store_pb2.ReadTranscriptRequest.DocumentRead()]
    request = session_store_pb2.ReadTranscriptRequest(conversation_id=1, documents=documents)
    assert _violated_rules(request) == ['required']


def test_a_transcript_read_that_asks_for_too_many_documents_is_rejected() -> None:
    documents = [_document_read(kind=f'kind-{n}') for n in range(129)]
    request = session_store_pb2.ReadTranscriptRequest(conversation_id=1, documents=documents)
    assert _violated_rules(request) == ['repeated.max_items']
