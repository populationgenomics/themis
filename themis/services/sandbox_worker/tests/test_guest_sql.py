"""The guest's SQL connection: the sandbox job's limits stated to the engine, and Parquet read through it.

The engine's defaults follow the machine it sees, which in the sandbox job is larger than the job, so what has to hold
is what the connection itself reports, read from a connection that ``connect`` handed out.

The limits are the exception to "reports". The engine reports a spill limit it does not enforce when the limit is
given at connect, and a reported limit says nothing of whether two connections share it. So a statement is driven
into each limit, through ``connect`` with the module's two limits set small enough for a test to reach.

Every test has a database of its own, with its spill directory and the workspace it locks under ``tmp_path``. What holds
between processes is tested with processes: each runs a snippet as the shell tool would, under ``python -c``.

A test's process has what a launch of the agent's commands has: the worker's file channel over a stand-in for
storage, on a port of this machine's loopback. The channel lists no file unless the test serves a session's files
(``session``). A set is served under the names the guest layout gives its files, so the helper finds it as it would
in the guest. The engine loads its ``httpfs`` extension whenever it is opened, so a test that opens it is gated on
the extension's file (``conftest.require_httpfs_extension``), and a test that opens none runs without it.

A snapshot of PanelApp Australia is served as the refresh job writes one: its two Parquet files come from the job's
own crawl of a stand-in for PanelApp's API and from the job's own writer, under the guest paths the worker serves.

A SpliceAI2 score table is served as a copy in a resources bucket holds one: a file for every chromosome of each
score table and the genes' file, written by the helper the copy tool's tests write a table with
(``themis/testing/spliceai2_table_files.py``), under the guest paths the worker serves. Every row, gene and score in
one is made up.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import http
import http.server
import itertools
import json
import os
import pathlib
import re
import signal
import struct
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence

import duckdb
import httpx2
import pytest

from themis.family_data import guest_paths
from themis.reference_data import panelapp_australia_snapshot, spliceai2_scores
from themis.rpc import sample_metadata_pb2
from themis.services.evidence.gene_disease.refresh.panelapp_australia import crawl, publish, tables
from themis.services.evidence.gene_disease.tests import fake_panelapp
from themis.services.sandbox_worker import file_channel
from themis.services.sandbox_worker.guest import sql
from themis.services.sandbox_worker.tests import conftest, dataset_fakes, served_files
from themis.testing import spliceai2_table_files

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_GUEST_SPILL_DIRECTORY = sql.SPILL_DIRECTORY
# The port the helper reads the channel at in a guest: every test has its own channel on another.
_GUEST_FILES_PORT = sql.FILES_PORT

# Every setting the helper sets, as the engine lists it, but for the spill directory, which is each test's own. Two
# settings have an alias.
_SET = {
    'threads': '4',
    'worker_threads': '4',
    'memory_limit': '1.8 GiB',
    'max_memory': '1.8 GiB',
    'max_temp_directory_size': '953.6 MiB',
    'parquet_metadata_cache': 'true',
    'parquet_prefetch_column_gap': '0',
    'lock_configuration': 'true',
    'http_client_pool_capacity': str(sql.FILE_CHANNEL_CONNECTIONS),
}
# What a reader of a CRAM in the engine's process holds of the channel beside the engine: a connection for the
# file and one for the reference.
_CONNECTIONS_OF_A_CRAM_READER = 2
# The engine computes this default from the memory limit and the thread count.
_DERIVED = frozenset({'write_buffer_row_group_memory_limit'})
# The helper's connections are cursors, which have the progress bar off. A plain connection has it on where
# `__main__` has no file, as in a pytest-xdist worker, so its value depends on how the test process was started.
_PROGRESS_BAR = 'enable_progress_bar'

_SMALL_MEMORY_LIMIT = '50MB'
_SMALL_SPILL_LIMIT = '200MB'
_SMALL_SPILL_LIMIT_BYTES = 200_000_000
# About 190 MB of rows. Under the small memory limit the engine spilled 57 to 83 MB of it in repeated runs, which
# is well inside the small spill limit.
_OVERFLOWS_MEMORY = 'CREATE TABLE {name} AS SELECT range AS i, repeat(range::VARCHAR, 20) AS text FROM range(1500000)'
# 32 MB of rows in memory: one such table fits under the small memory limit, and two do not.
_FITS_IN_MEMORY = 'CREATE TABLE {name} AS SELECT range AS i, repeat(range::VARCHAR, 20) AS text FROM range(250000)'
# 13 MB of rows in memory: once memory is full, each one adds at most 9 MB to the spill.
_FILLER = 'CREATE TABLE {name} AS SELECT range AS i, repeat(range::VARCHAR, 20) AS text FROM range(100000)'
_SPILLED_BYTES = 'SELECT coalesce(sum(size), 0) FROM duckdb_temporary_files()'
# What the engine counts for the objects it caches, a Parquet file's parsed footer among them.
_CACHED_BYTES = "SELECT coalesce(sum(memory_usage_bytes), 0) FROM duckdb_memory() WHERE tag = 'OBJECT_CACHE'"
# Each table of a set a test serves: ten row groups, so a condition on one row can leave nine unread. Its rows are
# sorted by `i`, and every row states the set and the table it belongs to in `origin`.
_TABLE_ROWS = 20480
_ROW_GROUP_ROWS = 2048
_WRITE_TABLE = (
    "COPY (SELECT range AS i, 'row-' || range::VARCHAR AS text, ? AS origin FROM range(?)) TO ? "
    '(FORMAT parquet, ROW_GROUP_SIZE {row_group_rows})'
)
_WHOLE_TABLE = 'SELECT count(*), max(i), min(origin), max(origin) FROM {table}'
# A table whose columns `i` and `j` are small and lie, in each row group, either side of two that hold nine tenths
# of the file's bytes: text that no two rows share and that does not compress.
_WRITE_TABLE_WITH_WIDE_COLUMNS = (
    'COPY (SELECT range::INTEGER AS i, '
    "md5('a' || range::VARCHAR) || md5('b' || range::VARCHAR) AS wide, "
    "md5('c' || range::VARCHAR) || md5('d' || range::VARCHAR) AS also_wide, "
    '-range::INTEGER AS j FROM range(?)) TO ? (FORMAT parquet, ROW_GROUP_SIZE {row_group_rows})'
)
# A table with a list column, `ids`, beside a column that a plain condition selects a tenth of the rows by, `kind`.
_WRITE_TABLE_WITH_A_LIST_COLUMN = (
    'COPY (SELECT range AS i, range % 10 AS kind, [range % 50, range % 7 + 100] AS ids FROM range(?)) TO ? '
    '(FORMAT parquet)'
)
# A statement with a plain condition and a test of the list column against a list that `given` states.
_ROWS_OF_A_KIND_WITH_ANY_ID = 'SELECT i FROM variants WHERE kind = 3 AND list_has_any(ids, {given})'
_SUM_OF_I = _TABLE_ROWS * (_TABLE_ROWS - 1) // 2
_TEXT_OF_THE_LAST_ROW = 'SELECT text FROM {table} WHERE i = {last}'
# Every view that is not the engine's own, each with the file it reads.
_LIST_VIEWS = 'SELECT schema_name, view_name, sql FROM duckdb_views() WHERE NOT internal'
_DEFAULT_SCHEMA = 'main'
# The call every error about a set of annotation tables names, which opens the engine without naming a table.
_WITHOUT_NAMES = 'connect(name_tables=False)'
_WITHOUT_NAMES_PATTERN = re.escape(_WITHOUT_NAMES)

_REFUSED = (
    'SET threads = 8',
    'RESET threads',
    'PRAGMA threads=8',
    "SET memory_limit = '10GB'",
    'RESET memory_limit',
    "PRAGMA memory_limit='10GB'",
    "SET temp_directory = '/workspace'",
    'RESET temp_directory',
    "SET max_temp_directory_size = '10GiB'",
    'RESET max_temp_directory_size',
    "PRAGMA max_temp_directory_size='10GiB'",
    'SET enable_progress_bar = true',
    'SET parquet_metadata_cache = false',
    'SET GLOBAL parquet_metadata_cache = false',
    'SET parquet_prefetch_column_gap = 1048576',
    'SET GLOBAL parquet_prefetch_column_gap = NULL',
    'RESET parquet_prefetch_column_gap',
    'SET lock_configuration = false',
    'RESET lock_configuration',
    'PRAGMA lock_configuration=false',
    'SET preserve_insertion_order = false',
    "SET TimeZone = 'Australia/Sydney'",
    'PRAGMA enable_profiling',
    "SET enable_profiling = 'json'",
    "SET lambda_syntax = 'DISABLE_SINGLE_ARROW'",
    # The settings of the engine's HTTP reader, which the extension brings.
    'SET http_client_pool_capacity = 64',
    'RESET http_client_pool_capacity',
    'SET http_timeout = 600',
    'SET GLOBAL enable_external_file_cache = false',
)

# Each snippet runs under `python -c`, as the shell tool runs one, in a process of its own, after this preamble.
# Its arguments are a directory that stands in for the sandbox, with the workspace and the spill directory in it,
# the port of the test's file channel, and the extension's file. The memory limit is small, so that one table
# spills.
_IN_A_SANDBOX = """
import os
import pathlib
import sys

import duckdb

from themis.services.sandbox_worker.guest import sql

sql.SPILL_DIRECTORY = pathlib.Path(sys.argv[1]) / 'tmp' / 'duckdb-spill'
sql.ENGINE_LOCK_DIRECTORY = pathlib.Path(sys.argv[1]) / 'workspace'
sql.FILES_PORT = int(sys.argv[2])
sql.HTTPFS_EXTENSION = pathlib.Path(sys.argv[3])
sql.MEMORY_LIMIT = '50MB'
SPILLING_TABLE = 'CREATE TABLE spilled AS SELECT range AS i, repeat(range::VARCHAR, 20) AS text FROM range(1500000)'


def connect_in_a_forked_process(label, leave):
    child = os.fork()
    if child == 0:
        try:
            sql.connect().execute('SELECT 1')
            outcome = 'connected'
        except RuntimeError as error:
            outcome = f'RuntimeError: {error}'
        print(label, outcome, flush=True)
        leave(0)
    _, status = os.waitpid(child, 0)
    print(label, 'exit', os.waitstatus_to_exitcode(status), flush=True)
"""
_PROGRESS_BAR_SNIPPET = """
connection = sql.connect()
for opened in (duckdb.connect(), connection, connection.cursor()):
    print(opened.execute("SELECT current_setting('enable_progress_bar')").fetchone()[0])
"""
# Holds the engine, with a table spilled, until its standard input closes.
_HOLDER_SNIPPET = """
connection = sql.connect()
connection.execute(SPILLING_TABLE)
print('holding', flush=True)
sys.stdin.read()
"""
_CONTENDER_SNIPPET = """
try:
    sql.connect().execute('SELECT 1')
    print('connected')
except RuntimeError as error:
    print(f'RuntimeError: {error}')
"""
# The parent holds no connection across the second fork, so only the engine itself keeps the database alive. That
# child leaves through `sys.exit`, which runs the interpreter's whole shutdown.
_FORK_SNIPPET = """
connect_in_a_forked_process('forked before the parent connected:', os._exit)
connection = sql.connect()
connection.execute(SPILLING_TABLE)
print('spilled:', connection.execute('SELECT sum(size) > 0 FROM duckdb_temporary_files()').fetchone()[0], flush=True)
connection.close()
del connection
connect_in_a_forked_process('forked after the parent connected:', sys.exit)
print('parent:', sql.connect().execute('SELECT count(*), sum(i) FROM spilled').fetchone(), flush=True)
"""
# The thread lock is taken as a thread inside `connect` holds it, and the fork happens then.
_FORK_INSIDE_CONNECT_SNIPPET = """
sql.connect()
sql._ENGINE._lock.acquire()
connect_in_a_forked_process('forked while a thread was inside connect:', os._exit)
"""


@pytest.fixture(autouse=True)
def _a_database_of_its_own(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The database is one per process, so each test opens a new one, with its directories under ``tmp_path``.

    The process has a file channel that lists no file, until a test serves a session's files. The engine loads its
    extension whenever it is opened, so the file is asked for there: a test that opens the engine is skipped where
    no file is named, and a test that opens none runs.
    """
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    monkeypatch.setattr(sql, 'SPILL_DIRECTORY', tmp_path / 'spill')
    monkeypatch.setattr(sql, 'ENGINE_LOCK_DIRECTORY', workspace)
    engine = sql._ProcessEngine()
    monkeypatch.setattr(sql, '_ENGINE', engine)
    read_through_the_channel = sql._read_through_the_channel

    def read_with_the_named_extension(opened: duckdb.DuckDBPyConnection) -> None:
        monkeypatch.setattr(sql, 'HTTPFS_EXTENSION', conftest.require_httpfs_extension())
        read_through_the_channel(opened)

    monkeypatch.setattr(sql, '_read_through_the_channel', read_with_the_named_extension)
    with served_files.serving({}) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)
        yield
        if engine._opened is not None:
            engine._opened.engine.close()
            os.close(engine._opened.lock)


