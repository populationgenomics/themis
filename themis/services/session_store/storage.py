"""The session store's two ports: the storage of the sessions, and the queue of wake-ups.

The rules of the service (the lease, the commit's condition, the wake decision, what a read returns) are
written once, in the modules beside this one, as functions that run inside one transaction of a `Storage`.
A backend implements the statements those functions are made of: read the session's row, store an entry,
scan a page. Two backends exist, Cloud SQL (`cloudsql`) and memory (`fixture`), and the same tests hold
both to what this module states.

A transaction is on one Analysis. `Storage.write` holds the lock on the session's row from before the
work starts until its changes are committed, so two writes of one session run one after the other, and
each reads what the one before it committed. `Storage.read` shows one state of the session to every
statement of the work.

Records travel as the contract's messages (`themis.rpc.session_store_pb2`), which the backends store and
return as they are. A record's JSON text is never parsed.
"""

from __future__ import annotations

import abc
import dataclasses
import datetime
from collections.abc import Callable, Sequence

from themis.rpc import session_store_pb2


class NoSuchAnalysisError(Exception):
    """The Analysis of the call has no row, so it has no session id and can hold no session."""


class StorageFailedError(Exception):
    """The storage did not run a transaction: it is out of reach, or it refused or cancelled a statement.

    Nothing of the transaction is stored, unless it failed while its changes were being committed, in
    which case they may be.
    """


class WakeUpNotEnqueuedError(Exception):
    """The queue did not take a wake-up."""


