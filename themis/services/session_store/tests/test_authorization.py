"""Who reaches each rpc of the served session store, and that a call reaches the session of its own token only."""

from __future__ import annotations

from collections.abc import Iterator

import grpc
import pytest
from google.protobuf import message_factory

from themis.common import authored_status
from themis.rpc import session_store_pb2
from themis.services.session_store import fixture
from themis.services.session_store.tests import harness

_SERVICE = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore']

# The one caller each rpc admits, beside the operator account that every rpc admits.
_ADMITTED = {
    'TakeLease': 'worker',
    'RenewLease': 'worker',
    'ReleaseLease': 'worker',
    'RecordStartFailure': 'worker',
    'ReadCounters': 'worker',
    'ReadRecord': 'worker',
    'ScanConversations': 'worker',
    'ScanEntries': 'worker',
    'ScanTasks': 'worker',
    'ScanSubmissions': 'worker',
    'FindDocument': 'worker',
    'ReadDocument': 'worker',
    'ScanDocuments': 'worker',
    'ReadCommitState': 'worker',
    'Commit': 'worker',
    'ReadInbound': 'worker',
    'AckInbound': 'worker',
    'AppendInbound': 'web',
    'FindInbound': 'web',
    'ReadTranscript': 'web',
    'DecideWake': 'dispatcher',
    'ListWaitingSessions': 'dispatcher',
}
_CALLERS = {
    'worker': harness.worker(epoch=1),
    'web': harness.web(),
    'dispatcher': harness.dispatcher(),
    'agent': harness.AGENT,
}


@pytest.fixture
def served_on_fixture() -> Iterator[harness.Served]:
    """The service over the fixture backend: admission is decided before a backend is reached."""
    with harness.serving(fixture.FixtureStorage(harness.ANALYSES)) as running:
        yield running


def _code(served: harness.Served, method: str, metadata: harness.Metadata) -> grpc.StatusCode:
    """The status of a call of `method` with an empty request."""
    request = message_factory.GetMessageClass(_SERVICE.methods_by_name[method].input_type)()
    try:
        getattr(served.stub, method)(request, metadata=metadata)
    except grpc.RpcError as e:
        return harness.code_of(e)
    return grpc.StatusCode.OK


def test_the_admission_of_every_rpc_is_stated() -> None:
    assert set(_ADMITTED) == {method.name for method in _SERVICE.methods}


@pytest.mark.parametrize('caller', list(_CALLERS))
@pytest.mark.parametrize('method', list(_ADMITTED))
def test_an_rpc_is_denied_to_every_caller_but_the_one_it_admits(
    served_on_fixture: harness.Served, method: str, caller: str
) -> None:
    denied = _code(served_on_fixture, method, _CALLERS[caller]) is grpc.StatusCode.PERMISSION_DENIED

    assert denied == (_ADMITTED[method] != caller)


@pytest.mark.parametrize('method', list(_ADMITTED))
def test_an_rpc_is_denied_to_a_caller_whose_session_token_does_not_resolve(
    served_on_fixture: harness.Served, method: str
) -> None:
    callers = {
        'worker': harness.worker(epoch=1, token='unknown'),
        'web': harness.web('unknown'),
        'dispatcher': harness.dispatcher('unknown'),
    }

    assert _code(served_on_fixture, method, callers[_ADMITTED[method]]) is grpc.StatusCode.PERMISSION_DENIED


