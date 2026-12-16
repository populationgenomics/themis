"""What the `session_store` schema keeps, refuses and deletes, and what its login may do in it.

The session store's service relies on each of these without checking it again: the cascade from an Analysis,
the uniqueness that makes a request id idempotent, the columns that hold what the contract carries, and the
grants that bound its own login. Docker-gated, like every other test here that needs a server.
"""

from __future__ import annotations

import contextlib
import pathlib
from collections.abc import Iterator

import pg8000.dbapi
import pytest
import testcontainers.postgres

from themis.migrate import cloudsql, migrate
from themis.testing import postgres as postgres_db

_MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parents[1] / 'migrations'

_LOGIN = 'themis-session-store@example.iam'
# GRANT needs its grantee to exist; in the deploy these are Cloud SQL IAM users.
_DB_USERS = {
    'AUTH_DB_USER': 'themis-auth@example.iam',
    'WEB_DB_USER': 'themis-web@example.iam',
    'INGEST_DB_USER': 'themis-ingest@example.iam',
    'EVIDENCE_DB_USER': 'themis-evidence@example.iam',
    'SESSION_STORE_DB_USER': _LOGIN,
}

# One row in every table of the schema. The first three statements take the Analysis id, the others the
# Analysis id and then the payload.
_ROWS_WITHOUT_A_PAYLOAD = (
    'INSERT INTO session_store.sessions (analysis_id) VALUES (%s)',
    (
        'INSERT INTO session_store.inbound_messages (analysis_id, request_id, kind, text)'
        " VALUES (%s, 'request-1', 'steer', 'Look at the second variant.')"
    ),
    (
        'INSERT INTO session_store.record_ids (analysis_id, id, record_type)'
        " SELECT %s, id, record_type FROM (VALUES (1, 'conversation'), (2, 'entry'), (3, 'task'), (4, 'submission'),"
        " (5, 'document')) AS taken (id, record_type)"
    ),
)
_ROWS_WITH_A_PAYLOAD = (
    'INSERT INTO session_store.conversations (analysis_id, id, record) VALUES (%s, 1, %s)',
    'INSERT INTO session_store.entries (analysis_id, id, conversation_id, commit_seq, record) VALUES (%s, 2, 1, 1, %s)',
    (
        'INSERT INTO session_store.tasks (analysis_id, id, conversation_id, kind, status, abort_requested, background,'
        " record) VALUES (%s, 3, 1, 'turn', 'running', false, false, %s)"
    ),
    (
        'INSERT INTO session_store.submissions (analysis_id, id, conversation_id, request_id, status, record)'
        " VALUES (%s, 4, 1, 'request-0', 'done', %s)"
    ),
    (
        'INSERT INTO session_store.documents (analysis_id, id, kind, key_value, scope_kind, owner_id, created_seq,'
        " record) VALUES (%s, 5, 'pi.live', '', 'conversation', 1, 1, %s)"
    ),
    (
        'INSERT INTO session_store.document_revisions (analysis_id, document_id, seq, kind, version, content)'
        " VALUES (%s, 5, 1, 'base', 1, %s)"
    ),
)


@pytest.fixture(scope='module')
def server(postgres_image: str) -> Iterator[testcontainers.postgres.PostgresContainer]:
    """A throwaway Postgres carrying every committed migration."""
    with postgres_db.container(postgres_image) as postgres:
        with contextlib.closing(_dial(postgres)) as conn:
            with contextlib.closing(conn.cursor()) as cursor:
                for login in _DB_USERS.values():
                    cursor.execute(f'CREATE ROLE "{login}"')
            conn.commit()
            migrate.run(migrate.discover(_MIGRATIONS_DIR), cloudsql.CloudSqlLedger(conn), substitutions=_DB_USERS)
        yield postgres


@pytest.fixture
def cursor(server: testcontainers.postgres.PostgresContainer) -> Iterator[pg8000.dbapi.Cursor]:
    """A cursor of the tables' owner, in a transaction that is rolled back when the test ends."""
    with contextlib.closing(_dial(server)) as conn:
        try:
            with contextlib.closing(conn.cursor()) as cursor:
                yield cursor
        finally:
            conn.rollback()


