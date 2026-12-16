"""The file channel: a session's files, served to the guest as HTTP range reads on a port of its loopback interface.

See sandbox-worker.md §"A session's files are read through the file channel". The guest has no credential and no
network that leads anywhere, so it cannot read storage. `FileChannel` is a server for a port that is forwarded into
the guest, and it runs in a process that the worker starts for the execution (`file_channel_process`): for each
launch, postern opens a listening socket on `GUEST_PORT` inside the guest's network namespace, from the host and
before any code of the guest runs, and hands it to that process (`channel_sandbox`). The server takes the guest's
connections from that socket, so no process in the guest is part of the path.

A reader in the guest names a file, by the name the session's file map holds it under, and gets bytes of the
generation of the object that the worker pinned for that name when the execution started. It cannot name a bucket,
an object or a host: the request target is looked up in the map byte for byte as it was sent, and nothing else of a
request reaches storage but the offsets of a range, which the server has held to the pinned size. The server writes
every response field itself, and passes on no field of storage's answer to a read. Beside the bytes, a reader
learns two things storage said of the object when it was pinned: its size, and its generation, which is the
number storage gave that version of the object and is sent as it is, as the file's validator (`entity_tag`). The
generation is what pins the bytes, so a reader that holds it to a later answer holds the bytes to one version.

One name is the channel's own: `NAMES` answers with the names of the map, one to a line. It holds no storage
location, and no file can have that name (`FileChannel`).

The server speaks a subset of HTTP/1.1, which is what the SQL engine's HTTP reader and htslib's speak: `GET` and
`HEAD`, at most one byte range, `If-Match` and `If-Range` against the one validator a file has, and persistent
connections. The validator is the pinned generation, as a strong entity tag. The bytes a connection sends are
untrusted: every one of them comes from a process in the guest. They are parsed by h11, which also frames the
responses and decides whether a connection carries another request. `admitted` then holds a parsed request to the
subset, and refuses everything outside it with a status and no body.

Each connection is served on a thread of its own, and the channel takes a connection only while it has fewer than
its bound; the rest wait in the backlog of the launch's listener. A read is passed through as it arrives from
storage, a piece at a time, and nothing is kept. A reader that goes away in the middle of a response, as htslib
does at every seek, ends the read from storage with it: the server finds out when it sends the next piece, or,
while storage sends nothing, when the read from storage times out. A reader that pauses in the middle of a response
and then reads on, as htslib does while its buffer is full, keeps its connection. A write to a reader has no
timeout, because no length of pause tells a reader that will read on from one that will not. What bounds a write
is the end of the reader's launch: the channel then closes the launch's connections, the reads behind them and
the launch's listener (`ServedLaunch`), and no reader's process outlives its launch. A connection that does not
send a whole request in time gives up its place.

One wait of a connection's thread cannot be ended from outside: the wait for storage to begin its answer to a
read, which the storage client bounds itself (`object_storage.REQUEST_BUDGET_S`) and gives no handle to before the
answer's head is there. The end of a launch does not wait for such a thread. It counts the request as one whose
reader left before the answer, and the thread ends and gives its place back when storage answers or the request
runs out of time.

The channel counts what it served each launch (`Counts`), for the launch's span. Every connection on a launch's
listener is of that launch's guest, so the counts of a launch are of that launch alone. The channel counts a
request before it sends the last bytes of the answer, so a reader that holds a whole answer finds its request
counted. Of a request's time it also counts the part that was a wait for storage and the part that was a write to
the reader, with the longest single one of each, so the counts say which of the two a slow read waited on, and
whether it was slow throughout or stalled. A read that storage fails is logged once for each file and failure,
under the file's name in the guest.

An answer that ends short of its last byte is counted by how it ended, as one of three endings, which `Counts`
defines: a reader that left (`Counts.reader_left`), a stall (`Counts.stalled`) or a failed write
(`Counts.send_failed`). A reader that left is the ordinary ending, as htslib leaves at every seek, and it is
counted and not logged. A stall and a failed write are logged as well, once for each file. A stall is logged at
INFO: a reader may rest in the middle of an answer for as long as its launch lasts and then leave, as htslib does
with a full buffer, and the channel cannot tell that reader from one that hung. A failed write is logged at ERROR.

What the channel knows of a reader is when the kernel takes bytes for the reader's connection (`_write`), and the
kernel takes them ahead of the reader. So the bytes counted for an answer that ended short are those handed to the
kernel, of which the reader may have read fewer, and an answer whose last bytes the kernel took is counted as
whole. On loopback the kernel takes bytes some tens of KiB at a time, so a reader that reads slower than a few KiB
a second is not told from one that takes nothing.
"""

from __future__ import annotations

import contextlib
import dataclasses
import email.utils
import enum
import errno
import http
import logging
import re
import select
import socket
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Protocol

import h11
from postern import forward

from themis.services.sandbox_worker import object_storage

# The port of the guest's loopback interface that is forwarded to the channel. A file's address in the guest is
# `http://127.0.0.1:<port><name>`.
GUEST_PORT = 7375
# The one name that is the channel's own and no file's: it answers with the names of the session's file map.
NAMES = '/files'
# What a name in the file map is made of: segments of unreserved characters, which no client writes in another
# form, so the bytes a reader sends for a name are the bytes of the map's key.
_NAME = re.compile(r'(?:/[A-Za-z0-9._-]+)+')
# The SQL engine reads on four connections for each CPU it sees, which is 20 in the job, and a reader of a CRAM
# holds one for the file and one for the reference. The bound is the channel's and not a launch's, as the
# connections to storage behind it are: a thread that still waits for storage after its launch's end keeps both.
MAX_CONNECTIONS = 32
# The bytes under a name are those of one generation for as long as the channel serves, and no reader's process
# outlives a launch. The SQL engine's cache keeps what it read only under a freshness lifetime it was given.
CACHE_CONTROL = 'max-age=3600'

# How long a connection may take over a request, from when the server starts to wait for it to the end of its
# fields: a connection that sends nothing and one that sends a request a byte at a time give up their place alike.
_REQUEST_TIMEOUT_S = 60.0
# The bound of a stall (`Counts.stalled`). A write itself has no timeout.
_STALLED_S = 30.0
# How long a write that found no room waits for the connection to report room before it tries again. A kernel can
# take further bytes long before it reports room, as Linux does, so the tries are what show a slow reader taking
# bytes.
_ROOM_POLL_S = 1.0
# A request's line and fields are read in pieces of this size, and a request still incomplete with more than this
# read is refused: one of up to this size is always taken, and none of more than twice this. A name is at most 240
# characters.
_HEAD_BYTES = 4096
_CHUNK_BYTES = 256 * 1024
# How long the end of a launch waits for the connections it has shut down to end.
_CLOSE_GRACE_S = 5.0
# What a refused connection may still send before it is closed, and for how long in all: closing a socket with
# unread bytes resets its connection, and the reset can reach a reader before the status does.
_DRAIN_BYTES = 64 * 1024
_DRAIN_S = 1.0
_ACCEPT_RETRY_DELAY_S = 0.05
# How often a launch that waits for a place among the channel's connections looks whether it has ended.
_PLACE_POLL_S = 0.2
_VERSION = b'1.1'
_METHODS = ('GET', 'HEAD')
_BYTE_RANGE = re.compile(r'bytes=(?:(?P<first>\d{1,18})-(?P<last>\d{1,18})?|-(?P<suffix>\d{1,18}))')
# The fields the server reads beyond those the parser reads itself. A request that states one twice is refused.
_FIELDS_READ = frozenset({'range', 'if-match', 'if-range', 'content-length', 'transfer-encoding'})