@pytest.fixture
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sql, 'MEMORY_LIMIT', _SMALL_MEMORY_LIMIT)
    monkeypatch.setattr(sql, 'SPILL_LIMIT', _SMALL_SPILL_LIMIT)


class _Session:
    """The files of one session, by their names in the guest, and the file channel a test serves them through.

    A test puts the files and calls ``serve``. From then on its process has the channel of a session with those
    files, and ``sql.connect`` finds the session's sets. A later ``serve`` serves the files as they are then, as a
    later run would.

    Attributes:
        files: The bytes of each file, by its name.
        extension: The engine's ``httpfs`` extension for the platform the test runs on.
    """

    def __init__(self, scratch: pathlib.Path, extension: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.files: dict[str, bytes] = {}
        self.extension = extension
        self._scratch = scratch
        self._monkeypatch = monkeypatch
        self._serving = contextlib.ExitStack()

    def serve(self) -> served_files.Served:
        """Serve the files as they are now, in place of what was served before."""
        self._serving.close()
        served = self._serving.enter_context(served_files.serving(self.files))
        self._monkeypatch.setattr(sql, 'FILES_PORT', served.port)
        return served

    def close(self) -> None:
        self._serving.close()

    def written(self, statement: str, parameters: Sequence[object]) -> bytes:
        """The bytes of the file that ``statement`` writes to the path it takes as its last parameter."""
        file = self._scratch / 'written'
        with duckdb.connect() as writer:
            writer.execute(statement, [*parameters, str(file)])
        return file.read_bytes()


@pytest.fixture
def session(
    tmp_path: pathlib.Path, httpfs_extension: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_Session]:
    """A session whose files a test serves through the file channel, read with the extension the test was given."""
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(sql, 'HTTPFS_EXTENSION', httpfs_extension)
    files = _Session(scratch, httpfs_extension, monkeypatch)
    try:
        yield files
    finally:
        files.close()


def _settings(connection: duckdb.DuckDBPyConnection) -> dict[str, str]:
    return dict(connection.execute('SELECT name, value FROM duckdb_settings()').fetchall())


def _set_by_the_helper() -> dict[str, str]:
    return {**_SET, 'temp_directory': str(sql.SPILL_DIRECTORY)}


def _manifest(entries: Sequence[object]) -> bytes:
    return json.dumps({'schema_version': '0.4.0', 'tables': entries}).encode()


def _put_set(
    session: _Session, family_id: str, file_set_id: str, tables: Sequence[str] = ('variants', 'transcripts')
) -> pathlib.PurePosixPath:
    """Put a set of annotation tables among the session's files, under the names the guest layout gives its files.

    Returns:
        The set's directory in the guest.
    """
    file_name_of = {table: f'{table}.parquet' for table in tables}
    in_the_guest = guest_paths.annotation_tables_paths(
        family_id=family_id,
        file_set_id=file_set_id,
        file_names=[guest_paths.MANIFEST_FILE_NAME, *file_name_of.values()],
    )
    for table, file_name in file_name_of.items():
        session.files[in_the_guest[file_name]] = session.written(
            _WRITE_TABLE.format(row_group_rows=_ROW_GROUP_ROWS), [_origin(family_id, file_set_id, table), _TABLE_ROWS]
        )
    session.files[in_the_guest[guest_paths.MANIFEST_FILE_NAME]] = _manifest(
        [{'table': table, 'path': file_name} for table, file_name in file_name_of.items()]
    )
    return pathlib.PurePosixPath(in_the_guest[guest_paths.MANIFEST_FILE_NAME]).parent


def _put_snapshot(session: _Session, scratch: pathlib.Path) -> None:
    """Put a snapshot of PanelApp Australia among the session's files, under the guest paths the worker serves.

    The snapshot is one panel with a gene that has a review of two comments, a gene without a review, a gene that
    the panel drops during the crawl, whose reviews are unknown, and an STR.

    Args:
        session: The session whose files the snapshot joins.
        scratch: An existing directory to write the Parquet files into.
    """
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[
                    fake_panelapp.gene('REVIEWED', 'HGNC:1'),
                    fake_panelapp.gene('UNREVIEWED', 'HGNC:2'),
                    fake_panelapp.gene('DROPPED', 'HGNC:3'),
                ],
                strs=[fake_panelapp.str_entry('HTT_CAG', 'HTT', 'HGNC:4851')],
            )
        ],
        {
            (7, 'HGNC:1'): [[fake_panelapp.review('GREEN', 'Three unrelated families.', 'Upgraded after review.')]],
            (7, 'HGNC:2'): [[]],
        },
        dropped=[(7, 'HGNC:3')],
    )

    async def crawled() -> crawl.Snapshot:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api.handle)) as client:
            return await crawl.crawl(client)

    snapshot = asyncio.run(crawled())
    for table, rows in ((tables.PANELS, snapshot.panels), (tables.ENTRIES, snapshot.entries)):
        file = publish.write_parquet(table, rows, scratch)
        session.files[panelapp_australia_snapshot.guest_path(file.name)] = file.read_bytes()
    manifest = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.MANIFEST_FILE_NAME)
    session.files[manifest] = json.dumps({'crawled_at': snapshot.crawled_at.isoformat()}).encode()


def _schemas(connection: duckdb.DuckDBPyConnection) -> set[str]:
    """The schemas of the database that are not the engine's own."""
    return {
        schema
        for (schema,) in connection.execute('SELECT schema_name FROM duckdb_schemas() WHERE NOT internal').fetchall()
    }


def _put_reads(session: _Session, family_id: str, sample_id: str) -> pathlib.PurePosixPath:
    """Put a sample's aligned reads and their index among the session's files, under the guest layout's names.

    Returns:
        The sample's directory in the guest.
    """
    reads = guest_paths.per_sample_paths(
        sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, family_id=family_id, sample_id=sample_id
    )
    _put_empty(session, reads)
    return pathlib.PurePosixPath(reads.file).parent


def _put_empty(session: _Session, paths: guest_paths.IndexedPaths) -> None:
    """Put an empty file and an empty index among the session's files, under the names ``paths`` gives them."""
    session.files[paths.file] = b''
    session.files[paths.index] = b''


def _origin(family_id: str, file_set_id: str, table: str) -> str:
    return f'{family_id}/{file_set_id}/{table}'


def _whole(connection: duckdb.DuckDBPyConnection, table: str) -> tuple[object, ...] | None:
    return connection.execute(_WHOLE_TABLE.format(table=table)).fetchone()


def _whole_table_of(family_id: str, file_set_id: str, table: str) -> tuple[object, ...]:
    """What ``_whole`` reads from the table ``table`` of the set that ``_put_set`` made under these ids."""
    origin = _origin(family_id, file_set_id, table)
    return (_TABLE_ROWS, _TABLE_ROWS - 1, origin, origin)


def _views(connection: duckdb.DuckDBPyConnection) -> set[tuple[str, str]]:
    return {(schema, view) for schema, view, _ in connection.execute(_LIST_VIEWS).fetchall()}


def _scan(connection: duckdb.DuckDBPyConnection, query: str) -> dict[str, object]:
    """What the one scan of a file did when ``query`` ran: its row groups, and what the engine pushed into it."""
    ((_, analysed),) = connection.execute(f'EXPLAIN (ANALYZE, FORMAT JSON) {query}').fetchall()
    pending = list(json.loads(analysed)['operator'])
    scans = []
    while pending:
        operator = pending.pop()
        pending += operator.get('children', [])
        if operator['type'] == 'TABLE_SCAN':
            scans.append(operator)
    (scan,) = scans
    return {
        'row_groups_scanned': scan['row_groups_scanned'],
        'row_groups': scan['total_row_groups_to_scan'],
        'columns': scan['extra_info'].get('Projections'),
        'conditions': scan['extra_info'].get('Filters'),
    }


def _planned_conditions(
    connection: duckdb.DuckDBPyConnection, statement: str, parameters: Sequence[object] = ()
) -> tuple[str, str]:
    """Where the plan of ``statement``, which is not run, tests its conditions on the rows of the one Parquet file.

    Returns:
        What the scan of the file states as its filters, and what the operators between the scan and the result
        state of themselves, each as JSON text.
    """
    ((_, planned),) = connection.execute(f'EXPLAIN (FORMAT JSON) {statement}', parameters).fetchall()
    pending: list[tuple[dict[str, object], list[object]]] = [(root, []) for root in json.loads(planned)]
    scans = []
    while pending:
        operator, above = pending.pop()
        stated = operator['extra_info']
        assert isinstance(stated, dict)
        if operator['name'] == 'READ_PARQUET':
            scans.append((json.dumps(stated.get('Filters')), json.dumps(above)))
        children = operator.get('children', [])
        assert isinstance(children, list)
        pending += [(child, [*above, stated]) for child in children]
    (scan,) = scans
    return scan


@contextlib.contextmanager
def _process(snippet: str, sandbox: pathlib.Path) -> Iterator[subprocess.Popen[str]]:
    """A snippet started in a session of its own, whose every process is killed when the block is left.

    A snippet that forks can leave a child behind, and a child that hangs would outlive the test.
    """
    (sandbox / 'workspace').mkdir(parents=True, exist_ok=True)
    extension = conftest.require_httpfs_extension()
    with subprocess.Popen(  # noqa: S603
        [sys.executable, '-c', _IN_A_SANDBOX + snippet, str(sandbox), str(sql.FILES_PORT), str(extension)],
        cwd=_REPO_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            # Only while the snippet's own process has not been reaped is the group's id certain to be its own.
            # A snippet waits for the child it forks, so a child that hangs keeps it in that state.
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)


def _snippet(snippet: str, sandbox: pathlib.Path) -> list[str]:
    """The lines a snippet prints when it has run to its end in a process of its own."""
    with _process(snippet, sandbox) as process:
        output, errors = process.communicate(timeout=60)
    assert process.returncode == 0, errors
    return output.splitlines()


@contextlib.contextmanager
def _holding_the_engine(sandbox: pathlib.Path) -> Iterator[subprocess.Popen[str]]:
    """A process that has connected and spilled, and holds the engine until its standard input closes."""
    with _process(_HOLDER_SNIPPET, sandbox) as holder:
        assert holder.stdout is not None
        assert holder.stdout.readline() == 'holding\n'
        yield holder


def test_the_guests_spill_directory_lies_in_its_tmp_and_outside_the_repository() -> None:
    assert _GUEST_SPILL_DIRECTORY.is_relative_to('/tmp')  # noqa: S108
    assert not _GUEST_SPILL_DIRECTORY.is_relative_to('/workspace')


@pytest.mark.parametrize(
    'sets',
    [None, (), (('f-7', '57'),), (('f-7', '56'), ('f-7', '57'))],
    ids=['no-file', 'no-set', 'one-set', 'two-sets'],
)
def test_the_helper_sets_what_it_documents_and_no_other_setting(
    session: _Session, sets: Sequence[tuple[str, str]] | None
) -> None:
    """Every setting but the documented ones reads as it does on a plain ``duckdb.connect()`` in this process.

    The comparison is with a plain connection that has loaded the same extension, which brings settings of its own,
    and so with the engine's defaults on the machine the test runs on. A default the engine derives from that
    machine, such as the size of its pool of I/O threads, therefore counts as unchanged whatever it is. Naming the
    tables of the session's sets changes no setting.
    """
    if sets is not None:
        _put_reads(session, 'f-7', 's-711')
        for family_id, file_set_id in sets:
            _put_set(session, family_id, file_set_id)
        session.serve()
    with sql.connect() as connection:
        _assert_the_documented_settings_and_no_other(connection, extension=session.extension)


def _assert_the_documented_settings_and_no_other(
    connection: duckdb.DuckDBPyConnection, *, extension: pathlib.Path
) -> None:
    """Hold ``connection`` to the helper's settings, beside a plain connection that has loaded ``extension``.

    The progress bar is held to off, whatever the plain connection reports for it.
    """
    with duckdb.connect() as default:
        default.execute(f"LOAD '{extension}'")
        reported, defaults = _settings(connection), _settings(default)
    expected = _set_by_the_helper()
    assert {name: reported[name] for name in expected} == expected
    assert reported[_PROGRESS_BAR] == 'false'
    assert reported.keys() == defaults.keys()
    others = reported.keys() - expected.keys() - _DERIVED - {_PROGRESS_BAR}
    changed = sorted(name for name in others if reported[name] != defaults[name])
    assert not changed, f'the helper changes settings it does not document: {changed}'