def _dial(postgres: testcontainers.postgres.PostgresContainer) -> pg8000.dbapi.Connection:
    return pg8000.dbapi.connect(
        user=postgres.username,
        password=postgres.password,
        host=postgres.get_container_host_ip(),
        port=int(postgres.get_exposed_port(5432)),
        database=postgres.dbname,
    )


def _store_an_analysis(cursor: pg8000.dbapi.Cursor, analysis_id: str) -> None:
    """Store an Analysis as the web tier does: its row, and the row that its session token resolves through."""
    cursor.execute(
        'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
        (analysis_id, f'sesn_{analysis_id}', 'validation', b'', 'someone@example.org'),
    )
    cursor.execute(
        'INSERT INTO session_context (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask)'
        " VALUES (%s, 'validation', %s, '{}', '')",
        (analysis_id.ljust(64, '0'), analysis_id),
    )


def _take_an_id(cursor: pg8000.dbapi.Cursor, analysis_id: str, record_id: int, record_type: str) -> None:
    cursor.execute(
        'INSERT INTO session_store.record_ids (analysis_id, id, record_type) VALUES (%s, %s, %s)',
        (analysis_id, record_id, record_type),
    )


def _store_a_session(cursor: pg8000.dbapi.Cursor, analysis_id: str, *, payload: str = '{}') -> None:
    """Store one row in every table of the schema for an Analysis, as the role the cursor acts as."""
    for statement in _ROWS_WITHOUT_A_PAYLOAD:
        cursor.execute(statement, (analysis_id,))
    for statement in _ROWS_WITH_A_PAYLOAD:
        cursor.execute(statement, (analysis_id, payload))


def _act_as_the_login(cursor: pg8000.dbapi.Cursor) -> None:
    cursor.execute(f'SET ROLE "{_LOGIN}"')


def _act_as_the_owner(cursor: pg8000.dbapi.Cursor) -> None:
    cursor.execute('RESET ROLE')


def _tables(cursor: pg8000.dbapi.Cursor) -> set[str]:
    cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'session_store'")
    return {row[0] for row in cursor.fetchall()}


def _tables_holding(cursor: pg8000.dbapi.Cursor, analysis_id: str) -> set[str]:
    """The tables of the schema that hold at least one row of an Analysis."""
    holding = set()
    for table in _tables(cursor):
        cursor.execute(
            f'SELECT EXISTS (SELECT FROM session_store.{table} WHERE analysis_id = %s)',  # noqa: S608 - names from the catalog
            (analysis_id,),
        )
        if cursor.fetchall()[0][0]:
            holding.add(table)
    return holding


