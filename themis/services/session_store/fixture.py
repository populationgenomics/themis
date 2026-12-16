"""The session storage in memory, for offline runs and tests, and the wake-up queue that goes with it.

`FixtureStorage` keeps each session's tables as dictionaries and implements the statements of the storage
port over them. The rules above the port are the service's own, so an offline run takes, refuses and
answers as a deployment does. It holds its state for the life of the process and is lost with it.

The seed names the Analyses that exist, each with its session id, as the `analyses` table does for the
Cloud SQL backend. `THEMIS_SESSION_STORE_FIXTURE` carries it as JSON:

    {"analyses": {"<analysis id>": "<session id>"}}

`"analyses": {}` is a deployment without an Analysis. A session's content is not seeded: it arrives through
the rpcs.
"""

from __future__ import annotations

import bisect
import copy
import dataclasses
import datetime
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import override

from themis.rpc import session_store_pb2
from themis.services.session_store import storage

_logger = logging.getLogger(__name__)

FIXTURE_VAR = 'THEMIS_SESSION_STORE_FIXTURE'

_DESCENDING = session_store_pb2.SCAN_ORDER_DESCENDING
_BASE = session_store_pb2.DocumentRevision.KIND_BASE

_NEW_SESSION = storage.SessionRow(
    next_id=2,
    next_seq=1,
    last_commit_token=None,
    lease=None,
    storage_format=0,
    timer_at=None,
    outcome=None,
    starts_without_progress=0,
    start_answered_at=None,
)


@dataclasses.dataclass
class _Session:
    """The rows of one session. Stored messages are never changed in place, so a copy of the dictionaries is a copy."""

    row: storage.SessionRow = _NEW_SESSION
    inbound: dict[str, storage.InboundRow] = dataclasses.field(default_factory=dict)
    kinds: dict[int, session_store_pb2.RecordKind] = dataclasses.field(default_factory=dict)
    conversations: dict[int, session_store_pb2.ConversationRow] = dataclasses.field(default_factory=dict)
    entries: dict[int, session_store_pb2.EntryRow] = dataclasses.field(default_factory=dict)
    tasks: dict[int, session_store_pb2.TaskRow] = dataclasses.field(default_factory=dict)
    submissions: dict[int, session_store_pb2.SubmissionRow] = dataclasses.field(default_factory=dict)
    documents: dict[int, session_store_pb2.DocumentRow] = dataclasses.field(default_factory=dict)
    revisions: dict[int, dict[int, session_store_pb2.DocumentRevision]] = dataclasses.field(default_factory=dict)

    def copied(self) -> _Session:
        return _Session(
            row=self.row,
            inbound=dict(self.inbound),
            kinds=dict(self.kinds),
            conversations=dict(self.conversations),
            entries=dict(self.entries),
            tasks=dict(self.tasks),
            submissions=dict(self.submissions),
            documents=dict(self.documents),
            revisions={document_id: dict(revisions) for document_id, revisions in self.revisions.items()},
        )


class FixtureStorage(storage.Storage):
    """Sessions in memory, for the Analyses of a seed.

    A transaction runs without a pause on the server's one thread, so no two overlap.
    """

    def __init__(self, analyses: Mapping[str, str]) -> None:
        """Hold no session yet.

        Args:
            analyses: The session id of each Analysis that exists.
        """
        self._analyses = dict(analyses)
        self._sessions: dict[str, _Session] = {}

    @override
    async def read[Result](self, analysis_id: str, work: Callable[[storage.Snapshot], Result]) -> Result:
        return work(_Transaction(self._analyses.get(analysis_id), self._sessions.get(analysis_id)))

    @override
    async def write[Result](
        self, analysis_id: str, work: Callable[[storage.Transaction], Result], *, create_session: bool
    ) -> Result:
        session_id = self._analyses.get(analysis_id)
        stored = self._sessions.get(analysis_id)
        if stored is None and create_session:
            if session_id is None:
                raise storage.NoSuchAnalysisError(analysis_id)
            stored = _Session()
        tx = _Transaction(session_id, None if stored is None else stored.copied())
        result = work(tx)
        if tx.rows is not None:
            self._sessions[analysis_id] = tx.rows
        return result

    @override
    async def waiting_sessions(
        self, now: datetime.datetime, *, after_session_id: str | None, limit: int
    ) -> list[storage.WaitingSession]:
        waiting = []
        for analysis_id, session in self._sessions.items():
            session_id = self._analyses[analysis_id]
            since = _waiting_since(session, now)
            if since is not None and (after_session_id is None or session_id > after_session_id):
                waiting.append(storage.WaitingSession(session_id=session_id, waiting_since=since))
        return sorted(waiting, key=lambda session: session.session_id)[:limit]