_logger = logging.getLogger(__name__)


class RefusedError(Exception):
    """A request is outside what the channel serves.

    Attributes:
        status: The status the request is answered with.
    """

    def __init__(self, status: http.HTTPStatus) -> None:
        super().__init__(status.phrase)
        self.status = status


@dataclasses.dataclass(frozen=True)
class ByteRange:
    """The one range of a request, as stated: `first-last`, `first-` or `-suffix`.

    Attributes:
        first: The offset of the first byte; `None` for a suffix range.
        last: The offset of the last byte; `None` where the request leaves it open.
        suffix: How many bytes from the end; `None` unless it is a suffix range.
    """

    first: int | None
    last: int | None
    suffix: int | None

    def within(self, size: int) -> tuple[int, int] | None:
        """The first and last offsets the range covers of `size` bytes, or `None` where it covers none of them."""
        if self.suffix is not None:
            return (max(size - self.suffix, 0), size - 1) if self.suffix > 0 and size > 0 else None
        if self.first is None or self.first >= size:
            return None
        return self.first, size - 1 if self.last is None else min(self.last, size - 1)


@dataclasses.dataclass(frozen=True)
class Request:
    """A request the channel serves.

    Attributes:
        method: `GET` or `HEAD`.
        target: The request target as it was sent, which is looked up in the file map without any decoding.
        byte_range: The range asked for, if any.
        if_match: The `If-Match` field's value, if any.
        if_range: The `If-Range` field's value, if any.
    """

    method: str
    target: str
    byte_range: ByteRange | None
    if_match: str | None
    if_range: str | None


@dataclasses.dataclass(frozen=True)
class Counts:
    """What the channel served one launch.

    A request whose answer reaches its end is counted before the last bytes of the answer are sent, so a reader
    that holds a whole answer finds its request counted. A request whose answer ends short of its last byte is
    counted when the server finds that out, which is at the launch's end at the latest.

    A request's time divides into its waits for storage, its writes to the reader, and the rest, which is the
    server's own work. The waits and the writes are counted up to the request's count, as its duration is, so the
    two sums are never more than `duration`. For an answer that reached its end, the write of its last piece is
    in neither, and such an answer of one piece shows no write. An answer that ended short is counted where it
    ended, with every write of it, the one that broke included.

    What the server knows of a reader is what the kernel took for the reader's connection. For an answer that
    ended short, `size` therefore holds bytes that the reader may not have read, and an answer whose last bytes
    the kernel took is counted as whole, whether or not its reader read them.

    A request is in at most one of `not_found`, `refused` and `failed`, which between them hold every answer
    with a 4xx or a 5xx status.

    Attributes:
        requests: Requests answered, whatever the answer, and those whose reader left before the answer's end.
        not_found: Those answered with 404, for a name that is no file of the session. Readers ask for such names
            as a matter of course: htslib looks for a file's index under several names.
        refused: Those outside what the channel serves, otherwise than by their name. They are the requests that
            the channel refused for their form before it looked up a name, whatever class the status is of: 400,
            405 and 431, and of the 5xx statuses 501, for a transfer coding the parser does not read, and 505, for
            a version other than HTTP/1.1. And they are the requests for a file that were answered with 412 or
            416, for a condition or a range that the file does not meet.
        failed: Those that storage or the server failed: those answered with 410, for a file whose pinned
            generation storage no longer holds, those answered with 502, for a read that storage failed before
            its first byte, those whose read storage broke off after the status, those whose answer the server
            framed wrongly, and those whose answer any other fault in the channel's own code ended, before its
            first byte or after some of its bytes. Each of the five is logged at ERROR: the first three under
            the file's name, once for each file and failure, and the last two with a traceback and no name. A
            request that the channel refused for its form is not among them, whatever its status.
        reader_left: Those whose answer ended short of its last byte because the reader closed its connection or
            its launch ended, and that are no stall. Readers do this as a matter of course.
        stalled: Those whose answer ended short of its last byte in a write that the reader's close or its
            launch's end broke when the reader's connection had taken no byte of that write for the channel's
            bound or longer (`FileChannel(stalled_after=)`, `_STALLED_S`). The time is of that one write: it runs
            from the write's start, or from the last bytes that the connection took of it. So a wait for storage
            between two writes is no part of it, and a pause that the reader ended by reading on is not counted,
            however long it was.
        send_failed: Those whose answer ended short of its last byte in a write that failed with an error that is
            neither the reader's close nor its launch's end, however long the reader's connection had taken no
            byte.
        size: The bytes of the bodies that the readers' connections took.
        pieces: The pieces of files' bytes, each read from storage, that the readers' connections took whole.
        duration: Seconds from a request's head to its count, summed over the requests. Requests are served side
            by side, so the sum can exceed the time that passed.
        storage_duration: Seconds the requests waited for storage, summed: for the head of its answer to a read,
            further attempts included, and for each piece.
        storage_longest: The longest single one of those waits, in seconds.
        send_duration: Seconds the requests' writes to their readers' connections took, summed. A write carries a
            piece of a file's bytes, with the answer's head before the first piece, or the whole of an answer
            that has no such piece: a head alone, or the list of names. The sum holds the writes that a request
            is counted with (above): of an answer that reached its end, those before the write it ends with, and
            of an answer that ended short, all of them. So an answer of a head alone adds its write where that
            write ended short, and nothing where it did not.
        send_longest: The longest single one of those writes, in seconds.
    """

    requests: int = 0
    not_found: int = 0
    refused: int = 0
    failed: int = 0
    reader_left: int = 0
    stalled: int = 0
    send_failed: int = 0
    size: int = 0
    pieces: int = 0
    duration: float = 0.0
    storage_duration: float = 0.0
    storage_longest: float = 0.0
    send_duration: float = 0.0
    send_longest: float = 0.0


# What the serving of a launch calls once it has ended (`FileChannel.serve`): with what the launch was served, and
# with the fault of the serving, which is `None` for a launch that ended or was ended. The fault is what the taking
# of the launch's connections failed with, or, where the taking did not fail, the failure of the closing after it.
Ended = Callable[[Counts, BaseException | None], None]