@pytest.mark.parametrize(
    ('method', 'request_', 'metadata'),
    [
        (
            'AppendInbound',
            session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer()),
            harness.auth_fixture.WEB,
        ),
        ('FindInbound', session_store_pb2.FindInboundRequest(request_id='r-1'), harness.auth_fixture.WEB),
        ('ReadTranscript', session_store_pb2.ReadTranscriptRequest(conversation_id=1), harness.auth_fixture.WEB),
        ('DecideWake', session_store_pb2.DecideWakeRequest(), harness.auth_fixture.DISPATCHER),
        ('ReadCounters', session_store_pb2.ReadCountersRequest(), harness.auth_fixture.CLU),
        ('RenewLease', session_store_pb2.RenewLeaseRequest(), harness.auth_fixture.CLU),
        (
            'ReleaseLease',
            session_store_pb2.ReleaseLeaseRequest(no_timer=harness.NO_TIMER),
            harness.auth_fixture.CLU,
        ),
        (
            'Commit',
            session_store_pb2.CommitRequest(
                expected_next_seq=1, next_seq=2, next_id=3, changes=[harness.entry(2)], commit_token='commit-a'
            ),
            harness.auth_fixture.CLU,
        ),
        (
            'AckInbound',
            session_store_pb2.AckInboundRequest(
                request_id='r-1', delivered=session_store_pb2.AckInboundRequest.Delivered()
            ),
            harness.auth_fixture.CLU,
        ),
    ],
    ids=[
        'the-web-tier-appending',
        'the-web-tier-finding',
        'the-web-tier-reading',
        'the-dispatcher-deciding',
        'the-operator-reading',
        'the-operator-renewing-without-an-epoch-either',
        'the-operator-releasing-without-an-epoch-either',
        'the-operator-committing-without-an-epoch-either',
        'the-operator-acknowledging-without-an-epoch-either',
    ],
)
def test_a_valid_request_that_is_admitted_and_carries_no_session_is_invalid(
    served_on_fixture: harness.Served, method: str, request_: object, metadata: harness.Metadata
) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        getattr(served_on_fixture.stub, method)(request_, metadata=metadata)

    assert harness.code_of(refused.value) is grpc.StatusCode.INVALID_ARGUMENT


def test_the_list_of_waiting_sessions_is_read_without_a_session(served_on_fixture: harness.Served) -> None:
    assert _code(served_on_fixture, 'ListWaitingSessions', harness.SWEEP) is grpc.StatusCode.OK


def test_a_session_in_the_claim_changes_nothing_about_the_list_of_waiting_sessions(
    served_on_fixture: harness.Served,
) -> None:
    request = session_store_pb2.AppendInboundRequest(request_id='r-1', message=harness.steer())
    served_on_fixture.stub.AppendInbound(request, metadata=harness.web(harness.OTHER_TOKEN))

    listed = served_on_fixture.stub.ListWaitingSessions(
        session_store_pb2.ListWaitingSessionsRequest(), metadata=harness.dispatcher(harness.TOKEN)
    )

    assert [session.session_id for session in listed.sessions] == [harness.OTHER_SESSION_ID]


@pytest.mark.parametrize(
    ('method', 'request_'),
    [
        ('RenewLease', session_store_pb2.RenewLeaseRequest()),
        ('ReleaseLease', session_store_pb2.ReleaseLeaseRequest(no_timer=harness.NO_TIMER)),
        (
            'Commit',
            session_store_pb2.CommitRequest(
                expected_next_seq=1, next_seq=2, next_id=3, changes=[harness.entry(2)], commit_token='commit-a'
            ),
        ),
        (
            'AckInbound',
            session_store_pb2.AckInboundRequest(
                request_id='kickoff-1', delivered=session_store_pb2.AckInboundRequest.Delivered()
            ),
        ),
    ],
    ids=['a-renewal', 'a-release', 'a-commit', 'an-acknowledgement'],
)
def test_a_writer_side_call_without_an_epoch_in_its_claim_is_a_fault_of_the_caller(
    served: harness.Served, method: str, request_: object
) -> None:
    harness.leased(served)

    with pytest.raises(grpc.RpcError) as failed:
        getattr(served.stub, method)(request_, metadata=harness.worker(epoch=None))

    assert harness.code_of(failed.value) is grpc.StatusCode.INTERNAL
    assert isinstance(failed.value, grpc.Call)
    assert authored_status.authored(failed.value)
    assert harness.unread(served) == ['kickoff-1']
    assert harness.entry_records(served) == []


def test_a_status_that_the_contract_lists_carries_the_services_mark(served: harness.Served) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        harness.counters(served)

    assert isinstance(refused.value, grpc.Call)
    assert authored_status.authored(refused.value)