def _waiting_since(session: _Session, now: datetime.datetime) -> datetime.datetime | None:
    """Since when the session has had work, or None when it has none at `now` or its lease is live."""
    lease = session.row.lease
    expires_at = None if lease is None else lease.expires_at
    if expires_at is not None and expires_at > now:
        return None
    reasons = [row.appended_at for row in session.inbound.values() if row.acked_at is None]
    if expires_at is not None:
        reasons.append(expires_at)
    if session.row.timer_at is not None and session.row.timer_at <= now:
        reasons.append(session.row.timer_at)
    return min(reasons, default=None)


def _size(text: str) -> int:
    return len(text.encode())


def _paged[Row](rows: Iterable[Row], size: Callable[[Row], int], room: storage.Room) -> storage.Page[Row]:
    """The page of `rows`, which are in the scan's order, that `room` holds."""
    matching = list(rows)
    kept: list[Row] = []
    total = 0
    for row in matching[: room.rows]:
        total_with_row = total + size(row)
        if total_with_row > room.bytes and not (room.whole_first and not kept):
            break
        kept.append(row)
        total = total_with_row
    return storage.Page(rows=kept, more=len(kept) < len(matching), bytes=total)


def _in_order[Row](rows: Mapping[int, Row], *, descending: bool) -> list[tuple[int, Row]]:
    return sorted(rows.items(), reverse=descending)


def _behind(record_id: int, after_id: int | None, *, descending: bool) -> bool:
    if after_id is None:
        return True
    return record_id < after_id if descending else record_id > after_id


def _address_key(address: session_store_pb2.DocumentAddress) -> bytes:
    return address.SerializeToString(deterministic=True)


def _exists_at(row: session_store_pb2.DocumentRow, at_seq: int | None) -> bool:
    if at_seq is None:
        return not row.HasField('retired_seq')
    return row.created_seq <= at_seq and (not row.HasField('retired_seq') or row.retired_seq > at_seq)


