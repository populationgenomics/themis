"""The harness the session store tests share: the service as it is served, over either backend.

A server runs on a thread of its own behind the auth interceptor, and a test drives it with the
synchronous stub. Three session tokens resolve to three Analyses, so a test can tell one session from
another, and a fourth resolves to an Analysis that has no row. The clock stands still until a test
advances it, and the wake-up queue records what it is given and fails when a test says so. Imported by
the test modules as a module.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import uuid
from collections.abc import Iterator, Mapping
from typing import override

import grpc

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store import settings as settings_mod
from themis.services.session_store import storage
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

Metadata = auth_fixture.Metadata

# The shared authorization fixture's token and the Analysis that it resolves to, and two more of each.
TOKEN = 'good'
ANALYSIS_ID = auth_fixture.SESSION.analysis_id
SESSION_ID = 'sesn-ana'
OTHER_TOKEN = 'other'
OTHER_ANALYSIS_ID = 'ana-other'
# A capital letter, which sorts before the others by code point and after `sesn-ana` in a language's collation.
OTHER_SESSION_ID = 'sesn-Other'
THIRD_TOKEN = 'third'
THIRD_ANALYSIS_ID = 'ana-third'
THIRD_SESSION_ID = 'sesn-third'
ANALYSES = {ANALYSIS_ID: SESSION_ID, OTHER_ANALYSIS_ID: OTHER_SESSION_ID, THIRD_ANALYSIS_ID: THIRD_SESSION_ID}
# A token that resolves to an Analysis without a row, as the token of an Analysis that was erased since.
ERASED_TOKEN = 'erased'
ERASED_ANALYSIS_ID = 'ana-erased'

_TOKENS = {
    TOKEN: ANALYSIS_ID,
    OTHER_TOKEN: OTHER_ANALYSIS_ID,
    THIRD_TOKEN: THIRD_ANALYSIS_ID,
    ERASED_TOKEN: ERASED_ANALYSIS_ID,
}

_SELF = sandbox_options_pb2.CALLING_AS_SELF
_WORKER_SESSION = sandbox_options_pb2.CALLING_AS_WORKER_SESSION

# Wide bounds, so that only a test about a bound meets one.
SETTINGS = settings_mod.Settings(
    lease_duration=datetime.timedelta(minutes=2),
    sweep_interval=datetime.timedelta(minutes=5),
    start_allowance=datetime.timedelta(minutes=4),
    start_limit=3,
    timer_wake_up_margin=datetime.timedelta(seconds=5),
    page_rows=1000,
    reply_bytes=1 << 20,
    waiting_sessions_page=100,
    failed_inbound_shown=20,
)

START = datetime.datetime(2026, 12, 11, 14, 0, tzinfo=datetime.UTC)

ASCENDING = session_store_pb2.SCAN_ORDER_ASCENDING
DESCENDING = session_store_pb2.SCAN_ORDER_DESCENDING
NO_TIMER = session_store_pb2.ReleaseLeaseRequest.NoTimer()
# What a transcript read answers for an Analysis without a session row.
EMPTY_SESSION = session_store_pb2.ReadTranscriptResponse(lease_state=session_store_pb2.LEASE_STATE_NOT_GRANTED)
SESSION_SCOPE = session_store_pb2.DocumentScope(session=session_store_pb2.DocumentScope.Session())
BASE = session_store_pb2.DocumentRevision.KIND_BASE
DELTA = session_store_pb2.DocumentRevision.KIND_DELTA


def worker(epoch: int | None = None, *, token: str = TOKEN) -> Metadata:
    """The sandbox worker calling within the session of `token`, stating the lease epoch `epoch` if any."""
    return (*auth_fixture.SANDBOX_JOB, *auth_fixture.claim(_WORKER_SESSION, token, lease_epoch=epoch))


def web(token: str = TOKEN) -> Metadata:
    """The web tier naming the session of `token` in a self claim."""
    return (*auth_fixture.WEB, *auth_fixture.claim(_SELF, token))


def dispatcher(token: str = TOKEN) -> Metadata:
    """The dispatcher naming the session of `token` in a self claim."""
    return (*auth_fixture.DISPATCHER, *auth_fixture.claim(_SELF, token))


# The dispatcher on a sweep: itself, naming no session.
SWEEP: Metadata = auth_fixture.DISPATCHER
AGENT: Metadata = auth_fixture.AGENT


class Clock:
    """The service's clock, which moves only when a test advances it."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime.datetime:
        return self.now

    def advance(self, by: datetime.timedelta) -> None:
        self.now += by


