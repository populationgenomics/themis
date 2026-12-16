"""Opening the SQL engine inside the sandbox job's limits, for code-mode snippets.

The engine is DuckDB, in process. It sizes itself for the machine it sees, which has more processors than the sandbox
job and memory that the job's other processes share. So ``connect`` opens the process's one database with the job's
limits, and locks its configuration::

    from themis.agent import sql

    con = sql.connect()
    con.sql('DESCRIBE variants').show()

The database runs queries on 4 threads, keeps at most ``2GB`` in memory, and spills at most ``1GB`` beyond that.
These limits bind only a connection from ``connect``. ``duckdb.connect()`` and ``duckdb.sql()`` get the engine's
defaults, and past the job's memory the platform ends the whole execution, where the engine would have failed one
statement.

- A statement that cannot spill and reaches the memory limit, or one whose spill reaches the spill limit, raises
  ``duckdb.OutOfMemoryException``, and the connection stays usable. The engine refuses every ``SET``, ``RESET`` and
  ``PRAGMA`` of a configuration option, the ones its out-of-memory message suggests among them. ``SET VARIABLE``,
  ``SET schema``, ``SET search_path``, ``AT TIME ZONE`` and ``EXPLAIN ANALYZE`` still work.
- A test on the elements of a list column that is written as a subquery or a join can end in the engine's
  out-of-memory error on ``variants``: ``x = ANY(list_column)``, ``EXISTS (SELECT … FROM unnest(list_column) …)``,
  or ``FROM variants, unnest(list_column) AS t(e) WHERE e = x``. ``list_contains(list_column, x)`` does not.
- ``list_has_any(list_column, xs)`` with a long constant list ``xs`` is tested on every row of the table, which is
  slow on ``variants``. With ``xs`` as a scalar subquery, ``(SELECT list(id) FROM ids)``, it is tested only on the
  rows that the other conditions leave.
- One process in the sandbox holds the engine at a time, from its first ``connect`` until it exits. ``connect`` in any
  other process raises at once.
- A fork of the process that opened the engine cannot use it, and ``multiprocessing`` forks by default: ``connect``
  raises there, and a statement on an inherited connection never returns.
- Each table of each of the session's sets of annotation tables is a view over the table's file, under the name its
  set's ``manifest.json`` gives it, in the schema ``schema_name`` gives the set. Where the session has exactly one
  set, the views exist under their plain names too, so ``variants`` is that set's table. Where it has several, no
  plain name exists: ``SHOW TABLES`` lists nothing, and ``SHOW ALL TABLES`` lists the tables of every schema.
- ``connect`` names every table of every set, or it raises ``AnnotationTablesError``, which states the fault, and
  leaves no engine open. ``connect(name_tables=False)`` then opens the same engine with no view, for a query that
  reads a file by its address.
- Where the session's files hold the PanelApp Australia snapshot, its two tables are the views
  ``panelapp_australia.panels`` and ``panelapp_australia.entries``, and
  ``/skills/reading-panelapp-australia/SKILL.md`` says what they do not show. In a session without the
  snapshot, the schema ``panelapp_australia`` does not exist. Where ``connect`` cannot make one of the two views, it
  raises ``PanelAppAustraliaTablesError``, which states the file, and leaves no engine open.
  ``connect(name_tables=False)`` has no view of the snapshot either.
- Illumina's precomputed SpliceAI2 scores are the views ``spliceai2.snvs``, ``spliceai2.indels`` and
  ``spliceai2.genes``, and ``/skills/reading-spliceai2-scores/SKILL.md`` says what a row and a missing
  row mean. ``snvs`` and ``indels`` read one file for each chromosome, and a query that compares ``chrom`` with
  constants reads those chromosomes' files alone.
"""

# Guest-side: shipped into the guest rootfs as `themis.agent.sql`. Why the limits, the lock and the views are as they
# are: docs/design/family-data.md, "The SQL engine is told the job's limits".

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import fcntl
import http
import http.client
import json
import os
import pathlib
import re
import shutil
import tempfile
import threading
from collections.abc import Collection, Mapping, Sequence

import duckdb

from themis.family_data import guest_paths
from themis.reference_data import panelapp_australia_snapshot, spliceai2_scores

THREADS = 4
# The engine reads both units as decimal: 2 * 10**9 bytes, reported as 1.8 GiB, and 10**9, reported as 953.6 MiB.
MEMORY_LIMIT = '2GB'
SPILL_LIMIT = '1GB'
# No engine setting: the spill lies in the job's memory, which has to hold both limits, this much for the process
# that runs the agent loop, which nothing but the job's memory bounds, and this much for the rest.
HARNESS_ALLOWANCE = '2GB'
REST_OF_JOB_ALLOWANCE = '1GB'
# The guest's /tmp is a tmpfs of its own, new at every launch.
SPILL_DIRECTORY = pathlib.Path('/tmp/duckdb-spill')  # noqa: S108
# The directory every launch of an execution binds.
ENGINE_LOCK_DIRECTORY = pathlib.Path('/workspace')
# The extension the engine reads a file at an HTTP address with, where the guest image holds it. The engine's
# Python package is built without it, and the guest can download nothing.
HTTPFS_EXTENSION = pathlib.Path('/usr/local/lib/duckdb/httpfs.duckdb_extension')
# The connections the engine holds to the file channel at once, fewer than the channel serves. The engine's own
# figure follows the processors it sees.
FILE_CHANNEL_CONNECTIONS = 20
# Unset, the engine's cost model widens this gap over a fast link and fetches columns that a query does not read.
PARQUET_PREFETCH_COLUMN_GAP = 0
# The name the file channel answers with the names of the session's files, one to a line.
FILE_NAMES = '/files'
# The port of the guest's loopback interface that the worker serves the file channel on. The worker states it for
# itself (`file_channel.GUEST_PORT`), and no guest module imports the worker's.
FILES_PORT = 7375