def test_the_helper_and_the_worker_agree_on_where_the_channel_is_and_what_it_serves() -> None:
    # No guest module imports the worker's, so each side states these for itself.
    assert _GUEST_FILES_PORT == file_channel.GUEST_PORT
    assert sql.FILE_NAMES == file_channel.NAMES
    # The engine holds fewer connections than the channel serves, with room for a reader of a CRAM beside it.
    assert sql.FILE_CHANNEL_CONNECTIONS + _CONNECTIONS_OF_A_CRAM_READER <= file_channel.MAX_CONNECTIONS


@pytest.mark.parametrize('change', _REFUSED)
def test_the_configuration_cannot_be_changed_afterwards(change: str) -> None:
    expected = _set_by_the_helper()
    with sql.connect() as connection:
        with pytest.raises(duckdb.InvalidInputException, match='the configuration has been locked'):
            connection.execute(change)
        assert {name: value for name, value in _settings(connection).items() if name in expected} == expected


def test_what_the_docstring_says_still_works_under_the_lock() -> None:
    with sql.connect() as connection:
        sydney = "SELECT (TIMESTAMPTZ '2026-01-01 00:00:00+00' AT TIME ZONE 'Australia/Sydney')::VARCHAR"
        assert connection.execute(sydney).fetchone() == ('2026-01-01 11:00:00',)
        assert connection.execute('EXPLAIN ANALYZE SELECT count(*) FROM range(1000)').fetchall()
        connection.execute('SET VARIABLE answer = 42')
        assert connection.execute("SELECT getvariable('answer')").fetchone() == (42,)
        connection.execute('CREATE SCHEMA work')
        connection.execute("SET schema = 'work'")
        connection.execute('CREATE TABLE made AS SELECT 1 AS one')
        connection.execute("SET search_path = 'main,work'")
        assert connection.execute('SELECT one FROM made').fetchone() == (1,)
        assert connection.execute('SELECT one FROM work.made').fetchone() == (1,)


@pytest.mark.parametrize('name_tables', [True, False], ids=['with-names', 'without-names'])
@pytest.mark.parametrize(
    'statement',
    ['SELECT list_transform([1, 2, 3], x -> x + 1)', 'SELECT list_transform([1, 2, 3], lambda x: x + 1)'],
    ids=['arrow', 'lambda-keyword'],
)
def test_a_lambda_runs_in_either_spelling(statement: str, name_tables: bool) -> None:
    """DuckDB 2.0.0 refuses the arrow by default, and under the lock no caller could set what its error suggests."""
    with sql.connect(name_tables=name_tables) as connection:
        assert connection.execute(statement).fetchone() == ([2, 3, 4],)


def test_the_module_docstring_states_the_limits_the_helper_sets() -> None:
    assert sql.__doc__ is not None
    stated = ' '.join(sql.__doc__.split())
    assert f'on {sql.THREADS} threads' in stated
    assert f'at most ``{sql.MEMORY_LIMIT}`` in memory' in stated
    assert f'at most ``{sql.SPILL_LIMIT}`` beyond that' in stated


def test_every_connect_hands_out_a_connection_to_the_one_database() -> None:
    first, second = sql.connect(), sql.connect()
    first.execute('CREATE TABLE committed AS SELECT 7 AS seven')
    assert second.execute('SELECT seven FROM committed').fetchone() == (7,)
    first.close()
    assert second.execute('SELECT seven FROM committed').fetchone() == (7,)
    with sql.connect() as third:
        assert third.execute('SELECT seven FROM committed').fetchone() == (7,)


def test_a_temporary_table_and_an_open_transactions_table_stay_with_their_connection() -> None:
    with sql.connect() as first, sql.connect() as second:
        first.execute('CREATE TEMPORARY TABLE scratch AS SELECT 1 AS one')
        with pytest.raises(duckdb.CatalogException, match='scratch'):
            second.execute('SELECT one FROM scratch')
        first.execute('BEGIN')
        first.execute('CREATE TABLE pending AS SELECT 2 AS two')
        with pytest.raises(duckdb.CatalogException, match='pending'):
            second.execute('SELECT two FROM pending')
        first.execute('COMMIT')
        assert second.execute('SELECT two FROM pending').fetchone() == (2,)


def test_threads_that_connect_at_the_same_moment_open_one_database(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[duckdb.DuckDBPyConnection] = []
    open_database = sql._open

    def counted(*, name_tables: bool) -> duckdb.DuckDBPyConnection:
        opened.append(open_database(name_tables=name_tables))
        return opened[-1]

    monkeypatch.setattr(sql, '_open', counted)
    threads = 8
    together = threading.Barrier(threads)

    def connect() -> duckdb.DuckDBPyConnection:
        together.wait(timeout=30)
        return sql.connect()

    with concurrent.futures.ThreadPoolExecutor(threads) as pool:
        connecting = [pool.submit(connect) for _ in range(threads)]
        connections = [future.result(timeout=60) for future in connecting]
    assert len(opened) == 1
    connections[0].execute('CREATE TABLE shared AS SELECT 7 AS seven')
    assert [other.execute('SELECT seven FROM shared').fetchone() for other in connections[1:]] == [(7,)] * (threads - 1)


def test_a_forked_process_cannot_use_the_database_and_leaves_the_parents_intact(tmp_path: pathlib.Path) -> None:
    """A process forked after ``connect`` is refused, and the parent's spilled table reads whole afterwards.

    The child must neither release the engine it inherited nor destroy it as its interpreter shuts down: either
    deletes the parent's spill files. The parent holds no connection across the fork, so nothing but the engine
    keeps its database. A process forked before the parent connected inherits no database, so it opens its own.
    """
    lines = _snippet(_FORK_SNIPPET, tmp_path / 'sandbox')
    refusal = lines.pop(3)
    assert lines == [
        'forked before the parent connected: connected',
        'forked before the parent connected: exit 0',
        'spilled: True',
        'forked after the parent connected: exit 0',
        'parent: (1500000, 1124999250000)',
    ]
    assert refusal.startswith('forked after the parent connected: RuntimeError: this process is a fork of the one')


def test_a_process_forked_while_a_thread_was_inside_connect_is_refused_and_does_not_wait(
    tmp_path: pathlib.Path,
) -> None:
    refusal, left = _snippet(_FORK_INSIDE_CONNECT_SNIPPET, tmp_path / 'sandbox')
    assert refusal.startswith('forked while a thread was inside connect: RuntimeError: this process is a fork')
    assert left == 'forked while a thread was inside connect: exit 0'


def test_a_second_process_cannot_connect_while_the_first_lives_and_can_once_it_has_exited(
    tmp_path: pathlib.Path,
) -> None:
    sandbox = tmp_path / 'sandbox'
    with _holding_the_engine(sandbox) as holder:
        (refused,) = _snippet(_CONTENDER_SNIPPET, sandbox)
        assert refused.startswith('RuntimeError: another process in this sandbox holds the SQL engine')
        assert holder.stdin is not None
        holder.stdin.close()
        assert holder.wait(timeout=60) == 0
        assert _snippet(_CONTENDER_SNIPPET, sandbox) == ['connected']
    assert list((sandbox / 'workspace').iterdir()) == []


def test_the_process_that_takes_the_engine_empties_what_a_killed_holder_spilled(tmp_path: pathlib.Path) -> None:
    """A killed holder gives up the lock and leaves its spill files, which no engine's spill limit counts."""
    sandbox = tmp_path / 'sandbox'
    spill = sandbox / 'tmp' / 'duckdb-spill'
    with _holding_the_engine(sandbox) as holder:
        holder.kill()
        holder.wait(timeout=60)
        assert list(spill.iterdir())
        assert _snippet(_CONTENDER_SNIPPET, sandbox) == ['connected']
    assert list(spill.iterdir()) == []


def test_the_helper_leaves_nothing_in_the_workspace_it_locks() -> None:
    with sql.connect() as connection:
        assert connection.execute('SELECT 42').fetchone() == (42,)
        assert list(sql.ENGINE_LOCK_DIRECTORY.iterdir()) == []


def test_a_workspace_that_is_missing_fails_the_connect(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sql, 'ENGINE_LOCK_DIRECTORY', tmp_path / 'absent')
    with pytest.raises(FileNotFoundError, match='absent'):
        sql.connect()


@pytest.mark.usefixtures('small_limits')
def test_a_statement_that_spills_within_the_spill_limit_completes() -> None:
    with sql.connect() as connection:
        connection.execute(_OVERFLOWS_MEMORY.format(name='overflowing'))
        (spilled,) = connection.execute(_SPILLED_BYTES).fetchone() or (0,)
        assert spilled > 0
        assert connection.execute('SELECT count(*) FROM overflowing').fetchone() == (1_500_000,)


def test_a_statement_that_spills_past_the_spill_limit_fails_and_leaves_the_connection_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sql, 'MEMORY_LIMIT', _SMALL_MEMORY_LIMIT)
    monkeypatch.setattr(sql, 'SPILL_LIMIT', '5MB')
    with sql.connect() as connection:
        with pytest.raises(duckdb.OutOfMemoryException, match='max_temp_directory_size'):
            connection.execute(_OVERFLOWS_MEMORY.format(name='overflowing'))
        # What the engine's message suggests, which the locked configuration refuses.
        with pytest.raises(duckdb.InvalidInputException, match='locked'):
            connection.execute("PRAGMA max_temp_directory_size='10GiB'")
        with pytest.raises(duckdb.OutOfMemoryException, match='max_temp_directory_size'):
            connection.execute(_OVERFLOWS_MEMORY.format(name='overflowing'))
        assert connection.execute('SELECT 42').fetchone() == (42,)


@pytest.mark.usefixtures('small_limits')
def test_a_statement_that_cannot_spill_fails_at_the_memory_limit_and_leaves_the_connection_usable() -> None:
    with sql.connect() as connection:
        with pytest.raises(duckdb.OutOfMemoryException, match='failed to allocate'):
            connection.execute('SELECT len(list(range)) FROM range(20000000)')
        assert connection.execute('SELECT 42').fetchone() == (42,)


@pytest.mark.usefixtures('small_limits')
def test_two_connections_share_one_spill_limit() -> None:
    """A statement that completes under the spill limit alone fails once another connection has used most of it.

    The first connection fills the spill to 85% of the limit, in steps of at most 9 MB, which leaves at most 30
    MB. The second connection's statement spills 57 MB or more, and no more than 83 MB, so alone it stays under
    the 200 MB limit with room to spare, as the test of a statement within the limit shows.
    """
    with sql.connect() as first, sql.connect() as second:
        filled, fillers = 0, 0
        while filled < 0.85 * _SMALL_SPILL_LIMIT_BYTES:
            first.execute(_FILLER.format(name=f'filler_{fillers}'))
            fillers += 1
            (filled,) = first.execute(_SPILLED_BYTES).fetchone() or (0,)
        with pytest.raises(duckdb.OutOfMemoryException, match='max_temp_directory_size'):
            second.execute(_OVERFLOWS_MEMORY.format(name='overflowing'))
        assert second.execute('SELECT count(*) FROM filler_0').fetchone() == (100_000,)