class RecordedWakeUps(storage.WakeUpQueue):
    """A wake-up queue that records what it is given.

    Attributes:
        enqueued: The session id and the delivery time of each wake-up taken, in order.
        failing: While set, the queue takes nothing and raises.
    """

    def __init__(self) -> None:
        self.enqueued: list[tuple[str, datetime.datetime | None]] = []
        self.failing = False

    @override
    async def enqueue(self, session_id: str, *, at: datetime.datetime | None) -> None:
        if self.failing:
            raise storage.WakeUpNotEnqueuedError('the queue of the test takes nothing')
        self.enqueued.append((session_id, at))


@dataclasses.dataclass(frozen=True)
class Served:
    """The running service: a stub to it, and the clock and the queue it was built over."""

    stub: session_store_pb2_grpc.SessionStoreStub
    clock: Clock
    wake_ups: RecordedWakeUps


def _resolving(tokens: Mapping[str, str]) -> session_mod.SessionResolver:
    """A resolver of each session token in `tokens` to the Analysis beside it, which reads `tokens` at each call."""

    async def resolve(session_token: str) -> auth_pb2.SessionContext:
        try:
            analysis_id = tokens[session_token]
        except KeyError:
            raise session_mod.UnresolvedSessionError from None
        return auth_pb2.SessionContext(
            analysis_id=analysis_id,
            project=auth_pb2.ProjectGrant(id='proj'),
            data_scope=auth_pb2.DataScope(),
            clinvar_mask=auth_pb2.ClinVarMask(),
        )

    return resolve


@contextlib.contextmanager
def serving_target(servicer: servicer_mod.Servicer, tokens: Mapping[str, str] = _TOKENS) -> Iterator[str]:
    """Serve `servicer` behind the auth interceptor until the block ends; yield the `host:port` it listens on.

    Args:
        servicer: The service.
        tokens: The Analysis that each session token resolves to. A token added while the server runs resolves
            from then on.
    """
    authorizer = dataclasses.replace(auth_fixture.authorizer(), session_resolver=_resolving(tokens))
    with in_process_grpc.serving_in_thread(
        lambda server: session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server),
        server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
    ) as target:
        yield target


@contextlib.contextmanager
def serving_servicer(servicer: servicer_mod.Servicer) -> Iterator[session_store_pb2_grpc.SessionStoreStub]:
    """Serve `servicer` behind the auth interceptor until the block ends; yield a stub to it."""
    with serving_target(servicer) as target, grpc.insecure_channel(target) as channel:
        yield session_store_pb2_grpc.SessionStoreStub(channel)


@contextlib.contextmanager
def serving(store: storage.Storage, settings: settings_mod.Settings = SETTINGS) -> Iterator[Served]:
    """Serve the session store over `store`, behind the auth interceptor, until the block ends."""
    clock = Clock()
    wake_ups = RecordedWakeUps()
    servicer = servicer_mod.Servicer(store, wake_ups, clock=clock, settings=settings)
    with serving_servicer(servicer) as stub:
        yield Served(stub=stub, clock=clock, wake_ups=wake_ups)


def code_of(call: grpc.RpcError) -> grpc.StatusCode:
    """The status code a failed call ended with."""
    if not isinstance(call, grpc.Call):
        raise TypeError(f'expected a failed call, got {type(call).__name__}')
    return call.code()


def steer(text: str = 'Check the father too.') -> session_store_pb2.InboundMessage:
    return session_store_pb2.InboundMessage(steer=session_store_pb2.InboundMessage.Steer(text=text))