def admitted(parsed: h11.Request) -> Request:
    """Hold a request the parser accepted to what the channel serves.

    Raises:
        RefusedError: 505 for a version other than HTTP/1.1, 405 for a method other than `GET` and `HEAD`, and
            400 for a target that is not a plain absolute path (a query, a fragment, the absolute and authority
            forms, `*`), for a body, for a field the server reads stated twice, and for a `Range` that is not one
            range of bytes.
    """
    if parsed.http_version != _VERSION:
        raise RefusedError(http.HTTPStatus.HTTP_VERSION_NOT_SUPPORTED)
    # The parser admits tokens and visible ASCII alone for these two.
    method, target = parsed.method.decode('ascii'), parsed.target.decode('ascii')
    if method not in _METHODS:
        raise RefusedError(http.HTTPStatus.METHOD_NOT_ALLOWED)
    if not target.startswith('/') or '?' in target or '#' in target:
        raise RefusedError(http.HTTPStatus.BAD_REQUEST)
    fields = _fields(parsed.headers)
    if 'transfer-encoding' in fields or fields.get('content-length', '0') != '0':
        raise RefusedError(http.HTTPStatus.BAD_REQUEST)
    return Request(
        method=method,
        target=target,
        byte_range=_byte_range(fields['range']) if 'range' in fields else None,
        if_match=fields.get('if-match'),
        if_range=fields.get('if-range'),
    )


def _fields(headers: Iterable[tuple[bytes, bytes]]) -> dict[str, str]:
    """The fields the server reads, by the lower-case name the parser gives each."""
    fields: dict[str, str] = {}
    for raw_name, raw_value in headers:
        name = raw_name.decode('ascii')
        if name not in _FIELDS_READ:
            continue
        if name in fields:
            raise RefusedError(http.HTTPStatus.BAD_REQUEST)
        try:
            fields[name] = raw_value.decode('ascii')
        except UnicodeDecodeError as error:
            raise RefusedError(http.HTTPStatus.BAD_REQUEST) from error
    return fields


def _byte_range(value: str) -> ByteRange:
    stated = _BYTE_RANGE.fullmatch(value)
    if stated is None:
        raise RefusedError(http.HTTPStatus.BAD_REQUEST)
    first, last, suffix = (None if group is None else int(group) for group in stated.group('first', 'last', 'suffix'))
    if first is not None and last is not None and last < first:
        raise RefusedError(http.HTTPStatus.BAD_REQUEST)
    return ByteRange(first, last, suffix)


def is_name(name: str) -> bool:
    """Whether a file map may hold a file under `name`: a path of two or more segments of unreserved characters."""
    return _NAME.fullmatch(name) is not None and name.count('/') >= 2


def entity_tag(pinned: object_storage.PinnedObject) -> str:
    """The validator of a file: the generation the session reads of it, as a strong entity tag."""
    return f'"{pinned.generation}"'


def _matches(if_match: str, tag: str) -> bool:
    return if_match == '*' or tag in {stated.strip(' \t') for stated in if_match.split(',')}


def _response(status: http.HTTPStatus, fields: Sequence[tuple[str, str]], *, length: int) -> h11.Response:
    headers = [('Date', email.utils.formatdate(usegmt=True)), *fields, ('Content-Length', str(length))]
    return h11.Response(status_code=status.value, reason=status.phrase, headers=headers)


class Poller(Protocol):
    """What a write waits on for its connection to report room: the part of a `select.poll` that a write uses."""

    def register(self, fd: socket.socket, eventmask: int, /) -> None:
        """Have `poll` wait for the events of `eventmask` on `fd`."""
        ...

    def poll(self, timeout: float, /) -> object:
        """Wait for a registered event, for `timeout` milliseconds at most."""
        ...


@dataclasses.dataclass
class _Connection:
    """A connection that a thread serves, and what the end of its launch has to stop or to count for it.

    Attributes:
        thread: The thread that serves the connection.
        read: The read from storage behind the answer in progress, which the launch's end stops.
        awaited: The request whose read storage has not begun to answer. The thread cannot be stopped in that
            wait, so the launch's end counts the request and does not wait for the thread.
    """

    thread: threading.Thread
    read: object_storage.ObjectRead | None = None
    awaited: _Answer | None = None


@dataclasses.dataclass
class _Waits:
    """The waits of one kind that a request has had: for storage, or for its reader to take what is written.

    Attributes:
        total: Seconds waited, summed.
        longest: The longest single wait, in seconds.
    """

    total: float = 0.0
    longest: float = 0.0

    def add(self, seconds: float) -> None:
        """Note one wait of `seconds`."""
        self.total += seconds
        self.longest = max(self.longest, seconds)


class _Category(enum.Enum):
    """The one of `Counts.not_found`, `Counts.refused` and `Counts.failed` that a request is counted in.

    `NONE` is for a request that is in none of the three. It is one whose answer has a 2xx status and that
    neither storage nor the server failed, whether or not the answer reached its last byte, or one whose reader
    left or whose launch ended before a status was sent.
    """

    NONE = enum.auto()
    NOT_FOUND = enum.auto()
    REFUSED = enum.auto()
    FAILED = enum.auto()


@dataclasses.dataclass
class _Answer:
    """What a request is counted as: a failure of the server's until the status of its answer is decided.

    Attributes:
        started: The channel's clock at the request's head.
        category: What the request is counted as. It is set wherever the status of the answer is decided, and
            again where storage or the server fails an answer whose status was decided.
        size: The bytes of the body that the reader's connection has taken.
        pieces: The pieces of a file's bytes that it has taken whole.
        storage: The request's waits for storage.
        send: The request's writes of pieces to its reader.
        asked: The channel's clock when storage was asked for the read behind the answer, while storage has not
            begun to answer. It is read and changed under the channel's lock, since the launch's end counts a
            request in that wait from another thread.
        idle: Seconds for which the reader's connection had taken no byte when a write of the answer broke, and
            `None` while no write has broken. An answer that ends short with none broken is one that the channel
            ended itself, for its launch's end.
        counted: What the request has added to its launch's counts, which hold each request once, and `None`
            until it is counted.
        ended_short: Whether the answer is counted as one that ended short of its last byte, which it is once.
    """

    started: float
    category: _Category = _Category.FAILED
    size: int = 0
    pieces: int = 0
    storage: _Waits = dataclasses.field(default_factory=_Waits)
    send: _Waits = dataclasses.field(default_factory=_Waits)
    asked: float | None = None
    idle: float | None = None
    counted: Counts | None = None
    ended_short: bool = False


@dataclasses.dataclass(frozen=True)
class _Session:
    """What every launch that a channel serves has in common: the session's files and the channel's bounds.

    Attributes:
        files: The session's file map.
        names: The answer to a read of `NAMES`.
        storage: Reads the objects.
        request_timeout: Seconds a connection may take to send a whole request.
        stalled_after: The bound of a stall (`Counts.stalled`), in seconds.
        clock: The seconds that have passed, by which the channel measures what it counts.
        poller: Makes what a write that found no room waits on for its connection to report room.
        slots: The places among the connections that the channel serves at a time.
        lock: Held to read or change the state of a launch, and `reported`.
        reported: The failed reads that were logged, as the file's name and the failure.
    """

    files: Mapping[str, object_storage.PinnedObject]
    names: bytes
    storage: object_storage.CloudStorage
    request_timeout: float
    stalled_after: float
    clock: Callable[[], float]
    poller: Callable[[], Poller]
    slots: threading.Semaphore
    lock: threading.Lock
    reported: set[tuple[str, str]]


