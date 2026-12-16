"""The transcript read of the web tier: what is new in one conversation, and the state of its session.

`read` runs inside one read of the session's storage, so every part of the reply shows the same state.
The parts that are paged share one bound on the reply's size, and the session's inbound messages have
a bound of their own. The tasks that a request asks for are returned whole. Design:
docs/design/session-store.md, "What the web tier reads".
"""

from __future__ import annotations

import datetime

from themis.rpc import session_store_pb2
from themis.services.session_store import inbound, lease, records, storage, wake
from themis.services.session_store import settings as settings_mod

_ASCENDING = session_store_pb2.SCAN_ORDER_ASCENDING
_START_LIMIT_REACHED = session_store_pb2.DecideWakeResponse.DECISION_START_LIMIT_REACHED


def read(
    tx: storage.Snapshot,
    request: session_store_pb2.ReadTranscriptRequest,
    *,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> session_store_pb2.ReadTranscriptResponse:
    """One poll of the workbench."""
    budget = records.Budget(settings.reply_bytes)
    response = session_store_pb2.ReadTranscriptResponse()
    _read_session(tx, response, now=now, settings=settings)
    _read_inbound(tx, response, settings)

    entries = budget.spend(
        tx.scan_entries(
            session_store_pb2.ScanEntriesRequest(
                conversation_id=request.conversation_id,
                min_id=request.after_entry_id + 1 if request.HasField('after_entry_id') else None,
                order=_ASCENDING,
            ),
            budget.room(settings.page_rows),
        )
    )
    response.entries.extend(entries.rows)
    response.more_entries = entries.more

    conversation = tx.record(session_store_pb2.RECORD_KIND_CONVERSATION, request.conversation_id)
    if conversation is not None:
        response.conversation = conversation
        budget.spend_bytes(len(conversation.encode()))

    children = budget.spend(
        tx.scan_conversations(
            session_store_pb2.ScanConversationsRequest(
                owner_conversation_id=request.conversation_id,
                after_id=request.after_child_id if request.HasField('after_child_id') else None,
                order=_ASCENDING,
            ),
            budget.room(settings.page_rows),
        )
    )
    response.children.extend(children.rows)
    response.more_children = children.more

    if request.HasField('submissions'):
        submissions = budget.spend(
            tx.scan_submissions(
                session_store_pb2.ScanSubmissionsRequest(
                    conversation_id=request.conversation_id,
                    after_id=request.submissions.after_id if request.submissions.HasField('after_id') else None,
                    order=_ASCENDING,
                ),
                budget.room(settings.page_rows),
            )
        )
        response.submissions.extend(submissions.rows)
        response.more_submissions = submissions.more

    if request.HasField('tasks'):
        response.tasks.extend(tx.tasks_of_kind(request.tasks.kind, request.tasks.statuses))

    documents = tx.current_documents([wanted.address for wanted in request.documents])
    newest = tx.newest_revisions([document.id for document in documents if document is not None], None)
    for wanted, document in zip(request.documents, documents, strict=True):
        if document is None:
            continue
        holds_it = wanted.HasField('held') and wanted.held.document_id == document.id
        response.documents.append(
            records.document_state(
                tx,
                document,
                newest[document.id],
                at_seq=None,
                held_seq=wanted.held.seq if holds_it else None,
                budget=budget,
                settings=settings,
            )
        )
    return response


def _read_session(
    tx: storage.Snapshot,
    response: session_store_pb2.ReadTranscriptResponse,
    *,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> None:
    session = tx.session()
    response.lease_state = lease.state(session, now)
    if session is None:
        return
    response.storage_format = session.storage_format
    if session.outcome is not None:
        response.last_outcome.kind = session.outcome.kind
        response.last_outcome.detail = session.outcome.detail
    decided = wake.decision(session, unread_inbound=tx.has_unread_inbound(), now=now, settings=settings)
    response.start_limit_reached = decided == _START_LIMIT_REACHED


def _read_inbound(
    tx: storage.Snapshot, response: session_store_pb2.ReadTranscriptResponse, settings: settings_mod.Settings
) -> None:
    """Add the unread messages that no submission has taken, and the newest failed ones with a failed kickoff.

    The inbound messages have no cursor, so the two do not draw on the bound of the paged parts, which a
    long conversation uses up. They have one bound of the same size between them. Unread messages beyond
    it are left out, oldest kept, as `ReadInbound` leaves them out, and the reply says so.

    A failed kickoff is returned whatever the bounds leave of the failed messages. After a failed kickoff
    every later steer fails as well, so the newest failed messages alone would stop holding the kickoff. The
    web tier stores a kickoff again that it finds neither stored nor failed.
    """
    bound = records.Budget(settings.reply_bytes)
    unread = tx.unread_inbound(
        storage.Room(rows=settings.page_rows, bytes=bound.left, whole_first=True), without_submitted=True
    )
    bound.spend_bytes(unread.bytes)
    response.unread_inbound.extend(inbound.stored(row) for row in unread.rows)
    response.more_unread_inbound = unread.more
    failed = tx.failed_inbound(storage.Room(rows=settings.failed_inbound_shown, bytes=bound.left, whole_first=True))
    rows = failed.rows
    kickoff = tx.failed_kickoff()
    if kickoff is not None and all(row.request_id != kickoff.request_id for row in rows):
        # Older than every message of the page, which holds the newest.
        rows = [kickoff, *rows]
    for row in rows:
        if row.failure is None:
            raise AssertionError('a failed inbound message has a reason')
        response.failed_inbound.add(inbound=inbound.stored(row), reason=row.failure)
