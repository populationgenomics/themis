"""The typed reads of a session's records, each bounded in the size of its reply.

Every function runs inside one read of the session's storage, so what it returns comes from one state of
the session. A page holds the records that fit the reply's bound, and at least one when any matches. A
document is read as the revisions that its reader lacks.
"""

from __future__ import annotations

import grpc

from themis.rpc import session_store_pb2
from themis.services.session_store import errors, storage
from themis.services.session_store import settings as settings_mod


class Budget:
    """What is left of one reply's bound, shared by the parts of the reply.

    The first paged item of a reply is returned whatever its size, so that a reader always advances.
    """

    def __init__(self, reply_bytes: int) -> None:
        self._left = reply_bytes
        self._nothing_paged = True

    @property
    def left(self) -> int:
        """The bytes the reply may still take."""
        return self._left

    def room(self, rows: int) -> storage.Room:
        """The room for the next page of the reply."""
        return storage.Room(rows=rows, bytes=self._left, whole_first=self._nothing_paged)

    def spend[Row](self, page: storage.Page[Row]) -> storage.Page[Row]:
        """Take a page's size off what is left, and return the page."""
        self.spend_bytes(page.bytes)
        if page.rows:
            self._nothing_paged = False
        return page

    def spend_bytes(self, size: int) -> None:
        """Take the size of a part that is not paged off what is left."""
        self._left = max(0, self._left - size)


def _room(limit: int, settings: settings_mod.Settings) -> storage.Room:
    return storage.Room(rows=limit, bytes=settings.reply_bytes, whole_first=True)


def read_counters(tx: storage.Snapshot) -> session_store_pb2.ReadCountersResponse:
    """The session's id and sequence counters.

    Raises:
        errors.RefusedError: NOT_FOUND when the Analysis has no session row.
    """
    session = tx.session()
    if session is None:
        raise errors.RefusedError(grpc.StatusCode.NOT_FOUND, 'the Analysis has no session')
    return session_store_pb2.ReadCountersResponse(next_id=session.next_id, next_seq=session.next_seq)


def read_record(
    tx: storage.Snapshot, request: session_store_pb2.ReadRecordRequest
) -> session_store_pb2.ReadRecordResponse:
    """One conversation, task or submission by id."""
    return session_store_pb2.ReadRecordResponse(record=tx.record(request.kind, request.id))


def _record_page(page: storage.Page[str]) -> session_store_pb2.RecordPage:
    return session_store_pb2.RecordPage(records=page.rows, more=page.more)


def scan_conversations(
    tx: storage.Snapshot, request: session_store_pb2.ScanConversationsRequest, settings: settings_mod.Settings
) -> session_store_pb2.RecordPage:
    """One page of the session's conversations."""
    return _record_page(tx.scan_conversations(request, _room(request.limit, settings)))


def scan_entries(
    tx: storage.Snapshot, request: session_store_pb2.ScanEntriesRequest, settings: settings_mod.Settings
) -> session_store_pb2.ScanEntriesResponse:
    """One page of the session's entries."""
    page = tx.scan_entries(request, _room(request.limit, settings))
    return session_store_pb2.ScanEntriesResponse(entries=page.rows, more=page.more)


def scan_tasks(
    tx: storage.Snapshot, request: session_store_pb2.ScanTasksRequest, settings: settings_mod.Settings
) -> session_store_pb2.RecordPage:
    """One page of the session's tasks."""
    return _record_page(tx.scan_tasks(request, _room(request.limit, settings)))


def scan_submissions(
    tx: storage.Snapshot, request: session_store_pb2.ScanSubmissionsRequest, settings: settings_mod.Settings
) -> session_store_pb2.RecordPage:
    """One page of the session's submissions."""
    return _record_page(tx.scan_submissions(request, _room(request.limit, settings)))


def scan_documents(
    tx: storage.Snapshot, request: session_store_pb2.ScanDocumentsRequest, settings: settings_mod.Settings
) -> session_store_pb2.RecordPage:
    """One page of the document records of a scope."""
    return _record_page(tx.scan_documents(request, _room(request.limit, settings)))


def find_document(
    tx: storage.Snapshot, request: session_store_pb2.FindDocumentRequest
) -> session_store_pb2.FindDocumentResponse:
    """The record of the document at an address, now or at an earlier commit."""
    found = tx.find_document(request.address, request.at_seq if request.HasField('at_seq') else None)
    return session_store_pb2.FindDocumentResponse(record=None if found is None else found.record)


def document_state(
    tx: storage.Snapshot,
    document: storage.StoredDocument,
    newest: storage.NewestRevisions,
    *,
    at_seq: int | None,
    held_seq: int | None,
    budget: Budget,
    settings: settings_mod.Settings,
) -> session_store_pb2.DocumentState:
    """A document's record and the revisions that a reader lacks, as far as the reply has room.

    A reader that holds nothing starts from the newest base at or before `at_seq`. One that holds the
    content up to `held_seq` gets the deltas behind it, unless a base newer than `held_seq` is stored, from
    which it then starts over.

    `newest` gives the document's newest revisions at or before `at_seq` (`storage.Snapshot.newest_revisions`).
    The revisions are read only where it shows that the reader lacks one.
    """
    budget.spend_bytes(len(document.record.encode()))
    base_seq = newest.base_seq
    starts_over_from = base_seq if base_seq is not None and (held_seq is None or base_seq > held_seq) else None
    if starts_over_from is not None:
        from_seq = starts_over_from
    elif held_seq is None:
        from_seq = 0
    else:
        from_seq = held_seq + 1
    if newest.seq is None or newest.seq < from_seq:
        return session_store_pb2.DocumentState(record=document.record)
    page = budget.spend(
        tx.revisions(document.id, from_seq=from_seq, at_seq=at_seq, room=budget.room(settings.page_rows))
    )
    state = session_store_pb2.DocumentState(record=document.record, more=page.more)
    revisions = page.rows
    if starts_over_from is not None and revisions:
        state.base.CopyFrom(revisions[0])
        revisions = revisions[1:]
    state.deltas.extend(revisions)
    return state


def read_document(
    tx: storage.Snapshot, request: session_store_pb2.ReadDocumentRequest, settings: settings_mod.Settings
) -> session_store_pb2.ReadDocumentResponse:
    """One document by id, with the revisions that the reader lacks up to a point."""
    record = tx.document(request.id)
    if record is None:
        return session_store_pb2.ReadDocumentResponse()
    at_seq = request.at_seq if request.HasField('at_seq') else None
    state = document_state(
        tx,
        storage.StoredDocument(id=request.id, record=record),
        tx.newest_revisions([request.id], at_seq)[request.id],
        at_seq=at_seq,
        held_seq=request.held_seq if request.HasField('held_seq') else None,
        budget=Budget(settings.reply_bytes),
        settings=settings,
    )
    return session_store_pb2.ReadDocumentResponse(document=state)


def read_commit_state(
    tx: storage.Snapshot, request: session_store_pb2.ReadCommitStateRequest
) -> session_store_pb2.ReadCommitStateResponse:
    """The stored state of the ids, documents and addresses that a commit touches."""
    response = session_store_pb2.ReadCommitStateResponse(documents=tx.stored_documents(request.document_ids))
    for record_id, kind in sorted(tx.taken_ids(request.ids).items()):
        response.taken_ids.add(id=record_id, kind=kind)
    for address, current in zip(request.addresses, tx.current_documents(request.addresses), strict=True):
        if current is not None:
            response.current_documents.add(address=address, document_id=current.id)
    return response