class FileChannel:
    """Serves the files of one session, each at its pinned generation, to the launches whose listeners it is given.

    The channel has no listener of its own. Each launch of the sandbox that has the channel's port forward brings
    one, which `serve` takes, and the channel serves until `close`, which is final.

    A file's name is a path of two or more segments, as the guest layout and the reference data give every file
    one, and `NAMES` has a single segment, so the list of names can stand under no file's name.
    """

    def __init__(
        self,
        files: Mapping[str, object_storage.PinnedObject],
        storage: object_storage.CloudStorage,
        *,
        max_connections: int = MAX_CONNECTIONS,
        request_timeout: float = _REQUEST_TIMEOUT_S,
        stalled_after: float = _STALLED_S,
        clock: Callable[[], float] = time.monotonic,
        poller: Callable[[], Poller] = select.poll,
    ) -> None:
        """Prepare the channel; nothing is served yet.

        Args:
            files: The session's file map: the name a reader asks for, and the generation of the object it gets.
            storage: Reads the objects.
            max_connections: How many connections are served at a time.
            request_timeout: Seconds a connection may take to send a whole request, the wait for its first byte
                included, before it is closed.
            stalled_after: The bound of a stall (`Counts.stalled`), in seconds. No write is cut off for it: a
                reader may pause for as long as its launch lasts.
            clock: The seconds that have passed, by which the channel measures what it counts: a request's
                duration, its waits for storage, its writes, and how long a connection took no byte. What the
                channel waits for itself, such as a request's timeout, goes by `time.monotonic()`.
            poller: Makes what a write that found no room waits on for its connection to report room, one for
                each such write. The wait for a launch's connections is on a `select.poll` whatever this is.

        Raises:
            ValueError: A name of `files` is not a path of two or more segments of unreserved characters. The
                message does not repeat the name.
        """
        if not all(is_name(name) for name in files):
            raise ValueError(
                'a name in the file map is not a path of two or more segments of letters, digits, ".", "_" and "-"'
            )
        self._session = _Session(
            files=dict(files),
            names=''.join(f'{name}\n' for name in sorted(files)).encode('ascii'),
            storage=storage,
            request_timeout=request_timeout,
            stalled_after=stalled_after,
            clock=clock,
            poller=poller,
            slots=threading.Semaphore(max_connections),
            lock=threading.Lock(),
            reported=set(),
        )
        self._closing = False
        self._launches: set[ServedLaunch] = set()

    def serve(self, handoff: forward.Handoff, *, ended: Ended | None = None) -> ServedLaunch:
        """Serve the connections of one launch's guest, from the listener that postern handed over for the launch.

        The connections are taken on a thread, so this returns at once. The channel owns `handoff` from here on
        and closes it when the launch ends, when the returned launch is ended, or here where it raises.

        Args:
            handoff: The launch's listener on `GUEST_PORT`, with the control connection whose end is the launch's.
            ended: Called once when the serving of the launch has ended, whichever way it ended: the launch's end,
                `ServedLaunch.end`, the channel's `close`, a listener that failed, or a fault in the closing of
                what the launch was served on. It is given what the launch was served, which is what
                `ServedLaunch.end` returns, and the fault of the serving, or `None`: what the taking of the
                launch's connections failed with, or, where that did not fail, what the closing of the launch's
                connections, the reads behind them and its listener failed with, which is logged as well. The
                call is made on the thread that took the launch's connections, once that closing is over, and
                under no lock of the channel's. That thread is the one `ServedLaunch.end` waits for, so `ended`
                can call neither `end` nor the channel's `close`, which ends every launch that way and would
                wait for its own thread. Where this raises, `ended` is not called.

        Returns:
            The serving of the launch, which the caller ends for what the launch was served.

        Raises:
            RuntimeError: The channel was closed, or the thread that takes the connections could not be started.
        """
        launch = ServedLaunch(self._session, handoff, forget=self._forget, ended=ended)
        try:
            with self._session.lock:
                if self._closing:
                    raise RuntimeError('the file channel is closed')
                launch.start()
                self._launches.add(launch)
        except BaseException:
            handoff.close()
            raise
        return launch

    def close(self) -> None:
        """Stop serving: end every launch that is still served, with its connections and the reads behind them.

        A launch is still served until what its serving was given to call at its end (`serve`) has returned, and
        each launch is waited for as `ServedLaunch.end` waits, one launch after the other.
        """
        with self._session.lock:
            if self._closing:
                return
            self._closing = True
            launches = list(self._launches)
        for launch in launches:
            launch.end()

    def _forget(self, launch: ServedLaunch) -> None:
        with self._session.lock:
            self._launches.discard(launch)