@dataclasses.dataclass(frozen=True)
class Lease:
    """The newest lease of a session.

    Attributes:
        epoch: The number of grants so far, this one included; at least 1.
        holder: The execution the lease was granted to.
        expires_at: When the lease expires unless it is renewed. None once the holder has released it.
    """

    epoch: int
    holder: str
    expires_at: datetime.datetime | None


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What the last worker recorded about how it ended."""

    kind: session_store_pb2.WorkerOutcome.Kind
    detail: str


@dataclasses.dataclass(frozen=True)
class SessionRow:
    """The row of one session.

    Attributes:
        next_id: The lowest id that no record has taken.
        next_seq: The sequence number that the next commit takes.
        last_commit_token: The token of the commit that set `next_seq`; None in a session without a commit.
        lease: The newest lease; None before the first grant.
        storage_format: The highest storage format a lease was granted to; 0 before the first grant.
        timer_at: The earliest timer the last release recorded; None when it recorded none, and after a grant.
        outcome: What the last worker recorded; None when it recorded nothing, and after a grant.
        starts_without_progress: The starts the wake decision has answered since the session's last progress.
        start_answered_at: When the wake decision last answered "start"; None after a grant, and after a
            start failure that was recorded as final.
    """

    next_id: int
    next_seq: int
    last_commit_token: str | None
    lease: Lease | None
    storage_format: int
    timer_at: datetime.datetime | None
    outcome: Outcome | None
    starts_without_progress: int
    start_answered_at: datetime.datetime | None


@dataclasses.dataclass(frozen=True)
class InboundRow:
    """A stored inbound message.

    Attributes:
        request_id: The id the web tier appended the message with.
        message: The message.
        appended_at: When it was stored.
        acked_at: When a harness acknowledged it; None while it is unread.
        failure: The reason of an acknowledgement as failed; None for an unread or a delivered message.
    """

    request_id: str
    message: session_store_pb2.InboundMessage
    appended_at: datetime.datetime
    acked_at: datetime.datetime | None
    failure: str | None


@dataclasses.dataclass(frozen=True)
class StoredDocument:
    """A document's id and its record's JSON text."""

    id: int
    record: str


@dataclasses.dataclass(frozen=True)
class NewestRevisions:
    """The sequence numbers of a document's newest revisions, among those a read looks at.

    Attributes:
        base_seq: The sequence number of the newest base; None when the document has no base among them.
        seq: The sequence number of the newest revision; None when the document has no revision among them.
    """

    base_seq: int | None
    seq: int | None


@dataclasses.dataclass(frozen=True)
class WaitingSession:
    """A session that has work and no live lease, and since when."""

    session_id: str
    waiting_since: datetime.datetime


@dataclasses.dataclass(frozen=True)
class Room:
    """How much a page may hold.

    A page is the longest run of matching rows, from the first one in the scan's order, that is at most
    `rows` long and whose sizes add up to at most `bytes`. A row's size is the length in bytes of its JSON
    text (an inbound message's is that of its text). With `whole_first` the first matching row is on the
    page whatever its size.
    """

    rows: int
    bytes: int
    whole_first: bool


@dataclasses.dataclass(frozen=True)
class Page[Row]:
    """One page of a scan.

    Attributes:
        rows: The rows, in the scan's order.
        more: Whether a matching row lies behind the last one of the page.
        bytes: The sizes of the rows, added up as `Room` measures them.
    """

    rows: list[Row]
    more: bool
    bytes: int


class Snapshot(abc.ABC):
    """What the work of a transaction reads, all of it about the transaction's one session."""

    @abc.abstractmethod
    def session(self) -> SessionRow | None:
        """The session's row, or None when the Analysis has none."""

    @abc.abstractmethod
    def session_id(self) -> str:
        """The session id of the Analysis row.

        Raises:
            NoSuchAnalysisError: The Analysis has no row.
        """

    @abc.abstractmethod
    def inbound(self, request_id: str) -> InboundRow | None:
        """The inbound message stored with `request_id`, or None."""

    @abc.abstractmethod
    def has_unread_inbound(self) -> bool:
        """Whether an inbound message is unacknowledged."""

    @abc.abstractmethod
    def unread_inbound(self, room: Room, *, without_submitted: bool) -> Page[InboundRow]:
        """The unacknowledged inbound messages, oldest first.

        Args:
            room: What the page may hold.
            without_submitted: Leave out a message whose request id a submission of the session has.
        """

    @abc.abstractmethod
    def failed_inbound(self, room: Room) -> Page[InboundRow]:
        """The inbound messages acknowledged as failed: the newest that `room` holds, oldest first.

        `more` says whether an older one was left out.
        """

    @abc.abstractmethod
    def failed_kickoff(self) -> InboundRow | None:
        """The oldest kickoff that was acknowledged as failed, or None where the session has none."""

    @abc.abstractmethod
    def record(self, kind: session_store_pb2.RecordKind, record_id: int) -> str | None:
        """The JSON text of the conversation, task or submission with `record_id`, or None."""

    @abc.abstractmethod
    def scan_conversations(self, request: session_store_pb2.ScanConversationsRequest, room: Room) -> Page[str]:
        """Conversations by the request's filters, order and cursor. `room` bounds the page, not the request's limit."""

    @abc.abstractmethod
    def scan_entries(self, request: session_store_pb2.ScanEntriesRequest, room: Room) -> Page[session_store_pb2.Entry]:
        """Entries by the request's filters, id range and order. `room` bounds the page, not the request's limit."""

    @abc.abstractmethod
    def scan_tasks(self, request: session_store_pb2.ScanTasksRequest, room: Room) -> Page[str]:
        """Tasks by the request's filters, order and cursor. `room` bounds the page, not the request's limit."""

    @abc.abstractmethod
    def tasks_of_kind(self, kind: str, statuses: Sequence[str]) -> list[str]:
        """The JSON text of every task of `kind` whose status is one of `statuses`, in ascending order of id."""

    @abc.abstractmethod
    def scan_submissions(self, request: session_store_pb2.ScanSubmissionsRequest, room: Room) -> Page[str]:
        """Submissions by the request's filters, order and cursor. `room` bounds the page, not the request's limit."""

    @abc.abstractmethod
    def scan_documents(self, request: session_store_pb2.ScanDocumentsRequest, room: Room) -> Page[str]:
        """Document records of one scope, ascending. `room` bounds the page, not the request's limit."""

    @abc.abstractmethod
    def find_document(self, address: session_store_pb2.DocumentAddress, at_seq: int | None) -> StoredDocument | None:
        """The document at `address`.

        Args:
            address: The address.
            at_seq: The document created at or before this sequence number and retired after it or never.
                None: the document that is not retired.
        """

    @abc.abstractmethod
    def current_documents(self, addresses: Sequence[session_store_pb2.DocumentAddress]) -> list[StoredDocument | None]:
        """The document that is not retired at each of `addresses`, in their order; None where an address has none."""

    @abc.abstractmethod
    def document(self, document_id: int) -> str | None:
        """The JSON text of the document record with `document_id`, or None."""

    @abc.abstractmethod
    def newest_revisions(self, document_ids: Sequence[int], at_seq: int | None) -> dict[int, NewestRevisions]:
        """The newest revisions of each of `document_ids`, among those at or before `at_seq` when it is set.

        Every id is a key of the result, one that no stored document has included.
        """

    @abc.abstractmethod
    def revisions(
        self, document_id: int, *, from_seq: int, at_seq: int | None, room: Room
    ) -> Page[session_store_pb2.DocumentRevision]:
        """The document's revisions from `from_seq` on, up to `at_seq` when it is set, in ascending order."""

    @abc.abstractmethod
    def taken_ids(self, ids: Sequence[int]) -> dict[int, session_store_pb2.RecordKind]:
        """Each of `ids` that a record has taken, with the kind of that record."""

    @abc.abstractmethod
    def stored_documents(
        self, document_ids: Sequence[int]
    ) -> list[session_store_pb2.ReadCommitStateResponse.StoredDocument]:
        """Each stored document among `document_ids`, with the version of its newest revision, in ascending id order."""


class Transaction(Snapshot):
    """What the work of a write does: a `Snapshot` with the session's row locked, and the changes.

    Every change needs the session's row to exist.
    """

    @abc.abstractmethod
    def update_session(self, row: SessionRow) -> None:
        """Replace the session's row."""

    @abc.abstractmethod
    def insert_inbound(
        self, request_id: str, message: session_store_pb2.InboundMessage, appended_at: datetime.datetime
    ) -> None:
        """Store an unread inbound message. The request id is unused in the session."""

    @abc.abstractmethod
    def acknowledge_inbound(self, request_id: str, acked_at: datetime.datetime, failure: str | None) -> None:
        """Mark the stored inbound message as acknowledged, as failed when `failure` gives the reason."""

    @abc.abstractmethod
    def take_id(self, record_id: int, kind: session_store_pb2.RecordKind) -> bool:
        """Give `record_id` to a record of `kind`. False, with nothing changed, when a record holds the id."""

    @abc.abstractmethod
    def insert_conversation(self, row: session_store_pb2.ConversationRow) -> None:
        """Store a conversation whose id was taken for it."""

    @abc.abstractmethod
    def insert_entry(self, row: session_store_pb2.EntryRow) -> None:
        """Store an entry whose id was taken for it."""

    @abc.abstractmethod
    def insert_task(self, row: session_store_pb2.TaskRow) -> None:
        """Store a task whose id was taken for it."""

    @abc.abstractmethod
    def replace_task(self, row: session_store_pb2.TaskRow) -> None:
        """Replace the row of the stored task with the row's id."""

    @abc.abstractmethod
    def insert_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        """Store a submission whose id was taken for it."""

    @abc.abstractmethod
    def replace_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        """Replace the row of the stored submission with the row's id."""

    @abc.abstractmethod
    def insert_document(self, row: session_store_pb2.DocumentRow) -> bool:
        """Store a document whose id was taken for it.

        Returns:
            False, with nothing stored, when the row is not retired and its address has a document that
            is not retired.
        """

    @abc.abstractmethod
    def retire_document(self, retirement: session_store_pb2.DocumentRetirement) -> bool:
        """Retire the stored document. False, with nothing changed, when no document with the id is unretired."""

    @abc.abstractmethod
    def delete_document_revisions(self, document_id: int) -> None:
        """Delete every stored revision of the document."""

    @abc.abstractmethod
    def insert_document_revision(self, row: session_store_pb2.DocumentRevisionRow) -> bool:
        """Store a revision of a stored document. False, with nothing stored, when its sequence number is taken."""


class Storage(abc.ABC):
    """The sessions of every Analysis, read and changed one session at a time."""

    @abc.abstractmethod
    async def read[Result](self, analysis_id: str, work: Callable[[Snapshot], Result]) -> Result:
        """Run `work` over one state of the Analysis's session, and return what it returns.

        Raises:
            StorageFailedError: The storage did not run the transaction.
        """

    @abc.abstractmethod
    async def write[Result](
        self, analysis_id: str, work: Callable[[Transaction], Result], *, create_session: bool
    ) -> Result:
        """Run `work` with the session's row locked, and store its changes together or not at all.

        The changes are stored when `work` returns and dropped when it raises. Nothing is locked when
        the Analysis has no session row, and `work` then reads a session that is None.

        Args:
            analysis_id: The Analysis.
            work: Reads and changes the session.
            create_session: Store the session's row first when the Analysis has none.

        Raises:
            NoSuchAnalysisError: `create_session` is set and the Analysis has no row.
            StorageFailedError: The storage did not run the transaction.
        """

    @abc.abstractmethod
    async def waiting_sessions(
        self, now: datetime.datetime, *, after_session_id: str | None, limit: int
    ) -> list[WaitingSession]:
        """The sessions that have work at `now` and no live lease, in ascending order of session id.

        A session has work when an inbound message is unacknowledged, when its lease expired at or before
        `now` without a release, or when its recorded timer is due at `now`. `waiting_since` is the
        earliest of the three times that apply: when the oldest such message was appended, when the lease
        expired, when the timer was due.

        Args:
            now: The time to judge leases and timers by.
            after_session_id: Only sessions whose id sorts behind this one. Ids are ordered by code point.
            limit: The most sessions to return.

        Raises:
            StorageFailedError: The storage did not run the query.
        """


class WakeUpQueue(abc.ABC):
    """Where a wake-up for the dispatcher goes."""

    @abc.abstractmethod
    async def enqueue(self, session_id: str, *, at: datetime.datetime | None) -> None:
        """Ask the dispatcher to run the wake decision for a session.

        Args:
            session_id: The session id of the Analysis row.
            at: When to deliver the wake-up. None: at once.

        Raises:
            WakeUpNotEnqueuedError: The queue did not take the wake-up.
        """
