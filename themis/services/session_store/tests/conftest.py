"""The backends the session store tests run over.

`served` runs a test twice: over the Cloud SQL backend on a throwaway Postgres that carries the committed
migrations, and over the fixture backend. The same tests therefore hold both backends to the storage port.
The Postgres server is Docker-gated and started once per test session. The pool's connections act as the
session store's login, so a statement that the migration's grants do not cover fails its test.
`statements_sent` lists what the Cloud SQL backend of a test sends to the server.
"""

from __future__ import annotations

import contextlib
import pathlib
from collections.abc import Iterator

import pg8000.dbapi
import pytest
import sqlalchemy
import sqlalchemy.event
import testcontainers.postgres

from themis.common import sql_pool
from themis.migrate import cloudsql as migrate_cloudsql
from themis.migrate import migrate
from themis.services.session_store import cloudsql, fixture, storage
from themis.services.session_store.tests import harness
from themis.testing import postgres as postgres_db

POOLED_APP = 'session-store-under-test'

_MIGRATIONS_DIR = pathlib.Path(migrate.__file__).resolve().parent / 'migrations'
_LOGIN = 'themis-session-store@example.iam'
# GRANT needs its grantee to exist; in the deploy these are Cloud SQL IAM users.
_DB_USERS = {
    'AUTH_DB_USER': 'themis-auth@example.iam',
    'WEB_DB_USER': 'themis-web@example.iam',
    'INGEST_DB_USER': 'themis-ingest@example.iam',
    'EVIDENCE_DB_USER': 'themis-evidence@example.iam',
    'SESSION_STORE_DB_USER': _LOGIN,
}
_ANALYSIS = 'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)'


def _dial(postgres: testcontainers.postgres.PostgresContainer, application_name: str) -> pg8000.dbapi.Connection:
    return pg8000.dbapi.connect(
        user=postgres.username,
        password=postgres.password,
        host=postgres.get_container_host_ip(),
        port=int(postgres.get_exposed_port(5432)),
        database=postgres.dbname,
        application_name=application_name,
    )


def _dial_as_the_login(postgres: testcontainers.postgres.PostgresContainer) -> pg8000.dbapi.Connection:
    conn = _dial(postgres, POOLED_APP)
    with contextlib.closing(conn.cursor()) as cursor:
        cursor.execute(f'SET ROLE "{_LOGIN}"')
    conn.commit()
    return conn


class Admin:
    """A connection of the tables' owner, outside the pool, for arranging rows and watching the server."""

    def __init__(self, conn: pg8000.dbapi.Connection) -> None:
        self._conn = conn
        self._conn.autocommit = True

    def execute(self, operation: str, args: tuple[object, ...] = ()) -> list[list[object]]:
        with contextlib.closing(self._conn.cursor()) as cursor:
            cursor.execute(operation, args)
            return list(cursor.fetchall()) if cursor.description else []

    def store_analysis(self, analysis_id: str, session_id: str) -> None:
        """Store the row of an Analysis, which has no session until a message is appended for it."""
        self.execute(_ANALYSIS, (analysis_id, session_id, 'proj', b'', 'someone@example.org'))


@contextlib.contextmanager
def migrated_postgres(image: str) -> Iterator[testcontainers.postgres.PostgresContainer]:
    """Start a throwaway Postgres from `image`, apply every committed migration, and stop it on exit."""
    with postgres_db.container(image) as container:
        with contextlib.closing(_dial(container, 'session-store-test-migrator')) as conn:
            with contextlib.closing(conn.cursor()) as cursor:
                for login in _DB_USERS.values():
                    cursor.execute(f'CREATE ROLE "{login}"')
            conn.commit()
            migrate.run(
                migrate.discover(_MIGRATIONS_DIR), migrate_cloudsql.CloudSqlLedger(conn), substitutions=_DB_USERS
            )
        yield container


@contextlib.contextmanager
def administering(
    postgres: testcontainers.postgres.PostgresContainer, application_name: str = 'session-store-test-admin'
) -> Iterator[Admin]:
    """A connection of the tables' owner to `postgres`, closed on exit."""
    with contextlib.closing(_dial(postgres, application_name)) as conn:
        yield Admin(conn)


@pytest.fixture(scope='session')
def session_store_postgres(postgres_image: str) -> Iterator[testcontainers.postgres.PostgresContainer]:
    """A throwaway Postgres carrying every committed migration."""
    with migrated_postgres(postgres_image) as container:
        yield container