class ServedLaunch:
    """What the channel serves one launch: the connections on the listener that was handed over for the launch.

    The listener lies in the network namespace of one launch's guest, so every connection on it is of that guest,
    and what is counted here is what that launch was served. The serving ends when the launch does. postern then
    closes the launch's control connection, and the thread that takes the connections closes each one it took, the
    reads behind them and the listener. What can be left of a launch once its serving has ended is a thread that
    waits for storage to begin its answer to a read: it serves no one, its request is counted, and it ends when
    storage answers or the request runs out of time.
    """

    def __init__(
        self,
        session: _Session,
        handoff: forward.Handoff,
        *,
        forget: Callable[[ServedLaunch], None],
        ended: Ended | None = None,
    ) -> None:
        """Prepare to serve `handoff` over `session`.

        Once the serving has ended, `ended` is called as `FileChannel.serve` says, and `forget` after it.
        """
        self._files = session.files
        self._names = session.names
        self._storage = session.storage
        self._request_timeout = session.request_timeout
        self._stalled_after = session.stalled_after
        self._clock = session.clock
        self._poller = session.poller
        self._slots = session.slots
        self._lock = session.lock
        self._reported = session.reported
        self._handoff = handoff
        self._forget = forget
        self._ended = ended
        self._acceptor = threading.Thread(target=self._accept, name='file-channel-accept', daemon=True)
        self._ending = threading.Event()
        self._handoff_lock = threading.Lock()
        self._handoff_closed = False
        self._live: dict[socket.socket, _Connection] = {}
        # Set once the launch's connections are being closed: no read is begun for the launch from then on.
        self._over = False
        # Set once the closing is over, which is before what the serving was given to call is called.
        self._settled = threading.Event()
        self._counts = Counts()

    def start(self) -> None:
        """Start the thread that takes the launch's connections.

        Raises:
            RuntimeError: The thread could not be started.
        """
        self._acceptor.start()

    def end(self) -> Counts:
        """End the serving, for a launch that has ended, and say what the launch was served.

        Every connection of the launch is closed when this returns, and the thread of each has ended and counted
        its request, or waits for storage and had its request counted for it (`_close_what_was_taken`). So the
        counts hold every request of the launch. A second call gives the same counts.

        What the serving was given to call at its end (`FileChannel.serve`) is called on the thread that this
        waits for, with the same counts, so it has returned as well unless it outlasted the wait. The wait is one
        of `2 * _CLOSE_GRACE_S` seconds for the closing and the call together. A closing that outlasts it and a
        call that outlasts it are each logged as an error, in words of their own, and this returns all the same.
        """
        self._ending.set()
        # The end of the control connection wakes the thread that waits on it, which then closes what it took.
        # That thread alone closes the listener and the control connection, so it never waits on a closed one, and
        # under the lock, so this never shuts down a descriptor that was closed and given out again.
        with self._handoff_lock, contextlib.suppress(OSError):
            if not self._handoff_closed:
                self._handoff.control.shutdown(socket.SHUT_RDWR)
        self._acceptor.join(2 * _CLOSE_GRACE_S)
        if self._acceptor.is_alive():
            if self._settled.is_set():
                _logger.error(
                    "what the file channel was given to call at a launch's end had not returned %g s after the "
                    "launch's end; the channel's own serving of the launch had ended",
                    2 * _CLOSE_GRACE_S,
                )
            else:
                _logger.error(
                    "the file channel was still serving a launch %g s after the launch's end", 2 * _CLOSE_GRACE_S
                )
        with self._lock:
            return self._counts

    def _accept(self) -> None:
        fault: BaseException | None = None
        try:
            try:
                self._take_connections()
            except OSError as error:
                fault = error
                _logger.exception("the file channel could not take a launch's connections, and serves it no further")
            except BaseException as error:
                fault = error
                raise
            finally:
                try:
                    self._close_what_was_taken()
                except Exception as error:
                    fault = error if fault is None else fault
                    _logger.exception('the file channel could not close all that it had taken of a launch')
                except BaseException as error:
                    fault = error if fault is None else fault
                    raise
        finally:
            self._settled.set()
            try:
                self._tell_ended(fault)
            finally:
                # After the call, so the channel's close finds the launch and waits for the call to return.
                self._forget(self)

    def _tell_ended(self, fault: BaseException | None) -> None:
        """Call what the serving was given to call at its end, with the launch's counts as they are settled."""
        if self._ended is None:
            return
        with self._lock:
            counts = self._counts
        try:
            self._ended(counts, fault)
        except Exception:
            _logger.exception("what the file channel was given to call at a launch's end raised")

    def _take_connections(self) -> None:
        """Take the launch's connections, each onto a thread of its own, until the launch ends.

        The listener and the control connection are waited on here and not in `forward.Handoff.accept`, which
        would have the launch hold a place among the channel's connections while no connection waits.

        Raises:
            OSError: The listener failed.
        """
        waiting = select.poll()
        waiting.register(self._handoff.listener, select.POLLIN)
        waiting.register(self._handoff.control, select.POLLIN)
        # Connections in a row that got no thread. Each is closed, so its reader fails at once and does not wait.
        unserved = 0
        # A place is taken once a connection waits and before it is accepted: a launch that reads nothing holds no
        # place, and a connection not yet taken waits in the backlog and holds nothing here.
        while self._connection_waits(waiting) and self._has_a_place(waiting):
            try:
                connection = self._accepted()
            except BaseException:
                self._slots.release()
                raise
            if connection is None:
                self._slots.release()
                continue
            if self._started(connection):
                if unserved:
                    _logger.warning('the file channel serves again, after %d connections it had to close', unserved)
                unserved = 0
                continue
            connection.close()
            self._slots.release()
            if not unserved:
                _logger.error(
                    'the file channel could not start a thread for a connection and closed it; it closes each '
                    'connection it cannot serve, and says when it serves again'
                )
            unserved += 1
            time.sleep(_ACCEPT_RETRY_DELAY_S)

    def _connection_waits(self, waiting: select.poll) -> bool:
        """Wait for a connection on the launch's listener, and say whether one waits or the launch has ended."""
        return not self._launch_ended(dict(waiting.poll()))

    def _has_a_place(self, waiting: select.poll) -> bool:
        """Wait for a place among the channel's connections, and say whether the launch got one before it ended."""
        while not self._slots.acquire(timeout=_PLACE_POLL_S):
            if self._launch_ended(dict(waiting.poll(0))):
                return False
        if self._ending.is_set():
            self._slots.release()
            return False
        return True

    def _launch_ended(self, ready: Mapping[int, int]) -> bool:
        """Whether the launch has ended, given the descriptors a poll found ready."""
        # postern sends nothing on the control connection, so it is ready only at its end.
        return self._ending.is_set() or self._handoff.control.fileno() in ready

    def _accepted(self) -> socket.socket | None:
        """The connection that waits on the launch's listener, or `None` where there is none to serve.

        Raises:
            OSError: The listener failed.
        """
        try:
            connection, _ = self._handoff.listener.accept()
        except (BlockingIOError, ConnectionAbortedError):
            # The reader left before its connection was taken.
            return None
        except OSError as error:
            if error.errno not in (errno.EMFILE, errno.ENFILE):
                raise
            # This process is out of descriptors, and the connection waits in the backlog for one.
            time.sleep(_ACCEPT_RETRY_DELAY_S)
            return None
        try:
            # The listener does not block, and on some platforms a connection takes that from it.
            connection.setblocking(True)
            # An answer's last bytes are not to wait for the reader to acknowledge the ones before them.
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            # The reader left before it was served.
            connection.close()
            return None
        return connection

    def _close_what_was_taken(self) -> None:
        """Close the launch's connections, the reads behind them and its listener, and settle the launch's counts.

        A connection's thread ends once its connection is shut down and its read is stopped, and it counts its
        request on the way, so each is waited for. The one exception is a thread that waits for storage to begin
        its answer to a read, which nothing here can end. Its request is counted here, as one whose reader left
        before the answer, and the thread is left to end when storage answers or the request runs out of time.
        """
        with self._lock:
            self._over = True
            live = list(self._live.items())
            # Under the lock that a thread marks its wait under: a thread is found waiting here, or it finds the
            # launch over before it asks storage.
            unanswered = {state.thread: state.awaited for _, state in live if state.awaited is not None}
            reads = [state.read for _, state in live if state.read is not None]
        for connection, _ in live:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
        for read in reads:
            read.abort()
        for answer in unanswered.values():
            self._count(answer)
            self._count_short(answer)
        if unanswered:
            _logger.info(
                "a launch ended while %d of its reads waited for storage's answer; each is counted as a request "
                'whose reader left, and its thread ends when storage answers or the request runs out of time',
                len(unanswered),
            )
        deadline = time.monotonic() + _CLOSE_GRACE_S
        for _, state in live:
            if state.thread in unanswered:
                continue
            state.thread.join(max(deadline - time.monotonic(), 0))
            if state.thread.is_alive():
                _logger.error(
                    "a thread of the file channel did not end within %g s of its launch's end", _CLOSE_GRACE_S
                )
        with self._handoff_lock:
            self._handoff_closed = True
            self._handoff.close()

    def _started(self, connection: socket.socket) -> bool:
        """Start serving `connection` on a thread of its own, and say whether a thread now serves it.

        No thread serves it where the thread could not be started.
        """
        thread = threading.Thread(target=self._serve, args=(connection,), name='file-channel', daemon=True)
        # Under the lock, which the new thread takes before it reads `_live`: the launch's end joins every thread
        # it finds there, and a thread that never started cannot be joined.
        with self._lock:
            try:
                thread.start()
            except RuntimeError:
                return False
            self._live[connection] = _Connection(thread)
        return True

    def _serve(self, connection: socket.socket) -> None:
        try:
            with connection:
                self._serve_requests(connection)
        except OSError:
            # The reader went away, as htslib does at every seek, or its launch ended. An answer that this cut
            # short is counted by then, and logged where it was no reader leaving (`_end_short`).
            return
        except h11.LocalProtocolError:
            _logger.exception('the file channel framed an answer wrongly, and closed the connection it was on')
        except Exception:
            # The connection is closed by here, so its reader finds an answer in progress ended where the fault
            # came, and no answer at all where it came before the first byte. No other connection is touched.
            _logger.exception("the file channel closed a connection for a fault in the channel's own code")
        finally:
            with self._lock:
                self._live.pop(connection, None)
            self._slots.release()

    def _serve_requests(self, connection: socket.socket) -> None:
        """Answer the requests of `connection`, one after the other, until it carries no further one.

        Raises:
            OSError: The connection broke, or its launch ended during an answer.
            h11.LocalProtocolError: An answer of the server's was not the HTTP it had stated.
        """
        parser = h11.Connection(h11.SERVER, max_incomplete_event_size=_HEAD_BYTES)
        while True:
            try:
                parsed = _next_request(connection, parser, deadline=time.monotonic() + self._request_timeout)
                if parsed is None:
                    return
                request = admitted(parsed)
                # An admitted request states no body, so it ends where its fields end.
                if not isinstance(parser.next_event(), h11.EndOfMessage):
                    raise RefusedError(http.HTTPStatus.BAD_REQUEST)
            except h11.RemoteProtocolError as error:
                self._refuse(connection, parser, http.HTTPStatus(error.error_status_hint))
                return
            except RefusedError as refused:
                self._refuse(connection, parser, refused.status)
                return
            # A write waits for room itself, which is how it knows when the connection last took bytes (`_write`).
            # It has no timeout: the end of the launch shuts the connection down, which ends a write nobody takes.
            connection.setblocking(False)
            if not self._answer(connection, parser, request) or parser.our_state is not h11.DONE:
                return
            parser.start_next_cycle()

    def _refuse(self, connection: socket.socket, parser: h11.Connection, status: http.HTTPStatus) -> None:
        """Answer a request the channel does not serve, and take what the reader still sends before the close.

        Raises:
            OSError: The response could not be sent.
        """
        fields = [('Connection', 'close')]
        if status is http.HTTPStatus.METHOD_NOT_ALLOWED:
            fields.append(('Allow', ', '.join(_METHODS)))
        self._count(_Answer(started=self._clock(), category=_Category.REFUSED))
        connection.settimeout(_DRAIN_S)
        connection.sendall(_sent(parser, _response(status, fields, length=0)) + _sent(parser, h11.EndOfMessage()))
        connection.shutdown(socket.SHUT_WR)
        _drain(connection)

    def _answer(self, connection: socket.socket, parser: h11.Connection, request: Request) -> bool:
        """Answer `request`, count it once whatever becomes of the answer, and say whether all of it was sent.

        Where a write to the reader broke or the launch ended, the request is counted in the category that the
        answer's status gave it, or in none of the three where no status was sent, with the bytes that the
        reader's connection took, and by how the answer ended (`_end_short`). Where storage broke the read off
        after the status, the request is counted as failed (`_send`). Where a fault in the channel's own code
        ended the answer, of which a wrongly framed answer is one kind, the request is counted as failed too
        (`_count_failed`).

        Raises:
            OSError: The response could not be sent.
            h11.LocalProtocolError: The answer was not the HTTP its head had stated.
        """
        answer = _Answer(started=self._clock())
        try:
            return self._send(connection, parser, request, answer)
        except OSError as error:
            self._end_short(request.target, answer, error)
            raise
        except Exception:
            # `_send` handles what storage raises, and a reader that left and a launch's end are an `OSError`, so
            # any other error is a fault in the channel's own code.
            self._count_failed(answer)
            raise
        finally:
            self._count(answer)

    def _count_failed(self, answer: _Answer) -> None:
        """Count the request that `answer` is to as failed, with the bytes that its reader's connection took.

        A request that is counted, because its answer was about to end (`_conclude`), is counted again in place
        of that. One that is counted as ended short stays as it is counted: the launch's end counted it while it
        waited for storage (`_close_what_was_taken`), and the launch's counts are read from then on.
        """
        with self._lock:
            if answer.ended_short:
                return
        answer.category = _Category.FAILED
        self._count(answer, anew=True)

    def _end_short(self, target: str, answer: _Answer, error: OSError) -> None:
        """Count `answer`, which `error` ended short of its last byte, as it stands and by how it ended.

        The ending is one of the three that `Counts` defines. A stall and a failed write are logged as well, once
        for each file, with the bytes of the body that the kernel had taken for the reader: a stall at INFO, and a
        failed write at ERROR.
        """
        idle = answer.idle
        # With no write broken, `error` is the `ConnectionAbortedError` that the channel raises for the launch's end.
        left = idle is None or isinstance(error, ConnectionError) or self._is_over()
        stalled = left and idle is not None and idle >= self._stalled_after
        if not self._count_short(answer, stalled=stalled, failed=not left):
            return
        # Anew: a count made before the answer's last bytes were due holds those bytes, and none of that write.
        self._count(answer, anew=True)
        if idle is None or (left and not stalled):
            return
        # A name of the file map alone: any other target is whatever the guest wrote.
        name = target if target in self._files else 'a name that is no file of the session'
        taken = f'{answer.size} bytes of the body had been handed to the kernel for the reader'
        if stalled:
            self._report(
                name,
                "a reader's connection stopped taking bytes of an answer, and the answer ended short of its last byte",
                level=logging.INFO,
                detail=f' (it had taken none for {idle:.1f} s; {taken})',
            )
        else:
            self._report(
                name,
                f'a write of an answer failed ({type(error).__name__}: {error})',
                detail=f' (the connection had taken no byte for {idle:.1f} s; {taken})',
            )

    def _count_short(self, answer: _Answer, *, stalled: bool = False, failed: bool = False) -> bool:
        """Count `answer` once as one that ended short of its last byte, and say whether this call counted it.

        Args:
            answer: The answer.
            stalled: Whether its ending is a stall (`Counts.stalled`).
            failed: Whether its ending is a failed write (`Counts.send_failed`). With neither `stalled` nor
                `failed`, it is a reader that left (`Counts.reader_left`).
        """
        with self._lock:
            if answer.ended_short:
                return False
            answer.ended_short = True
            self._counts = dataclasses.replace(
                self._counts,
                reader_left=self._counts.reader_left + (not stalled and not failed),
                stalled=self._counts.stalled + stalled,
                send_failed=self._counts.send_failed + failed,
            )
        return True

    def _conclude(self, connection: socket.socket, answer: _Answer, head: bytes, body: bytes = b'') -> None:
        """Count the request that `answer` is to, and then send what its answer ends with: `head`, and `body`.

        Raises:
            OSError: The bytes could not be sent.
        """
        # In this order: a reader that holds a whole answer has to find its request counted.
        self._count(answer, due_size=len(body))
        _write(connection, answer, head + body, head=len(head), clock=self._clock, poller=self._poller)

    def _send(self, connection: socket.socket, parser: h11.Connection, request: Request, answer: _Answer) -> bool:
        """Send the answer to `request`, noting in `answer` what it is and how far it got.

        An answer that reaches its end is counted there, before its last bytes are sent (`_conclude`).

        Returns:
            Whether the whole answer was sent.

        Raises:
            OSError: The response could not be sent, or the launch ended before the read behind it had begun.
            h11.LocalProtocolError: The answer was not the HTTP its head had stated.
        """

        def without_body(
            status: http.HTTPStatus, fields: Sequence[tuple[str, str]], *, category: _Category, length: int = 0
        ) -> bool:
            answer.category = category
            head = _sent(parser, _response(status, fields, length=length))
            self._conclude(connection, answer, head + _sent(parser, h11.EndOfMessage()))
            return True

        if request.target == NAMES:
            names = [('Content-Type', 'text/plain; charset=us-ascii')]
            if request.method == 'HEAD':
                return without_body(http.HTTPStatus.OK, names, category=_Category.NONE, length=len(self._names))
            answer.category = _Category.NONE
            head = _sent(parser, _response(http.HTTPStatus.OK, names, length=len(self._names)))
            body = _sent(parser, h11.Data(data=self._names)) + _sent(parser, h11.EndOfMessage())
            self._conclude(connection, answer, head, body)
            return True
        # The target as it was sent is the key: nothing is decoded or normalised on the way to this lookup.
        pinned = self._files.get(request.target)
        if pinned is None:
            return without_body(http.HTTPStatus.NOT_FOUND, (), category=_Category.NOT_FOUND)
        tag = entity_tag(pinned)
        fields = [
            ('Accept-Ranges', 'bytes'),
            ('ETag', tag),
            ('Cache-Control', CACHE_CONTROL),
            ('Content-Type', 'application/octet-stream'),
        ]
        if request.if_match is not None and not _matches(request.if_match, tag):
            return without_body(http.HTTPStatus.PRECONDITION_FAILED, fields, category=_Category.REFUSED)
        status, first, last = http.HTTPStatus.OK, 0, pinned.size - 1
        # A range is defined for GET alone, and one made conditional on another validator is not applied.
        if request.method == 'GET' and request.byte_range is not None and request.if_range in (None, tag):
            covered = request.byte_range.within(pinned.size)
            if covered is None:
                unsatisfied = [*fields, ('Content-Range', f'bytes */{pinned.size}')]
                return without_body(
                    http.HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, unsatisfied, category=_Category.REFUSED
                )
            status, (first, last) = http.HTTPStatus.PARTIAL_CONTENT, covered
            fields.append(('Content-Range', f'bytes {first}-{last}/{pinned.size}'))
        length = last - first + 1
        if request.method == 'HEAD' or length == 0:
            return without_body(status, fields, category=_Category.NONE, length=length)
        # Before storage is asked: a request whose launch ends during that wait is counted in none of the three.
        answer.category = _Category.NONE
        try:
            read = self._opened(connection, answer, pinned, first=first, last=last)
        except object_storage.ObjectNotFoundError:
            self._report(
                request.target,
                'storage no longer holds the generation that this execution pinned: the file was replaced or '
                'removed, and reads of it are answered with 410',
            )
            return without_body(http.HTTPStatus.GONE, (), category=_Category.FAILED)
        except (object_storage.StorageRefusedError, object_storage.StorageFaultError) as error:
            self._report(request.target, f'a read from storage failed ({type(error).__name__}: {error})')
            return without_body(http.HTTPStatus.BAD_GATEWAY, (), category=_Category.FAILED)
        with contextlib.closing(read), self._ended_by_close(connection, read):
            try:
                for chunk in _timed(read.chunks(_CHUNK_BYTES), answer.storage, self._clock):
                    # The head goes with the first bytes, so a short answer is one write and one packet.
                    head = b'' if answer.pieces else _sent(parser, _response(status, fields, length=length))
                    framed = parser.send_with_data_passthrough(h11.Data(data=chunk)) or ()
                    if answer.size + len(chunk) == length:
                        # The answer ends with this piece, so its request is counted first, with the piece, as
                        # `_conclude` does.
                        self._count(answer, due_size=len(chunk), due_pieces=1)
                    for part in framed:
                        data = head + part if head else part
                        _write(connection, answer, data, head=len(head), clock=self._clock, poller=self._poller)
                        head = b''
                    answer.pieces += 1
                ended = _sent(parser, h11.EndOfMessage())
                _write(connection, answer, ended, head=len(ended), clock=self._clock, poller=self._poller)
            except object_storage.StorageFaultError as error:
                if self._is_over():
                    # The launch's end stopped the read, so storage failed nothing and the reader has left.
                    raise ConnectionAbortedError('the launch ended during a read from storage') from error
                self._report(request.target, f'a read from storage broke off ({error})')
                answer.category = _Category.FAILED
                if answer.size:
                    # The status is sent, so the connection ends short of the length it stated.
                    return False
                gateway = _response(http.HTTPStatus.BAD_GATEWAY, (), length=0)
                self._conclude(connection, answer, _sent(parser, gateway) + _sent(parser, h11.EndOfMessage()))
        return True

    def _opened(
        self,
        connection: socket.socket,
        answer: _Answer,
        pinned: object_storage.PinnedObject,
        *,
        first: int,
        last: int,
    ) -> object_storage.ObjectRead:
        """Ask storage for the read behind `answer`, with the wait for its answer marked for the launch's end.

        Returns:
            The read, which the caller closes.

        Raises:
            ConnectionAbortedError: The launch had ended before storage was asked.
            object_storage.ObjectNotFoundError: As `object_storage.CloudStorage.open` raises it.
            object_storage.StorageRefusedError: As `object_storage.CloudStorage.open` raises it.
            object_storage.StorageFaultError: As `object_storage.CloudStorage.open` raises it.
        """
        with self._lock:
            if self._over:
                raise ConnectionAbortedError('the launch ended before storage was asked for a read')
            self._live[connection].awaited = answer
            answer.asked = self._clock()
        try:
            return self._storage.open(pinned, first=first, last=last)
        finally:
            with self._lock:
                self._live[connection].awaited = None
                # Unless the launch's end counted the request during the wait, and the wait up to there with it.
                if answer.asked is not None:
                    answer.storage.add(self._clock() - answer.asked)
                    answer.asked = None

    @contextlib.contextmanager
    def _ended_by_close(self, connection: socket.socket, read: object_storage.ObjectRead) -> Iterator[None]:
        """Have the launch's end stop `read` along with `connection`, for the block.

        Raises:
            ConnectionAbortedError: The launch has ended, so nothing would stop the read.
        """
        with self._lock:
            if self._over:
                raise ConnectionAbortedError('the launch ended while storage was asked for a read')
            self._live[connection].read = read
        try:
            yield
        finally:
            with self._lock:
                self._live[connection].read = None

    def _is_over(self) -> bool:
        """Whether the launch's connections are being closed, or are closed."""
        with self._lock:
            return self._over

    def _count(self, answer: _Answer, *, due_size: int = 0, due_pieces: int = 0, anew: bool = False) -> None:
        """Count the request that `answer` is to, as `answer` now stands, unless it is counted already.

        Args:
            answer: The answer.
            due_size: The bytes of the body that are about to be written, which the request is counted with as
                if the reader's connection had taken them: those an answer ends with, since it is counted before
                they are sent.
            due_pieces: The pieces of a file's bytes that those bytes are.
            anew: Whether a request that is counted is counted again as `answer` now stands, in place of what it
                was counted as.
        """
        with self._lock:
            if answer.counted is not None and not anew:
                return
            now = self._clock()
            if answer.asked is not None:
                # Storage has not begun its answer to the read, so the wait for it is counted as far as it got.
                answer.storage.add(now - answer.asked)
                answer.asked = None
            was = Counts() if answer.counted is None else answer.counted
            answer.counted = Counts(
                requests=1,
                not_found=int(answer.category is _Category.NOT_FOUND),
                refused=int(answer.category is _Category.REFUSED),
                failed=int(answer.category is _Category.FAILED),
                size=answer.size + due_size,
                pieces=answer.pieces + due_pieces,
                duration=now - answer.started,
                storage_duration=answer.storage.total,
                storage_longest=answer.storage.longest,
                send_duration=answer.send.total,
                send_longest=answer.send.longest,
            )
            self._counts = _recounted(self._counts, was, answer.counted)

    def _report(self, target: str, failure: str, *, level: int = logging.ERROR, detail: str = '') -> None:
        """Log a failure of an answer for `target` once for each failure, however often readers meet it again.

        Args:
            target: What the answer was for, as the log names it.
            failure: The failure, which is logged once for `target`.
            level: The level to log at.
            detail: What the first such failure adds to the line, which is no part of what makes it the same.
        """
        with self._lock:
            first = (target, failure) not in self._reported
            self._reported.add((target, failure))
        if first:
            _logger.log(level, '%s: %s%s', target, failure, detail)


