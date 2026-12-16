"""The session storage in Cloud SQL: the tables of the `session_store` schema, a transaction at a time.

`Storage.write` opens a READ COMMITTED transaction and locks the session's row with its first read. Each
later statement takes its own snapshot, after the lock was granted, so it reads everything the lock's
previous holder committed. One row is locked per transaction, so no two transactions wait on each other.
`Storage.read` opens a REPEATABLE READ transaction, whose statements all read the snapshot of the first.

Every value reaches a statement as a parameter. Statements are assembled from the fragments written in
this module, and no fragment is built from a value.

Connections are pooled (`sql_pool.cloud_sql_engine`) and run in autocommit, so a transaction is opened and
committed with statements of its own. One that fails is rolled back by the pool, which rolls back whatever
a connection still has open when it takes the connection back. pg8000 is a blocking driver: a transaction
runs on a worker thread, with the work the caller hands in. Importing this module pulls the connector,
pg8000 and SQLAlchemy, so it is imported only when the `live` backend is selected.

Each transaction is a `cloudsql.transaction` span, a child of the rpc's, which says how many statements the
transaction sent. The list of the waiting sessions is one statement outside a transaction, under a span of
the same name. A statement has no span of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import Callable, Iterator, Sequence
from typing import override

import sqlalchemy
import sqlalchemy.exc
from opentelemetry import trace

from themis.common import sql, sql_pool
from themis.rpc import session_store_pb2
from themis.services.session_store import storage

_TRACER = trace.get_tracer(__name__)

# How many statements a transaction sent on its connection, its BEGIN and its COMMIT included.
STATEMENTS_COUNT = 'themis.cloudsql.statements.count'

# Connections open per instance at most. A statement of a transaction takes a few milliseconds, and a
# transaction that waits for a session's lock holds its connection while it waits. The deployment's
# instance cap times this has to fit the database's max_connections, which every service shares.
POOL_SIZE = 4
# Under Cloud Run's 20-minute idle timeout on egress to the internet, the connector's path to the
# instance's public IP. It also bounds how long a connection outlives the IAM token it logged in with.
POOL_RECYCLE_S = 15 * 60

_BEGIN_WRITE = 'BEGIN ISOLATION LEVEL READ COMMITTED'
_BEGIN_READ = 'BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY'

_SESSION_COLUMNS = (
    'next_id, next_seq, last_commit_token, lease_epoch, lease_holder, lease_expires_at, storage_format,'
    ' timer_at, outcome_kind, outcome_detail, starts_without_progress, start_answered_at'
)
_SESSION = f'SELECT {_SESSION_COLUMNS} FROM session_store.sessions WHERE analysis_id = %s'  # noqa: S608 — a constant
_CREATE_SESSION = (
    'INSERT INTO session_store.sessions (analysis_id) SELECT id FROM public.analyses WHERE id = %s'
    ' ON CONFLICT (analysis_id) DO NOTHING'
)
_UPDATE_SESSION = (
    'UPDATE session_store.sessions SET next_id = %s, next_seq = %s, last_commit_token = %s, lease_epoch = %s,'
    ' lease_holder = %s, lease_expires_at = %s, storage_format = %s, timer_at = %s, outcome_kind = %s,'
    ' outcome_detail = %s, starts_without_progress = %s, start_answered_at = %s WHERE analysis_id = %s'
)

_INBOUND_COLUMNS = ('request_id', 'kind', 'text', 'model_id', 'effort', 'appended_at', 'acked_at', 'failure')
_INBOUND_SIZE = 'coalesce(octet_length(text), 0)'
_NOT_SUBMITTED = (
    'NOT EXISTS (SELECT 1 FROM session_store.submissions AS submitted'
    ' WHERE submitted.analysis_id = inbound_messages.analysis_id'
    ' AND submitted.request_id = inbound_messages.request_id)'
)

# The three reasons a session waits, each read through an index that holds only the rows with that reason
# (sessions_unreleased_lease, sessions_timer, inbound_messages_unread), and then the sessions among them
# whose lease is not live.
_WAITING = (
    'WITH waiting AS ('
    'SELECT analysis_id, lease_expires_at AS since FROM session_store.sessions WHERE lease_expires_at <= %s'
    ' UNION ALL'
    ' SELECT analysis_id, timer_at FROM session_store.sessions WHERE timer_at <= %s'
    ' UNION ALL'
    ' SELECT analysis_id, min(appended_at) FROM session_store.inbound_messages WHERE acked_at IS NULL'
    ' GROUP BY analysis_id'
    ') SELECT analyses.session_id, min(waiting.since) FROM waiting'
    ' JOIN session_store.sessions AS sessions ON sessions.analysis_id = waiting.analysis_id'
    ' JOIN public.analyses AS analyses ON analyses.id = waiting.analysis_id'
    ' WHERE (sessions.lease_expires_at IS NULL OR sessions.lease_expires_at <= %s)'
)

# One address that `current_documents` looks up, with its place in the request. Every member is a parameter of
# its own: a text array would read a kind or a key that spells "null" as no value.
_WANTED_ADDRESS = '(%s::int, %s::text, %s::text, %s::bigint, %s::text)'

_RECORD_TYPES = {
    session_store_pb2.RECORD_KIND_CONVERSATION: 'conversation',
    session_store_pb2.RECORD_KIND_ENTRY: 'entry',
    session_store_pb2.RECORD_KIND_TASK: 'task',
    session_store_pb2.RECORD_KIND_SUBMISSION: 'submission',
    session_store_pb2.RECORD_KIND_DOCUMENT: 'document',
}
_RECORD_KINDS = {record_type: kind for kind, record_type in _RECORD_TYPES.items()}
# The table of each kind that `ReadRecord` reads by id.
_RECORD_TABLES = {
    session_store_pb2.RECORD_KIND_CONVERSATION: 'conversations',
    session_store_pb2.RECORD_KIND_TASK: 'tasks',
    session_store_pb2.RECORD_KIND_SUBMISSION: 'submissions',
}
_OUTCOME_KINDS = {
    session_store_pb2.WorkerOutcome.KIND_START_FAILED: 'START_FAILED',
    session_store_pb2.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED: 'WORKSPACE_NOT_SAVED',
}
_OUTCOMES = {stored: kind for kind, stored in _OUTCOME_KINDS.items()}
_REVISION_KINDS = {
    session_store_pb2.DocumentRevision.KIND_BASE: 'base',
    session_store_pb2.DocumentRevision.KIND_DELTA: 'delta',
}
_REVISIONS = {stored: kind for kind, stored in _REVISION_KINDS.items()}
_DESCENDING = session_store_pb2.SCAN_ORDER_DESCENDING


def engine(*, connection_name: str, database: str, db_user: str) -> sqlalchemy.Engine:
    """The pooled engine `CloudSqlStorage` runs on, for one Cloud SQL database.

    Its connector lives as long as the process: nothing in the service handles shutdown.
    """
    return sql_pool.cloud_sql_engine(
        sql.lazy_connector(),
        connection_name=connection_name,
        database=database,
        db_user=db_user,
        pool_size=POOL_SIZE,
        recycle_s=POOL_RECYCLE_S,
    )


class CloudSqlStorage(storage.Storage):
    """The `session_store` schema, on a pooled engine."""

    def __init__(self, pooled: sqlalchemy.Engine) -> None:
        self._engine = pooled

    @override
    async def read[Result](self, analysis_id: str, work: Callable[[storage.Snapshot], Result]) -> Result:
        def run() -> Result:
            with self._transaction(_BEGIN_READ, 'read') as statements:
                return work(_Transaction(statements, analysis_id))

        return await _off_the_loop(run)

    @override
    async def write[Result](
        self, analysis_id: str, work: Callable[[storage.Transaction], Result], *, create_session: bool
    ) -> Result:
        def run() -> Result:
            with self._transaction(_BEGIN_WRITE, 'write') as statements:
                if create_session:
                    statements.execute(_CREATE_SESSION, (analysis_id,))
                row = statements.execute(f'{_SESSION} FOR UPDATE', (analysis_id,)).fetchone()
                if row is None and create_session:
                    raise storage.NoSuchAnalysisError(analysis_id)
                tx = _Transaction(statements, analysis_id)
                tx.hold(None if row is None else _session_row(row))
                return work(tx)

        return await _off_the_loop(run)

    @override
    async def waiting_sessions(
        self, now: datetime.datetime, *, after_session_id: str | None, limit: int
    ) -> list[storage.WaitingSession]:
        statement, params = waiting_sessions_statement(now, after_session_id=after_session_id, limit=limit)

        def run() -> list[storage.WaitingSession]:
            with self._connection('read') as statements:
                rows = statements.execute(statement, params).fetchall()
            return [storage.WaitingSession(session_id=session_id, waiting_since=since) for session_id, since in rows]

        return await _off_the_loop(run)

    @contextlib.contextmanager
    def _connection(self, operation: str) -> Iterator[_Statements]:
        """A pooled connection for the block, under a span that counts the statements the block sends on it."""
        attributes = {'db.system.name': 'postgresql', 'db.operation.name': operation}
        with (
            _TRACER.start_as_current_span('cloudsql.transaction', attributes=attributes) as span,
            self._engine.connect() as conn,
        ):
            statements = _Statements(conn)
            try:
                yield statements
            finally:
                span.set_attribute(STATEMENTS_COUNT, statements.count)

    @contextlib.contextmanager
    def _transaction(self, begin: str, operation: str) -> Iterator[_Statements]:
        with self._connection(operation) as statements:
            statements.execute(begin)
            yield statements
            statements.execute('COMMIT')

    def close(self) -> None:
        """Close the pooled connections."""
        self._engine.dispose()


class _Statements:
    """The statements sent on one connection, counted.

    Attributes:
        count: How many statements were sent so far, one that failed included.
    """

    def __init__(self, conn: sqlalchemy.Connection) -> None:
        self._conn = conn
        self.count = 0

    def execute(self, statement: str, params: Sequence[object] = ()) -> sqlalchemy.CursorResult[*tuple[sql.Row, ...]]:
        self.count += 1
        return self._conn.exec_driver_sql(statement, tuple(params))


async def _off_the_loop[Result](run: Callable[[], Result]) -> Result:
    """Run a blocking transaction on a worker thread, and state a failure of the database as the port does.

    The driver's error holds the statement and the server's message, so it stays the cause, for the log,
    and what is raised says neither.
    """
    try:
        # `to_thread` carries the rpc's context, so the transaction's span is a child of the rpc's.
        return await asyncio.to_thread(run)
    except (sqlalchemy.exc.SQLAlchemyError, sql_pool.DialError, OSError) as e:
        raise storage.StorageFailedError(f'the database did not run a transaction: {type(e).__name__}') from e


def waiting_sessions_statement(
    now: datetime.datetime, *, after_session_id: str | None, limit: int
) -> tuple[str, tuple[object, ...]]:
    """The statement that lists the waiting sessions, and its parameters."""
    params: list[object] = [now, now, now]
    behind = ''
    if after_session_id is not None:
        behind = ' AND analyses.session_id COLLATE "C" > %s'
        params.append(after_session_id)
    params.append(limit)
    # Ordered by code point, as the fixture backend orders them, whatever the database's collation is.
    statement = f'{_WAITING}{behind} GROUP BY analyses.session_id ORDER BY analyses.session_id COLLATE "C" LIMIT %s'
    return statement, tuple(params)


def _session_row(row: sql.Row) -> storage.SessionRow:
    (
        next_id,
        next_seq,
        last_commit_token,
        lease_epoch,
        lease_holder,
        lease_expires_at,
        storage_format,
        timer_at,
        outcome_kind,
        outcome_detail,
        starts_without_progress,
        start_answered_at,
    ) = row
    return storage.SessionRow(
        next_id=next_id,
        next_seq=next_seq,
        last_commit_token=last_commit_token,
        lease=(
            None
            if lease_holder is None
            else storage.Lease(epoch=lease_epoch, holder=lease_holder, expires_at=lease_expires_at)
        ),
        storage_format=storage_format,
        timer_at=timer_at,
        outcome=None if outcome_kind is None else storage.Outcome(kind=_OUTCOMES[outcome_kind], detail=outcome_detail),
        starts_without_progress=starts_without_progress,
        start_answered_at=start_answered_at,
    )


def _session_values(row: storage.SessionRow) -> tuple[object, ...]:
    return (
        row.next_id,
        row.next_seq,
        row.last_commit_token,
        0 if row.lease is None else row.lease.epoch,
        None if row.lease is None else row.lease.holder,
        None if row.lease is None else row.lease.expires_at,
        row.storage_format,
        row.timer_at,
        None if row.outcome is None else _OUTCOME_KINDS[row.outcome.kind],
        None if row.outcome is None else row.outcome.detail,
        row.starts_without_progress,
        row.start_answered_at,
    )


def _inbound_row(row: sql.Row) -> storage.InboundRow:
    request_id, kind, text, model_id, effort, appended_at, acked_at, failure = row
    if kind == 'kickoff':
        kickoff = session_store_pb2.InboundMessage.Kickoff(text=text, model_id=model_id, effort=effort)
        message = session_store_pb2.InboundMessage(kickoff=kickoff)
    elif kind == 'steer':
        message = session_store_pb2.InboundMessage(steer=session_store_pb2.InboundMessage.Steer(text=text))
    else:
        message = session_store_pb2.InboundMessage(interrupt=session_store_pb2.InboundMessage.Interrupt())
    return storage.InboundRow(
        request_id=request_id, message=message, appended_at=appended_at, acked_at=acked_at, failure=failure
    )


def _inbound_values(message: session_store_pb2.InboundMessage) -> tuple[str, str | None, str | None, str | None]:
    """The kind, text, model id and effort columns of a message."""
    kind = message.WhichOneof('message')
    if kind == 'kickoff':
        kickoff = message.kickoff
        return kind, kickoff.text, kickoff.model_id, kickoff.effort if kickoff.HasField('effort') else None
    if kind == 'steer':
        return kind, message.steer.text, None, None
    if kind == 'interrupt':
        return kind, None, None, None
    raise ValueError('an inbound message is a kickoff, a steer or an interrupt')


def _scope(scope: session_store_pb2.DocumentScope) -> tuple[str, int]:
    """The scope_kind and owner_id columns of a document scope."""
    kind = scope.WhichOneof('scope')
    if kind == 'session':
        return 'session', 0
    if kind == 'conversation_id':
        return 'conversation', scope.conversation_id
    if kind == 'task_id':
        return 'task', scope.task_id
    raise ValueError('a document scope is the session, a conversation or a task')


def _address(address: session_store_pb2.DocumentAddress) -> tuple[str, str, int, str]:
    """The kind, scope_kind, owner_id and key_value columns of a document address."""
    return (address.kind, *_scope(address.scope), address.key if address.HasField('key') else '')


class _Where:
    """The conditions of one statement on a session's rows, and the parameters they take, in order."""

    def __init__(self, analysis_id: str) -> None:
        self.conditions = ['analysis_id = %s']
        self.params: list[object] = [analysis_id]

    def add(self, condition: str, *values: object) -> None:
        self.conditions.append(condition)
        self.params.extend(values)

    def add_point(self, at_seq: int | None) -> None:
        """Keep the documents that exist at `at_seq`, or those that are not retired when it is None."""
        if at_seq is None:
            self.add('retired_seq IS NULL')
        else:
            self.add('created_seq <= %s AND (retired_seq IS NULL OR retired_seq > %s)', at_seq, at_seq)

    @override
    def __str__(self) -> str:
        return ' AND '.join(self.conditions)