# The schema that holds the views of the PanelApp Australia snapshot's tables. No set's schema has this name:
# `schema_name` starts each of those with `family_`.
PANELAPP_AUSTRALIA_SCHEMA = 'panelapp_australia'
# The schema that holds the views of the SpliceAI2 score table's tables, which no set's schema is named either.
SPLICEAI2_SCHEMA = 'spliceai2'

_DATA_ROOT = pathlib.PurePosixPath(guest_paths.ROOT)
# How long the channel may leave a read of the names or of a manifest without an answer.
_CHANNEL_TIMEOUT_S = 30.0
# The most bytes such a read takes of an answer. A manifest is tens of kilobytes, and the names are fewer.
_CHANNEL_ANSWER_LIMIT_BYTES = 4 * 1024 * 1024
_DEFAULT_SCHEMA = 'main'
# With the default schema, the schemas whose views a query reaches by a bare name.
_CATALOG_SCHEMA = 'pg_catalog'
_MANIFEST_TABLES = 'tables'
_ENTRY_TABLE = 'table'
_ENTRY_FILE = 'path'
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_WITHOUT_NAMES = 'connect(name_tables=False)'


class AnnotationTablesError(Exception):
    """A set of annotation tables of the session has a table that ``connect`` cannot name. The message states which."""

    def __init__(self, fault: str) -> None:
        super().__init__(
            f'{fault}. connect() names every table of every set of the session or leaves no engine open, and the '
            "session's files are the same for the whole of a run: the fault lies in what was registered "
            f'for the family and stays until that is corrected, and until then {_WITHOUT_NAMES} opens the engine '
            'inside the same limits with no table named.'
        )


class PanelAppAustraliaTablesError(Exception):
    """``connect`` cannot name a table of the PanelApp Australia snapshot. The message states the table's file."""

    def __init__(self, fault: str, *, base: str) -> None:
        super().__init__(
            f'{fault}. connect() names both tables of the snapshot or leaves no engine open, and the '
            "session's files are the same for the whole of a run: the fault lies in the snapshot that the "
            f'deployment holds and stays for this run. {_WITHOUT_NAMES} opens the engine inside the same limits '
            "with no table named, of the snapshot or of a family's set, and a query there reads a file by its "
            f"address, which is {base} followed by the file's name."
        )


class SpliceAi2TablesError(Exception):
    """``connect`` cannot name a table of the SpliceAI2 score table. The message states the table."""

    def __init__(self, fault: str, *, base: str) -> None:
        super().__init__(
            f'{fault}. The fault lies in the table that the deployment holds and stays for this run. '
            f'{_WITHOUT_NAMES} opens the engine with no table named, and a query there reads a file by its '
            f"address, which is {base} followed by the file's name."
        )


class _AnswerTooLargeError(OSError):
    """The file channel holds more under a name than ``_CHANNEL_ANSWER_LIMIT_BYTES``. The message states the name."""