def _next_request(connection: socket.socket, parser: h11.Connection, *, deadline: float) -> h11.Request | None:
    """Read the next request from `connection`.

    Args:
        connection: The reader's connection.
        parser: The parser's record of the connection.
        deadline: The `time.monotonic()` reading by which the whole request has to be there.

    Returns:
        The request as parsed, or `None` where the reader closed the connection, or had not sent a whole request
        by `deadline`.

    Raises:
        h11.RemoteProtocolError: What was sent is no HTTP request, or is longer than the bound.
        OSError: The connection broke.
    """
    while True:
        event = parser.next_event()
        if event is h11.NEED_DATA:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            connection.settimeout(remaining)
            try:
                parser.receive_data(connection.recv(_HEAD_BYTES))
            except TimeoutError:
                return None
        elif isinstance(event, h11.Request):
            return event
        else:
            return None


def _drain(connection: socket.socket) -> None:
    """Take what a refused reader still sends, up to `_DRAIN_BYTES` and for `_DRAIN_S` in all."""
    deadline = time.monotonic() + _DRAIN_S
    drained = 0
    with contextlib.suppress(OSError):
        while drained < _DRAIN_BYTES and (remaining := deadline - time.monotonic()) > 0:
            connection.settimeout(remaining)
            received = connection.recv(_DRAIN_BYTES)
            if not received:
                return
            drained += len(received)