def test_two_connections_share_one_memory_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A table that one connection holds in memory leaves no room for the same table through a second.

    With next to nothing allowed to spill, the second statement has only the memory limit to fit in. Under a
    limit of its own it would fit, as the first did: the table takes 32 MB of the 50 MB.
    """
    monkeypatch.setattr(sql, 'MEMORY_LIMIT', _SMALL_MEMORY_LIMIT)
    monkeypatch.setattr(sql, 'SPILL_LIMIT', '1MB')
    with sql.connect() as first, sql.connect() as second:
        first.execute(_FITS_IN_MEMORY.format(name='one'))
        assert first.execute(_SPILLED_BYTES).fetchone() == (0,)
        with pytest.raises(duckdb.OutOfMemoryException):
            second.execute(_FITS_IN_MEMORY.format(name='two'))


def test_a_spill_directory_that_cannot_be_created_fails_the_connect(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    occupied = tmp_path / 'occupied'
    occupied.write_bytes(b'')
    monkeypatch.setattr(sql, 'SPILL_DIRECTORY', occupied / 'spill')
    with pytest.raises(OSError, match='occupied'):
        sql.connect()
    # The failed attempt gave the engine's lock back: the next one, with a usable directory, takes it.
    monkeypatch.setattr(sql, 'SPILL_DIRECTORY', tmp_path / 'usable')
    with sql.connect() as connection:
        assert connection.execute('SELECT 42').fetchone() == (42,)


@pytest.mark.skipif(os.geteuid() == 0, reason='root writes to a directory whatever its mode')
def test_a_spill_directory_that_cannot_be_written_to_fails_the_connect(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unwritable = tmp_path / 'unwritable'
    unwritable.mkdir(mode=0o500)
    monkeypatch.setattr(sql, 'SPILL_DIRECTORY', unwritable)
    with pytest.raises(PermissionError, match='unwritable'):
        sql.connect()


def test_a_footer_read_through_one_connection_is_cached_for_every_other(tmp_path: pathlib.Path) -> None:
    """The cache is the database's: every connection handed out reports it on, and one read fills it for all.

    A setting made on the engine's own connection alone would report on there and off on the connections handed
    out, so the report is read from those, and the effect from what the engine counts for its cached objects. That
    grows by more than the footer's length at the first read and not at all at the second, where a plain
    ``duckdb.connect()`` caches no footer.
    """
    table = tmp_path / 'many-row-groups.parquet'
    read = 'SELECT count(*), max(i) FROM read_parquet(?)'
    with duckdb.connect() as plain:
        plain.execute(
            "COPY (SELECT range AS i, 'value-' || range::VARCHAR AS text FROM range(40960)) TO ? "
            '(FORMAT parquet, ROW_GROUP_SIZE 2048)',
            [str(table)],
        )
        plain.execute(read, [str(table)])
        (uncached,) = plain.execute(_CACHED_BYTES).fetchone() or (0,)
    with table.open('rb') as file:
        file.seek(-8, os.SEEK_END)
        (footer_bytes,) = struct.unpack('<I', file.read(4))
    assert uncached < footer_bytes
    with sql.connect() as first, sql.connect() as second, second.cursor() as third:
        for connection in (first, second, third):
            assert connection.execute("SELECT current_setting('parquet_metadata_cache')").fetchone() == (True,)
        assert first.execute(read, [str(table)]).fetchone() == (40960, 40959)
        (cached,) = second.execute(_CACHED_BYTES).fetchone() or (0,)
        assert cached > footer_bytes
        assert second.execute(read, [str(table)]).fetchone() == (40960, 40959)
        assert third.execute(_CACHED_BYTES).fetchone() == (cached,)


def test_the_progress_bar_is_off_where_the_engine_turns_it_on_by_default(tmp_path: pathlib.Path) -> None:
    """Under ``python -c`` a plain connection has the bar on, and the helper's connections do not."""
    assert _snippet(_PROGRESS_BAR_SNIPPET, tmp_path / 'snippet') == ['True', 'False', 'False']


def test_a_parquet_file_reads_through_the_connection_with_its_struct_and_list_columns(tmp_path: pathlib.Path) -> None:
    table = tmp_path / 'variants.parquet'
    with duckdb.connect() as writer:
        writer.execute(
            """
            COPY (
                SELECT * FROM (VALUES
                    ('1-1000-A-G', {'gt': '0/1', 'dp': 31}, ['missense_variant', 'splice_region_variant']),
                    ('2-2000-C-T', {'gt': '1/1', 'dp': 12}, ['stop_gained']),
                    ('3-3000-G-A', {'gt': '0/0', 'dp': 40}, [])
                ) AS t(variant_id, "s-711", consequences)
            ) TO ? (FORMAT parquet)
            """,
            [str(table)],
        )
    with sql.connect() as connection:
        described = connection.execute('DESCRIBE SELECT * FROM read_parquet(?)', [str(table)]).fetchall()
        rows = connection.execute('SELECT * FROM read_parquet(?) ORDER BY variant_id', [str(table)]).fetchall()
        filtered = connection.execute(
            """
            SELECT variant_id, "s-711".dp, len(consequences)
            FROM read_parquet(?)
            WHERE "s-711".gt <> '0/0' AND list_contains(consequences, 'stop_gained')
            """,
            [str(table)],
        ).fetchall()
    assert [(name, kind) for name, kind, *_ in described] == [
        ('variant_id', 'VARCHAR'),
        ('s-711', 'STRUCT(gt VARCHAR, dp INTEGER)'),
        ('consequences', 'VARCHAR[]'),
    ]
    assert rows == [
        ('1-1000-A-G', {'gt': '0/1', 'dp': 31}, ['missense_variant', 'splice_region_variant']),
        ('2-2000-C-T', {'gt': '1/1', 'dp': 12}, ['stop_gained']),
        ('3-3000-G-A', {'gt': '0/0', 'dp': 40}, []),
    ]
    assert filtered == [('2-2000-C-T', 12, 1)]


@pytest.mark.parametrize(
    ('family_id', 'file_set_id'),
    [('f-7', '57'), ('1234', '98765'), ('-_', '_d-')],
    ids=['ids-with-a-hyphen', 'ids-of-digits', 'ids-of-hyphens-and-underscores'],
)
def test_a_sessions_one_set_has_its_tables_under_plain_names_and_in_its_schema(
    session: _Session, family_id: str, file_set_id: str
) -> None:
    """``DESCRIBE variants`` works on a new connection, and the same table reads through the set's schema.

    The views are the database's, so a second connection has them too, and each is over the address of its file.
    A file the manifest does not name is served like the others and has no view.
    """
    directory = _put_set(session, family_id, file_set_id)
    session.files[str(directory / 'unnamed.parquet')] = session.files[str(directory / 'variants.parquet')]
    served = session.serve()
    schema = sql.schema_name(family_id=family_id, file_set_id=file_set_id)
    with sql.connect() as connection, sql.connect() as second:
        assert [name for name, *_ in connection.execute('DESCRIBE variants').fetchall()] == ['i', 'text', 'origin']
        for opened, table in itertools.product((connection, second), ('variants', f'{schema}.variants')):
            assert _whole(opened, table) == _whole_table_of(family_id, file_set_id, 'variants')
        assert _views(connection) == {
            (holder, table) for holder in (schema, _DEFAULT_SCHEMA) for table in ('variants', 'transcripts')
        }
        for _, table, definition in connection.execute(_LIST_VIEWS).fetchall():
            assert f"'{served.base}{directory}/{table}.parquet'" in definition


@pytest.mark.parametrize(
    'sets',
    [(('f-7', '56'), ('f-7', '57')), (('f-7', '57'), ('f-8', '57'))],
    ids=['two-sets-of-one-family', 'one-set-each-of-two-families'],
)
def test_a_sessions_several_sets_have_a_schema_each_and_no_plain_name(
    session: _Session, sets: Sequence[tuple[str, str]]
) -> None:
    """Each set's table reads through its own schema, and a plain name raises the engine's error, which lists them."""
    for family_id, file_set_id in sets:
        _put_set(session, family_id, file_set_id)
    session.serve()
    schemas = [sql.schema_name(family_id=family_id, file_set_id=file_set_id) for family_id, file_set_id in sets]
    with sql.connect() as connection:
        assert _views(connection) == {(schema, table) for schema in schemas for table in ('variants', 'transcripts')}
        for (family_id, file_set_id), schema in zip(sets, schemas, strict=True):
            assert _whole(connection, f'{schema}.variants') == _whole_table_of(family_id, file_set_id, 'variants')
        with pytest.raises(duckdb.CatalogException) as caught:
            connection.execute('SELECT count(*) FROM variants')
        for schema in schemas:
            assert f'{schema}.variants' in str(caught.value)
        assert connection.execute('SHOW TABLES').fetchall() == []
        listed = {(schema, table) for _, schema, table, *_ in connection.execute('SHOW ALL TABLES').fetchall()}
        assert listed == _views(connection)


def test_the_engines_own_listings_name_the_tables_of_a_sessions_one_set(session: _Session) -> None:
    """A table whose name only starts as the names of the engine's own views do is named like any other."""
    tables = ('duckdb_scores', 'pg_scores', 'variants')
    _put_set(session, 'f-7', '57', tables)
    session.serve()
    schema = sql.schema_name(family_id='f-7', file_set_id='57')
    with sql.connect() as connection:
        assert connection.execute('SHOW TABLES').fetchall() == [(table,) for table in tables]
        in_every_schema = {(holder, table) for holder in (schema, _DEFAULT_SCHEMA) for table in tables}
        assert {(holder, table) for _, holder, table, *_ in connection.execute('SHOW ALL TABLES').fetchall()} == (
            in_every_schema
        )
        listed = connection.execute('SELECT table_schema, table_name FROM information_schema.tables').fetchall()
        assert set(listed) == in_every_schema


def test_a_condition_and_a_column_selection_reach_the_file_through_a_view(session: _Session) -> None:
    """A query through a view reads the row groups and the columns that the same query by the file's address reads."""
    directory = _put_set(session, 'f-7', '57')
    served = session.serve()
    schema = sql.schema_name(family_id='f-7', file_set_id='57')
    by_its_address = f"read_parquet('{served.base}{directory}/variants.parquet')"
    with sql.connect() as connection:
        by_address, *through_views = [
            _scan(connection, _TEXT_OF_THE_LAST_ROW.format(table=table, last=_TABLE_ROWS - 1))
            for table in (by_its_address, 'variants', f'{schema}.variants')
        ]
        whole = _scan(connection, 'SELECT * FROM variants')
    assert through_views == [by_address, by_address]
    assert by_address['row_groups_scanned'] == 1
    assert by_address['columns'] == 'text'
    assert by_address['conditions'] is not None
    assert whole['row_groups_scanned'] == whole['row_groups'] == _TABLE_ROWS // _ROW_GROUP_ROWS


def _put_set_with_a_list_column(session: _Session) -> None:
    """Put a set among the session's files whose ``variants`` has the list column ``ids`` and the column ``kind``."""
    directory = _put_set(session, 'f-7', '57')
    session.files[f'{directory}/variants.parquet'] = session.written(_WRITE_TABLE_WITH_A_LIST_COLUMN, [_TABLE_ROWS])


@pytest.mark.parametrize(
    ('given', 'parameters'),
    [('[3, 11, 104]', []), ('?', [[3, 11, 104]])],
    ids=['written-in-the-statement', 'passed-as-a-parameter'],
)
def test_a_constant_list_given_to_list_has_any_is_tested_inside_the_scan_of_the_file(
    session: _Session, given: str, parameters: Sequence[object]
) -> None:
    """DuckDB 2.0.0 plans it so: once this fails, the module docstring's bullet on ``list_has_any`` may be untrue."""
    _put_set_with_a_list_column(session)
    session.serve()
    with sql.connect() as connection:
        in_the_scan, above_the_scan = _planned_conditions(
            connection, _ROWS_OF_A_KIND_WITH_ANY_ID.format(given=given), parameters
        )
    assert 'list_has_any(ids, ' in in_the_scan
    assert 'list_has_any' not in above_the_scan


def test_a_scalar_subquery_given_to_list_has_any_is_tested_above_the_scan_that_tests_the_other_condition(
    session: _Session,
) -> None:
    """DuckDB 2.0.0 plans it so: once this fails, the module docstring's bullet on ``list_has_any`` may be untrue."""
    _put_set_with_a_list_column(session)
    session.serve()
    with sql.connect() as connection:
        connection.execute('CREATE TEMP TABLE wanted AS SELECT * FROM (VALUES (3), (11), (104)) AS t(id)')
        in_the_scan, above_the_scan = _planned_conditions(
            connection, _ROWS_OF_A_KIND_WITH_ANY_ID.format(given='(SELECT list(id) FROM wanted)')
        )
    assert 'list_has_any' not in in_the_scan
    assert 'kind = 3' in in_the_scan
    assert 'list_has_any(ids, ' in above_the_scan