def connect(*, name_tables: bool = True) -> duckdb.DuckDBPyConnection:
    """Open a connection to the process's in-memory DuckDB database, which holds itself to the sandbox job's limits.

    The database runs queries on ``THREADS`` threads, keeps at most ``MEMORY_LIMIT`` in memory, and spills what
    exceeds that to ``SPILL_DIRECTORY``, up to ``SPILL_LIMIT``. It caches the footers of the Parquet files it
    reads, it fetches two byte ranges of such a file as one only where at most ``PARQUET_PREFETCH_COLUMN_GAP`` bytes
    lie between them, it takes a lambda written with an arrow (``x -> x + 1``) as well as one written
    ``lambda x: x + 1``, and its configuration is locked. It reads a file at its HTTP address, through the
    extension at ``HTTPFS_EXTENSION``, on at most ``FILE_CHANNEL_CONNECTIONS`` connections. Every other setting is
    the engine's default. The connection's progress bar is off.

    Every table of every set of annotation tables among the session's files is a view over the address of the
    table's file, under the name its set's manifest gives it, in the schema ``schema_name`` gives the set. Where
    the session has exactly one set, the same views exist under their plain names as well, so
    ``SELECT ... FROM variants`` reads that set's table. Where it has several sets, no plain name exists and
    ``SHOW TABLES`` lists nothing, so list the tables of every schema with ``SHOW ALL TABLES``. Where it has no
    set, there is no view of an annotation table.

    Where the session's files hold the PanelApp Australia snapshot, each of its two tables is a view over the
    address of the table's file, ``panels`` and ``entries`` in the schema ``PANELAPP_AUSTRALIA_SCHEMA``, with any
    number of sets and with none.

    Args:
        name_tables: With ``False``, the database has the same limits and the same locked configuration, and
            ``connect`` reads no manifest and makes no view, which leaves a query to read a file by its address
            after ``AnnotationTablesError``, ``PanelAppAustraliaTablesError`` or ``SpliceAi2TablesError``. A
            process's database is opened with the names or without them, so once it is open, a call that asks
            for the other raises ``RuntimeError``.

    Raises:
        OSError: ``SPILL_DIRECTORY`` cannot be created, emptied or written to, ``ENGINE_LOCK_DIRECTORY`` cannot
            be opened or locked, or the file channel does not give the names of the session's files or a set's
            manifest, gives a list of names that is too large or is not ASCII text, lists the file of one
            table of the PanelApp Australia snapshot without the file of the other, or lists some of the
            Parquet files of the SpliceAI2 score table and not all of them. No database is opened.
        RuntimeError: Another process in the sandbox holds the engine, this process is a fork of the one that
            opened the database, or this process opened its database with the other value of ``name_tables``.
            No database is opened.
        AnnotationTablesError: A set has a table that cannot be named: the set has no manifest, or one that is
            too large, is not JSON or lists no table, or an entry of the manifest lacks a table name or a file
            name, gives a name that a query would have to quote, that the engine has a view of its own under or
            that another entry gives, or names a file that is not among the set's files or is not Parquet. No
            database stays open.
        PanelAppAustraliaTablesError: The engine cannot make a view over the file of a table of the PanelApp
            Australia snapshot, as over one that is not Parquet. No database stays open.
        SpliceAi2TablesError: The engine cannot make a view over a table of the SpliceAI2 score table. No
            database stays open.
        duckdb.IOException: The engine could not load the extension or read the file of a table. No database
            stays open.
    """
    return _ENGINE.connection(name_tables=name_tables)


def schema_name(*, family_id: str, file_set_id: str) -> str:
    """The schema that holds the views of one set of annotation tables.

    The name is ``family_<family id>_tables_<file set id>``. An id may hold ``-``, which no name in SQL can
    without quotes, so each ``-`` of an id is written ``_d`` and each ``_`` is written ``__``. Read from the left,
    a ``_`` in the name therefore starts ``__``, ``_d`` or the ``_tables_`` between the two ids, and the name
    gives back both ids: no two sets share one. The engine ignores case in a name, so ``connect`` raises where
    two of the session's sets have ids that differ only in the case of a letter.

    Args:
        family_id: The family whose set it is, as ``DescribeFamily`` and the set's guest path give it.
        file_set_id: The set's id, as ``DescribeFamily`` and the set's guest path give it.

    Raises:
        ValueError: An id is not 1 to 64 characters of ``[A-Za-z0-9_-]``, so it is no id of the guest layout.
    """
    for what, value in (('family id', family_id), ('file set id', file_set_id)):
        if not guest_paths.is_path_safe(value):
            raise ValueError(f'the {what} is not 1 to 64 characters of [A-Za-z0-9_-]')
    return f'family_{_in_a_name(family_id)}_tables_{_in_a_name(file_set_id)}'


def manifests() -> dict[str, dict[str, object]]:
    """The ``manifest.json`` of each of the session's sets of annotation tables, as JSON, by the set's schema.

    Raises:
        OSError: The file channel does not give the names of the session's files, or a manifest.
        AnnotationTablesError: A set lies in a directory that is no family's, has no manifest, or has a manifest
            that is too large or is not a JSON object.
    """
    channel = _FileChannel(FILES_PORT)
    documents: dict[str, dict[str, object]] = {}
    for (directory, file_set_id), file_names in sorted(_files_by_set(_session_file_names(channel)).items()):
        document = _manifest_document(channel, directory, file_names)
        if not isinstance(document, dict):
            raise AnnotationTablesError(
                f'the manifest {directory / guest_paths.MANIFEST_FILE_NAME} is not a JSON object'
            )
        documents[_set_schema(directory, file_set_id)] = document
    return documents


def panelapp_australia_manifest() -> dict[str, object] | None:
    """The ``manifest.json`` of the PanelApp Australia snapshot, as JSON; ``None`` in a session without the snapshot.

    Raises:
        OSError: The file channel does not give the names of the session's files or the manifest, or gives a
            manifest that is too large.
        PanelAppAustraliaTablesError: The manifest is not a JSON object.
    """
    channel = _FileChannel(FILES_PORT)
    manifest = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.MANIFEST_FILE_NAME)
    if manifest not in _session_file_names(channel):
        return None
    try:
        document = json.loads(channel.read(manifest))
    except (RecursionError, ValueError) as error:
        raise PanelAppAustraliaTablesError(
            f'the manifest {manifest} of the PanelApp Australia snapshot is not JSON ({error})', base=channel.base
        ) from error
    if not isinstance(document, dict):
        raise PanelAppAustraliaTablesError(
            f'the manifest {manifest} of the PanelApp Australia snapshot is not a JSON object', base=channel.base
        )
    return document