class _Transaction(storage.Transaction):
    """One open transaction on one session."""

    def __init__(self, statements: _Statements, analysis_id: str) -> None:
        self._statements = statements
        self._analysis_id = analysis_id
        self._session_read = False
        self._session: storage.SessionRow | None = None

    def hold(self, session: storage.SessionRow | None) -> None:
        """Take the session's row as the write read it under its lock."""
        self._session_read = True
        self._session = session

    def _all(self, statement: str, params: Sequence[object]) -> Sequence[sql.Row]:
        return self._statements.execute(statement, params).fetchall()

    def _one(self, statement: str, params: Sequence[object]) -> sql.Row | None:
        return self._statements.execute(statement, params).fetchone()

    def _run(self, statement: str, params: Sequence[object]) -> int:
        return self._statements.execute(statement, params).rowcount

    def _page(
        self,
        table: str,
        columns: Sequence[str],
        *,
        size: str,
        where: _Where,
        room: storage.Room,
        order_by: str = 'id',
        descending: bool = False,
    ) -> storage.Page[sql.Row]:
        """The page of `table` that `room` holds, read in one statement.

        The innermost query numbers the matching rows in the scan's order and adds their sizes up, over
        one row more than the page may hold. The next marks the rows that the room holds. The outermost
        returns the columns of those rows and nulls for the others, whose presence says that more match.
        """
        direction = 'DESC' if descending else 'ASC'
        selected = ', '.join(columns)
        kept = ', '.join(f'CASE WHEN keep THEN {column} END' for column in columns)
        statement = (
            f'SELECT keep, total, {kept} FROM ('  # noqa: S608 — fragments of this module; values are parameters
            f'SELECT {selected}, total, position, position <= %s AND (total <= %s OR (position = 1 AND %s)) AS keep'
            f' FROM (SELECT {selected}, sum({size}) OVER scan AS total, row_number() OVER scan AS position'
            f' FROM session_store.{table} WHERE {where}'
            f' WINDOW scan AS (ORDER BY {order_by} {direction}) ORDER BY {order_by} {direction} LIMIT %s'
            ') AS fetched) AS judged ORDER BY position'
        )
        fetched = self._all(statement, (room.rows, room.bytes, room.whole_first, *where.params, room.rows + 1))
        rows = [row for row in fetched if row[0]]
        return storage.Page(
            rows=[row[2:] for row in rows], more=len(rows) < len(fetched), bytes=int(rows[-1][1]) if rows else 0
        )

    @override
    def session(self) -> storage.SessionRow | None:
        if not self._session_read:
            row = self._one(_SESSION, (self._analysis_id,))
            self.hold(None if row is None else _session_row(row))
        return self._session

    @override
    def session_id(self) -> str:
        row = self._one('SELECT session_id FROM public.analyses WHERE id = %s', (self._analysis_id,))
        if row is None:
            raise storage.NoSuchAnalysisError(self._analysis_id)
        return row[0]

    @override
    def inbound(self, request_id: str) -> storage.InboundRow | None:
        row = self._one(
            f'SELECT {", ".join(_INBOUND_COLUMNS)} FROM session_store.inbound_messages'  # noqa: S608 — constants
            ' WHERE analysis_id = %s AND request_id = %s',
            (self._analysis_id, request_id),
        )
        return None if row is None else _inbound_row(row)

    @override
    def has_unread_inbound(self) -> bool:
        row = self._one(
            'SELECT EXISTS (SELECT 1 FROM session_store.inbound_messages WHERE analysis_id = %s AND acked_at IS NULL)',
            (self._analysis_id,),
        )
        return bool(row is not None and row[0])

    @override
    def unread_inbound(self, room: storage.Room, *, without_submitted: bool) -> storage.Page[storage.InboundRow]:
        where = _Where(self._analysis_id)
        where.add('acked_at IS NULL')
        if without_submitted:
            where.add(_NOT_SUBMITTED)
        page = self._page('inbound_messages', _INBOUND_COLUMNS, size=_INBOUND_SIZE, where=where, room=room)
        return storage.Page(rows=[_inbound_row(row) for row in page.rows], more=page.more, bytes=page.bytes)

    @override
    def failed_inbound(self, room: storage.Room) -> storage.Page[storage.InboundRow]:
        where = _Where(self._analysis_id)
        where.add('failure IS NOT NULL')
        page = self._page(
            'inbound_messages', _INBOUND_COLUMNS, size=_INBOUND_SIZE, where=where, room=room, descending=True
        )
        return storage.Page(rows=[_inbound_row(row) for row in reversed(page.rows)], more=page.more, bytes=page.bytes)

    @override
    def failed_kickoff(self) -> storage.InboundRow | None:
        row = self._one(
            f'SELECT {", ".join(_INBOUND_COLUMNS)} FROM session_store.inbound_messages'  # noqa: S608 — constants
            " WHERE analysis_id = %s AND failure IS NOT NULL AND kind = 'kickoff' ORDER BY id LIMIT 1",
            (self._analysis_id,),
        )
        return None if row is None else _inbound_row(row)

    @override
    def record(self, kind: session_store_pb2.RecordKind, record_id: int) -> str | None:
        row = self._one(
            f'SELECT record FROM session_store.{_RECORD_TABLES[kind]} WHERE analysis_id = %s AND id = %s',  # noqa: S608 — a table name of this module
            (self._analysis_id, record_id),
        )
        return None if row is None else row[0]

    def _records(
        self, table: str, where: _Where, *, after_id: int | None, descending: bool, room: storage.Room
    ) -> storage.Page[str]:
        """A page of `table`'s records that pass `where`, behind `after_id` in the scan's order."""
        if after_id is not None:
            where.add('id < %s' if descending else 'id > %s', after_id)
        page = self._page(table, ['record'], size='octet_length(record)', where=where, room=room, descending=descending)
        return storage.Page(rows=[record for (record,) in page.rows], more=page.more, bytes=page.bytes)

    @override
    def scan_conversations(
        self, request: session_store_pb2.ScanConversationsRequest, room: storage.Room
    ) -> storage.Page[str]:
        where = _Where(self._analysis_id)
        if request.HasField('owner_conversation_id'):
            where.add('owner_conversation_id = %s', request.owner_conversation_id)
        if request.HasField('owner_task_id'):
            where.add('owner_task_id = %s', request.owner_task_id)
        return self._records(
            'conversations',
            where,
            after_id=request.after_id if request.HasField('after_id') else None,
            descending=request.order == _DESCENDING,
            room=room,
        )

    @override
    def scan_entries(
        self, request: session_store_pb2.ScanEntriesRequest, room: storage.Room
    ) -> storage.Page[session_store_pb2.Entry]:
        where = _Where(self._analysis_id)
        if request.HasField('conversation_id'):
            where.add('conversation_id = %s', request.conversation_id)
        if request.HasField('min_id'):
            where.add('id >= %s', request.min_id)
        if request.HasField('max_id'):
            where.add('id <= %s', request.max_id)
        if request.head_markers_only:
            where.add('head IS NOT NULL')
        page = self._page(
            'entries',
            ['record', 'commit_seq'],
            size='octet_length(record)',
            where=where,
            room=room,
            descending=request.order == _DESCENDING,
        )
        entries = [session_store_pb2.Entry(record=record, commit_seq=commit_seq) for record, commit_seq in page.rows]
        return storage.Page(rows=entries, more=page.more, bytes=page.bytes)

    @override
    def scan_tasks(self, request: session_store_pb2.ScanTasksRequest, room: storage.Room) -> storage.Page[str]:
        where = _Where(self._analysis_id)
        if request.HasField('conversation_id'):
            where.add('conversation_id = %s', request.conversation_id)
        if request.HasField('kind'):
            where.add('kind = %s', request.kind)
        if request.HasField('status'):
            where.add('status = %s', request.status)
        if request.HasField('abort_requested'):
            where.add('abort_requested = %s', request.abort_requested)
        if request.HasField('background'):
            where.add('background = %s', request.background)
        return self._records(
            'tasks',
            where,
            after_id=request.after_id if request.HasField('after_id') else None,
            descending=request.order == _DESCENDING,
            room=room,
        )

    @override
    def tasks_of_kind(self, kind: str, statuses: Sequence[str]) -> list[str]:
        rows = self._all(
            'SELECT record FROM session_store.tasks'
            ' WHERE analysis_id = %s AND kind = %s AND status = ANY(%s::text[]) ORDER BY id',
            (self._analysis_id, kind, list(statuses)),
        )
        return [record for (record,) in rows]

    @override
    def scan_submissions(
        self, request: session_store_pb2.ScanSubmissionsRequest, room: storage.Room
    ) -> storage.Page[str]:
        where = _Where(self._analysis_id)
        if request.HasField('conversation_id'):
            where.add('conversation_id = %s', request.conversation_id)
        if request.HasField('status'):
            where.add('status = %s', request.status)
        if request.HasField('request_id'):
            where.add('request_id = %s', request.request_id)
        return self._records(
            'submissions',
            where,
            after_id=request.after_id if request.HasField('after_id') else None,
            descending=request.order == _DESCENDING,
            room=room,
        )

    @override
    def scan_documents(self, request: session_store_pb2.ScanDocumentsRequest, room: storage.Room) -> storage.Page[str]:
        where = _Where(self._analysis_id)
        where.add('scope_kind = %s AND owner_id = %s', *_scope(request.scope))
        if request.HasField('kind'):
            where.add('kind = %s', request.kind)
        where.add_point(request.at_seq if request.HasField('at_seq') else None)
        return self._records(
            'documents',
            where,
            after_id=request.after_id if request.HasField('after_id') else None,
            descending=False,
            room=room,
        )

    @override
    def find_document(
        self, address: session_store_pb2.DocumentAddress, at_seq: int | None
    ) -> storage.StoredDocument | None:
        where = _Where(self._analysis_id)
        where.add('kind = %s AND scope_kind = %s AND owner_id = %s AND key_value = %s', *_address(address))
        where.add_point(at_seq)
        row = self._one(
            f'SELECT id, record FROM session_store.documents WHERE {where} ORDER BY created_seq DESC LIMIT 1',  # noqa: S608 — fragments of this module
            where.params,
        )
        return None if row is None else storage.StoredDocument(id=row[0], record=row[1])

    @override
    def current_documents(
        self, addresses: Sequence[session_store_pb2.DocumentAddress]
    ) -> list[storage.StoredDocument | None]:
        if not addresses:
            return []
        wanted = ', '.join([_WANTED_ADDRESS] * len(addresses))
        params: list[object] = []
        for position, address in enumerate(addresses):
            params.extend((position, *_address(address)))
        # The documents_current index allows one document that is not retired for an address.
        rows = self._all(
            'SELECT wanted.position, documents.id, documents.record'  # noqa: S608 — fragments of this module
            f' FROM (VALUES {wanted}) AS wanted (position, kind, scope_kind, owner_id, key_value)'
            ' JOIN session_store.documents AS documents ON documents.analysis_id = %s'
            ' AND documents.kind = wanted.kind AND documents.scope_kind = wanted.scope_kind'
            ' AND documents.owner_id = wanted.owner_id AND documents.key_value = wanted.key_value'
            ' AND documents.retired_seq IS NULL',
            (*params, self._analysis_id),
        )
        found = {
            position: storage.StoredDocument(id=document_id, record=record) for position, document_id, record in rows
        }
        return [found.get(position) for position in range(len(addresses))]

    @override
    def document(self, document_id: int) -> str | None:
        row = self._one(
            'SELECT record FROM session_store.documents WHERE analysis_id = %s AND id = %s',
            (self._analysis_id, document_id),
        )
        return None if row is None else row[0]

    @override
    def newest_revisions(self, document_ids: Sequence[int], at_seq: int | None) -> dict[int, storage.NewestRevisions]:
        if not document_ids:
            return {}
        up_to = '' if at_seq is None else ' AND seq <= %s'
        point = () if at_seq is None else (at_seq,)
        newest_seq = (
            '(SELECT max(seq) FROM session_store.document_revisions'  # noqa: S608 — fragments of this module
            f' WHERE analysis_id = %s AND document_id = wanted.id{up_to}'
        )
        rows = self._all(
            f"SELECT wanted.id, {newest_seq} AND kind = 'base'), {newest_seq})"  # noqa: S608 — fragments of this module
            ' FROM unnest(%s::bigint[]) AS wanted (id)',
            (self._analysis_id, *point, self._analysis_id, *point, list(document_ids)),
        )
        return {document_id: storage.NewestRevisions(base_seq=base_seq, seq=seq) for document_id, base_seq, seq in rows}

    @override
    def revisions(
        self, document_id: int, *, from_seq: int, at_seq: int | None, room: storage.Room
    ) -> storage.Page[session_store_pb2.DocumentRevision]:
        where = _Where(self._analysis_id)
        where.add('document_id = %s AND seq >= %s', document_id, from_seq)
        if at_seq is not None:
            where.add('seq <= %s', at_seq)
        page = self._page(
            'document_revisions',
            ['seq', 'kind', 'version', 'content'],
            size='octet_length(content)',
            where=where,
            room=room,
            order_by='seq',
        )
        revisions = [
            session_store_pb2.DocumentRevision(seq=seq, kind=_REVISIONS[kind], version=version, content=content)
            for seq, kind, version, content in page.rows
        ]
        return storage.Page(rows=revisions, more=page.more, bytes=page.bytes)

    @override
    def taken_ids(self, ids: Sequence[int]) -> dict[int, session_store_pb2.RecordKind]:
        if not ids:
            return {}
        rows = self._all(
            'SELECT id, record_type FROM session_store.record_ids WHERE analysis_id = %s AND id = ANY(%s::bigint[])',
            (self._analysis_id, list(ids)),
        )
        return {record_id: _RECORD_KINDS[record_type] for record_id, record_type in rows}

    @override
    def stored_documents(
        self, document_ids: Sequence[int]
    ) -> list[session_store_pb2.ReadCommitStateResponse.StoredDocument]:
        if not document_ids:
            return []
        rows = self._all(
            'SELECT documents.record, (SELECT revisions.version FROM session_store.document_revisions AS revisions'
            ' WHERE revisions.analysis_id = documents.analysis_id AND revisions.document_id = documents.id'
            ' ORDER BY revisions.seq DESC LIMIT 1)'
            ' FROM session_store.documents AS documents'
            ' WHERE documents.analysis_id = %s AND documents.id = ANY(%s::bigint[]) ORDER BY documents.id',
            (self._analysis_id, list(document_ids)),
        )
        return [
            session_store_pb2.ReadCommitStateResponse.StoredDocument(record=record, latest_version=latest_version)
            for record, latest_version in rows
        ]

    @override
    def update_session(self, row: storage.SessionRow) -> None:
        self._run(_UPDATE_SESSION, (*_session_values(row), self._analysis_id))
        self.hold(row)

    @override
    def insert_inbound(
        self, request_id: str, message: session_store_pb2.InboundMessage, appended_at: datetime.datetime
    ) -> None:
        self._run(
            'INSERT INTO session_store.inbound_messages'
            ' (analysis_id, request_id, kind, text, model_id, effort, appended_at) VALUES (%s, %s, %s, %s, %s, %s, %s)',
            (self._analysis_id, request_id, *_inbound_values(message), appended_at),
        )

    @override
    def acknowledge_inbound(self, request_id: str, acked_at: datetime.datetime, failure: str | None) -> None:
        self._run(
            'UPDATE session_store.inbound_messages SET acked_at = %s, failure = %s'
            ' WHERE analysis_id = %s AND request_id = %s',
            (acked_at, failure, self._analysis_id, request_id),
        )

    @override
    def take_id(self, record_id: int, kind: session_store_pb2.RecordKind) -> bool:
        stored = self._run(
            'INSERT INTO session_store.record_ids (analysis_id, id, record_type) VALUES (%s, %s, %s)'
            ' ON CONFLICT (analysis_id, id) DO NOTHING',
            (self._analysis_id, record_id, _RECORD_TYPES[kind]),
        )
        return stored == 1

    @override
    def insert_conversation(self, row: session_store_pb2.ConversationRow) -> None:
        owner = row.owner if row.HasField('owner') else None
        self._run(
            'INSERT INTO session_store.conversations (analysis_id, id, owner_conversation_id, owner_task_id, record)'
            ' VALUES (%s, %s, %s, %s, %s)',
            (
                self._analysis_id,
                row.id,
                None if owner is None else owner.conversation_id,
                None if owner is None else owner.task_id,
                row.record,
            ),
        )

    @override
    def insert_entry(self, row: session_store_pb2.EntryRow) -> None:
        self._run(
            'INSERT INTO session_store.entries (analysis_id, id, conversation_id, head, commit_seq, record)'
            ' VALUES (%s, %s, %s, %s, %s, %s)',
            (
                self._analysis_id,
                row.id,
                row.conversation_id,
                row.head if row.HasField('head') else None,
                row.commit_seq,
                row.record,
            ),
        )

    @override
    def insert_task(self, row: session_store_pb2.TaskRow) -> None:
        self._run(
            'INSERT INTO session_store.tasks'
            ' (analysis_id, id, conversation_id, kind, status, abort_requested, background, record)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
            (
                self._analysis_id,
                row.id,
                row.conversation_id,
                row.kind,
                row.status,
                row.abort_requested,
                row.background,
                row.record,
            ),
        )

    @override
    def replace_task(self, row: session_store_pb2.TaskRow) -> None:
        self._run(
            'UPDATE session_store.tasks SET conversation_id = %s, kind = %s, status = %s, abort_requested = %s,'
            ' background = %s, record = %s WHERE analysis_id = %s AND id = %s',
            (
                row.conversation_id,
                row.kind,
                row.status,
                row.abort_requested,
                row.background,
                row.record,
                self._analysis_id,
                row.id,
            ),
        )

    @override
    def insert_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        self._run(
            'INSERT INTO session_store.submissions (analysis_id, id, conversation_id, request_id, status, record)'
            ' VALUES (%s, %s, %s, %s, %s, %s)',
            (
                self._analysis_id,
                row.id,
                row.conversation_id,
                row.request_id if row.HasField('request_id') else None,
                row.status,
                row.record,
            ),
        )

    @override
    def replace_submission(self, row: session_store_pb2.SubmissionRow) -> None:
        self._run(
            'UPDATE session_store.submissions SET conversation_id = %s, request_id = %s, status = %s, record = %s'
            ' WHERE analysis_id = %s AND id = %s',
            (
                row.conversation_id,
                row.request_id if row.HasField('request_id') else None,
                row.status,
                row.record,
                self._analysis_id,
                row.id,
            ),
        )

    @override
    def insert_document(self, row: session_store_pb2.DocumentRow) -> bool:
        stored = self._run(
            'INSERT INTO session_store.documents'
            ' (analysis_id, id, kind, scope_kind, owner_id, key_value, created_seq, retired_seq, record)'
            ' VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)'
            ' ON CONFLICT (analysis_id, kind, scope_kind, owner_id, key_value) WHERE retired_seq IS NULL DO NOTHING',
            (
                self._analysis_id,
                row.id,
                *_address(row.address),
                row.created_seq,
                row.retired_seq if row.HasField('retired_seq') else None,
                row.record,
            ),
        )
        return stored == 1

    @override
    def retire_document(self, retirement: session_store_pb2.DocumentRetirement) -> bool:
        retired = self._run(
            'UPDATE session_store.documents SET retired_seq = %s, record = %s'
            ' WHERE analysis_id = %s AND id = %s AND retired_seq IS NULL',
            (retirement.retired_seq, retirement.record, self._analysis_id, retirement.id),
        )
        return retired == 1

    @override
    def delete_document_revisions(self, document_id: int) -> None:
        self._run(
            'DELETE FROM session_store.document_revisions WHERE analysis_id = %s AND document_id = %s',
            (self._analysis_id, document_id),
        )

    @override
    def insert_document_revision(self, row: session_store_pb2.DocumentRevisionRow) -> bool:
        revision = row.revision
        stored = self._run(
            'INSERT INTO session_store.document_revisions (analysis_id, document_id, seq, kind, version, content)'
            ' VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (analysis_id, document_id, seq) DO NOTHING',
            (
                self._analysis_id,
                row.document_id,
                revision.seq,
                _REVISION_KINDS[revision.kind],
                revision.version,
                revision.content,
            ),
        )
        return stored == 1