def test_deleting_an_analysis_deletes_its_rows_in_every_table(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_erased')
    _store_an_analysis(cursor, 'an_kept')
    _store_a_session(cursor, 'an_erased')
    _store_a_session(cursor, 'an_kept')
    every_table = _tables(cursor)
    assert every_table, 'the schema has no table'
    assert _tables_holding(cursor, 'an_erased') == every_table, 'a table of the schema has no row to delete'

    # session_context refers to the Analysis without a cascade, so an erasure deletes that row first
    cursor.execute("DELETE FROM session_context WHERE analysis_id = 'an_erased'")
    cursor.execute("DELETE FROM analyses WHERE id = 'an_erased'")

    assert _tables_holding(cursor, 'an_erased') == set()
    assert _tables_holding(cursor, 'an_kept') == every_table


def test_only_the_login_of_the_session_store_has_a_right_on_the_schema(cursor: pg8000.dbapi.Cursor) -> None:
    cursor.execute(
        "SELECT rolname FROM pg_roles WHERE rolname LIKE '%@example.iam'"
        " AND has_schema_privilege(rolname, 'session_store', 'USAGE, CREATE')"
    )
    assert list(cursor.fetchall()) == [['themis-session-store@example.iam']]


def test_the_login_can_store_a_row_in_every_table(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _act_as_the_login(cursor)
    _store_a_session(cursor, 'an_first')
    _act_as_the_owner(cursor)
    assert _tables_holding(cursor, 'an_first') == _tables(cursor)


@pytest.mark.parametrize(
    'change',
    [
        "UPDATE session_store.sessions SET lease_epoch = 1, lease_holder = 'execution-1', next_seq = 2",
        "UPDATE session_store.inbound_messages SET acked_at = now(), failure = 'unknown model'",
        (
            'INSERT INTO session_store.tasks (analysis_id, id, conversation_id, kind, status, abort_requested,'
            " background, record) VALUES ('an_first', 3, 1, 'turn', 'terminal', false, false, '{}')"
            ' ON CONFLICT (analysis_id, id) DO UPDATE SET status = excluded.status, record = excluded.record'
        ),
        (
            'INSERT INTO session_store.submissions (analysis_id, id, conversation_id, status, record)'
            " VALUES ('an_first', 4, 1, 'placed', '{}')"
            ' ON CONFLICT (analysis_id, id) DO UPDATE SET status = excluded.status, record = excluded.record'
        ),
        "UPDATE session_store.documents SET retired_seq = 2, record = '{}' WHERE retired_seq IS NULL",
        'DELETE FROM session_store.document_revisions WHERE document_id = 5',
        'SELECT analysis_id FROM session_store.sessions FOR UPDATE',
    ],
)
def test_the_login_can_make_each_change_of_a_stored_row_that_an_rpc_makes(
    cursor: pg8000.dbapi.Cursor, change: str
) -> None:
    _store_an_analysis(cursor, 'an_first')
    _act_as_the_login(cursor)
    _store_a_session(cursor, 'an_first')
    cursor.execute(change)
    assert cursor.rowcount == 1


@pytest.mark.parametrize(
    'change',
    [
        "UPDATE session_store.entries SET record = '{}'",
        'DELETE FROM session_store.entries',
        "UPDATE session_store.conversations SET record = '{}'",
        'DELETE FROM session_store.conversations',
        "UPDATE session_store.record_ids SET record_type = 'task'",
        'DELETE FROM session_store.record_ids',
        "UPDATE session_store.inbound_messages SET text = 'Stop.'",
        'DELETE FROM session_store.inbound_messages',
        "UPDATE session_store.documents SET kind = 'pi.inbox'",
        'DELETE FROM session_store.documents',
        'DELETE FROM session_store.tasks',
        'DELETE FROM session_store.submissions',
        'DELETE FROM session_store.sessions',
    ],
)
def test_the_login_is_refused_a_change_of_a_stored_row_that_no_rpc_makes(
    cursor: pg8000.dbapi.Cursor, change: str
) -> None:
    _store_an_analysis(cursor, 'an_first')
    _act_as_the_login(cursor)
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='permission denied for table'):
        cursor.execute(change)


def test_the_login_reads_the_session_id_of_an_analysis(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _act_as_the_login(cursor)
    cursor.execute("SELECT session_id FROM analyses WHERE id = 'an_first'")
    assert list(cursor.fetchall()) == [['sesn_an_first']]


@pytest.mark.parametrize(
    'statement',
    [
        "SELECT inputs FROM analyses WHERE id = 'an_first'",
        "UPDATE analyses SET session_id = 'sesn_other' WHERE id = 'an_first'",
        "DELETE FROM analyses WHERE id = 'an_first'",
    ],
)
def test_the_login_reaches_nothing_else_of_an_analysis(cursor: pg8000.dbapi.Cursor, statement: str) -> None:
    _store_an_analysis(cursor, 'an_first')
    _act_as_the_login(cursor)
    with pytest.raises(pg8000.dbapi.DatabaseError, match='permission denied for table analyses'):
        cursor.execute(statement)


def test_a_payload_with_an_escaped_nul_is_read_back_unchanged(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first', payload='{"output":"ELF\\u0000\\u0001"}')
    cursor.execute(
        "SELECT 'conversations', record FROM session_store.conversations"
        " UNION ALL SELECT 'entries', record FROM session_store.entries"
        " UNION ALL SELECT 'tasks', record FROM session_store.tasks"
        " UNION ALL SELECT 'submissions', record FROM session_store.submissions"
        " UNION ALL SELECT 'documents', record FROM session_store.documents"
        " UNION ALL SELECT 'document_revisions', content FROM session_store.document_revisions"
    )
    assert dict(cursor.fetchall()) == {
        'conversations': '{"output":"ELF\\u0000\\u0001"}',
        'entries': '{"output":"ELF\\u0000\\u0001"}',
        'tasks': '{"output":"ELF\\u0000\\u0001"}',
        'submissions': '{"output":"ELF\\u0000\\u0001"}',
        'documents': '{"output":"ELF\\u0000\\u0001"}',
        'document_revisions': '{"output":"ELF\\u0000\\u0001"}',
    }


def test_the_largest_id_and_sequence_number_of_the_contract_are_read_back_unchanged(
    cursor: pg8000.dbapi.Cursor,
) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first')")
    _take_an_id(cursor, 'an_first', 9007199254740991, 'entry')
    # 2^53 - 1, the largest id and sequence number of the contract, in an entry's four columns
    cursor.execute(
        'INSERT INTO session_store.entries (analysis_id, id, conversation_id, head, commit_seq, record)'
        " VALUES ('an_first', 9007199254740991, 9007199254740990, 9007199254740989, 9007199254740988, '{}')"
    )
    cursor.execute('SELECT id, conversation_id, head, commit_seq FROM session_store.entries')
    assert list(cursor.fetchall()) == [[9007199254740991, 9007199254740990, 9007199254740989, 9007199254740988]]


def test_the_id_counter_holds_the_value_above_the_largest_id(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id, next_id) VALUES ('an_first', 9007199254740992)")
    cursor.execute('SELECT next_id FROM session_store.sessions')
    assert list(cursor.fetchall()) == [[9007199254740992]]


def test_the_largest_storage_format_and_revision_version_of_the_contract_are_read_back_unchanged(
    cursor: pg8000.dbapi.Cursor,
) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    # the contract bounds both at 2^31 - 1
    cursor.execute(
        "UPDATE session_store.sessions SET lease_epoch = 1, lease_holder = 'execution-1', storage_format = 2147483647"
    )
    cursor.execute('UPDATE session_store.document_revisions SET version = 2147483647')
    cursor.execute(
        'SELECT storage_format, version FROM session_store.sessions JOIN session_store.document_revisions'
        ' USING (analysis_id)'
    )
    assert list(cursor.fetchall()) == [[2147483647, 2147483647]]


def test_every_whole_number_of_the_schema_is_64_bit_but_a_format_a_version_and_a_count(
    cursor: pg8000.dbapi.Cursor,
) -> None:
    # Ids, sequence numbers and epochs reach 2^53. A narrower column is one of the three that the contract
    # bounds below 2^31, or it is a defect.
    cursor.execute(
        'SELECT table_name, column_name FROM information_schema.columns'
        " WHERE table_schema = 'session_store' AND data_type IN ('smallint', 'integer')"
    )
    assert sorted(cursor.fetchall()) == [
        ['document_revisions', 'version'],
        ['sessions', 'starts_without_progress'],
        ['sessions', 'storage_format'],
    ]


def test_a_new_session_starts_with_the_counters_of_an_empty_storage(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first')")
    cursor.execute('SELECT next_id, next_seq, lease_epoch FROM session_store.sessions')
    assert list(cursor.fetchall()) == [[2, 1, 0]]


def test_a_second_inbound_message_with_a_request_id_of_its_session_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first')")
    cursor.execute(
        'INSERT INTO session_store.inbound_messages (analysis_id, request_id, kind, text)'
        " VALUES ('an_first', 'request-7', 'steer', 'Look at the second variant.')"
    )
    with pytest.raises(pg8000.dbapi.DatabaseError, match='inbound_messages_analysis_id_request_id_key'):
        cursor.execute(
            'INSERT INTO session_store.inbound_messages (analysis_id, request_id, kind)'
            " VALUES ('an_first', 'request-7', 'interrupt')"
        )


def test_two_sessions_can_each_hold_an_inbound_message_with_the_same_request_id(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_an_analysis(cursor, 'an_second')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first'), ('an_second')")
    cursor.execute(
        'INSERT INTO session_store.inbound_messages (analysis_id, request_id, kind)'
        " VALUES ('an_first', 'request-7', 'interrupt'), ('an_second', 'request-7', 'interrupt')"
    )
    cursor.execute("SELECT analysis_id FROM session_store.inbound_messages WHERE request_id = 'request-7'")
    assert sorted(cursor.fetchall()) == [['an_first'], ['an_second']]


def test_a_second_document_at_an_address_whose_document_is_not_retired_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    _take_an_id(cursor, 'an_first', 6, 'document')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='documents_current'):
        cursor.execute(
            'INSERT INTO session_store.documents (analysis_id, id, kind, key_value, scope_kind, owner_id, created_seq,'
            " record) VALUES ('an_first', 6, 'pi.live', '', 'conversation', 1, 2, '{}')"
        )


def test_a_document_is_stored_at_an_address_whose_document_is_retired(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    cursor.execute('UPDATE session_store.documents SET retired_seq = 2 WHERE id = 5')
    _take_an_id(cursor, 'an_first', 6, 'document')
    cursor.execute(
        'INSERT INTO session_store.documents (analysis_id, id, kind, key_value, scope_kind, owner_id, created_seq,'
        " record) VALUES ('an_first', 6, 'pi.live', '', 'conversation', 1, 2, '{}')"
    )
    cursor.execute("SELECT id FROM session_store.documents WHERE kind = 'pi.live' AND retired_seq IS NULL")
    assert list(cursor.fetchall()) == [[6]]


def test_a_document_with_a_key_does_not_take_the_address_of_the_one_without(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    _take_an_id(cursor, 'an_first', 6, 'document')
    cursor.execute(
        'INSERT INTO session_store.documents (analysis_id, id, kind, key_value, scope_kind, owner_id, created_seq,'
        " record) VALUES ('an_first', 6, 'pi.live', 'call-1', 'conversation', 1, 2, '{}')"
    )
    cursor.execute('SELECT id, key_value FROM session_store.documents WHERE retired_seq IS NULL ORDER BY id')
    assert list(cursor.fetchall()) == [[5, ''], [6, 'call-1']]


def test_a_revision_of_a_document_that_is_not_stored_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='document_revisions_analysis_id_document_id_fkey'):
        cursor.execute(
            'INSERT INTO session_store.document_revisions (analysis_id, document_id, seq, kind, version, content)'
            " VALUES ('an_first', 6, 2, 'base', 1, '{}')"
        )


def test_a_second_revision_of_a_document_at_a_sequence_number_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='document_revisions_pkey'):
        cursor.execute(
            'INSERT INTO session_store.document_revisions (analysis_id, document_id, seq, kind, version, content)'
            " VALUES ('an_first', 5, 1, 'delta', 1, '[]')"
        )


def test_an_id_of_a_session_is_taken_once(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='record_ids_pkey'):
        _take_an_id(cursor, 'an_first', 2, 'task')


def test_a_task_under_the_id_of_an_entry_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first')")
    _take_an_id(cursor, 'an_first', 2, 'entry')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='tasks_analysis_id_id_record_type_fkey'):
        cursor.execute(
            'INSERT INTO session_store.tasks (analysis_id, id, conversation_id, kind, status, abort_requested,'
            " background, record) VALUES ('an_first', 2, 1, 'turn', 'running', false, false, '{}')"
        )


def test_a_record_whose_id_is_not_taken_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    cursor.execute("INSERT INTO session_store.sessions (analysis_id) VALUES ('an_first')")
    with pytest.raises(pg8000.dbapi.DatabaseError, match='entries_analysis_id_id_record_type_fkey'):
        cursor.execute(
            'INSERT INTO session_store.entries (analysis_id, id, conversation_id, commit_seq, record)'
            " VALUES ('an_first', 2, 1, 1, '{}')"
        )


@pytest.mark.parametrize(
    'change',
    [
        "UPDATE session_store.sessions SET last_commit_token = repeat('x', 64)",
        "UPDATE session_store.inbound_messages SET request_id = repeat('x', 512)",
        "UPDATE session_store.tasks SET kind = repeat('x', 256)",
        "UPDATE session_store.tasks SET status = repeat('x', 64)",
        "UPDATE session_store.submissions SET request_id = repeat('x', 512)",
        "UPDATE session_store.submissions SET status = repeat('x', 64)",
        "UPDATE session_store.documents SET kind = repeat('x', 256)",
        "UPDATE session_store.documents SET key_value = repeat('x', 1024)",
    ],
)
def test_a_text_of_the_length_that_the_contract_allows_is_stored(cursor: pg8000.dbapi.Cursor, change: str) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    cursor.execute(change)
    assert cursor.rowcount == 1


@pytest.mark.parametrize(
    'change',
    [
        "UPDATE session_store.sessions SET last_commit_token = repeat('x', 65)",
        "UPDATE session_store.inbound_messages SET request_id = repeat('x', 513)",
        "UPDATE session_store.tasks SET kind = repeat('x', 257)",
        "UPDATE session_store.tasks SET status = repeat('x', 65)",
        "UPDATE session_store.submissions SET request_id = repeat('x', 513)",
        "UPDATE session_store.submissions SET status = repeat('x', 65)",
        "UPDATE session_store.documents SET kind = repeat('x', 257)",
        "UPDATE session_store.documents SET key_value = repeat('x', 1025)",
    ],
)
def test_a_text_one_byte_longer_than_the_contract_allows_is_refused(cursor: pg8000.dbapi.Cursor, change: str) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='violates check constraint'):
        cursor.execute(change)


@pytest.mark.parametrize(
    'change',
    [
        # 64 characters, which is the bound of a commit token and of a status, in 128 bytes
        "UPDATE session_store.sessions SET last_commit_token = repeat('é', 64)",
        "UPDATE session_store.tasks SET status = repeat('é', 64)",
    ],
)
def test_the_bound_of_a_text_counts_bytes(cursor: pg8000.dbapi.Cursor, change: str) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='violates check constraint'):
        cursor.execute(change)


def test_an_empty_commit_token_is_refused(cursor: pg8000.dbapi.Cursor) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='violates check constraint'):
        cursor.execute("UPDATE session_store.sessions SET last_commit_token = ''")