def _in_a_name(path_safe_id: str) -> str:
    return path_safe_id.replace('_', '__').replace('-', '_d')


@dataclasses.dataclass(frozen=True)
class _Opened:
    """What a process holds once it has opened the engine."""

    engine: duckdb.DuckDBPyConnection
    lock: int
    names_tables: bool


class _ProcessEngine:
    """A process's one database: opened once, by the first caller, and used only by the process that opened it.

    Every ``connect`` hands out a cursor of it, from whichever thread it is called, so the limits are the process's:
    two connections share one memory limit and one spill limit, and closing one leaves the others as they were. A
    table that one connection has created and committed is visible through another. A temporary table, and a table
    of a transaction that is still open, are visible only through the connection that made them.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._opened: _Opened | None = None
        self._inherited = False

    def connection(self, *, name_tables: bool) -> duckdb.DuckDBPyConnection:
        with self._lock:
            if self._inherited:
                raise RuntimeError(
                    'this process is a fork of the one that opened the SQL engine, and a forked process cannot use '
                    'it. Run the query in the process that opened the engine, or, once that process has exited, in '
                    'one that is started on its own and not forked.'
                )
            if self._opened is None:
                lock = _lock_the_engine()
                try:
                    self._opened = _Opened(_open(name_tables=name_tables), lock, name_tables)
                except BaseException:
                    os.close(lock)
                    raise
            elif self._opened.names_tables != name_tables:
                raise RuntimeError(_opened_the_other_way(names_tables=self._opened.names_tables))
            # A cursor has the progress bar off. The engine turns it on only for a connection that
            # `duckdb.connect` opens where `__main__` has no file, as under `python -c`.
            return self._opened.engine.cursor()

    def after_fork_in_child(self) -> None:
        """Leave an engine that the parent opened as it is, for good, and refuse it to this process."""
        self._lock = threading.Lock()  # the inherited one may be held by a thread that does not exist here
        if self._opened is not None:
            self._inherited = True
            # A reference that is never given back: the engine is then never destroyed in this process, where
            # destroying it would delete the spill files its owner is using.
            ctypes.pythonapi.Py_IncRef(ctypes.py_object(self._opened.engine))


# One per process: the limits are a database's, so a second database would hold a second budget.
_ENGINE = _ProcessEngine()


def _after_fork_in_child() -> None:
    _ENGINE.after_fork_in_child()


os.register_at_fork(after_in_child=_after_fork_in_child)


def _opened_the_other_way(*, names_tables: bool) -> str:
    """What a ``connect`` is told that asks for the engine the other way than this process opened it."""
    if names_tables:
        opened, state = 'connect()', "the session's annotation tables have their names in it"
    else:
        opened, state = _WITHOUT_NAMES, 'no annotation table has a name in it'
    return (
        f'this process opened its SQL engine with {opened}, so {state}, and a process has one engine until it exits. '
        f'Call {opened} here as well, or run the query in a process that starts after this one has exited.'
    )


def _lock_the_engine() -> int:
    """Take the sandbox's one engine lock for this process, or raise at once if another process holds it.

    Returns:
        The descriptor the lock is held on. The lock lasts until the descriptor is closed, which the kernel does
        when the process ends, however it ends, and when every process forked from it has ended too.
    """
    descriptor = os.open(ENGINE_LOCK_DIRECTORY, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        raise RuntimeError(
            'another process in this sandbox holds the SQL engine, and one process holds it at a time. Run the '
            'query in that process, or wait until that process has exited and run it again.'
        ) from None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


@dataclasses.dataclass(frozen=True)
class _FileChannel:
    """The file channel as a process in the guest reaches it: plain reads by name on the guest's loopback interface.

    Attributes:
        port: The port the worker serves the channel on.
    """

    port: int

    @property
    def base(self) -> str:
        """The address a file's name follows."""
        return f'http://127.0.0.1:{self.port}'

    def read(self, name: str) -> bytes:
        """The whole of what the channel holds under ``name``.

        Raises:
            _AnswerTooLargeError: The channel holds more than ``_CHANNEL_ANSWER_LIMIT_BYTES`` under ``name``.
            OSError: The channel could not be reached, broke the read off, or answered with a status other than
                200.
        """
        address = f'{self.base}{name}'
        try:
            with contextlib.closing(
                http.client.HTTPConnection('127.0.0.1', self.port, timeout=_CHANNEL_TIMEOUT_S)
            ) as connection:
                connection.request('GET', name)
                response = connection.getresponse()
                stated = response.length
                content = response.read(_CHANNEL_ANSWER_LIMIT_BYTES + 1)
                # A read of a given number of bytes returns what came before the connection broke, with no error.
                if stated is not None and len(content) < min(stated, _CHANNEL_ANSWER_LIMIT_BYTES + 1):
                    raise http.client.IncompleteRead(content, stated - len(content))
        except (OSError, http.client.HTTPException) as error:
            raise OSError(
                f'{address} could not be read through the file channel ({type(error).__name__}: {error})'
            ) from error
        if response.status != http.HTTPStatus.OK:
            raise OSError(f'the file channel answered the read of {address} with status {response.status}')
        if len(content) > _CHANNEL_ANSWER_LIMIT_BYTES:
            raise _AnswerTooLargeError(
                f'the file channel holds more than {_CHANNEL_ANSWER_LIMIT_BYTES} bytes under {address}, and a read '
                'of the names or of a manifest takes no more'
            )
        return content