def kickoff(text: str = 'Assess the variant.', model_id: str = 'model-a') -> session_store_pb2.InboundMessage:
    return session_store_pb2.InboundMessage(
        kickoff=session_store_pb2.InboundMessage.Kickoff(text=text, model_id=model_id)
    )


def append(
    served: Served, request_id: str, message: session_store_pb2.InboundMessage | None = None, *, token: str = TOKEN
) -> None:
    """Store an inbound message for the session of `token`, as the web tier does."""
    request = session_store_pb2.AppendInboundRequest(request_id=request_id, message=message or steer())
    served.stub.AppendInbound(request, metadata=web(token))


def take(served: Served, holder: str = 'exec-1', *, storage_format: int = 1) -> session_store_pb2.TakeLeaseResponse:
    """Ask for the lease on the session of the shared token."""
    request = session_store_pb2.TakeLeaseRequest(holder=holder, storage_format=storage_format)
    return served.stub.TakeLease(request, metadata=worker())


def leased(served: Served, holder: str = 'exec-1') -> int:
    """Give the session of the shared token work and a worker; return the epoch of the worker's lease.

    The work is an inbound message with the request id `kickoff-1`, which stays unread.
    """
    append(served, 'kickoff-1', kickoff())
    response = take(served, holder)
    if not response.HasField('granted'):
        raise AssertionError(f'the lease was not granted: {response}')
    return response.granted.epoch


def release(
    served: Served,
    *,
    epoch: int,
    timer_at: datetime.datetime | None = None,
    workspace_not_saved_reason: str | None = None,
) -> session_store_pb2.ReleaseLeaseResponse.Result:
    """Ask to release the lease of `epoch`, reporting the timer `timer_at` or none."""
    request = session_store_pb2.ReleaseLeaseRequest(workspace_not_saved_reason=workspace_not_saved_reason)
    if timer_at is None:
        request.no_timer.SetInParent()
    else:
        request.earliest_timer_at.FromDatetime(timer_at)
    return served.stub.ReleaseLease(request, metadata=worker(epoch)).result


def transcript(served: Served, *, token: str = TOKEN) -> session_store_pb2.ReadTranscriptResponse:
    """The web tier's read of the root conversation and the session's state."""
    return served.stub.ReadTranscript(session_store_pb2.ReadTranscriptRequest(conversation_id=1), metadata=web(token))


def counters(served: Served) -> tuple[int, int]:
    """The session's `next_id` and `next_seq`."""
    response = served.stub.ReadCounters(session_store_pb2.ReadCountersRequest(), metadata=worker())
    return response.next_id, response.next_seq


def entry_records(served: Served, *, token: str = TOKEN) -> list[str]:
    """The JSON text of every entry of the session, oldest first."""
    request = session_store_pb2.ScanEntriesRequest(order=ASCENDING, limit=1000)
    return [found.record for found in served.stub.ScanEntries(request, metadata=worker(token=token)).entries]


def unread(served: Served) -> list[str]:
    """The request ids of the session's unread inbound messages, oldest first."""
    response = served.stub.ReadInbound(session_store_pb2.ReadInboundRequest(), metadata=worker())
    return [message.request_id for message in response.messages]


def decide(served: Served, *, token: str = TOKEN) -> session_store_pb2.DecideWakeResponse.Decision:
    """The wake decision for the session of `token`."""
    return served.stub.DecideWake(session_store_pb2.DecideWakeRequest(), metadata=dispatcher(token)).decision


def acknowledge(served: Served, request_id: str, *, epoch: int) -> None:
    """Acknowledge an inbound message as delivered."""
    request = session_store_pb2.AckInboundRequest(
        request_id=request_id, delivered=session_store_pb2.AckInboundRequest.Delivered()
    )
    served.stub.AckInbound(request, metadata=worker(epoch))


def entry(
    entry_id: int, *, conversation_id: int = 1, commit_seq: int = 1, record: str | None = None, head: int | None = None
) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        insert_entry=session_store_pb2.EntryRow(
            id=entry_id,
            conversation_id=conversation_id,
            commit_seq=commit_seq,
            head=head,
            record=record if record is not None else f'{{"entry":{entry_id}}}',
        )
    )