def test_a_connection_without_names_asks_the_channel_nothing_when_it_is_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing listens where the channel would be, and the engine opens: it reads a file only when a query does."""
    monkeypatch.setattr(sql, 'FILES_PORT', 1)
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()
        assert connection.execute('SELECT 42').fetchone() == (42,)
        with pytest.raises(duckdb.IOException):
            connection.execute("SELECT count(*) FROM read_parquet('http://127.0.0.1:1/data/f-7/t/variants.parquet')")


def test_a_session_with_no_annotation_tables_among_its_files_gets_a_connection_without_views(
    session: _Session,
) -> None:
    _put_reads(session, 'f-7', 's-711')
    _put_empty(
        session,
        guest_paths.family_level_paths(
            sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS, family_id='f-7', file_set_id='41'
        ),
    )
    # A file outside every family's directory, as the reference genome's are.
    session.files['/reference/annotation-tables-38/genome.fa'] = b''
    session.serve()
    with sql.connect() as connection:
        assert _views(connection) == set()
        assert connection.execute('SELECT 42').fetchone() == (42,)


def test_a_session_whose_channel_lists_the_reference_genome_alone_gets_a_connection_without_views(
    session: _Session,
) -> None:
    """A channel whose names hold no file of the snapshot and no set of tables gives a database with no table in it."""
    for guest_path in dataset_fakes.GENOME_GUEST_PATHS:
        session.files[guest_path] = b''
    served = session.serve()
    with sql.connect() as connection:
        assert _views(connection) == set()
        assert _schemas(connection).isdisjoint({sql.PANELAPP_AUSTRALIA_SCHEMA, sql.SPLICEAI2_SCHEMA})
        with pytest.raises(duckdb.CatalogException):
            connection.execute(f'SELECT count(*) FROM {sql.PANELAPP_AUSTRALIA_SCHEMA}.panels')  # noqa: S608 - a constant
        with pytest.raises(duckdb.CatalogException):
            connection.execute(f'SELECT count(*) FROM {sql.SPLICEAI2_SCHEMA}.snvs')  # noqa: S608 - a constant
        assert connection.execute('SELECT 42').fetchone() == (42,)
    # The helper asked the channel for the names of the session's files, and read none of them.
    assert served.storage.media_requests() == []


_SNAPSHOT_VIEWS = {(sql.PANELAPP_AUSTRALIA_SCHEMA, table) for table in panelapp_australia_snapshot.TABLES}


def test_the_helpers_own_account_names_the_snapshots_views_as_it_makes_them() -> None:
    """The agent reads the module's docstring for the names, and nothing else holds that text to the helper."""
    assert sql.__doc__ is not None
    for schema, table in _SNAPSHOT_VIEWS:
        assert f'``{schema}.{table}``' in sql.__doc__


def test_the_reference_data_alone_gives_a_view_for_each_table_of_the_panelapp_snapshot(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """The channel lists what the worker serves a session of the empty scope: the genome, the snapshot, the scores."""
    for guest_path in dataset_fakes.GENOME_GUEST_PATHS:
        session.files[guest_path] = b''
    _put_snapshot(session, tmp_path)
    _put_score_table(session, tmp_path)
    assert set(session.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    served = session.serve()
    with sql.connect() as connection:
        assert _views(connection) == _SNAPSHOT_VIEWS | _SCORE_TABLE_VIEWS
        panels = connection.execute('SELECT id, name FROM panelapp_australia.panels').fetchall()
        entries = connection.execute(
            'SELECT entity_name, entity_type, confidence_level, panel_name FROM panelapp_australia.entries'
        ).fetchall()
        # No view has a plain name: a family's set may have a table called the same.
        assert connection.execute('SHOW TABLES').fetchall() == []
    assert panels == [(7, 'Cardiac')]
    assert sorted(entries) == [
        ('DROPPED', 'gene', '3', 'Cardiac'),
        ('HTT_CAG', 'str', '3', 'Cardiac'),
        ('REVIEWED', 'gene', '3', 'Cardiac'),
        ('UNREVIEWED', 'gene', '3', 'Cardiac'),
    ]
    # The helper reads no manifest of the snapshot: the two tables have fixed names.
    manifest = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.MANIFEST_FILE_NAME)
    assert served.requests_for(manifest) == 0


def test_a_query_reads_the_reviews_and_comments_nested_in_an_entry(session: _Session, tmp_path: pathlib.Path) -> None:
    _put_snapshot(session, tmp_path)
    session.serve()
    with sql.connect() as connection:
        reviews = connection.execute(
            'SELECT entity_name, evaluations IS NULL, len(evaluations), '
            'list_transform(evaluations, lambda review: review.rating) FROM panelapp_australia.entries'
        ).fetchall()
        comments = connection.execute(
            'SELECT entity_name, review.rating, comment.user_name, comment.comment '
            'FROM panelapp_australia.entries, unnest(evaluations) AS reviews(review), '
            'unnest(review.comments) AS comments(comment)'
        ).fetchall()
    assert {name: (unknown, count, ratings) for name, unknown, count, ratings in reviews} == {
        'REVIEWED': (False, 1, ['GREEN']),
        'UNREVIEWED': (False, 0, []),
        'DROPPED': (True, None, None),
        'HTT_CAG': (True, None, None),
    }
    assert sorted(comments) == [
        ('REVIEWED', 'GREEN', 'A Curator', 'Three unrelated families.'),
        ('REVIEWED', 'GREEN', 'A Curator', 'Upgraded after review.'),
    ]


@pytest.mark.parametrize('sets', [1, 2], ids=['one set', 'two sets'])
def test_the_snapshots_views_stand_beside_the_views_of_a_familys_sets_and_change_none_of_their_names(
    session: _Session, tmp_path: pathlib.Path, sets: int
) -> None:
    file_set_ids = ['57', '58'][:sets]
    for file_set_id in file_set_ids:
        _put_set(session, 'f-7', file_set_id)
    without_the_snapshot = dict(session.files)
    _put_snapshot(session, tmp_path)
    session.serve()
    with sql.connect() as connection:
        views = _views(connection)
        plain = connection.execute('SHOW TABLES').fetchall()
        assert connection.execute('SELECT count(*) FROM panelapp_australia.entries').fetchall() == [(4,)]
        for file_set_id in file_set_ids:
            schema = sql.schema_name(family_id='f-7', file_set_id=file_set_id)
            assert _whole(connection, f'{schema}.variants') == _whole_table_of('f-7', file_set_id, 'variants')
    assert views >= _SNAPSHOT_VIEWS
    # One set alone has its tables under their plain names too, with the snapshot as without it.
    assert sorted(plain) == ([('transcripts',), ('variants',)] if sets == 1 else [])
    assert {view for schema, view in views if schema == _DEFAULT_SCHEMA} == (
        {'transcripts', 'variants'} if sets == 1 else set()
    )
    assert set(without_the_snapshot) < set(session.files)


def test_a_connection_without_names_has_no_view_of_the_snapshot_either(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_snapshot(session, tmp_path)
    served = session.serve()
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()
        assert sql.PANELAPP_AUSTRALIA_SCHEMA not in _schemas(connection)
        entries = panelapp_australia_snapshot.guest_path(
            panelapp_australia_snapshot.table_file_name(panelapp_australia_snapshot.ENTRIES)
        )
        by_address = connection.execute(f"SELECT count(*) FROM read_parquet('{served.base}{entries}')").fetchall()  # noqa: S608 - a test's own address
    assert by_address == [(4,)]


@pytest.mark.parametrize('table', panelapp_australia_snapshot.TABLES)
def test_half_a_snapshot_among_the_files_fails_the_connect_and_leaves_no_engine(
    session: _Session, tmp_path: pathlib.Path, table: str
) -> None:
    """The worker serves a snapshot whole or not at all, so a list with one table's file is no list of the worker's."""
    _put_snapshot(session, tmp_path)
    missing = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.table_file_name(table))
    del session.files[missing]
    session.serve()
    with pytest.raises(OSError, match=f'not {re.escape(missing)}'):
        sql.connect()
    # A process has one engine, opened with the names or without: the failed attempt left none to refuse this one.
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()


@pytest.mark.parametrize(
    ('faulty', 'whole', 'rows'),
    [
        (panelapp_australia_snapshot.ENTRIES, panelapp_australia_snapshot.PANELS, 1),
        (panelapp_australia_snapshot.PANELS, panelapp_australia_snapshot.ENTRIES, 4),
    ],
    ids=['entries', 'panels'],
)
def test_a_snapshot_file_that_is_not_parquet_fails_the_connect_with_an_error_that_names_the_file_and_the_way_on(
    session: _Session, tmp_path: pathlib.Path, faulty: str, whole: str, rows: int
) -> None:
    """The failed attempt leaves no database, and the call the error names opens one that reads the other file."""
    _put_set(session, 'f-7', '57')
    _put_snapshot(session, tmp_path)
    file = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.table_file_name(faulty))
    session.files[file] = b'not a Parquet file, and longer than the footer a reader looks for'
    served = session.serve()
    with pytest.raises(sql.PanelAppAustraliaTablesError) as caught:
        sql.connect()
    message = str(caught.value)
    assert file in message
    assert repr(faulty) in message
    assert _WITHOUT_NAMES in message
    assert f'{served.base} followed by' in message
    with sql.connect(name_tables=False) as connection:
        # As the error says: no table has a name, a family's included, and a file reads by its address.
        assert _views(connection) == set()
        other = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.table_file_name(whole))
        assert connection.execute(f"SELECT count(*) FROM read_parquet('{served.base}{other}')").fetchall() == [(rows,)]  # noqa: S608 - a test's own address


_SCORE_TABLE_VIEWS = {(sql.SPLICEAI2_SCHEMA, table) for table in ('snvs', 'indels', 'genes')}
# Two invented genes of chr7 whose intervals overlap from 400 to 900, one on each strand, and no gene elsewhere.
_GENE_ON_PLUS = spliceai2_table_files.gene(
    'ENSG90000000001', 'chr7', 100, 900, '+', symbol='TSTONE', hgnc_id='HGNC:9000001'
)
_GENE_ON_MINUS = spliceai2_table_files.gene(
    'ENSG90000000002', 'chr7', 400, 1200, '-', symbol='TSTTWO', hgnc_id='HGNC:9000002'
)
_INTERVALS_AT = (
    "SELECT strand, symbol FROM spliceai2.genes WHERE chrom = 'chr7' AND {pos} BETWEEN gene_start AND gene_end "
    'ORDER BY strand DESC'
)


def _put_score_table(
    session: _Session,
    scratch: pathlib.Path,
    *,
    snvs: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    indels: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    genes: Sequence[Mapping[str, object]] = (_GENE_ON_PLUS, _GENE_ON_MINUS),
) -> pathlib.Path:
    """Put a SpliceAI2 score table among the session's files, under the guest paths the worker serves.

    The table has a file for every chromosome of each score table, as a copy in a resources bucket has, and a
    file holds the rows a test gives for its chromosome, or none.

    Args:
        session: The session whose files the table joins.
        scratch: An existing directory to write the table's folder into.
        snvs: The rows of `snvs` for each chromosome that has any.
        indels: The rows of `indels` for each chromosome that has any.
        genes: The rows of `genes`.

    Returns:
        The table's folder, whose files a test may write again before it calls ``_take_score_table``.
    """
    folder = scratch / 'score-table'
    spliceai2_table_files.write_table(folder, snvs=snvs, indels=indels, genes=genes)
    _take_score_table(session, folder)
    return folder


def _take_score_table(session: _Session, folder: pathlib.Path) -> None:
    """Put the files of the table in ``folder`` among the session's files, as they are now."""
    for file_name in spliceai2_scores.guest_file_names():
        session.files[spliceai2_scores.guest_path(file_name)] = (folder / file_name).read_bytes()


def _score_files_asked_for(served: served_files.Served, table: spliceai2_scores.ScoreTable) -> set[str]:
    """The chromosomes whose file of ``table`` the channel has asked storage for bytes of."""
    return {
        chromosome
        for chromosome in table.chromosomes
        if served.requests_for(spliceai2_scores.guest_path(table.file_name(chromosome)))
    }


def test_the_helpers_own_account_names_the_score_tables_views_as_it_makes_them() -> None:
    """The agent reads the module's docstring for the names, and nothing else holds that text to the helper."""
    assert sql.__doc__ is not None
    for schema, table in _SCORE_TABLE_VIEWS:
        assert f'``{schema}.{table}``' in sql.__doc__