@dataclasses.dataclass(frozen=True)
class _Table:
    """One entry of a manifest: a table's name, its file's name in the guest, and where the entry stands."""

    name: str
    file: pathlib.PurePosixPath
    entry: str


@dataclasses.dataclass(frozen=True)
class _TableSet:
    """One of the session's sets of annotation tables, as its manifest names its tables."""

    schema: str
    directory: pathlib.PurePosixPath
    tables: tuple[_Table, ...]


def _session_table_sets(channel: _FileChannel, names: Sequence[str]) -> list[_TableSet]:
    """Every set of annotation tables among the session's files, which have the ``names``, read from its manifest.

    Raises:
        AnnotationTablesError: A set lies in a directory that is no family's, has no manifest, or has a manifest
            that is too large, is not JSON, lists no table or has an entry that does not name a table and a file
            of the set, or two sets would share a schema.
        OSError: The channel does not give a manifest.
    """
    sets: list[_TableSet] = []
    for (directory, file_set_id), file_names in sorted(_files_by_set(names).items()):
        schema = _set_schema(directory, file_set_id)
        sets.append(_TableSet(schema, directory, _manifest_tables(channel, directory, file_names)))
    by_schema: dict[str, _TableSet] = {}
    for table_set in sets:
        # The engine ignores case in a name, and an id of the layout does not.
        other = by_schema.setdefault(table_set.schema.lower(), table_set)
        if other is not table_set:
            raise AnnotationTablesError(
                f'the sets in {other.directory} and {table_set.directory} differ only in the case of a letter of '
                'their ids, and the engine ignores case in the name of a schema, so the two cannot both have one'
            )
    return sets


def _set_schema(directory: pathlib.PurePosixPath, file_set_id: str) -> str:
    """The schema of the set of annotation tables in ``directory``, which lies in its family's directory.

    Raises:
        AnnotationTablesError: The name of the family's directory is not the id of a family.
    """
    family = directory.parent
    if not guest_paths.is_path_safe(family.name):
        raise AnnotationTablesError(
            f'the set in {directory} lies in the directory {family}, whose name is not the id of a family: '
            'such an id is 1 to 64 characters of [A-Za-z0-9_-]'
        )
    return schema_name(family_id=family.name, file_set_id=file_set_id)


def _session_file_names(channel: _FileChannel) -> list[str]:
    """The names of the session's files, as the channel lists them.

    Raises:
        OSError: The channel does not give the list, or gives one that is too large or is not ASCII text.
    """
    listed = channel.read(FILE_NAMES)
    try:
        return listed.decode('ascii').splitlines()
    except UnicodeDecodeError as error:
        raise OSError(
            f'the file channel answered the read of {channel.base}{FILE_NAMES} with a list of names that is not '
            f'ASCII text ({error})'
        ) from error


def _files_by_set(names: Sequence[str]) -> dict[tuple[pathlib.PurePosixPath, str], set[str]]:
    """The file names, among ``names``, in each directory the guest layout gives a set of annotation tables.

    Returns:
        The names of the files in each such directory, by the directory and the id of the set it is the place of.
    """
    file_names: dict[tuple[pathlib.PurePosixPath, str], set[str]] = {}
    for name in names:
        file = pathlib.PurePosixPath(name)
        directory = file.parent
        if directory.parent.parent != _DATA_ROOT:
            continue
        file_set_id = guest_paths.annotation_tables_file_set_id(directory.name)
        if file_set_id is not None:
            file_names.setdefault((directory, file_set_id), set()).add(file.name)
    return file_names


def _manifest_document(channel: _FileChannel, directory: pathlib.PurePosixPath, file_names: Collection[str]) -> object:
    """The manifest in a set's ``directory`` as JSON, where it is among the set's ``file_names``.

    Raises:
        AnnotationTablesError: The set has no manifest, or one that is too large or is not JSON.
        OSError: The channel does not give the manifest.
    """
    manifest = directory / guest_paths.MANIFEST_FILE_NAME
    if manifest.name not in file_names:
        raise AnnotationTablesError(
            f'{directory} has the name of the directory of a set of annotation tables and no manifest at '
            f"{manifest}: either the manifest is not among the set's files, or the directory is that of "
            "a sample whose id has the form of a set's directory name"
        )
    try:
        content = channel.read(str(manifest))
    except _AnswerTooLargeError as error:
        raise AnnotationTablesError(
            f'the manifest {manifest} is larger than {_CHANNEL_ANSWER_LIMIT_BYTES} bytes, and connect() reads no '
            'more of a manifest'
        ) from error
    try:
        return json.loads(content)
    except RecursionError as error:
        raise AnnotationTablesError(
            f'the manifest {manifest} nests its values more deeply than the JSON parser reads'
        ) from error
    except ValueError as error:  # bytes that are no text among them: the parser decodes them itself
        raise AnnotationTablesError(f'the manifest {manifest} is not JSON ({error})') from error


