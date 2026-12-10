"""`0021_session_scope` gives every session row the empty list of families.

The test seeds sessions under the schema as it stands before `0021`, where a session row has no such
column, then runs `0021` over them. Docker-gated, like every other test here that needs a server.
"""

from __future__ import annotations

import contextlib
import pathlib
from collections.abc import Iterator

import pg8000.dbapi
import pytest

from themis.migrate import cloudsql, migrate
from themis.testing import postgres as postgres_db

_MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parents[1] / 'migrations'
_SESSION_SCOPE = 'session_scope'

# GRANT needs its grantee to exist; in the deploy these are Cloud SQL IAM users.
_DB_USERS = {
    'AUTH_DB_USER': 'themis-auth@example.iam',
    'WEB_DB_USER': 'themis-web@example.iam',
    'INGEST_DB_USER': 'themis-ingest@example.iam',
    'EVIDENCE_DB_USER': 'themis-evidence@example.iam',
}


class _Database:
    """A throwaway Postgres migrated to just before `0021`, applying it on request."""

    def __init__(self, conn: pg8000.dbapi.Connection) -> None:
        self.conn = conn
        self._ledger = cloudsql.CloudSqlLedger(conn)
        self._migrations = migrate.discover(_MIGRATIONS_DIR)
        version = self._version()
        migrate.run([m for m in self._migrations if m.version < version], self._ledger, substitutions=_DB_USERS)

    def _version(self) -> int:
        return next(m.version for m in self._migrations if m.name == _SESSION_SCOPE)

    def add_the_scope(self) -> None:
        version = self._version()
        migrate.run([m for m in self._migrations if m.version <= version], self._ledger, substitutions=_DB_USERS)

    def store_a_session(self, analysis_id: str) -> None:
        with contextlib.closing(self.conn.cursor()) as cursor:
            cursor.execute(
                'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
                (analysis_id, f'sesn_{analysis_id}', 'validation', b'', 'someone@example.org'),
            )
            cursor.execute(
                "INSERT INTO session_context (token_hash, project_id, analysis_id) VALUES (%s, 'validation', %s)",
                (analysis_id.ljust(64, '0'), analysis_id),
            )
        self.conn.commit()

    def scopes(self) -> dict[str, list[str] | None]:
        with contextlib.closing(self.conn.cursor()) as cursor:
            cursor.execute('SELECT analysis_id, scope_family_ids FROM session_context')
            return {row[0]: row[1] for row in cursor.fetchall()}


@pytest.fixture
def database(postgres_image: str) -> Iterator[_Database]:
    with postgres_db.container(postgres_image) as postgres:
        conn = pg8000.dbapi.connect(
            user=postgres.username,
            password=postgres.password,
            host=postgres.get_container_host_ip(),
            port=int(postgres.get_exposed_port(5432)),
            database=postgres.dbname,
        )
        try:
            with contextlib.closing(conn.cursor()) as cursor:
                for login in _DB_USERS.values():
                    cursor.execute(f'CREATE ROLE "{login}"')
            conn.commit()
            yield _Database(conn)
        finally:
            conn.close()


def test_a_session_stored_before_the_column_existed_gets_the_empty_list(database: _Database) -> None:
    database.store_a_session('an_first')
    database.store_a_session('an_second')
    database.add_the_scope()
    assert database.scopes() == {'an_first': [], 'an_second': []}
