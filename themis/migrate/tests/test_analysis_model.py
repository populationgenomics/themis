"""`0023_analysis_model` leaves every Analysis that exists without a model and without an effort level.

The test seeds Analyses under the schema as it stands before `0023`, where an Analysis row has neither
column, then runs `0023` over them. Docker-gated, like every other test here that needs a server.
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
_ANALYSIS_MODEL = 'analysis_model'

# GRANT needs its grantee to exist; in the deploy these are Cloud SQL IAM users.
_DB_USERS = {
    'AUTH_DB_USER': 'themis-auth@example.iam',
    'WEB_DB_USER': 'themis-web@example.iam',
    'INGEST_DB_USER': 'themis-ingest@example.iam',
    'EVIDENCE_DB_USER': 'themis-evidence@example.iam',
}


class _Database:
    """A throwaway Postgres migrated to just before `0023`, applying it on request."""

    def __init__(self, conn: pg8000.dbapi.Connection) -> None:
        self.conn = conn
        self._ledger = cloudsql.CloudSqlLedger(conn)
        self._migrations = migrate.discover(_MIGRATIONS_DIR)
        version = self._version()
        migrate.run([m for m in self._migrations if m.version < version], self._ledger, substitutions=_DB_USERS)

    def _version(self) -> int:
        return next(m.version for m in self._migrations if m.name == _ANALYSIS_MODEL)

    def add_the_model_and_effort(self) -> None:
        version = self._version()
        migrate.run([m for m in self._migrations if m.version <= version], self._ledger, substitutions=_DB_USERS)

    def store_an_analysis(self, analysis_id: str) -> None:
        with contextlib.closing(self.conn.cursor()) as cursor:
            cursor.execute(
                'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
                (analysis_id, f'sesn_{analysis_id}', 'validation', b'', 'someone@example.org'),
            )
        self.conn.commit()

    def models_and_efforts(self) -> dict[str, tuple[str | None, str | None]]:
        with contextlib.closing(self.conn.cursor()) as cursor:
            cursor.execute('SELECT id, model_id, effort FROM analyses')
            return {row[0]: (row[1], row[2]) for row in cursor.fetchall()}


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


def test_an_analysis_stored_before_the_columns_existed_states_no_model_and_no_effort(database: _Database) -> None:
    database.store_an_analysis('an_first')
    database.store_an_analysis('an_second')
    database.add_the_model_and_effort()
    assert database.models_and_efforts() == {'an_first': (None, None), 'an_second': (None, None)}