def _manifest_tables(
    channel: _FileChannel, directory: pathlib.PurePosixPath, file_names: Collection[str]
) -> tuple[_Table, ...]:
    """The tables the manifest in a set's ``directory`` names, each with its file among ``file_names``."""
    manifest = directory / guest_paths.MANIFEST_FILE_NAME
    document = _manifest_document(channel, directory, file_names)
    entries = document.get(_MANIFEST_TABLES) if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise AnnotationTablesError(f'the manifest {manifest} has no list under "{_MANIFEST_TABLES}"')
    if not entries:
        raise AnnotationTablesError(
            f'the manifest {manifest} lists no table under "{_MANIFEST_TABLES}", and a set has at least one table'
        )
    tables: list[_Table] = []
    entry_of: dict[str, int] = {}
    for position, entry in enumerate(entries, start=1):
        where = f'entry {position} of "{_MANIFEST_TABLES}" in the manifest {manifest}'
        table = _table(directory, file_names, entry, where)
        first = entry_of.setdefault(table.name.lower(), position)
        if first != position:
            raise AnnotationTablesError(
                f'{where} names its table {table.name!r}, as entry {first} does: the engine ignores case in a '
                'name, so a set has one table of a name'
            )
        tables.append(table)
    return tuple(tables)


def _table(directory: pathlib.PurePosixPath, file_names: Collection[str], entry: object, where: str) -> _Table:
    """The table one ``entry`` of the manifest in ``directory`` names, with its file checked to be among the set's."""
    name = entry.get(_ENTRY_TABLE) if isinstance(entry, dict) else None
    file_name = entry.get(_ENTRY_FILE) if isinstance(entry, dict) else None
    if not isinstance(name, str) or not isinstance(file_name, str):
        raise AnnotationTablesError(
            f'{where} is not an object with a string "{_ENTRY_TABLE}", the table\'s name, and a string '
            f'"{_ENTRY_FILE}", the name of its file'
        )
    if _NAME.fullmatch(name) is None:
        raise AnnotationTablesError(
            f'{where} names its table {name!r}, and a query can write a name without quotes only if it is letters, '
            'digits and "_" and does not start with a digit'
        )
    if '/' in file_name or file_name in ('', '.', '..'):
        raise AnnotationTablesError(
            f"{where} gives table {name!r} the file {file_name!r}, which is not the name of a file in the set's own "
            'directory'
        )
    file = directory / file_name
    if file_name not in file_names:
        raise AnnotationTablesError(
            f"{where} gives table {name!r} the file {file}, which is not among the session's files"
        )
    return _Table(name, file, where)


def _name_tables(engine: duckdb.DuckDBPyConnection, base: str, table_sets: Sequence[_TableSet]) -> None:
    """Make every table of ``table_sets`` a view in its set's schema, and in the default schema where one set is all.

    Args:
        engine: The database's connection.
        base: The address a file's name follows.
        table_sets: The session's sets.

    Raises:
        AnnotationTablesError: A table's name is a word the engine's parser reserves or the name of a view of the
            engine's own, or the engine cannot make a view over a table's file, as over one that is not Parquet.
        duckdb.IOException: The engine could not read a table's file.
    """
    one_set = len(table_sets) == 1
    own_views = _own_view_names(engine) if table_sets else frozenset()
    for table_set in table_sets:
        engine.execute(f'CREATE SCHEMA {table_set.schema}')
        schemas = (table_set.schema, _DEFAULT_SCHEMA) if one_set else (table_set.schema,)
        for table in table_set.tables:
            _name_table(engine, base, table, schemas, own_views)


def _own_view_names(engine: duckdb.DuckDBPyConnection) -> frozenset[str]:
    """The names, in lower case, of the views of the engine's own that a query reaches by a bare name."""
    rows = engine.execute(
        'SELECT lower(view_name) FROM duckdb_views() WHERE internal AND schema_name IN (?, ?)',
        [_DEFAULT_SCHEMA, _CATALOG_SCHEMA],
    ).fetchall()
    return frozenset(name for (name,) in rows)