class _Transaction(storage.Transaction):
    """One transaction on one session: its rows, or a copy of them that a write keeps when its work returns."""

    def __init__(self, session_id: str | None, rows: _Session | None) -> None:
        self._session_id = session_id
        self.rows = rows

    def _stored(self) -> _Session:
        if self.rows is None:
            raise RuntimeError('the Analysis has no session row, and a change needs one')
        return self.rows

    @override
    def session(self) -> storage.SessionRow | None:
        return None if self.rows is None else self.rows.row

    @override
    def session_id(self) -> str:
        if self._session_id is None:
            raise storage.NoSuchAnalysisError
        return self._session_id

    @override
    def inbound(self, request_id: str) -> storage.InboundRow | None:
        return None if self.rows is None else self.rows.inbound.get(request_id)

    @override
    def has_unread_inbound(self) -> bool:
        return self.rows is not None and any(row.acked_at is None for row in self.rows.inbound.values())

    @override
    def unread_inbound(self, room: storage.Room, *, without_submitted: bool) -> storage.Page[storage.InboundRow]:
        if self.rows is None:
            return storage.Page(rows=[], more=False, bytes=0)
        submitted = {row.request_id for row in self.rows.submissions.values() if row.HasField('request_id')}
        unread = (
            row
            for row in self.rows.inbound.values()
            if row.acked_at is None and not (without_submitted and row.request_id in submitted)
        )
        return _paged(unread, _inbound_size, room)

    @override
    def failed_inbound(self, room: storage.Room) -> storage.Page[storage.InboundRow]:
        if self.rows is None:
            return storage.Page(rows=[], more=False, bytes=0)
        newest_first = [row for row in reversed(self.rows.inbound.values()) if row.failure is not None]
        page = _paged(newest_first, _inbound_size, room)
        return storage.Page(rows=page.rows[::-1], more=page.more, bytes=page.bytes)

    @override
    def failed_kickoff(self) -> storage.InboundRow | None:
        if self.rows is None:
            return None
        failed = (
            row
            for row in self.rows.inbound.values()
            if row.failure is not None and row.message.WhichOneof('message') == 'kickoff'
        )
        return next(failed, None)

    @override
    def record(self, kind: session_store_pb2.RecordKind, record_id: int) -> str | None:
        if self.rows is None:
            return None
        tables: dict[session_store_pb2.RecordKind, Mapping[int, _Record]] = {
            session_store_pb2.RECORD_KIND_CONVERSATION: self.rows.conversations,
            session_store_pb2.RECORD_KIND_TASK: self.rows.tasks,
            session_store_pb2.RECORD_KIND_SUBMISSION: self.rows.submissions,
        }
        row = tables[kind].get(record_id)
        return None if row is None else row.record

    @override
    def scan_conversations(
        self, request: session_store_pb2.ScanConversationsRequest, room: storage.Room
    ) -> storage.Page[str]:
        def matches(row: session_store_pb2.ConversationRow) -> bool:
            if request.HasField('owner_conversation_id') and not (
                row.HasField('owner') and row.owner.conversation_id == request.owner_conversation_id
            ):
                return False
            return not request.HasField('owner_task_id') or (
                row.HasField('owner') and row.owner.task_id == request.owner_task_id
            )

        rows = {} if self.rows is None else self.rows.conversations
        after_id = request.after_id if request.HasField('after_id') else None
        return _records(rows, matches, after_id=after_id, descending=request.order == _DESCENDING, room=room)

    @override
    def scan_entries(
        self, request: session_store_pb2.ScanEntriesRequest, room: storage.Room
    ) -> storage.Page[session_store_pb2.Entry]:
        def matches(row: session_store_pb2.EntryRow) -> bool:
            return (
                (not request.HasField('conversation_id') or row.conversation_id == request.conversation_id)
                and (not request.HasField('min_id') or row.id >= request.min_id)
                and (not request.HasField('max_id') or row.id <= request.max_id)
                and (not request.head_markers_only or row.HasField('head'))
            )

        rows = {} if self.rows is None else self.rows.entries
        ordered = (row for _, row in _in_order(rows, descending=request.order == _DESCENDING) if matches(row))
        page = _paged(ordered, lambda row: _size(row.record), room)
        entries = [session_store_pb2.Entry(record=row.record, commit_seq=row.commit_seq) for row in page.rows]
        return storage.Page(rows=entries, more=page.more, bytes=page.bytes)

    @override
    def scan_tasks(self, request: session_store_pb2.ScanTasksRequest, room: storage.Room) -> storage.Page[str]:
        def matches(row: session_store_pb2.TaskRow) -> bool:
            return (
                (not request.HasField('conversation_id') or row.conversation_id == request.conversation_id)
                and (not request.HasField('kind') or row.kind == request.kind)
                and (not request.HasField('status') or row.status == request.status)
                and (not request.HasField('abort_requested') or row.abort_requested == request.abort_requested)
                and (not request.HasField('background') or row.background == request.background)
            )

        rows = {} if self.rows is None else self.rows.tasks
        after_id = request.after_id if request.HasField('after_id') else None
        return _records(rows, matches, after_id=after_id, descending=request.order == _DESCENDING, room=room)

    @override
    def tasks_of_kind(self, kind: str, statuses: Sequence[str]) -> list[str]:
        rows = {} if self.rows is None else self.rows.tasks
        return [
            row.record for _, row in _in_order(rows, descending=False) if row.kind == kind and row.status in statuses
        ]

    @override
    def scan_submissions(
        self, request: session_store_pb2.ScanSubmissionsRequest, room: storage.Room
    ) -> storage.Page[str]:
        def matches(row: session_store_pb2.SubmissionRow) -> bool:
            return (
                (not request.HasField('conversation_id') or row.conversation_id == request.conversation_id)
                and (not request.HasField('status') or row.status == request.status)
                and (
                    not request.HasField('request_id')
                    or (row.HasField('request_id') and row.request_id == request.request_id)
                )
            )

        rows = {} if self.rows is None else self.rows.submissions
        after_id = request.after_id if request.HasField('after_id') else None
        return _records(rows, matches, after_id=after_id, descending=request.order == _DESCENDING, room=room)

    @override
    def scan_documents(self, request: session_store_pb2.ScanDocumentsRequest, room: storage.Room) -> storage.Page[str]:
        at_seq = request.at_seq if request.HasField('at_seq') else None

        def matches(row: session_store_pb2.DocumentRow) -> bool:
            return (
                row.address.scope == request.scope
                and (not request.HasField('kind') or row.address.kind == request.kind)
                and _exists_at(row, at_seq)
            )

        rows = {} if self.rows is None else self.rows.documents
        after_id = request.after_id if request.HasField('after_id') else None
        return _records(rows, matches, after_id=after_id, descending=False, room=room)

    @override
    def find_document(
        self, address: session_store_pb2.DocumentAddress, at_seq: int | None
    ) -> storage.StoredDocument | None:
        if self.rows is None:
            return None
        key = _address_key(address)
        found = [
            row for row in self.rows.documents.values() if _address_key(row.address) == key and _exists_at(row, at_seq)
        ]
        if not found:
            return None
        newest = max(found, key=lambda row: row.created_seq)
        return storage.StoredDocument(id=newest.id, record=newest.record)

    @override
    def current_documents(
        self, addresses: Sequence[session_store_pb2.DocumentAddress]
    ) -> list[storage.StoredDocument | None]:
        return [self.find_document(address, None) for address in addresses]

    @override
    def document(self, document_id: int) -> str | None:
        row = None if self.rows is None else self.rows.documents.get(document_id)
        return None if row is None else row.record

    def _revisions(self, document_id: int) -> list[session_store_pb2.DocumentRevision]:
        if self.rows is None:
            return []
        return [revision for _, revision in sorted(self.rows.revisions.get(document_id, {}).items())]

    @override
    def newest_revisions(self, document_ids: Sequence[int], at_seq: int | None) -> dict[int, storage.NewestRevisions]:
        newest = {}
        for document_id in document_ids:
            looked_at = [
                revision for revision in self._revisions(document_id) if at_seq is None or revision.seq <= at_seq
            ]
            newest[document_id] = storage.NewestRevisions(
                base_seq=max((revision.seq for revision in looked_at if revision.kind == _BASE), default=None),
                seq=max((revision.seq for revision in looked_at), default=None),
            )
        return newest

    @override
    def revisions(
        self, document_id: int, *, from_seq: int, at_seq: int | None, room: storage.Room
    ) -> storage.Page[session_store_pb2.DocumentRevision]:
        stored = self._revisions(document_id)
        start = bisect.bisect_left([revision.seq for revision in stored], from_seq)
        wanted = (revision for revision in stored[start:] if at_seq is None or revision.seq <= at_seq)
        return _paged(wanted, lambda revision: _size(revision.content), room)

    @override
    def taken_ids(self, ids: Sequence[int]) -> dict[int, session_store_pb2.RecordKind]:
        if self.rows is None:
            return {}
        return {record_id: self.rows.kinds[record_id] for record_id in ids if record_id in self.rows.kinds}

    @override
    def stored_documents(
        self, document_ids: Sequence[int]
    ) -> list[session_store_pb2.ReadCommitStateResponse.StoredDocument]:
        if self.rows is None:
            return []
        stored = []
        for document_id in sorted(set(document_ids) & self.rows.documents.keys()):
            revisions = self._revisions(document_id)
            stored.append(
                session_store_pb2.ReadCommitStateResponse.StoredDocument(
                    record=self.rows.documents[document_id].record,
                    latest_version=revisions[-1].version if revisions else None,
                )
            )
        return stored

    @override
    def update_session(self, row: storage.SessionRow) -> None:
        self._stored().row = row

    @override
    def insert_inbound(
        self, request_id: str, message: session_store_pb2.InboundMessage, appended_at: datetime.datetime
    ) -> None:
        self._stored().inbound[request_id] = storage.InboundRow(
            request_id=request_id, message=copy.deepcopy(message), appended_at=appended_at, acked_at=None, failure=None
        )

    @override
    def acknowledge_inbound(self, request_id: str, acked_at: datetime.datetime, failure: str | None) -> None:
        inbound = self._stored().inbound
        inbound[request_id] = dataclasses.replace(inbound[request_id], acked_at=acked_at, failure=failure)

    @override
    def take_id(self, record_id: int, kind: session_store_pb2.RecordKind) -> bool:
        kinds = self._stored().kinds
        if record_id in kinds:
            return False
        kinds[record_id] = kind
        return True

    @override
    def insert_conversation(self, row: session_store_pb2.ConversationRow) -> None:
        self._stored().conversations[row.id] = copy.deepcopy(row)

    @override
    def insert_entry(self, row: session_store_pb2.EntryRow) -> None:
        self._stored().entries[row.id] = copy.deepcopy(row)

    @override
    def insert_task(self, row: session_store_pb2.TaskRow) -> None:
        self._stored().tasks[row.id] = copy.deepcopy(row)

    @override
    def replace_task(self, row: session_store_pb2.TaskRow) -> None:
        self._stored().tasks[row.id] = copy.deepcopy(row)

    @override
    def insert_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        self._stored().submissions[row.id] = copy.deepcopy(row)

    @override
    def replace_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        self._stored().submissions[row.id] = copy.deepcopy(row)

    @override
    def insert_document(self, row: session_store_pb2.DocumentRow) -> bool:
        documents = self._stored().documents
        key = _address_key(row.address)
        if not row.HasField('retired_seq') and any(
            _address_key(other.address) == key and not other.HasField('retired_seq') for other in documents.values()
        ):
            return False
        documents[row.id] = copy.deepcopy(row)
        return True

    @override
    def retire_document(self, retirement: session_store_pb2.DocumentRetirement) -> bool:
        documents = self._stored().documents
        stored = documents.get(retirement.id)
        if stored is None or stored.HasField('retired_seq'):
            return False
        retired = copy.deepcopy(stored)
        retired.retired_seq = retirement.retired_seq
        retired.record = retirement.record
        documents[retirement.id] = retired
        return True

    @override
    def delete_document_revisions(self, document_id: int) -> None:
        self._stored().revisions.pop(document_id, None)

    @override
    def insert_document_revision(self, row: session_store_pb2.DocumentRevisionRow) -> bool:
        revisions = self._stored().revisions.setdefault(row.document_id, {})
        if row.revision.seq in revisions:
            return False
        revisions[row.revision.seq] = copy.deepcopy(row.revision)
        return True