@pytest.mark.parametrize(
    'row',
    [
        # a lease that expires and has no holder
        'UPDATE session_store.sessions SET lease_expires_at = now()',
        # a holder without a grant, and a grant without a holder
        "UPDATE session_store.sessions SET lease_holder = 'execution-1'",
        'UPDATE session_store.sessions SET lease_epoch = 1',
        # half of an outcome
        "UPDATE session_store.sessions SET outcome_kind = 'START_FAILED'",
        "UPDATE session_store.sessions SET outcome_kind = 'CRASHED', outcome_detail = 'out of memory'",
        # a failure reason on a message that is unread
        "UPDATE session_store.inbound_messages SET failure = 'unknown model'",
        # a kickoff without a model, a steer with one, an interrupt with a text, a steer without one
        "UPDATE session_store.inbound_messages SET kind = 'kickoff'",
        "UPDATE session_store.inbound_messages SET model_id = 'mock-model'",
        "UPDATE session_store.inbound_messages SET kind = 'interrupt'",
        'UPDATE session_store.inbound_messages SET text = NULL',
        "UPDATE session_store.inbound_messages SET effort = 'high'",
        # an owner that names a task and no conversation
        'UPDATE session_store.conversations SET owner_task_id = 3',
        # a document of the session that has an owner
        "UPDATE session_store.documents SET scope_kind = 'session'",
        # a task that states another kind of record
        "UPDATE session_store.tasks SET record_type = 'entry'",
    ],
)
def test_a_row_whose_columns_contradict_each_other_is_refused(cursor: pg8000.dbapi.Cursor, row: str) -> None:
    _store_an_analysis(cursor, 'an_first')
    _store_a_session(cursor, 'an_first')
    with pytest.raises(pg8000.dbapi.DatabaseError, match='violates check constraint'):
        cursor.execute(row)