def _name_table(
    engine: duckdb.DuckDBPyConnection, base: str, table: _Table, schemas: Sequence[str], own_views: frozenset[str]
) -> None:
    """Make ``table`` a view over the address of its file in each of ``schemas``. Its name has matched ``_NAME``."""
    try:
        engine.extract_statements(f'SELECT * FROM {table.name}')  # noqa: S608 - parsed only, and matched by _NAME
    except duckdb.ParserException as error:
        raise AnnotationTablesError(
            f'{table.entry} names its table {table.name!r}, a word the engine reserves, which a query could write '
            'only in quotes'
        ) from error
    # A view made under a plain name replaces the engine's own of that name, and SHOW TABLES and
    # information_schema read some of the engine's by their bare names.
    if table.name.lower() in own_views:
        raise AnnotationTablesError(
            f'{table.entry} names its table {table.name!r}, and the engine has a view of its own under that name, '
            "which a view of the table would replace in the engine's listings"
        )
    address = f'{base}{table.file}'.replace("'", "''")
    for schema in schemas:
        try:
            engine.execute(
                f"CREATE VIEW {schema}.{table.name} AS SELECT * FROM read_parquet('{address}')"  # noqa: S608 - names matched by _NAME
            )
        except duckdb.IOException:
            raise
        except duckdb.Error as error:
            reason = str(error).splitlines()[0]
            raise AnnotationTablesError(
                f'{table.entry} gives table {table.name!r} the file {table.file}, over which the engine cannot make '
                f'a view ({reason})'
            ) from error


def _panelapp_australia_files(names: Collection[str]) -> dict[str, str]:
    """The file of each table of the PanelApp Australia snapshot, by the table's name, where ``names`` hold it.

    Returns:
        The guest path of each of the snapshot's two tables, or nothing for a session without the snapshot.

    Raises:
        OSError: ``names`` hold the file of one table and not the file of the other, where the worker serves a
            snapshot whole or not at all.
    """
    files = {
        table: panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.table_file_name(table))
        for table in panelapp_australia_snapshot.TABLES
    }
    listed = {table: file for table, file in files.items() if file in names}
    if listed and len(listed) != len(files):
        missing = ', '.join(sorted(set(files.values()) - set(listed.values())))
        raise OSError(
            f'the file channel lists {", ".join(sorted(listed.values()))} of the PanelApp Australia snapshot and '
            f'not {missing}, and a session has the whole snapshot or none of it'
        )
    return listed


def _name_panelapp_australia(engine: duckdb.DuckDBPyConnection, base: str, files: Mapping[str, str]) -> None:
    """Make each table of the PanelApp Australia snapshot a view over the address of its file, in the snapshot's schema.

    Args:
        engine: The database's connection.
        base: The address a file's name follows.
        files: The guest path of each table's file, by the table's name; nothing makes no schema.

    Raises:
        PanelAppAustraliaTablesError: The engine cannot make a view over a table's file, as over one that is not
            Parquet.
        duckdb.IOException: The engine could not read a table's file.
    """
    if not files:
        return
    engine.execute(f'CREATE SCHEMA {PANELAPP_AUSTRALIA_SCHEMA}')
    for table, file in files.items():
        address = f'{base}{file}'.replace("'", "''")
        try:
            engine.execute(
                f"CREATE VIEW {PANELAPP_AUSTRALIA_SCHEMA}.{table} AS SELECT * FROM read_parquet('{address}')"  # noqa: S608 - names of the snapshot's own module
            )
        except duckdb.IOException:
            raise
        except duckdb.Error as error:
            reason = str(error).splitlines()[0]
            raise PanelAppAustraliaTablesError(
                f'table {table!r} of the PanelApp Australia snapshot has the file {file}, over which the engine '
                f'cannot make a view ({reason})',
                base=base,
            ) from error


def _spliceai2_files(names: Collection[str]) -> dict[str, tuple[str, ...]]:
    """The files of each table of the SpliceAI2 score table, by the table's name, where ``names`` hold them.

    Returns:
        The guest paths of the files of each of the three tables, a score table's in the order of its
        chromosomes, or nothing for a session without the table.

    Raises:
        OSError: ``names`` hold some of the table's Parquet files and not all of them, where the worker serves a
            table whole or not at all.
    """
    files = {
        **{
            table.name: tuple(spliceai2_scores.guest_path(file_name) for file_name in table.file_names())
            for table in spliceai2_scores.SCORE_TABLES
        },
        spliceai2_scores.GENES: (spliceai2_scores.guest_path(spliceai2_scores.GENES_FILE_NAME),),
    }
    every = [file for of_a_table in files.values() for file in of_a_table]
    missing = sorted(file for file in every if file not in names)
    if len(missing) == len(every):
        return {}
    if missing:
        raise OSError(
            f'the file channel lists {len(every) - len(missing)} of the {len(every)} Parquet files of the SpliceAI2 '
            f'score table and not {", ".join(missing)}, and a session has the whole table or none of it'
        )
    return files