def test_a_worker_reads_none_of_another_sessions_records(served: harness.Served) -> None:
    harness.commit(served, harness.entry(2), harness.task(3), harness.document(4), epoch=harness.leased(served))
    other = harness.worker(token=harness.OTHER_TOKEN)

    entries = served.stub.ScanEntries(
        session_store_pb2.ScanEntriesRequest(order=harness.ASCENDING, limit=10), metadata=other
    )
    task = served.stub.ReadRecord(
        session_store_pb2.ReadRecordRequest(kind=session_store_pb2.RECORD_KIND_TASK, id=3), metadata=other
    )
    document = served.stub.ReadDocument(session_store_pb2.ReadDocumentRequest(id=4), metadata=other)
    state = served.stub.ReadCommitState(session_store_pb2.ReadCommitStateRequest(ids=[2, 3, 4]), metadata=other)

    assert list(entries.entries) == []
    assert not task.HasField('record')
    assert not document.HasField('document')
    assert list(state.taken_ids) == []


def test_a_worker_reads_none_of_another_sessions_inbound_messages(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    response = served.stub.ReadInbound(
        session_store_pb2.ReadInboundRequest(), metadata=harness.worker(token=harness.OTHER_TOKEN)
    )

    assert list(response.messages) == []


def test_the_web_tier_reads_none_of_another_sessions_transcript(served: harness.Served) -> None:
    harness.commit(served, harness.conversation(1), harness.entry(2), epoch=harness.leased(served))

    assert harness.transcript(served, token=harness.OTHER_TOKEN) == harness.EMPTY_SESSION


def test_two_sessions_each_store_a_record_under_the_same_id(served: harness.Served) -> None:
    other_web, other_worker = harness.web(harness.OTHER_TOKEN), harness.worker(1, token=harness.OTHER_TOKEN)
    harness.commit(served, harness.entry(2, record='"ours"'), epoch=harness.leased(served))
    served.stub.AppendInbound(
        session_store_pb2.AppendInboundRequest(request_id='kickoff-1', message=harness.kickoff()), metadata=other_web
    )
    served.stub.TakeLease(
        session_store_pb2.TakeLeaseRequest(holder='exec-9', storage_format=1),
        metadata=harness.worker(token=harness.OTHER_TOKEN),
    )

    served.stub.Commit(
        session_store_pb2.CommitRequest(
            expected_next_seq=1,
            next_seq=2,
            next_id=3,
            changes=[harness.entry(2, record='"theirs"')],
            commit_token='commit-of-theirs',
        ),
        metadata=other_worker,
    )

    assert harness.entry_records(served) == ['"ours"']
    assert harness.entry_records(served, token=harness.OTHER_TOKEN) == ['"theirs"']


def test_the_epoch_of_one_sessions_lease_admits_no_write_to_another_session(served: harness.Served) -> None:
    # Our session is at epoch 2 and the other one at epoch 1.
    harness.leased(served, 'exec-1')
    served.clock.advance(harness.SETTINGS.lease_duration)
    assert harness.take(served, 'exec-2').granted.epoch == 2
    served.stub.AppendInbound(
        session_store_pb2.AppendInboundRequest(request_id='kickoff-1', message=harness.kickoff()),
        metadata=harness.web(harness.OTHER_TOKEN),
    )
    theirs = served.stub.TakeLease(
        session_store_pb2.TakeLeaseRequest(holder='exec-9', storage_format=1),
        metadata=harness.worker(token=harness.OTHER_TOKEN),
    )
    assert theirs.granted.epoch == 1

    with pytest.raises(grpc.RpcError) as refused:
        served.stub.Commit(
            session_store_pb2.CommitRequest(
                expected_next_seq=1, next_seq=2, next_id=3, changes=[harness.entry(2)], commit_token='commit-a'
            ),
            metadata=harness.worker(2, token=harness.OTHER_TOKEN),
        )

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.entry_records(served, token=harness.OTHER_TOKEN) == []


def test_a_lease_on_one_session_leaves_another_session_without_one(served: harness.Served) -> None:
    harness.leased(served)

    assert harness.decide(served, token=harness.OTHER_TOKEN) == session_store_pb2.DecideWakeResponse.DECISION_NO_WORK
    assert (
        harness.transcript(served, token=harness.OTHER_TOKEN).lease_state == session_store_pb2.LEASE_STATE_NOT_GRANTED
    )