def conversation(
    conversation_id: int, *, owner: tuple[int, int] | None = None, record: str | None = None
) -> session_store_pb2.RowChange:
    """A conversation, owned by the task `owner[1]` of the conversation `owner[0]` when `owner` is given."""
    row = session_store_pb2.ConversationRow(
        id=conversation_id, record=record if record is not None else f'{{"conversation":{conversation_id}}}'
    )
    if owner is not None:
        row.owner.conversation_id, row.owner.task_id = owner
    return session_store_pb2.RowChange(insert_conversation=row)


def task(
    task_id: int,
    *,
    conversation_id: int = 1,
    kind: str = 'turn',
    status: str = 'running',
    abort_requested: bool = False,
    background: bool = False,
    record: str | None = None,
) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        upsert_task=session_store_pb2.TaskRow(
            id=task_id,
            conversation_id=conversation_id,
            kind=kind,
            status=status,
            abort_requested=abort_requested,
            background=background,
            record=record if record is not None else f'{{"task":{task_id},"status":"{status}"}}',
        )
    )


def submission(
    submission_id: int,
    *,
    conversation_id: int = 1,
    request_id: str | None = None,
    status: str = 'pending',
    record: str | None = None,
) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        upsert_submission=session_store_pb2.SubmissionRow(
            id=submission_id,
            conversation_id=conversation_id,
            request_id=request_id,
            status=status,
            record=record if record is not None else f'{{"submission":{submission_id},"status":"{status}"}}',
        )
    )


def address(
    kind: str = 'pi.live', *, conversation_id: int | None = 1, key: str | None = None
) -> session_store_pb2.DocumentAddress:
    """The address of a document of a conversation, or of the session when `conversation_id` is None."""
    scope = (
        SESSION_SCOPE if conversation_id is None else session_store_pb2.DocumentScope(conversation_id=conversation_id)
    )
    return session_store_pb2.DocumentAddress(kind=kind, scope=scope, key=key)


def document(
    document_id: int,
    at: session_store_pb2.DocumentAddress | None = None,
    *,
    created_seq: int = 1,
    retired_seq: int | None = None,
    record: str | None = None,
) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        insert_document=session_store_pb2.DocumentRow(
            id=document_id,
            address=at if at is not None else address(),
            created_seq=created_seq,
            retired_seq=retired_seq,
            record=record if record is not None else f'{{"document":{document_id}}}',
        )
    )


def retirement(document_id: int, *, retired_seq: int, record: str | None = None) -> session_store_pb2.RowChange:
    return session_store_pb2.RowChange(
        retire_document=session_store_pb2.DocumentRetirement(
            id=document_id,
            retired_seq=retired_seq,
            record=record if record is not None else f'{{"document":{document_id},"retired":{retired_seq}}}',
        )
    )


def revision(
    document_id: int,
    seq: int,
    kind: session_store_pb2.DocumentRevision.Kind = DELTA,
    *,
    version: int = 1,
    content: str | None = None,
) -> session_store_pb2.RowChange:
    stored = session_store_pb2.DocumentRevision(
        seq=seq, kind=kind, version=version, content=content if content is not None else f'{{"seq":{seq}}}'
    )
    return session_store_pb2.RowChange(
        insert_document_revision=session_store_pb2.DocumentRevisionRow(document_id=document_id, revision=stored)
    )


def commit(
    served: Served,
    *changes: session_store_pb2.RowChange,
    epoch: int,
    expected_next_seq: int = 1,
    next_seq: int | None = None,
    next_id: int = 2,
    commit_token: str | None = None,
) -> None:
    """Store `changes` as one commit, which takes one sequence number unless `next_seq` says otherwise.

    Each call is a commit of its own, with a token that no other call has, unless `commit_token` gives
    the token: a test of a retry gives the same one to both calls.
    """
    request = session_store_pb2.CommitRequest(
        expected_next_seq=expected_next_seq,
        next_seq=expected_next_seq + 1 if next_seq is None else next_seq,
        next_id=next_id,
        changes=changes,
        commit_token=uuid.uuid4().hex if commit_token is None else commit_token,
    )
    served.stub.Commit(request, metadata=worker(epoch))