def _recounted(counts: Counts, was: Counts, now: Counts) -> Counts:
    """`counts` with one request's part in them changed from `was` to `now`.

    A request's longest wait and longest write only grow, so the longest of all of them needs no part taken out.
    """
    return dataclasses.replace(
        counts,
        requests=counts.requests - was.requests + now.requests,
        not_found=counts.not_found - was.not_found + now.not_found,
        refused=counts.refused - was.refused + now.refused,
        failed=counts.failed - was.failed + now.failed,
        size=counts.size - was.size + now.size,
        pieces=counts.pieces - was.pieces + now.pieces,
        duration=counts.duration - was.duration + now.duration,
        storage_duration=counts.storage_duration - was.storage_duration + now.storage_duration,
        storage_longest=max(counts.storage_longest, now.storage_longest),
        send_duration=counts.send_duration - was.send_duration + now.send_duration,
        send_longest=max(counts.send_longest, now.send_longest),
    )


def _timed(chunks: Iterator[bytes], waits: _Waits, clock: Callable[[], float]) -> Iterator[bytes]:
    """The pieces of `chunks`, with the wait for each noted in `waits`, and the wait that found no further one.

    Raises:
        object_storage.StorageFaultError: As `chunks` raises it, with the wait that ended in it noted.
    """
    while True:
        asked = clock()
        try:
            chunk = next(chunks, None)
        finally:
            waits.add(clock() - asked)
        if chunk is None:
            return
        yield chunk