def test_the_score_table_gives_three_views_with_the_columns_the_contract_names(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_score_table(session, tmp_path)
    served = session.serve()
    with sql.connect() as connection:
        assert _views(connection) == _SCORE_TABLE_VIEWS
        columns = {
            table: connection.execute(
                f'SELECT column_name, column_type FROM (DESCRIBE spliceai2.{table})'  # noqa: S608 - a test's own names
            ).fetchall()
            for table in ('snvs', 'indels', 'genes')
        }
        # No view has a plain name: a family's set may have a table called the same.
        assert connection.execute('SHOW TABLES').fetchall() == []
    assert columns['snvs'] == list(spliceai2_scores.SCORE_COLUMN_TYPES.items())
    assert columns['indels'] == list(spliceai2_scores.SCORE_COLUMN_TYPES.items())
    assert columns['genes'] == list(spliceai2_scores.GENE_COLUMN_TYPES.items())
    # The helper reads no manifest of the table: the three tables have fixed names.
    assert served.requests_for(spliceai2_scores.guest_path(spliceai2_scores.MANIFEST_FILE_NAME)) == 0


def test_a_score_tables_view_reads_the_rows_of_every_chromosomes_file_each_under_its_chromosome(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_score_table(
        session,
        tmp_path,
        snvs={
            'chr1': [
                spliceai2_table_files.score(
                    chrom='chr1',
                    pos=150,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.62, 3, 0.05, 0.67), (0.07, -210, 0.3, 0.37)],
                )
            ],
            'chrY': [
                spliceai2_table_files.score(
                    chrom='chrY', pos=77, ref='G', alt='T', strand='-', acceptor_loss=[(0.09, -12, 0.4, 0.31)]
                )
            ],
        },
        indels={
            'chr2': [spliceai2_table_files.score(chrom='chr2', pos=31, ref='C', alt='CAG', strand='+')],
            'chrX': [spliceai2_table_files.score(chrom='chrX', pos=18, ref='TGA', alt='T', strand='-')],
        },
    )
    session.serve()
    with sql.connect() as connection:
        snvs = connection.execute(
            'SELECT chrom, pos, ref, alt, strand, donor_gain_delta_score_0, donor_gain_dist_0, donor_gain_ref_score_0, '
            'donor_gain_alt_score_0, donor_gain_delta_score_1, donor_gain_dist_1, acceptor_loss_delta_score_0, '
            'acceptor_loss_dist_0, acceptor_loss_ref_score_0, acceptor_loss_alt_score_0 '
            'FROM spliceai2.snvs ORDER BY pos'
        ).fetchall()
        indels = connection.execute('SELECT chrom, pos, ref, alt, strand FROM spliceai2.indels ORDER BY pos').fetchall()
        whole_row = connection.execute("SELECT * FROM spliceai2.snvs WHERE chrom = 'chr1'").fetchall()
    assert snvs == [
        ('chrY', 77, 'G', 'T', '-', None, None, None, None, None, None, 0.09, -12, 0.4, 0.31),
        ('chr1', 150, 'A', 'C', '+', 0.62, 3, 0.05, 0.67, 0.07, -210, None, None, None, None),
    ]
    assert indels == [('chrX', 18, 'TGA', 'T', '-'), ('chr2', 31, 'C', 'CAG', '+')]
    # Every column of a file, in the file's order, and no other: an effect's delta scores by rank, then its
    # reference scores, its alternate scores and its distances.
    assert whole_row == [
        ('chr1', 150, 'A', 'C', '+', 0.62, 0.07, None, 0.05, 0.3, None, 0.67, 0.37, None, 3, -210, None, *[None] * 36)
    ]