type _Record = (
    session_store_pb2.ConversationRow
    | session_store_pb2.TaskRow
    | session_store_pb2.SubmissionRow
    | session_store_pb2.DocumentRow
)


def _records[Row: _Record](
    rows: Mapping[int, Row],
    matches: Callable[[Row], bool],
    *,
    after_id: int | None,
    descending: bool,
    room: storage.Room,
) -> storage.Page[str]:
    """A page of the records that match, behind `after_id` in the scan's order."""
    ordered = (
        row
        for record_id, row in _in_order(rows, descending=descending)
        if _behind(record_id, after_id, descending=descending) and matches(row)
    )
    page = _paged(ordered, lambda row: _size(row.record), room)
    return storage.Page(rows=[row.record for row in page.rows], more=page.more, bytes=page.bytes)


def _inbound_size(row: storage.InboundRow) -> int:
    kind = row.message.WhichOneof('message')
    if kind == 'kickoff':
        return _size(row.message.kickoff.text)
    return _size(row.message.steer.text) if kind == 'steer' else 0


class DroppedWakeUps(storage.WakeUpQueue):
    """The wake-up queue of an offline run, which has no dispatcher: each wake-up is logged and dropped."""

    @override
    async def enqueue(self, session_id: str, *, at: datetime.datetime | None) -> None:
        _logger.info(
            'a wake-up for session %s (at %s) is dropped: the fixture backend has no dispatcher', session_id, at
        )