def _write(
    connection: socket.socket,
    answer: _Answer,
    data: bytes,
    *,
    head: int = 0,
    clock: Callable[[], float],
    poller: Callable[[], Poller],
) -> None:
    """Write `data`, bytes of `answer`, to its reader's connection, which does not block, and note how it went.

    The write waits for the connection to have room for as long as that takes. `answer` then holds how long the
    write took and how many bytes of the body the connection took, which is what the kernel took for the reader
    and may be more than the reader has read.

    Args:
        connection: The reader's connection.
        answer: The answer.
        data: The bytes to write.
        head: How many of the first bytes of `data` are no bytes of the body.
        clock: The channel's clock.
        poller: Makes what the write waits on for the connection to report room, once it has found none.

    Raises:
        OSError: The bytes could not all be sent. `answer.idle` then says for how long the connection had taken
            none: since the last ones it took of `data`, or since the write began.
    """
    started = taken_at = clock()
    left = memoryview(data)
    sent = 0
    room: Poller | None = None
    try:
        while sent < len(data):
            try:
                taken = connection.send(left[sent:])
            except BlockingIOError:
                if room is None:
                    room = poller()
                    room.register(connection, select.POLLOUT)
                # Whether or not room is reported by then, the next try says what the connection takes.
                room.poll(_ROOM_POLL_S * 1000)
                continue
            answer.size += max(sent + taken, head) - max(sent, head)
            sent += taken
            taken_at = clock()
    except OSError:
        answer.idle = clock() - taken_at
        raise
    finally:
        answer.send.add(clock() - started)


def _sent(parser: h11.Connection, event: h11.Response | h11.Data | h11.EndOfMessage) -> bytes:
    """The bytes that say `event` on the wire, which the parser's record of the connection now holds as sent."""
    return parser.send(event) or b''