@pytest.fixture
def admin(session_store_postgres: testcontainers.postgres.PostgresContainer) -> Iterator[Admin]:
    """The owner's connection to a database that holds the harness's Analyses and no session."""
    with administering(session_store_postgres) as owner:
        owner.execute('DELETE FROM public.analyses')
        for analysis_id, session_id in harness.ANALYSES.items():
            owner.store_analysis(analysis_id, session_id)
        yield owner


@pytest.fixture
def lock_holder(session_store_postgres: testcontainers.postgres.PostgresContainer, admin: Admin) -> Iterator[Admin]:
    """A second connection of the owner, for a test that holds a lock in a transaction of its own.

    `admin` then watches the server from outside that transaction: inside one, the server shows a
    connection the activity of the others as it was at the transaction's first look.
    """
    del admin  # depended on for the Analyses it stores
    with administering(session_store_postgres, 'session-store-test-lock-holder') as holder:
        yield holder


def _engine_on(
    postgres: testcontainers.postgres.PostgresContainer,
    *,
    pool_size: int = cloudsql.POOL_SIZE,
    statement_timeout_s: float = sql_pool.STATEMENT_TIMEOUT_S,
    idle_in_transaction_timeout_s: float = sql_pool.IDLE_IN_TRANSACTION_TIMEOUT_S,
) -> sqlalchemy.Engine:
    """A pool whose connections act as the session store's login."""
    return sql_pool.pooled_engine(
        lambda: _dial_as_the_login(postgres),
        pool_size=pool_size,
        recycle_s=cloudsql.POOL_RECYCLE_S,
        statement_timeout_s=statement_timeout_s,
        idle_in_transaction_timeout_s=idle_in_transaction_timeout_s,
    )


@contextlib.contextmanager
def cloudsql_storage_on(
    postgres: testcontainers.postgres.PostgresContainer,
    *,
    pool_size: int = cloudsql.POOL_SIZE,
    statement_timeout_s: float = sql_pool.STATEMENT_TIMEOUT_S,
    idle_in_transaction_timeout_s: float = sql_pool.IDLE_IN_TRANSACTION_TIMEOUT_S,
) -> Iterator[cloudsql.CloudSqlStorage]:
    """The Cloud SQL backend on a pool whose connections act as the session store's login."""
    store = cloudsql.CloudSqlStorage(
        _engine_on(
            postgres,
            pool_size=pool_size,
            statement_timeout_s=statement_timeout_s,
            idle_in_transaction_timeout_s=idle_in_transaction_timeout_s,
        )
    )
    try:
        yield store
    finally:
        store.close()


@pytest.fixture
def cloudsql_engine(
    session_store_postgres: testcontainers.postgres.PostgresContainer, admin: Admin
) -> Iterator[sqlalchemy.Engine]:
    """The pool of `cloudsql_storage`, over a database that holds the harness's Analyses and no session."""
    del admin  # depended on for the Analyses it stores
    engine = _engine_on(session_store_postgres)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def cloudsql_storage(cloudsql_engine: sqlalchemy.Engine) -> cloudsql.CloudSqlStorage:
    """The Cloud SQL backend over a database that holds the harness's Analyses and no session."""
    return cloudsql.CloudSqlStorage(cloudsql_engine)


@pytest.fixture
def statements_sent(cloudsql_engine: sqlalchemy.Engine) -> list[str]:
    """Each statement that `cloudsql_storage` sends from here on, in order, as the driver is handed it.

    The pool's own ping of a connection that it hands out again is not among them.
    """
    sent: list[str] = []

    def note(
        conn: sqlalchemy.Connection, cursor: object, statement: str, parameters: object, context: object, many: bool
    ) -> None:
        del conn, cursor, parameters, context, many
        sent.append(statement)

    sqlalchemy.event.listen(cloudsql_engine, 'before_cursor_execute', note)
    return sent


@pytest.fixture(params=['cloudsql', 'fixture'])
def store(request: pytest.FixtureRequest) -> storage.Storage:
    """Each backend in turn, holding the harness's Analyses and no session."""
    if request.param == 'cloudsql':
        return request.getfixturevalue('cloudsql_storage')
    return fixture.FixtureStorage(harness.ANALYSES)


@pytest.fixture
def served(store: storage.Storage) -> Iterator[harness.Served]:
    """The service over each backend in turn, with the harness's settings."""
    with harness.serving(store) as running:
        yield running


@pytest.fixture
def served_on_cloudsql(cloudsql_storage: cloudsql.CloudSqlStorage) -> Iterator[harness.Served]:
    """The service over the Cloud SQL backend, for a test of what only a database does."""
    with harness.serving(cloudsql_storage) as running:
        yield running