def storage_from_env() -> FixtureStorage:
    """The fixture storage seeded from `THEMIS_SESSION_STORE_FIXTURE`, or `SystemExit`."""
    return FixtureStorage(parse_seed(os.environ.get(FIXTURE_VAR), var_name=FIXTURE_VAR))


def parse_seed(raw: str | None, *, var_name: str) -> dict[str, str]:
    """The session id of each Analysis that a seed document names.

    Args:
        raw: The JSON document, or None for an unset variable.
        var_name: The variable the document came from, for the error messages.

    Raises:
        SystemExit: The seed is unset, is not a JSON object with an `analyses` object of strings, names
            an empty id, or gives two Analyses one session id.
    """
    if raw is None:
        raise SystemExit(
            f'{var_name} is required for the fixture backend: a JSON object with "analyses", an object of '
            'analysis id -> session id; "analyses": {} states a deployment without an Analysis'
        )
    try:
        seed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SystemExit(f'{var_name} is not valid JSON: {e}') from e
    if not isinstance(seed, dict) or set(seed) != {'analyses'}:
        raise SystemExit(f'{var_name} must be a JSON object with the one key "analyses"')
    analyses = seed['analyses']
    if not isinstance(analyses, dict) or not all(
        isinstance(session_id, str) and analysis_id and session_id for analysis_id, session_id in analyses.items()
    ):
        raise SystemExit(f'{var_name}: "analyses" must be an object of non-empty analysis id -> non-empty session id')
    if len(set(analyses.values())) != len(analyses):
        raise SystemExit(f'{var_name}: "analyses" gives two Analyses the same session id')
    return analyses