def test_a_substitution_without_a_row_on_a_strand_whose_interval_holds_it_is_below_the_cut_on_that_strand(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """Position 500 lies in an interval of each strand, and the table holds a row for one substitution on one."""
    kept = spliceai2_table_files.score(
        chrom='chr7', pos=500, ref='A', alt='C', strand='+', donor_loss=[(0.31, -2, 0.42, 0.11)]
    )
    _put_score_table(session, tmp_path, snvs={'chr7': [kept]})
    session.serve()
    with sql.connect() as connection:
        strands_of = "SELECT strand FROM spliceai2.snvs WHERE chrom = 'chr7' AND pos = 500 AND ref = 'A' AND alt = '{}'"
        to_c = connection.execute(strands_of.format('C')).fetchall()
        to_g = connection.execute(strands_of.format('G')).fetchall()
        intervals = connection.execute(_INTERVALS_AT.format(pos=500)).fetchall()
    # Both strands were scored at the position. A>C has its row on the plus strand alone, and A>G has none.
    assert intervals == [('-', 'TSTTWO'), ('+', 'TSTONE')]
    assert to_c == [('+',)]
    assert to_g == []


def test_a_substitution_without_a_row_outside_every_interval_was_not_scored(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """Position 5000 lies in no interval, and 1000 in the minus strand's alone: the views show which strand has none."""
    _put_score_table(session, tmp_path)
    session.serve()
    with sql.connect() as connection:
        rows = connection.execute("SELECT count(*) FROM spliceai2.snvs WHERE chrom = 'chr7' AND pos IN (1000, 5000)")
        assert rows.fetchall() == [(0,)]
        outside_every_interval = connection.execute(_INTERVALS_AT.format(pos=5000)).fetchall()
        inside_the_minus_strands = connection.execute(_INTERVALS_AT.format(pos=1000)).fetchall()
    assert outside_every_interval == []
    assert inside_the_minus_strands == [('-', 'TSTTWO')]


def test_an_insertion_without_a_row_is_not_in_the_table_where_one_below_the_cut_has_a_row_of_empty_effects(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    below_the_cut = spliceai2_table_files.score(chrom='chr7', pos=500, ref='A', alt='AT', strand='+')
    _put_score_table(session, tmp_path, indels={'chr7': [below_the_cut]})
    session.serve()
    with sql.connect() as connection:
        effects_of = (
            'SELECT donor_gain_delta_score_0, donor_loss_delta_score_0, acceptor_gain_delta_score_0, '
            "acceptor_loss_delta_score_0 FROM spliceai2.indels WHERE chrom = 'chr7' AND pos = 500 AND ref = 'A' "
            "AND alt = '{}'"
        )
        held = connection.execute(effects_of.format('AT')).fetchall()
        not_held = connection.execute(effects_of.format('ATT')).fetchall()
    assert held == [(None, None, None, None)]
    assert not_held == []


def test_genes_states_a_gene_that_hgnc_does_not_have_without_a_symbol(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_score_table(
        session, tmp_path, genes=[_GENE_ON_PLUS, spliceai2_table_files.gene('ENSG90000000003', 'chrX', 50, 60, '-')]
    )
    session.serve()
    with sql.connect() as connection:
        genes = connection.execute('SELECT * FROM spliceai2.genes ORDER BY gene_id').fetchall()
    assert genes == [
        ('ENSG90000000001', 'chr7', 100, 900, '+', 'TSTONE', 'HGNC:9000001'),
        ('ENSG90000000003', 'chrX', 50, 60, '-', None, None),
    ]


def test_a_query_that_compares_chrom_with_constants_reads_the_files_of_those_chromosomes_alone(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """A lookup of one position asks the channel for one chromosome's file, and not for the 23 others."""
    rows = {
        chromosome: [spliceai2_table_files.score(chrom=chromosome, pos=500, ref='A', alt='C', strand='+')]
        for chromosome in ('chr7', 'chr9', 'chr12')
    }
    _put_score_table(session, tmp_path, snvs=rows, indels=rows)
    served = session.serve()
    with sql.connect() as connection:
        # Making a view reads the footer of the table's first file, for the columns.
        assert _score_files_asked_for(served, spliceai2_scores.SNVS) == {'chr1'}
        assert _score_files_asked_for(served, spliceai2_scores.INDELS) == {'chr1'}
        one = connection.execute("SELECT chrom, pos FROM spliceai2.snvs WHERE chrom = 'chr7' AND pos = 500").fetchall()
        assert _score_files_asked_for(served, spliceai2_scores.SNVS) == {'chr1', 'chr7'}
        several = connection.execute(
            "SELECT chrom FROM spliceai2.snvs WHERE chrom IN ('chr9', 'chr12') ORDER BY chrom"
        ).fetchall()
        assert _score_files_asked_for(served, spliceai2_scores.SNVS) == {'chr1', 'chr7', 'chr9', 'chr12'}
        given = connection.execute('SELECT chrom FROM spliceai2.indels WHERE chrom = ?', ['chr9']).fetchall()
        assert _score_files_asked_for(served, spliceai2_scores.INDELS) == {'chr1', 'chr9'}
    assert one == [('chr7', 500)]
    assert several == [('chr12',), ('chr9',)]
    assert given == [('chr9',)]


def test_a_query_that_states_no_chromosome_reads_every_file_of_the_table(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    row = spliceai2_table_files.score(chrom='chr7', pos=500, ref='A', alt='C', strand='+')
    _put_score_table(session, tmp_path, snvs={'chr7': [row]})
    served = session.serve()
    with sql.connect() as connection:
        assert connection.execute('SELECT chrom FROM spliceai2.snvs WHERE pos = 500').fetchall() == [('chr7',)]
    assert _score_files_asked_for(served, spliceai2_scores.SNVS) == set(spliceai2_scores.SNVS.chromosomes)
    assert _score_files_asked_for(served, spliceai2_scores.INDELS) == {'chr1'}


@pytest.mark.parametrize('chrom', ['chrY', 'chrM', '7'], ids=['no file of the table', 'no chromosome', 'no prefix'])
def test_a_query_for_a_chromosome_that_the_table_has_no_file_for_finds_no_row_and_reads_no_file(
    session: _Session, tmp_path: pathlib.Path, chrom: str
) -> None:
    """The table has no insertions or deletions for chrY, and no file of any kind under another name."""
    row = spliceai2_table_files.score(chrom='chr7', pos=500, ref='A', alt='AT', strand='+')
    _put_score_table(session, tmp_path, indels={'chr7': [row]})
    served = session.serve()
    with sql.connect() as connection:
        assert connection.execute('SELECT pos FROM spliceai2.indels WHERE chrom = ?', [chrom]).fetchall() == []
    # The one file is the table's first, whose footer the making of the view read.
    assert _score_files_asked_for(served, spliceai2_scores.INDELS) == {'chr1'}


def test_a_condition_on_pos_leaves_the_row_groups_of_other_positions_unread_through_a_score_tables_view(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """A file's rows are in the order of ``pos``, so a row group's statistics say whether it can hold a position."""
    folder = _put_score_table(session, tmp_path)
    rows = [
        spliceai2_table_files.score(chrom='chr7', pos=100 + n, ref='A', alt='C', strand='+')
        for n in range(5 * _ROW_GROUP_ROWS)
    ]
    spliceai2_table_files.write_parquet(
        folder / spliceai2_scores.SNVS.file_name('chr7'),
        rows,
        spliceai2_scores.SCORE_COLUMN_TYPES,
        row_group_rows=_ROW_GROUP_ROWS,
    )
    _take_score_table(session, folder)
    session.serve()
    with sql.connect() as connection:
        scan = _scan(connection, "SELECT alt FROM spliceai2.snvs WHERE chrom = 'chr7' AND pos = 5000")
    assert (scan['row_groups_scanned'], scan['row_groups']) == (1, 5)


def test_the_score_tables_views_stand_beside_the_other_views_and_change_none_of_their_names(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_set(session, 'f-7', '57')
    _put_snapshot(session, tmp_path)
    _put_score_table(session, tmp_path)
    session.serve()
    with sql.connect() as connection:
        views = _views(connection)
        plain = connection.execute('SHOW TABLES').fetchall()
        assert connection.execute('SELECT count(*) FROM spliceai2.genes').fetchall() == [(2,)]
        assert _whole(connection, 'variants') == _whole_table_of('f-7', '57', 'variants')
    assert views >= _SCORE_TABLE_VIEWS | _SNAPSHOT_VIEWS
    assert sorted(plain) == [('transcripts',), ('variants',)]


def test_a_connection_without_names_has_no_view_of_the_score_table_either(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    _put_score_table(session, tmp_path)
    served = session.serve()
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()
        assert sql.SPLICEAI2_SCHEMA not in _schemas(connection)
        genes = spliceai2_scores.guest_path(spliceai2_scores.GENES_FILE_NAME)
        by_address = connection.execute(f"SELECT count(*) FROM read_parquet('{served.base}{genes}')").fetchall()  # noqa: S608 - a test's own address
    assert by_address == [(2,)]


@pytest.mark.parametrize('file_name', ['snv/chr1.parquet', 'indel/chrX.parquet', 'genes.parquet'])
def test_part_of_a_score_table_among_the_files_fails_the_connect_and_leaves_no_engine(
    session: _Session, tmp_path: pathlib.Path, file_name: str
) -> None:
    """The worker serves a table whole or not at all, so a list that lacks one of its files is not the worker's."""
    _put_score_table(session, tmp_path)
    missing = spliceai2_scores.guest_path(file_name)
    del session.files[missing]
    session.serve()
    with pytest.raises(OSError, match=f'47 of the 48 Parquet files of the SpliceAI2 score table and not {missing}'):
        sql.connect()
    # A process has one engine, opened with the names or without: the failed attempt left none to refuse this one.
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()


@pytest.mark.parametrize(
    ('file_name', 'table'),
    [('snv/chr1.parquet', 'snvs'), ('indel/chr1.parquet', 'indels'), ('genes.parquet', 'genes')],
)
def test_a_score_table_file_that_is_not_parquet_fails_the_connect_with_an_error_that_names_the_table_and_the_way_on(
    session: _Session, tmp_path: pathlib.Path, file_name: str, table: str
) -> None:
    """The failed attempt leaves no database, and the call the error names opens one that reads another file."""
    _put_score_table(session, tmp_path)
    file = spliceai2_scores.guest_path(file_name)
    session.files[file] = b'not a Parquet file, and longer than the footer a reader looks for'
    served = session.serve()
    with pytest.raises(sql.SpliceAi2TablesError) as caught:
        sql.connect()
    message = str(caught.value)
    assert repr(table) in message
    assert file in message
    assert _WITHOUT_NAMES in message
    assert f'{served.base} followed by' in message
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()
        other = spliceai2_scores.guest_path('snv/chr7.parquet')
        assert connection.execute(f"SELECT count(*) FROM read_parquet('{served.base}{other}')").fetchall() == [(0,)]  # noqa: S608 - a test's own address


def test_a_launch_whose_channel_does_not_answer_fails_the_connect_at_its_first_read_and_leaves_no_engine(
    session: _Session,
) -> None:
    """Nothing listens at the channel's address: the error states the address, and no connection is without views."""
    _put_set(session, 'f-7', '57')
    served = session.serve()
    session.close()
    with pytest.raises(OSError, match=f'{served.base}{sql.FILE_NAMES} could not be read through the file channel'):
        sql.connect()
    # A process has one engine, opened with the names or without: the failed attempt left none to refuse this one.
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()


def test_naming_the_tables_reads_each_footer_once_and_the_configuration_is_locked_after_them(
    session: _Session,
) -> None:
    """A later query that the footer alone answers asks storage for nothing more."""
    directory = _put_set(session, 'f-7', '57')
    served = session.serve()
    with sql.connect() as connection:
        (cached,) = connection.execute(_CACHED_BYTES).fetchone() or (0,)
        assert cached > 0
        asked = {table: served.requests_for(f'{directory}/{table}.parquet') for table in ('variants', 'transcripts')}
        assert all(count > 0 for count in asked.values())
        for table in ('variants', 'transcripts'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone() == (_TABLE_ROWS,)  # noqa: S608
            assert served.requests_for(f'{directory}/{table}.parquet') == asked[table]
        assert connection.execute(_CACHED_BYTES).fetchone() == (cached,)
        with pytest.raises(duckdb.InvalidInputException, match='the configuration has been locked'):
            connection.execute('SET threads = 8')


def test_the_engine_reads_no_range_of_a_file_twice_in_one_process(session: _Session) -> None:
    """The channel's answers let a reader keep what it read, and the engine does, across its connections."""
    directory = _put_set(session, 'f-7', '57')
    served = session.serve()
    with sql.connect() as first, sql.connect() as second:
        assert _whole(first, 'variants') == _whole_table_of('f-7', '57', 'variants')
        asked = served.requests_for(f'{directory}/variants.parquet')
        assert _whole(second, 'variants') == _whole_table_of('f-7', '57', 'variants')
        assert served.requests_for(f'{directory}/variants.parquet') == asked


@pytest.mark.parametrize(
    ('query', 'answer'),
    [
        ('SELECT sum(i) FROM variants', (_SUM_OF_I,)),
        ('SELECT sum(i), sum(j) FROM variants', (_SUM_OF_I, -_SUM_OF_I)),
    ],
    ids=['one-column', 'two-columns-either-side-of-the-unread-ones'],
)
def test_a_query_asks_the_channel_for_no_column_it_does_not_read(
    session: _Session, query: str, answer: tuple[int, ...]
) -> None:
    """The columns a query does not read hold most of the file, and the channel is asked for a small part of it.

    The count is of every byte the channel asked storage for, the footer that naming the table read among them.
    Two columns that a query reads lie apart in each row group, with the unread ones between them, and a fetch of
    both as one range would take those along. Left to choose the gap, the engine may take none of them along over
    a file this small, so what this holds the helper to is a gap smaller than a row group's unread columns.
    """
    directory = _put_set(session, 'f-7', '57')
    name = f'{directory}/variants.parquet'
    session.files[name] = session.written(
        _WRITE_TABLE_WITH_WIDE_COLUMNS.format(row_group_rows=_ROW_GROUP_ROWS), [_TABLE_ROWS]
    )
    served = session.serve()
    with sql.connect() as connection:
        assert connection.execute(query).fetchone() == answer
    assert served.bytes_asked_of(name) < len(session.files[name]) // 4


_VARIANTS = {'table': 'variants', 'path': 'variants.parquet'}
_TRANSCRIPTS = {'table': 'transcripts', 'path': 'transcripts.parquet'}
_Fault = Callable[[_Session, pathlib.PurePosixPath], None]
# Arrays inside one another, many times more than any build of the JSON parser reads before it gives up.
_NESTED_PAST_ANY_PARSER = 100_000


def _manifest_holds(content: bytes) -> _Fault:
    def fault(session: _Session, directory: pathlib.PurePosixPath) -> None:
        session.files[str(directory / guest_paths.MANIFEST_FILE_NAME)] = content

    return fault


def _manifest_reads(text: str) -> _Fault:
    return _manifest_holds(text.encode())


def _manifest_lists(*entries: object) -> _Fault:
    return _manifest_holds(_manifest(entries))


def _manifest_is_longer_than_a_read_takes(session: _Session, directory: pathlib.PurePosixPath) -> None:
    """Only its length is at fault: the manifest lists the set's tables, and the spaces after it are JSON too."""
    as_it_should_be = _manifest([_VARIANTS, _TRANSCRIPTS])
    session.files[str(directory / guest_paths.MANIFEST_FILE_NAME)] = as_it_should_be.ljust(
        sql._CHANNEL_ANSWER_LIMIT_BYTES + 1
    )


def _second_table_is_named(name: str) -> _Fault:
    return _manifest_lists(_VARIANTS, {**_TRANSCRIPTS, 'table': name})


def _second_table_has_the_file(file_name: str) -> _Fault:
    return _manifest_lists(_VARIANTS, {**_TRANSCRIPTS, 'path': file_name})


def _without(file_name: str) -> _Fault:
    def fault(session: _Session, directory: pathlib.PurePosixPath) -> None:
        del session.files[str(directory / file_name)]

    return fault


def _second_file_is_no_parquet(session: _Session, directory: pathlib.PurePosixPath) -> None:
    session.files[str(directory / 'transcripts.parquet')] = b'a file that is not Parquet, longer than a footer'


# Each fault in a set of the tables `variants` and `transcripts`, the entry of the manifest the error has to state
# (none for a fault of the manifest as a whole), and what else it has to say.
_FAULTS = [
    pytest.param(_manifest_reads('{"tables": ['), None, ['JSON'], id='manifest-is-not-json'),
    pytest.param(_manifest_holds(b'\x80\x81\x82\x83'), None, ['JSON', "'utf-8' codec"], id='manifest-is-no-text'),
    pytest.param(
        _manifest_reads('[' * _NESTED_PAST_ANY_PARSER + ']' * _NESTED_PAST_ANY_PARSER),
        None,
        ['nests its values more deeply'],
        id='manifest-is-nested-past-the-parser',
    ),
    pytest.param(
        _manifest_is_longer_than_a_read_takes,
        None,
        [f'larger than {sql._CHANNEL_ANSWER_LIMIT_BYTES} bytes'],
        id='manifest-is-too-large',
    ),
    pytest.param(_without(guest_paths.MANIFEST_FILE_NAME), None, ['no manifest'], id='manifest-is-absent'),
    pytest.param(_manifest_reads('{"members": []}'), None, ['"tables"'], id='manifest-has-no-tables'),
    pytest.param(_manifest_reads('{"tables": {"variants": "variants.parquet"}}'), None, ['"tables"'], id='no-list'),
    pytest.param(_manifest_reads('[]'), None, ['"tables"'], id='manifest-is-no-object'),
    pytest.param(_manifest_reads('{"tables": []}'), None, ['"tables"', 'no table'], id='manifest-lists-no-table'),
    pytest.param(_manifest_lists(_VARIANTS, 'transcripts.parquet'), 2, ['"table"', '"path"'], id='entry-is-no-object'),
    pytest.param(_manifest_lists(_VARIANTS, {'table': 'transcripts'}), 2, ['"path"'], id='entry-names-no-file'),
    pytest.param(
        _manifest_lists({'path': 'variants.parquet'}, _TRANSCRIPTS), 1, ['"table"'], id='entry-names-no-table'
    ),
    pytest.param(_manifest_lists(_VARIANTS, {'table': 7, 'path': 'x.parquet'}), 2, ['"table"'], id='name-is-no-string'),
    pytest.param(
        _without('transcripts.parquet'), 2, ["'transcripts'", 'transcripts.parquet', 'not among'], id='no-file'
    ),
    pytest.param(
        _manifest_lists(_VARIANTS, _TRANSCRIPTS, {**_TRANSCRIPTS, 'table': 'variants'}),
        3,
        ["'variants'", 'entry 1'],
        id='table-named-twice',
    ),
    pytest.param(
        _manifest_lists(_VARIANTS, _TRANSCRIPTS, {**_TRANSCRIPTS, 'table': 'Variants'}),
        3,
        ["'Variants'", 'entry 1', 'case'],
        id='table-named-twice-but-for-case',
    ),
    *(
        pytest.param(_second_table_is_named(name), 2, [repr(name), 'quotes'], id=f'table-named-{label}')
        for name, label in [
            ('sv-transcripts', 'with-a-hyphen'),
            ('1st', 'with-a-digit-first'),
            ('my table', 'with-a-space'),
            ('', 'with-nothing'),
            ('transcripts; DROP VIEW variants', 'with-a-statement'),
            ('order', 'by-a-reserved-word'),
            ('Select', 'by-a-reserved-word-in-another-case'),
        ]
    ),
    *(
        pytest.param(_second_table_is_named(name), 2, [repr(name), 'of its own'], id=f'table-named-as-{label}')
        for name, label in [
            ('duckdb_views', 'a-view-the-engine-lists-tables-through'),
            ('DuckDB_Tables', 'such-a-view-in-another-case'),
            ('pg_tables', 'a-view-of-the-engines-catalog-schema'),
        ]
    ),
    *(
        pytest.param(_second_table_has_the_file(file_name), 2, [repr(file_name), 'directory'], id=f'file-{label}')
        for file_name, label in [
            ('nested/transcripts.parquet', 'in-a-directory-below'),
            ('../annotation-tables-57/transcripts.parquet', 'by-way-of-the-directory-above'),
            ('..', 'is-the-directory-above'),
            ('', 'has-no-name'),
        ]
    ),
    pytest.param(
        _second_file_is_no_parquet, 2, ["'transcripts'", 'transcripts.parquet', 'make a view'], id='no-parquet'
    ),
]


@pytest.mark.parametrize(('fault', 'entry', 'says'), _FAULTS)
def test_a_set_with_a_table_that_cannot_be_named_fails_the_connect_and_names_no_table(
    session: _Session, fault: _Fault, entry: int | None, says: Sequence[str]
) -> None:
    """The error states the manifest by its name in the guest, the entry and the value at fault.

    The failed attempt leaves no database and gives the engine's lock back: once the set is as it should be, the
    next ``connect`` in the same process names its tables.
    """
    directory = _put_set(session, 'f-7', '57')
    as_it_should_be = dict(session.files)
    fault(session, directory)
    session.serve()
    with pytest.raises(sql.AnnotationTablesError) as caught:
        sql.connect()
    message = str(caught.value)
    assert str(directory / guest_paths.MANIFEST_FILE_NAME) in message
    if entry is not None:
        assert f'entry {entry} of "tables"' in message
    for fragment in says:
        assert fragment in message
    assert _WITHOUT_NAMES in message
    session.files = as_it_should_be
    session.serve()
    with sql.connect() as connection:
        assert connection.execute('SELECT count(*) FROM transcripts').fetchone() == (_TABLE_ROWS,)


def test_a_fault_in_one_of_two_sets_fails_the_connect_for_both(session: _Session) -> None:
    _put_set(session, 'f-7', '56')
    faulty = _put_set(session, 'f-7', '57')
    del session.files[str(faulty / 'transcripts.parquet')]
    session.serve()
    with pytest.raises(sql.AnnotationTablesError, match='annotation-tables-57'):
        sql.connect()


def test_a_manifest_the_channel_cannot_read_fails_the_connect_with_the_status(session: _Session) -> None:
    """Storage no longer holds what the run pinned of the manifest, which is a fault of the read and none of the set."""
    directory = _put_set(session, 'f-7', '57')
    served = session.serve()
    manifest = str(directory / guest_paths.MANIFEST_FILE_NAME)
    served.replace(manifest, _manifest([_VARIANTS]))
    with pytest.raises(OSError, match=f'{served.base}{manifest} with status 410'):
        sql.connect()


@contextlib.contextmanager
def _a_channel_that_answers(answer: bytes, *, unsent: int) -> Iterator[int]:
    """Answer every read on a loopback port with ``answer``, which the worker's channel would never give.

    Args:
        answer: The bytes that follow the answer's fields.
        unsent: How many more bytes the answer states than ``answer`` has, before the connection closes.

    Yields:
        The port.
    """

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(http.HTTPStatus.OK)
            self.send_header('Content-Length', str(len(answer) + unsent))
            self.end_headers()
            self.wfile.write(answer)

    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
        serving = threading.Thread(target=server.serve_forever)
        serving.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            serving.join()


@pytest.mark.parametrize(
    ('answer', 'unsent', 'says'),
    [
        pytest.param(
            lambda: b'\n' * (sql._CHANNEL_ANSWER_LIMIT_BYTES + 1),
            0,
            f'holds more than {sql._CHANNEL_ANSWER_LIMIT_BYTES} bytes under ',
            id='more-than-a-read-takes',
        ),
        pytest.param(lambda: b'/data/f-7/reads-s-711/s-711\xe9.cram\n', 0, 'not ASCII text', id='no-text'),
        pytest.param(lambda: b'/data/f-7/reads-s-711/s-711.cram\n', 1, 'IncompleteRead', id='broken-off'),
    ],
)
def test_a_list_of_names_the_helper_cannot_take_fails_the_connect_as_a_fault_of_the_channel(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[], bytes], unsent: int, says: str
) -> None:
    """The error is the channel's, states the address of the list, and leaves no engine and no lock behind."""
    with _a_channel_that_answers(answer(), unsent=unsent) as port:
        monkeypatch.setattr(sql, 'FILES_PORT', port)
        with pytest.raises(OSError, match=says) as caught:
            sql.connect()
    assert f'http://127.0.0.1:{port}{sql.FILE_NAMES}' in str(caught.value)
    # A process has one engine, opened with the names or without: the failed attempt left none to refuse this one.
    with sql.connect(name_tables=False) as connection:
        assert _views(connection) == set()


def test_without_names_the_engine_opens_with_the_same_settings_whatever_a_set_holds(session: _Session) -> None:
    """After a fault in a set, the call the error names gives the documented engine, and a file reads by its address.

    No manifest is read for it: the faulty set's is not JSON, and the call still opens the database.
    """
    whole = _put_set(session, 'f-7', '56')
    faulty = _put_set(session, 'f-7', '57')
    session.files[str(faulty / guest_paths.MANIFEST_FILE_NAME)] = b'{"tables": ['
    served = session.serve()
    with pytest.raises(sql.AnnotationTablesError, match=_WITHOUT_NAMES_PATTERN):
        sql.connect()
    with sql.connect(name_tables=False) as connection, sql.connect(name_tables=False) as second:
        _assert_the_documented_settings_and_no_other(connection, extension=session.extension)
        with pytest.raises(duckdb.InvalidInputException, match='the configuration has been locked'):
            connection.execute('SET threads = 8')
        assert _views(connection) == set()
        assert connection.execute('SHOW ALL TABLES').fetchall() == []
        assert connection.execute(_CACHED_BYTES).fetchone() == (0,)
        by_its_address = f"read_parquet('{served.base}{whole}/variants.parquet')"
        assert _whole(connection, by_its_address) == _whole_table_of('f-7', '56', 'variants')
        connection.execute('CREATE TABLE committed AS SELECT 7 AS seven')
        assert second.execute('SELECT seven FROM committed').fetchone() == (7,)


@pytest.mark.parametrize(
    ('opened_with_names', 'opened_by'),
    [
        (True, r'opened its SQL engine with connect\(\),'),
        (False, f'opened its SQL engine with {_WITHOUT_NAMES_PATTERN},'),
    ],
    ids=['opened-with-names', 'opened-without-names'],
)
def test_a_connect_that_asks_for_the_engine_the_other_way_is_refused_and_told_how_it_was_opened(
    session: _Session, opened_with_names: bool, opened_by: str
) -> None:
    """A process has one database, so the second call cannot have one that differs, and the first keeps its own."""
    _put_set(session, 'f-7', '57')
    session.serve()
    with sql.connect(name_tables=opened_with_names) as connection:
        with pytest.raises(RuntimeError, match=opened_by):
            sql.connect(name_tables=not opened_with_names)
        assert (_views(connection) != set()) == opened_with_names
        with sql.connect(name_tables=opened_with_names) as again:
            assert again.execute('SELECT 42').fetchone() == (42,)


def test_two_sets_whose_ids_differ_only_in_case_fail_the_connect(session: _Session) -> None:
    """The layout tells ``a`` from ``A`` and the engine's schemas do not, so neither set could be named alone."""
    lower, upper = _put_set(session, 'f-7', 'a'), _put_set(session, 'f-7', 'A')
    session.serve()
    with pytest.raises(sql.AnnotationTablesError) as caught:
        sql.connect()
    assert str(lower) in str(caught.value)
    assert str(upper) in str(caught.value)
    assert _WITHOUT_NAMES in str(caught.value)


def test_a_set_in_a_directory_that_is_no_familys_fails_the_connect_and_names_the_directory(session: _Session) -> None:
    """The layout gives a family's directory the family's id, and an id has at most 64 characters."""
    family = _put_set(session, 'f-7', '57').parent
    no_family = family.with_name('f' * 65)
    session.files = {name.replace(f'{family}/', f'{no_family}/'): data for name, data in session.files.items()}
    session.serve()
    with pytest.raises(sql.AnnotationTablesError) as caught:
        sql.connect()
    assert f'the directory {no_family},' in str(caught.value)
    assert _WITHOUT_NAMES in str(caught.value)


def test_a_sample_whose_id_has_the_form_of_a_sets_directory_fails_the_connect(session: _Session) -> None:
    """The layout gives such a sample a directory that reads as a set's, and that directory holds no manifest.

    The helper tells a set's directory by its name alone. The error names the directory and both of the things it
    can be, and the family's whole set beside it is not named either.
    """
    _put_set(session, 'f-7', '57')
    of_the_sample = _put_reads(session, 'f-7', 'annotation-tables-s1')
    session.serve()
    with pytest.raises(sql.AnnotationTablesError) as caught:
        sql.connect()
    message = str(caught.value)
    assert f'{of_the_sample} has the name' in message
    assert str(of_the_sample / guest_paths.MANIFEST_FILE_NAME) in message
    assert "not among the set's files" in message
    assert 'a sample whose id' in message
    assert _WITHOUT_NAMES in message


def test_a_sample_whose_id_is_a_sets_directory_name_shares_that_sets_directory(session: _Session) -> None:
    """The layout places such a sample's files in the set's directory, and the helper names the set's tables.

    The sample's files are among the files of the directory that the set's manifest does not name, so they have
    no view.
    """
    of_the_set = _put_set(session, 'f-7', '57')
    of_the_sample = _put_reads(session, 'f-7', of_the_set.name)
    assert of_the_sample == of_the_set
    session.serve()
    schema = sql.schema_name(family_id='f-7', file_set_id='57')
    with sql.connect() as connection:
        assert _views(connection) == {
            (holder, table) for holder in (schema, _DEFAULT_SCHEMA) for table in ('variants', 'transcripts')
        }
        assert _whole(connection, 'variants') == _whole_table_of('f-7', '57', 'variants')


def test_a_sets_schema_is_named_from_the_ids_of_its_directory() -> None:
    assert sql.schema_name(family_id='f-7', file_set_id='57') == 'family_f_d7_tables_57'


def test_each_sets_manifest_is_given_as_json_by_the_sets_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {
        '/data/f-7/annotation-tables-56/manifest.json': b'{"schema_version": "0.5.1", "tables": []}',
        '/data/f-7/annotation-tables-56/variants.parquet': b'',
        '/data/f-8/annotation-tables-57/manifest.json': b'{"schema_version": "0.5.2"}',
        '/data/f-8/s-1/s-1.cram': b'',
    }

    with served_files.serving(files) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)
        manifests = sql.manifests()

    assert manifests == {
        'family_f_d7_tables_56': {'schema_version': '0.5.1', 'tables': []},
        'family_f_d8_tables_57': {'schema_version': '0.5.2'},
    }


def test_a_session_without_annotation_tables_has_no_manifest() -> None:
    assert sql.manifests() == {}


@pytest.mark.parametrize(
    ('manifest', 'fault'),
    [
        pytest.param(b'{"tables": [', 'is not JSON', id='not-json'),
        pytest.param(b'["variants"]', 'is not a JSON object', id='no-object'),
        pytest.param(b' ' * (sql._CHANNEL_ANSWER_LIMIT_BYTES + 1), 'is larger than', id='too-large'),
    ],
)
def test_a_manifest_that_cannot_be_read_as_a_json_object_is_refused_with_its_place_and_the_fault(
    monkeypatch: pytest.MonkeyPatch, manifest: bytes, fault: str
) -> None:
    with served_files.serving({'/data/f-7/annotation-tables-56/manifest.json': manifest}) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)

        with pytest.raises(
            sql.AnnotationTablesError, match=rf'manifest /data/f-7/annotation-tables-56/manifest\.json {fault}'
        ):
            sql.manifests()


def test_a_set_without_a_manifest_among_its_files_is_refused_by_manifests(monkeypatch: pytest.MonkeyPatch) -> None:
    with served_files.serving({'/data/f-7/annotation-tables-56/variants.parquet': b''}) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)

        with pytest.raises(sql.AnnotationTablesError, match='no manifest at /data/f-7/annotation-tables-56/manifest'):
            sql.manifests()


def test_the_snapshots_manifest_is_given_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {'/reference/panelapp-australia/manifest.json': b'{"crawled_at": "2026-11-16T01:42:00Z"}'}

    with served_files.serving(files) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)
        manifest = sql.panelapp_australia_manifest()

    assert manifest == {'crawled_at': '2026-11-16T01:42:00Z'}


def test_a_session_without_the_snapshot_has_no_manifest_of_it() -> None:
    assert sql.panelapp_australia_manifest() is None


@pytest.mark.parametrize('manifest', [b'{"crawled_at": ', b'"2026-11-16T01:42:00Z"'], ids=['not-json', 'no-object'])
def test_a_manifest_of_the_snapshot_that_is_no_json_object_is_refused_with_its_place(
    monkeypatch: pytest.MonkeyPatch, manifest: bytes
) -> None:
    with served_files.serving({'/reference/panelapp-australia/manifest.json': manifest}) as served:
        monkeypatch.setattr(sql, 'FILES_PORT', served.port)

        with pytest.raises(sql.PanelAppAustraliaTablesError, match=r'/reference/panelapp-australia/manifest\.json'):
            sql.panelapp_australia_manifest()


def test_no_two_sets_share_a_schema_name_and_every_name_needs_no_quotes() -> None:
    """Ids built from the characters the name's rule rewrites and from the word between the two ids.

    The engine ignores case in a name, so the names are counted as it compares them: two differ unless the ids
    they were made from differ only in the case of a letter.
    """
    pieces = ['-', '_', 'd', 'D', 't', 'tables', '7']
    ids = [''.join(chosen) for length in (1, 2, 3) for chosen in itertools.product(pieces, repeat=length)]
    pairs = list(itertools.product(ids, repeat=2))
    names = {sql.schema_name(family_id=family_id, file_set_id=file_set_id) for family_id, file_set_id in pairs}
    assert len(names) == len(pairs)
    apart_from_case = {(family_id.lower(), file_set_id.lower()) for family_id, file_set_id in pairs}
    assert len({name.lower() for name in names}) == len(apart_from_case)
    with duckdb.connect() as parser:
        for name in itertools.islice(sorted(names), 0, None, 97):
            assert parser.extract_statements(_WHOLE_TABLE.format(table=f'{name}.variants'))
    assert all(name.isascii() and name.replace('_', 'a').isalnum() and not name[0].isdigit() for name in names)


@pytest.mark.parametrize('not_an_id', ['', 'f 7', 'f/7', 'f.7', 'a' * 65])
def test_a_schema_name_is_refused_for_an_id_the_layout_could_not_hold(not_an_id: str) -> None:
    with pytest.raises(ValueError, match='family id'):
        sql.schema_name(family_id=not_an_id, file_set_id='57')
    with pytest.raises(ValueError, match='file set id'):
        sql.schema_name(family_id='f-7', file_set_id=not_an_id)