def _name_spliceai2(engine: duckdb.DuckDBPyConnection, base: str, files: Mapping[str, Sequence[str]]) -> None:
    """Make each table of the SpliceAI2 score table a view over the addresses of its files, in the table's schema.

    A score table's view reads one file for each chromosome. Its ``chrom`` is the chromosome in a file's name,
    which every row of the file has, so the engine drops the files of other chromosomes before it opens them
    where a query compares ``chrom`` with constants.

    Args:
        engine: The database's connection.
        base: The address a file's name follows.
        files: The guest paths of each table's files, by the table's name; nothing makes no schema.

    Raises:
        SpliceAi2TablesError: The engine cannot make a view over a table's files, as where the file it reads
            for the columns, a table's first, is not Parquet.
        duckdb.IOException: The engine could not read a table's file.
    """
    if not files:
        return
    engine.execute(f'CREATE SCHEMA {SPLICEAI2_SCHEMA}')
    score_tables = {table.name for table in spliceai2_scores.SCORE_TABLES}
    for table, of_the_table in files.items():
        addresses = ', '.join("'" + f'{base}{file}'.replace("'", "''") + "'" for file in of_the_table)
        columns, options = '*', ''
        if table in score_tables:
            # The engine drops a file by a condition on its name, and by one on a column only once it has read
            # the file's footer.
            columns = f'* EXCLUDE (filename) REPLACE (parse_filename(filename, true) AS {spliceai2_scores.CHROM})'
            options = ', filename = true'
        try:
            # The engine reads the first file's footer for the columns, and each other file's when a query scans it.
            engine.execute(
                f'CREATE VIEW {SPLICEAI2_SCHEMA}.{table} AS '  # noqa: S608 - names of the table's own module
                f'SELECT {columns} FROM read_parquet([{addresses}]{options})'
            )
        except duckdb.IOException:
            raise
        except duckdb.Error as error:
            reason = str(error).splitlines()[0]
            # The file whose footer the engine read: a table's first.
            raise SpliceAi2TablesError(
                f'table {table!r} of the SpliceAI2 score table has the file {of_the_table[0]}, over which the engine '
                f'cannot make a view ({reason})',
                base=base,
            ) from error


def _read_through_the_channel(engine: duckdb.DuckDBPyConnection) -> None:
    """Have ``engine`` read a file at an HTTP address, on no more connections than ``FILE_CHANNEL_CONNECTIONS``.

    Raises:
        duckdb.IOException: The engine could not load the extension.
    """
    path = str(HTTPFS_EXTENSION).replace("'", "''")
    # By path: by name the engine looks in a directory under the home directory, which a guest does not have.
    engine.execute(f"LOAD '{path}'")
    # The engine waits for one of this many HTTP clients before a request, whichever of its two pools the thread
    # is of.
    engine.execute(f'SET GLOBAL http_client_pool_capacity = {FILE_CHANNEL_CONNECTIONS}')


def _open(*, name_tables: bool) -> duckdb.DuckDBPyConnection:
    """Open a database configured as ``connect`` documents. The caller holds the engine's lock.

    The thread limit bounds the threads that run queries. The engine's second pool, for I/O, keeps its default
    size, which follows the processors the engine sees. If the file system under the spill directory fills before
    the spill limit is reached, a statement raises ``duckdb.IOException``.
    """
    # Every launch of a session's commands has the channel. Where nothing answers at its address, the read of the
    # names fails here, and without names the first query that reads a file fails in the engine.
    channel = _FileChannel(FILES_PORT)
    names = _session_file_names(channel) if name_tables else []
    table_sets = _session_table_sets(channel, names)
    snapshot_files = _panelapp_australia_files(frozenset(names))
    score_table_files = _spliceai2_files(frozenset(names))
    SPILL_DIRECTORY.mkdir(parents=True, exist_ok=True)
    for left_behind in SPILL_DIRECTORY.iterdir():  # by a holder that was killed: one that exits removes its own
        if left_behind.is_dir() and not left_behind.is_symlink():
            shutil.rmtree(left_behind)
        else:
            left_behind.unlink()
    with tempfile.TemporaryFile(dir=SPILL_DIRECTORY):
        pass  # the engine opens no spill file before it first spills
    engine = duckdb.connect(
        config={
            'threads': THREADS,
            'memory_limit': MEMORY_LIMIT,
            'temp_directory': str(SPILL_DIRECTORY),
        }
    )
    try:
        # DuckDB 2.0.0 reports a max_temp_directory_size given in `config` and never enforces it; set on the open
        # connection, it is enforced.
        engine.execute(f"SET max_temp_directory_size = '{SPILL_LIMIT}'")
        # GLOBAL: a plain SET turns the cache on for this connection alone, and `connect` hands out its cursors.
        engine.execute('SET GLOBAL parquet_metadata_cache = true')
        # GLOBAL for the same reason. At 0 the engine still fetches two ranges that touch as one.
        engine.execute(f'SET GLOBAL parquet_prefetch_column_gap = {PARQUET_PREFETCH_COLUMN_GAP}')
        # GLOBAL for the same reason. DuckDB 2.0.0 refuses `x -> x + 1` without this setting, and its error
        # suggests a SET of it, which the lock refuses.
        engine.execute("SET GLOBAL lambda_syntax = 'ENABLE_SINGLE_ARROW'")
        _read_through_the_channel(engine)
        _name_tables(engine, channel.base, table_sets)  # with the cache on: a view's making reads a footer
        _name_panelapp_australia(engine, channel.base, snapshot_files)
        _name_spliceai2(engine, channel.base, score_table_files)
        engine.execute('SET lock_configuration = true')  # last: it refuses every later SET, these included
    except BaseException:
        engine.close()
        raise
    return engine
