"""The file channel's server: what it answers, what it refuses, and what it leaves behind.

The channel reads through the worker's real storage client from a stand-in for the JSON API on loopback
(`fake_storage`). It serves launches whose listeners are on this machine's loopback, handed over as postern hands
over the one it opens in a guest (`local_launch`), and a test speaks to a launch's port as a reader in the guest
would: with the standard library's HTTP client where the request is one a client sends, and with raw bytes where
it is one no client would. Where a test turns on what a reader's connection took and when, the test says what each
send of the channel comes to and moves the channel's clock itself (`_Writes`), since what a system's buffers take
of an answer, and how fast, differs from one system to the next.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import http.client
import logging
import os
import queue
import re
import select
import socket
import sys
import threading
import time
from collections.abc import Buffer, Callable, Iterator, Mapping
from typing import NoReturn, override

import h11
import pytest
import urllib3
from postern import forward

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sandbox_worker import file_channel, object_storage, reference_genome
from themis.services.sandbox_worker.tests import fake_storage, local_launch

_WAIT_S = 10  # a channel that failed to answer or to let go fails a test this way, never by hanging the suite
# What a connection may hold unsent or unread where a test has to find the channel in the middle of a send.
_SMALL_BUFFER_BYTES = 4096
_BUCKET = 'example-ds-a'
_OBJECT = 'cram/inst-0042.cram'
_NAME = '/data/f-7/s-712/s-712.cram'
_EMPTY_NAME = '/data/f-7/annotation-tables-57/empty.parquet'
# In the bucket and not in the session's file map.
_UNLISTED_OBJECT = 'cram/inst-0099.cram'
_DATA = bytes(range(256)) * 4096
_SIZE = len(_DATA)


@pytest.fixture
def storage() -> fake_storage.FakeStorage:
    held = fake_storage.FakeStorage()
    held.put(_BUCKET, _OBJECT, _DATA)
    held.put(_BUCKET, 'tables/empty.parquet', b'')
    held.put(_BUCKET, _UNLISTED_OBJECT, b'not of this session')
    return held


@pytest.fixture
def endpoint(storage: fake_storage.FakeStorage) -> Iterator[str]:
    with fake_storage.serving(storage) as served:
        yield served


@pytest.fixture
def reads(endpoint: str) -> object_storage.CloudStorage:
    return object_storage.CloudStorage(object_storage.connection_pool(connections=32), endpoint=endpoint)


@pytest.fixture
def files(reads: object_storage.CloudStorage) -> dict[str, object_storage.PinnedObject]:
    """The session's file map, pinned as the start pins it."""
    return {_NAME: reads.pin(_BUCKET, _OBJECT), _EMPTY_NAME: reads.pin(_BUCKET, 'tables/empty.parquet')}


@dataclasses.dataclass(frozen=True)
class _Served:
    """A channel with one launch that it serves, which a test reads through and may end.

    Attributes:
        channel: The channel.
        launch: The launch a test reads through.
    """

    channel: file_channel.FileChannel
    launch: local_launch.Launch

    @property
    def port(self) -> int:
        """The loopback port a reader of the launch connects to."""
        return self.launch.port


Serve = Callable[..., contextlib.AbstractContextManager[_Served]]


@pytest.fixture
def serve(files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage) -> Serve:
    """Serve the session's files to one launch for a block, with whatever bounds a test states."""

    @contextlib.contextmanager
    def serving(
        *,
        max_connections: int = file_channel.MAX_CONNECTIONS,
        request_timeout: float = _WAIT_S,
        stalled_after: float = _WAIT_S,
        clock: Callable[[], float] = time.monotonic,
        poller: Callable[[], file_channel.Poller] = select.poll,
    ) -> Iterator[_Served]:
        channel = file_channel.FileChannel(
            files,
            reads,
            max_connections=max_connections,
            request_timeout=request_timeout,
            stalled_after=stalled_after,
            clock=clock,
            poller=poller,
        )
        try:
            with local_launch.launched(channel) as launch:
                yield _Served(channel, launch)
        finally:
            channel.close()

    return serving


@pytest.fixture
def channel(serve: Serve, storage: fake_storage.FakeStorage) -> Iterator[_Served]:
    with serve() as serving:
        # What the fixtures asked of storage to pin the files is not what a test reads off.
        storage.asked.clear()
        yield serving


@pytest.fixture
def small_send_buffers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the channel's side of each connection hold little unsent, so an answer is in no buffer but the reader's.

    Loopback TCP grows a connection's buffers past a megabyte, which would take a whole answer off the channel's
    hands while the reader has read none of it.
    """
    accepted = file_channel.ServedLaunch._accepted

    def accepted_with_a_small_buffer(launch: file_channel.ServedLaunch) -> socket.socket | None:
        connection = accepted(launch)
        if connection is not None:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, _SMALL_BUFFER_BYTES)
        return connection

    monkeypatch.setattr(file_channel.ServedLaunch, '_accepted', accepted_with_a_small_buffer)


class _Clock:
    """The seconds that have passed, which pass only as a test says.

    Attributes:
        now: The clock's reading.
    """

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Writes:
    """What the channel's sends to its readers come to, as a test says it in the place of the readers' kernels.

    Each send of the channel waits here until the test says what becomes of it, so a test knows where the channel
    is in an answer, and nothing depends on what a system's buffers hold or on how long anything takes. The bytes
    that a send takes go nowhere, so a reader gets none of an answer.

    Attributes:
        clock: The clock for the channel to measure by.
    """

    def __init__(self) -> None:
        self.clock = _Clock()
        self._asked: queue.Queue[int | AssertionError] = queue.Queue()
        self._told: queue.Queue[int | OSError] = queue.Queue()
        self._waiting: int | None = None

    def asked(self) -> int:
        """Wait for the channel to be at a send, and say how many bytes that send has to hand on.

        Raises:
            AssertionError: A thread of the channel's did what fails the test (`fail`).
        """
        if self._waiting is None:
            asked = self._asked.get(timeout=_WAIT_S)
            if isinstance(asked, AssertionError):
                raise asked
            self._waiting = asked
        return self._waiting

    def fail(self, fault: str) -> NoReturn:
        """Fail the test for `fault`, which a thread of the channel's has come to: the channel's side of this.

        The test's own thread raises the failure where it waits for the channel's next send, so the test fails
        there with `fault` and not at the end of a wait for a send that never comes.

        Raises:
            AssertionError: In the channel's thread, which ends with it.
        """
        self._asked.put(AssertionError(fault))
        raise AssertionError(fault)

    def then(self, outcome: int | OSError) -> None:
        """Have the send that the channel is at, or comes to next, take `outcome` bytes or fail with `outcome`."""
        self.asked()
        self._waiting = None
        self._told.put(outcome)

    def take(self, size: int | None = None) -> None:
        """Have the send that the channel is at, or comes to next, take `size` bytes, or all that it has."""
        self.then(self.asked() if size is None else size)

    def wait(self, seconds: float) -> None:
        """Have `seconds` pass while the channel is at a send, which it has noted every earlier one's outcome by."""
        self.asked()
        self.clock.now += seconds

    def sent(self, size: int) -> int:
        """What becomes of a send of `size` bytes: the channel's side of this.

        Raises:
            OSError: As the test said.
        """
        self._asked.put(size)
        outcome = self._told.get(timeout=_WAIT_S)
        if isinstance(outcome, OSError):
            raise outcome
        return outcome


class _Told(socket.socket):
    """A connection of the channel's whose sends take what a test says (`_Writes`)."""

    def __init__(self, connection: socket.socket, writes: _Writes) -> None:
        super().__init__(connection.family, connection.type, connection.proto, fileno=connection.detach())
        self._writes = writes

    @override
    def send(self, data: Buffer, flags: int = 0, /) -> int:
        del flags
        if self.getblocking():
            # A send that waited in the kernel for room would not show the channel when the connection takes bytes.
            self._writes.fail('the channel sends to a reader on a connection that blocks')
        return self._writes.sent(memoryview(data).nbytes)


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> _Writes:
    """Have each send of the channel to a reader come to what the test says, for a channel that goes by its clock."""
    told = _Writes()
    accepted = file_channel.ServedLaunch._accepted

    def accepted_and_told(launch: file_channel.ServedLaunch) -> socket.socket | None:
        connection = accepted(launch)
        return None if connection is None else _Told(connection, told)

    monkeypatch.setattr(file_channel.ServedLaunch, '_accepted', accepted_and_told)
    return told


class _NoRoomReported:
    """What a write waits on for room, for a connection that reports none, so that a wait ends at its bound alone.

    The time that a wait takes passes on the test's clock. A wait without a bound would not end, and it fails the
    test.
    """

    def __init__(self, writes: _Writes) -> None:
        self._writes = writes

    def register(self, fd: socket.socket, eventmask: int, /) -> None:
        del fd, eventmask

    def poll(self, timeout: float | None = None, /) -> list[tuple[int, int]]:
        if timeout is None:
            self._writes.fail('a write waits without a bound for room that its connection never reports')
        self._writes.clock.now += timeout / 1000
        return []


class _Counted(socket.socket):
    """A connection of the channel's that counts its sends that found no room.

    Attributes:
        found_no_room: How many of its sends found no room.
    """

    def __init__(self, connection: socket.socket) -> None:
        super().__init__(connection.family, connection.type, connection.proto, fileno=connection.detach())
        self.found_no_room = 0

    @override
    def send(self, data: Buffer, flags: int = 0, /) -> int:
        try:
            return super().send(data, flags)
        except BlockingIOError:
            self.found_no_room += 1
            raise

    def reader_sends_no_more(self) -> bool:
        """Whether the reader has closed its side for sending, which the channel has not read."""
        try:
            return self.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b''
        except BlockingIOError:
            return False


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch, small_send_buffers: None) -> list[_Counted]:
    """The channel's side of each connection it takes, which holds little unsent and counts its sends without room."""
    del small_send_buffers
    connections: list[_Counted] = []
    accepted = file_channel.ServedLaunch._accepted

    def accepted_and_counted(launch: file_channel.ServedLaunch) -> socket.socket | None:
        connection = accepted(launch)
        if connection is None:
            return None
        connections.append(_Counted(connection))
        return connections[-1]

    monkeypatch.setattr(file_channel.ServedLaunch, '_accepted', accepted_and_counted)
    return connections


def _left() -> ConnectionResetError:
    """What a send fails with once the reader has closed its connection."""
    return ConnectionResetError(errno.ECONNRESET, os.strerror(errno.ECONNRESET))


def _no_room() -> BlockingIOError:
    """What a send fails with while the connection has room for none of its bytes."""
    return BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))


def _no_buffer() -> OSError:
    """What a send or an accept fails with when the system has no buffer for it, which is no reader leaving."""
    return OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS))


class _Reader(http.client.HTTPConnection):
    """A stock HTTP client of one launch's port, as a reader in the guest is of the port on its own loopback."""

    def __init__(self, port: int, *, small_buffer: bool = False) -> None:
        super().__init__('127.0.0.1', port, timeout=_WAIT_S)
        self._small_buffer = small_buffer

    @override
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if self._small_buffer:
            # Before the connection is made, which fixes the window the reader offers.
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _SMALL_BUFFER_BYTES)
        self.sock.settimeout(_WAIT_S)
        self.sock.connect((self.host, self.port))

    def ask(
        self, name: str, headers: Mapping[str, str] | None = None, *, method: str = 'GET'
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        self.request(method, name, headers=dict(headers or {}))
        response = self.getresponse()
        return response.status, response.headers, response.read()


@pytest.fixture
def reader(channel: _Served) -> Iterator[_Reader]:
    with contextlib.closing(_Reader(channel.port)) as connection:
        yield connection


def _dial(port: int) -> socket.socket:
    """A connection to a launch's port, for a test that writes a request's bytes itself."""
    return socket.create_connection(('127.0.0.1', port), timeout=_WAIT_S)


def _raw(port: int, request: bytes) -> tuple[int, http.client.HTTPMessage, bytes, bool]:
    """What the channel answers the bytes `request`: status, fields, body, and whether it then closed."""
    with _dial(port) as connection:
        connection.sendall(request)
        response = http.client.HTTPResponse(connection, method='GET')
        response.begin()
        body = response.read()
        return response.status, response.headers, body, connection.recv(1) == b''


def _wait_until(holds: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + _WAIT_S
    while not holds():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def _channel_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith('file-channel')]


def _request(target: str, *fields: str, method: str = 'GET', version: str = 'HTTP/1.1') -> bytes:
    lines = [f'{method} {target} {version}', 'Host: 127.0.0.1:7375', *fields, '', '']
    return '\r\n'.join(lines).encode('latin-1')


@pytest.mark.parametrize(
    ('first', 'last', 'stated'),
    [
        (0, 0, 'bytes=0-0'),
        (4096, 300_000, 'bytes=4096-300000'),
        (_SIZE - 10, _SIZE - 1, f'bytes={_SIZE - 10}-'),
        (_SIZE - 7, _SIZE - 1, 'bytes=-7'),
        (0, _SIZE - 1, f'bytes=-{_SIZE * 2}'),
        (_SIZE - 3, _SIZE - 1, f'bytes={_SIZE - 3}-{_SIZE * 2}'),
        (0, _SIZE - 1, 'bytes=0-'),
    ],
    ids=['one byte', 'across pieces', 'open ended', 'a suffix', 'a suffix past the start', 'past the end', 'whole'],
)
def test_a_ranged_read_gives_exactly_the_bytes_of_its_range(
    reader: _Reader, first: int, last: int, stated: str
) -> None:
    status, fields, body = reader.ask(_NAME, {'Range': stated})
    assert status == 206
    assert body == _DATA[first : last + 1]
    assert fields['Content-Range'] == f'bytes {first}-{last}/{_SIZE}'
    assert fields['Content-Length'] == str(last - first + 1)


def test_a_read_without_a_range_gives_the_whole_file(reader: _Reader) -> None:
    status, fields, body = reader.ask(_NAME)
    assert status == 200
    assert body == _DATA
    assert 'Content-Range' not in fields


def test_a_head_states_the_size_and_asks_storage_nothing(reader: _Reader, storage: fake_storage.FakeStorage) -> None:
    status, fields, body = reader.ask(_NAME, {'Range': 'bytes=0-9'}, method='HEAD')
    assert (status, body) == (200, b'')
    assert fields['Content-Length'] == str(_SIZE)
    assert storage.asked == []


def test_every_answer_for_a_file_carries_what_the_two_readers_go_by(
    reader: _Reader, files: Mapping[str, object_storage.PinnedObject]
) -> None:
    for status, fields, _ in (reader.ask(_NAME, method='HEAD'), reader.ask(_NAME, {'Range': 'bytes=0-9'})):
        assert status in (200, 206)
        assert fields['Accept-Ranges'] == 'bytes'
        # The validator is the pinned generation, as a strong entity tag.
        assert fields['ETag'] == f'"{files[_NAME].generation}"'
        # The SQL engine keeps what it read only under a freshness lifetime, and never what is marked private.
        directives = {directive.strip() for directive in fields['Cache-Control'].split(',')}
        assert any(re.fullmatch(r'max-age=[1-9]\d*', directive) for directive in directives)
        assert not directives & {'private', 'no-store', 'no-cache'}


def test_an_empty_file_is_answered_without_a_read(reader: _Reader, storage: fake_storage.FakeStorage) -> None:
    assert reader.ask(_EMPTY_NAME)[::2] == (200, b'')
    status, fields, _ = reader.ask(_EMPTY_NAME, {'Range': 'bytes=0-0'})
    assert status == 416
    assert fields['Content-Range'] == 'bytes */0'
    assert storage.asked == []


@pytest.mark.parametrize('stated', [f'bytes={_SIZE}-', f'bytes={_SIZE}-{_SIZE + 5}', 'bytes=-0'])
def test_a_range_that_covers_no_byte_is_not_satisfiable(
    reader: _Reader, storage: fake_storage.FakeStorage, stated: str
) -> None:
    status, fields, body = reader.ask(_NAME, {'Range': stated})
    assert (status, body) == (416, b'')
    assert fields['Content-Range'] == f'bytes */{_SIZE}'
    assert storage.asked == []
    # The connection carries the next request.
    assert reader.ask(_NAME, {'Range': 'bytes=0-0'})[0] == 206


def test_a_read_conditional_on_the_files_validator_is_made_and_on_another_is_not(
    reader: _Reader, files: Mapping[str, object_storage.PinnedObject], storage: fake_storage.FakeStorage
) -> None:
    tag = file_channel.entity_tag(files[_NAME])
    for matching in (tag, '*', f'"0", {tag}'):
        assert reader.ask(_NAME, {'Range': 'bytes=0-9', 'If-Match': matching})[0] == 206
    storage.asked.clear()
    for other in ('"0"', f'W/{tag}', tag.strip('"')):
        status, _, body = reader.ask(_NAME, {'Range': 'bytes=0-9', 'If-Match': other})
        assert (status, body) == (412, b'')
    assert storage.asked == []


def test_a_range_conditional_on_another_validator_is_answered_with_the_whole_file(
    reader: _Reader, files: Mapping[str, object_storage.PinnedObject]
) -> None:
    tag = file_channel.entity_tag(files[_NAME])
    assert reader.ask(_NAME, {'Range': 'bytes=0-9', 'If-Range': tag})[0] == 206
    status, _, body = reader.ask(_NAME, {'Range': 'bytes=0-9', 'If-Range': '"0"'})
    assert (status, body) == (200, _DATA)


@pytest.mark.parametrize(
    'name',
    [
        f'/{_UNLISTED_OBJECT}',
        f'/{_BUCKET}/{_UNLISTED_OBJECT}',
        f'/{_OBJECT}',
        f'/{_BUCKET}/{_OBJECT}',
        f'/download/storage/v1/b/{_BUCKET}/o/cram%2Finst-0099.cram',
        '/data/f-7/s-712/s-713.cram',
        '/data/f-7/s-712/s%2D712.cram',
        '/data/f-7/s-712%2Fs-712.cram',
        '/data/f-7/../f-7/s-712/s-712.cram',
        '/data/f-7/./s-712/s-712.cram',
        '//data/f-7/s-712/s-712.cram',
        '/data/f-7//s-712/s-712.cram',
        '/data/f-7/s-712/s-712.cram/',
        '/DATA/f-7/s-712/s-712.cram',
        '/data/f-7/s-712/s-712.cram%00',
        '/data/f-7/s-712',
        '/',
    ],
)
def test_a_name_the_file_map_does_not_hold_is_not_found_whatever_storage_holds(
    reader: _Reader, storage: fake_storage.FakeStorage, name: str
) -> None:
    # The stock client sends the target as it is given, so the channel sees each of these byte for byte.
    for method in ('GET', 'HEAD'):
        status, _, body = reader.ask(name, method=method)
        assert (status, body) == (404, b'')
    assert storage.asked == []
    assert reader.ask(_NAME, {'Range': 'bytes=0-0'})[0] == 206


# Each request the channel does not serve, with the status it is refused with.
_REFUSED: dict[str, tuple[bytes, int]] = {
    'POST': (_request(_NAME, method='POST'), 405),
    'PUT': (_request(_NAME, method='PUT'), 405),
    'DELETE': (_request(_NAME, method='DELETE'), 405),
    'OPTIONS on the server': (_request('*', method='OPTIONS'), 405),
    'CONNECT': (_request('storage.googleapis.com:443', method='CONNECT'), 405),
    'a method in lower case': (_request(_NAME, method='get'), 405),
    'PUT with a body': (_request(_NAME, 'Content-Length: 5', method='PUT') + b'hello', 405),
    'a query': (_request(f'{_NAME}?alt=media'), 400),
    'an empty query': (_request(f'{_NAME}?'), 400),
    'a fragment': (_request(f'{_NAME}#x'), 400),
    'the absolute form': (_request(f'http://storage.googleapis.com/{_BUCKET}/{_OBJECT}'), 400),
    'the absolute form of a served name': (_request(f'http://127.0.0.1:7375{_NAME}'), 400),
    'the authority form': (_request('storage.googleapis.com:443'), 400),
    'the asterisk form': (_request('*'), 400),
    'no target': (b'GET  HTTP/1.1\r\nHost: x\r\n\r\n', 400),
    'a space in the target': (_request('/data/f-7/s 712.cram'), 400),
    'HTTP/1.0': (_request(_NAME, version='HTTP/1.0'), 505),
    'HTTP/2.0': (_request(_NAME, version='HTTP/2.0'), 505),
    'no version': (b'GET ' + _NAME.encode() + b'\r\nHost: x\r\n\r\n', 400),
    'a version that is none': (_request(_NAME, version='HTTP/1.1x'), 400),
    'two ranges': (_request(_NAME, 'Range: bytes=0-1,5-6'), 400),
    'two range fields': (_request(_NAME, 'Range: bytes=0-1', 'Range: bytes=5-6'), 400),
    'a range of another unit': (_request(_NAME, 'Range: items=0-1'), 400),
    'a range that ends before it starts': (_request(_NAME, 'Range: bytes=5-2'), 400),
    'a range that is no range': (_request(_NAME, 'Range: bytes=a-b'), 400),
    'a range with a space in it': (_request(_NAME, 'Range: bytes=0 - 1'), 400),
    'a range of no bytes at all': (_request(_NAME, 'Range: bytes=-'), 400),
    'a body': (_request(_NAME, 'Content-Length: 5') + b'hello', 400),
    'a chunked body': (_request(_NAME, 'Transfer-Encoding: chunked') + b'0\r\n\r\n', 400),
    'a transfer coding other than chunked': (_request(_NAME, 'Transfer-Encoding: gzip'), 501),
    'no Host': (f'GET {_NAME} HTTP/1.1\r\n\r\n'.encode(), 400),
    'two Hosts': (_request(_NAME, 'Host: storage.googleapis.com'), 400),
    'a continuation line with no field before it': (_request(_NAME).replace(b'\r\nHost', b'\r\n Host'), 400),
    'a field without a colon': (_request(_NAME, 'Range bytes=0-1'), 400),
    'a space before the colon': (_request(_NAME, 'Range : bytes=0-1'), 400),
    'a byte that is not ASCII in a range': (_request(_NAME, 'Range: bytes=0-\xff'), 400),
    'a NUL in a field': (_request(_NAME, 'X-A: \x00'), 400),
    'an empty line before the request': (b'\r\n' + _request(_NAME), 400),
    'a request line past the bound': (_request('/' + 'a' * 9000), 431),
    'a request line past the bound and never ended': (b'GET /' + b'a' * 9000, 431),
    'fields past the bound': (_request(_NAME, *(f'X-{n}: {"v" * 100}' for n in range(100))), 431),
}


@pytest.mark.parametrize('refused', _REFUSED)
def test_a_request_outside_the_grammar_is_refused_before_storage_is_asked(
    channel: _Served, storage: fake_storage.FakeStorage, refused: str
) -> None:
    request, expected = _REFUSED[refused]
    status, fields, body, closed = _raw(channel.port, request)
    assert (status, body) == (expected, b'')
    assert closed
    assert storage.asked == []
    if expected == 405:
        assert fields['Allow'] == 'GET, HEAD'


def test_a_request_never_completed_gives_up_its_place_at_the_timeout(serve: Serve) -> None:
    with serve(request_timeout=0.2) as channel, _dial(channel.port) as connection:
        # No empty line ends the fields.
        connection.sendall(f'GET {_NAME} HTTP/1.1\r\nHost: x\r\n'.encode())
        assert connection.recv(1) == b''


def _trickles_until_closed(connection: socket.socket) -> bool:
    """Send a byte every 50 ms, and say whether the channel closed the connection while they kept coming."""
    deadline = time.monotonic() + _WAIT_S
    while time.monotonic() < deadline:
        try:
            connection.send(b'a')
        except OSError:
            return True
        time.sleep(0.05)
    return False


def test_a_request_sent_a_byte_at_a_time_gives_up_its_place_at_the_timeout_all_the_same(serve: Serve) -> None:
    with serve(request_timeout=0.3) as channel, _dial(channel.port) as connection:
        connection.sendall(f'GET {_NAME} HTTP/1.1\r\nHost: x\r\nX-A: '.encode())
        # No byte is as late as the timeout, and the request as a whole is.
        assert _trickles_until_closed(connection)


def test_a_refused_connection_that_keeps_sending_is_closed_all_the_same(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_channel, '_DRAIN_S', 0.3)
    with serve() as channel, _dial(channel.port) as connection:
        connection.sendall(_request(_NAME, method='POST'))
        response = http.client.HTTPResponse(connection, method='POST')
        response.begin()
        assert response.status == 405
        assert _trickles_until_closed(connection)


@pytest.mark.usefixtures('small_send_buffers')
def test_a_reader_that_pauses_mid_answer_for_longer_than_a_request_may_take_gets_the_whole_file(
    serve: Serve,
) -> None:
    with (
        serve(request_timeout=0.2) as channel,
        contextlib.closing(_Reader(channel.port, small_buffer=True)) as reader,
    ):
        reader.request('GET', _NAME)
        response = reader.getresponse()
        assert response.read(1000) == _DATA[:1000]
        # The file is more than the connection holds, so the channel is in the middle of a send for the whole pause.
        time.sleep(0.6)
        assert response.read() == _DATA[1000:]


def test_nothing_of_a_request_reaches_storage_but_the_pinned_object_and_the_range(
    reader: _Reader, storage: fake_storage.FakeStorage, files: Mapping[str, object_storage.PinnedObject]
) -> None:
    sent = {
        'Range': 'bytes=5-14',
        'Authorization': 'Bearer of-the-guest',
        'Cookie': 'a=b',
        'X-Forwarded-For': '10.0.0.1',
        'X-Goog-User-Project': 'another-project',
        'User-Agent': 'a-reader',
    }
    assert reader.ask(_NAME, sent)[0] == 206
    (asked,) = storage.asked
    assert asked.query == {'alt': 'media', 'generation': str(files[_NAME].generation)}
    assert asked.headers['range'] == 'bytes=5-14'
    assert not {'authorization', 'cookie', 'x-forwarded-for', 'x-goog-user-project'} & set(asked.headers)
    assert 'a-reader' not in asked.headers.values()


def test_no_field_of_storages_answer_to_a_read_reaches_the_reader(reader: _Reader) -> None:
    _, fields, _ = reader.ask(_NAME, {'Range': 'bytes=0-9'})
    assert {name.lower() for name in fields} == {
        'date',
        'accept-ranges',
        'etag',
        'cache-control',
        'content-type',
        'content-range',
        'content-length',
    }


@pytest.mark.parametrize('change', ['replaced', 'removed'])
def test_a_file_that_changed_in_storage_is_gone_and_is_never_read_as_what_replaced_it(
    reader: _Reader, storage: fake_storage.FakeStorage, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    if change == 'replaced':
        storage.put(_BUCKET, _OBJECT, b'x' * _SIZE)
    else:
        storage.remove(_BUCKET, _OBJECT)
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        for _ in range(3):
            status, fields, body = reader.ask(_NAME, {'Range': 'bytes=0-9'})
            assert (status, body) == (410, b'')
            assert 'ETag' not in fields
    # Said once, under the file's name in the guest, however often a reader tries again.
    (record,) = caplog.records
    assert _NAME in record.getMessage()
    assert _BUCKET not in record.getMessage()
    assert _OBJECT not in record.getMessage()


@pytest.mark.parametrize('failure', ['refused', 501])
def test_a_read_storage_fails_is_a_bad_gateway_without_storages_own_words(
    reader: _Reader, storage: fake_storage.FakeStorage, caplog: pytest.LogCaptureFixture, failure: str | int
) -> None:
    if failure == 'refused':
        storage.refuse(_BUCKET)
    else:
        storage.failing.append(int(failure))
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        status, _, body = reader.ask(_NAME, {'Range': 'bytes=0-9'})
    assert (status, body) == (502, b'')
    assert caplog.records
    assert all(_BUCKET not in record.getMessage() for record in caplog.records)
    # The fault was storage's for that request, and the connection carries the next.
    if failure == 501:
        assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[0] == 206


def test_a_read_the_worker_gets_no_token_for_is_a_bad_gateway_and_is_counted(
    files: Mapping[str, object_storage.PinnedObject],
    endpoint: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = fake_storage.FakeCredentials()
    pool = object_storage.connection_pool(connections=4)
    as_account = object_storage.CloudStorage(pool, endpoint=endpoint, credentials=account)
    channel = file_channel.FileChannel(files, as_account)
    with contextlib.closing(channel):
        launch = local_launch.start(channel)
        with contextlib.closing(_Reader(launch.port)) as reader:
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[0] == 206
            account.expire()
            account.issuer_said = 'the issuer answered: an-invented-secret'
            with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
                status, _, body = reader.ask(_NAME, {'Range': 'bytes=0-9'})
            assert (status, body) == (502, b'')
            assert any(_NAME in record.getMessage() for record in caplog.records)
            assert all('an-invented-secret' not in record.getMessage() for record in caplog.records)
            # The connection carries the next request, which a renewed token serves.
            account.issuer_said = None
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[0] == 206
        counts = launch.end()
        assert (counts.requests, counts.failed) == (3, 1)


def test_a_read_storage_ends_before_its_first_byte_is_a_bad_gateway(
    reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    storage.truncate_at = 0
    status, _, body = reader.ask(_NAME, {'Range': 'bytes=0-9'})
    assert (status, body) == (502, b'')


def test_a_read_that_storage_breaks_off_ends_the_answer_short_and_never_pads_it(
    channel: _Served, reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    storage.truncate_at = 100_000
    reader.request('GET', _NAME)
    response = reader.getresponse()
    with pytest.raises(http.client.IncompleteRead) as short:
        response.read()
    assert short.value.partial == _DATA[: len(short.value.partial)]
    assert len(short.value.partial) < _SIZE
    assert channel.launch.end().failed == 1


def test_a_reader_that_drops_its_connection_mid_answer_leaves_nothing_behind(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    # Storage sends the megabyte over a third of a second, so the reader is gone long before the last piece.
    storage.pace_s = 0.02
    with serve(max_connections=2) as channel:
        # More drops than the channel has places: a place that was not given back would stop the last request.
        for dropped in range(1, 6):
            connection = _Reader(channel.port)
            connection.request('GET', _NAME)
            response = connection.getresponse()
            assert response.read(1000) == _DATA[:1000]
            connection.close()
            # The read from storage ends with the reader, short of its last byte.
            assert _wait_until(lambda: storage.reading == 0)
            assert storage.broken_off == dropped
        assert _wait_until(lambda: len(_channel_threads()) == 1)
        storage.pace_s = 0
        with contextlib.closing(_Reader(channel.port)) as connection:
            assert connection.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]


def test_a_reader_that_leaves_mid_answer_is_counted_with_what_it_got_and_is_no_failure(
    channel: _Served, storage: fake_storage.FakeStorage, caplog: pytest.LogCaptureFixture
) -> None:
    storage.pace_s = 0.02
    with caplog.at_level(logging.INFO, logger=file_channel.__name__):
        connection = _Reader(channel.port)
        connection.request('GET', _NAME)
        assert connection.getresponse().read(1000) == _DATA[:1000]
        connection.close()
        assert _wait_until(lambda: len(_channel_threads()) == 1)
    counts = channel.launch.end()
    assert (counts.requests, counts.refused, counts.failed) == (1, 0, 0)
    # A reader that leaves is an ordinary ending: it is counted as one, and nothing is logged.
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    # The size is of the bytes that the reader's connection took, and the reader left before the last of them.
    assert counts.size < _SIZE
    assert caplog.records == []


@pytest.mark.usefixtures('small_send_buffers')
def test_the_end_of_a_launch_ends_a_write_that_its_reader_does_not_take(
    serve: Serve, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve() as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        contextlib.closing(_Reader(channel.port, small_buffer=True)) as reader,
    ):
        reader.request('GET', _NAME)
        assert reader.getresponse().read(1000) == _DATA[:1000]
        # The reader takes no more, and the file is more than any system holds for the connection, so the channel
        # comes to a write that waits, with no timeout, until the launch's end shuts the connection down.
        began = time.monotonic()
        counts = channel.launch.end()
        assert time.monotonic() - began < file_channel._CLOSE_GRACE_S
    assert (counts.requests, counts.failed) == (1, 0)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert counts.size < _SIZE
    assert caplog.records == []


def test_a_write_to_a_reader_that_takes_nothing_does_not_spin_while_it_waits_for_room(
    serve: Serve, counted: list[_Counted], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_channel, '_ROOM_POLL_S', 0.05)
    with serve() as channel, contextlib.closing(_Reader(channel.port, small_buffer=True)) as reader:
        reader.request('GET', _NAME)
        assert reader.getresponse().read(1000) == _DATA[:1000]
        (connection,) = counted
        # The reader takes no more, so the channel comes to a write that finds no room, and that tries again.
        assert _wait_until(lambda: connection.found_no_room >= 3)
        tried = connection.found_no_room
        time.sleep(0.5)
        # A write that waits between its tries makes 9 of them in this time on Linux 6.8 and about 70 on macOS,
        # which reports room every few milliseconds. One that tries again at once makes more than 10,000, even on
        # a tenth of a CPU.
        assert connection.found_no_room - tried < 500


@pytest.mark.skipif(
    sys.platform != 'linux',
    reason="macOS refuses to shut down a connection whose reader has half-closed it, so the launch's end ends no write",
)
def test_the_end_of_a_launch_ends_a_write_to_a_reader_that_half_closed_and_stopped_reading(
    serve: Serve, counted: list[_Counted], caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve() as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        contextlib.closing(_Reader(channel.port, small_buffer=True)) as reader,
    ):
        reader.request('GET', _NAME)
        assert reader.getresponse().read(1000) == _DATA[:1000]
        # The reader closes its side for sending and takes no more, so the channel comes to a write that waits.
        reader.sock.shutdown(socket.SHUT_WR)
        (connection,) = counted
        assert _wait_until(lambda: connection.found_no_room >= 1)
        assert _wait_until(connection.reader_sends_no_more)
        counts = channel.launch.end()
    # The write ended with the launch. One that had not would leave its request out of the counts, and the launch's
    # end would log the thread that it could not end.
    assert (counts.requests, counts.failed) == (1, 0)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert caplog.records == []
    # It was the write of the first piece, which the reader's connection had not taken whole.
    assert counts.pieces == 0


_PIECE = file_channel._CHUNK_BYTES
_STALLED_AFTER = 30.0


def _asks(connection: socket.socket, name: str = _NAME, *, pieces: int | None = None) -> None:
    """Ask for `name` on `connection`: all of it, or its first `pieces` pieces of the channel's."""
    connection.sendall(_request(name, *([] if pieces is None else [f'Range: bytes=0-{pieces * _PIECE - 1}'])))


def _bytes_stated(message: str) -> list[int]:
    """Each number of bytes that a log line states, whole."""
    return [int(stated) for stated in re.findall(r'(\d+) bytes', message)]


@pytest.mark.parametrize('ending', ['the reader leaves', 'the launch ends'])
def test_a_write_that_breaks_when_its_reader_took_nothing_for_the_bound_is_counted_as_a_stall_and_logged(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader)
        # The reader takes the first piece and 1000 bytes of the second, and then nothing for the bound. A try
        # that finds no room on the way is no byte taken.
        writes.take()
        writes.take(1000)
        writes.wait(20)
        writes.then(_no_room())
        writes.wait(_STALLED_AFTER - 20)
        if ending == 'the launch ends':
            channel.launch.finish()
            assert _wait_until(channel.launch.served._is_over)
            # ENOBUFS is no `ConnectionError`: the write counts as ended with its reader because the launch is over.
            writes.then(_no_buffer())
        else:
            writes.then(_left())
        counts = channel.launch.end()
    assert (counts.requests, counts.failed) == (1, 0)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 1, 0)
    # What the trace shows of it: the bytes that the connection took, and the write that waited.
    assert (counts.size, counts.pieces) == (_PIECE + 1000, 1)
    assert counts.send_longest == counts.send_duration == counts.duration == _STALLED_AFTER
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.getMessage().startswith(f'{_NAME}: ')
    assert f'none for {_STALLED_AFTER:.1f} s' in record.getMessage()
    assert _bytes_stated(record.getMessage()) == [_PIECE + 1000]


def test_a_reader_that_takes_bytes_slowly_and_then_leaves_is_no_stall_however_long_the_write_took(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader)
        writes.take()
        # 4 KiB every 20 s, which is never the bound without a byte, in one write that takes seven times the bound.
        for _ in range(10):
            writes.wait(20)
            writes.take(4096)
        writes.wait(10)
        writes.then(_left())
        counts = channel.launch.end()
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert counts.send_longest == 7 * _STALLED_AFTER
    assert counts.size == _PIECE + 10 * 4096
    assert caplog.records == []


def test_a_reader_that_pauses_past_the_bound_reads_on_and_then_leaves_is_no_stall(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader)
        writes.take(1000)
        writes.wait(3 * _STALLED_AFTER)
        # It reads on, to the end of the first piece and into the second, and then leaves as a seek does.
        writes.take()
        writes.take(1000)
        writes.wait(1)
        writes.then(_left())
        counts = channel.launch.end()
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert counts.send_longest == 3 * _STALLED_AFTER
    assert caplog.records == []


class _HeldAtItsSecondPiece(object_storage.ObjectRead):
    """A read that calls `held` when it is asked for its second piece, before it gives the piece."""

    def __init__(self, read: object_storage.ObjectRead, held: Callable[[], None]) -> None:
        super().__init__(read._response)
        self._held = held

    @override
    def chunks(self, size: int) -> Iterator[bytes]:
        for index, chunk in enumerate(super().chunks(size)):
            if index == 1:
                self._held()
            yield chunk


class _HoldsASecondPiece(object_storage.CloudStorage):
    """Storage whose reads call `held` while the channel waits for a read's second piece.

    `held` runs on the channel's own thread, after the channel has asked for the piece and before it gets it. So
    a clock that `held` moves is moved within that one wait for storage, and during no write.
    """

    def __init__(self, pool: urllib3.PoolManager, *, endpoint: str, held: Callable[[], None]) -> None:
        super().__init__(pool, endpoint=endpoint)
        self._held = held

    @override
    def open(self, pinned: object_storage.PinnedObject, *, first: int, last: int) -> object_storage.ObjectRead:
        return _HeldAtItsSecondPiece(super().open(pinned, first=first, last=last), self._held)


def test_a_wait_for_storage_before_a_write_is_no_part_of_the_time_that_its_reader_took_nothing(
    files: Mapping[str, object_storage.PinnedObject],
    endpoint: str,
    writes: _Writes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def forty_seconds_pass() -> None:
        writes.clock.now += 40

    pool = object_storage.connection_pool(connections=4)
    slow = _HoldsASecondPiece(pool, endpoint=endpoint, held=forty_seconds_pass)
    channel = file_channel.FileChannel(files, slow, stalled_after=_STALLED_AFTER, clock=writes.clock)
    with (
        contextlib.closing(channel),
        local_launch.launched(channel) as launch,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(launch.port) as reader,
    ):
        _asks(reader)
        # The reader takes the first piece, storage holds the second for 40 s, and the reader leaves when the
        # write of the second has waited 25 s. Its connection took no byte for 65 s, of which 25 s were of a write.
        writes.take()
        writes.wait(25)
        writes.then(_left())
        counts = launch.end()
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert caplog.records == []
    # The 40 s passed in the wait for storage, and in no write.
    assert (counts.storage_longest, counts.send_longest) == (40, 25)


def test_a_reader_that_pauses_past_the_bound_and_then_reads_to_the_end_is_counted_as_one_long_write(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    paused = 3 * _STALLED_AFTER
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader, pieces=2)
        writes.take(1000)
        writes.wait(paused)
        writes.take()
        writes.take()
        counts = channel.launch.end()
    # The answer reached its end, so it is in none of the counts of answers that ended short, and nothing is logged.
    assert (counts.requests, counts.size, counts.pieces) == (1, 2 * _PIECE, 2)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 0)
    assert caplog.records == []
    # The pause is a write and no wait for storage.
    assert counts.send_longest == counts.send_duration == paused
    assert counts.storage_duration == 0
    assert _divides_the_requests_time(counts)


def test_a_write_whose_connection_never_reports_room_tries_again_at_each_bound_and_goes_on_when_bytes_are_taken(
    serve: Serve, writes: _Writes
) -> None:
    tries_without_room = 3
    with (
        serve(clock=writes.clock, poller=lambda: _NoRoomReported(writes)) as channel,
        _dial(channel.port) as reader,
    ):
        _asks(reader, pieces=2)
        # The write of the first piece finds no room, and no wait of it has room reported. It tries again after
        # each wait all the same, and the connection takes the piece at the fourth try.
        for _ in range(tries_without_room):
            writes.then(_no_room())
        writes.take()
        writes.take()
        counts = channel.launch.end()
    assert (counts.requests, counts.size, counts.pieces) == (1, 2 * _PIECE, 2)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 0)
    # Each wait ended at the bound, and no other time passed.
    assert counts.send_duration == pytest.approx(tries_without_room * file_channel._ROOM_POLL_S)


def test_an_answer_of_one_piece_that_stalls_is_counted_with_what_its_reader_took_and_the_write_that_waited(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader, pieces=1)
        # The one write has the answer's head before the piece.
        head = writes.asked() - _PIECE
        writes.take(head + 1000)
        writes.wait(_STALLED_AFTER + 1)
        writes.then(_left())
        counts = channel.launch.end()
    assert (counts.requests, counts.stalled) == (1, 1)
    # The request was counted with the whole piece before the write, and is counted here as the write left it.
    assert (counts.size, counts.pieces) == (1000, 0)
    assert counts.send_longest == counts.send_duration == counts.duration == _STALLED_AFTER + 1
    (record,) = caplog.records
    assert _bytes_stated(record.getMessage()) == [1000]


def test_an_answer_that_ends_with_its_launch_while_it_waits_for_storage_is_no_stall_whatever_its_writes_waited(
    serve: Serve, writes: _Writes, storage: fake_storage.FakeStorage, caplog: pytest.LogCaptureFixture
) -> None:
    # Storage sends two pieces of the channel's and holds the third.
    storage.hold_after = 2 * _PIECE
    storage.hold.set()
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader)
        writes.take(1000)
        writes.wait(3 * _STALLED_AFTER)
        writes.take()
        writes.take()
        counts = channel.launch.end()
        storage.release.set()
    # No write broke: the reader had read on, and the launch ended in a wait for storage.
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert caplog.records == []


def test_a_write_that_fails_otherwise_than_by_its_readers_leaving_is_counted_and_logged_with_its_type(
    channel: _Served, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=file_channel.__name__):
        with _dial(channel.port) as connection:
            _asks(connection)
            writes.then(_no_buffer())
            assert _has_ended(connection)
        counts = channel.launch.end()
    assert (counts.requests, counts.failed) == (1, 0)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 1)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert record.getMessage().startswith(f'{_NAME}: ')
    assert 'OSError' in record.getMessage()
    assert _bytes_stated(record.getMessage()) == [0]


def test_a_write_that_fails_otherwise_when_its_reader_took_nothing_for_the_bound_is_a_failed_write_and_no_stall(
    serve: Serve, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        serve(stalled_after=_STALLED_AFTER, clock=writes.clock) as channel,
        caplog.at_level(logging.INFO, logger=file_channel.__name__),
        _dial(channel.port) as reader,
    ):
        _asks(reader)
        writes.take()
        writes.wait(_STALLED_AFTER + 1)
        # No reader's close and no launch's end: the launch ends once the channel has ended the connection.
        writes.then(_no_buffer())
        assert _has_ended(reader)
        counts = channel.launch.end()
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 1)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert 'OSError' in record.getMessage()
    # The line also says for how long the connection had taken nothing, and what it had taken before.
    assert f'no byte for {_STALLED_AFTER + 1:.1f} s' in record.getMessage()
    assert _bytes_stated(record.getMessage()) == [_PIECE]


def test_a_write_that_fails_once_its_launch_has_ended_is_the_launchs_end_and_no_failed_write(
    channel: _Served, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=file_channel.__name__), _dial(channel.port) as connection:
        _asks(connection)
        writes.asked()
        channel.launch.finish()
        assert _wait_until(channel.launch.served._is_over)
        writes.then(_no_buffer())
        counts = channel.launch.end()
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert caplog.records == []


def test_a_log_line_for_an_answer_that_ended_short_never_holds_a_name_that_the_guest_wrote(
    channel: _Served, writes: _Writes, caplog: pytest.LogCaptureFixture
) -> None:
    # No file of the session: the target is bytes that a process in the guest chose.
    written = '/a-name/that-the-guest/wrote'
    with caplog.at_level(logging.INFO, logger=file_channel.__name__):
        with _dial(channel.port) as connection:
            _asks(connection, written)
            writes.then(_no_buffer())
            assert _has_ended(connection)
        counts = channel.launch.end()
    assert (counts.requests, counts.not_found, counts.send_failed) == (1, 1, 1)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert not any(segment in record.getMessage() for segment in written.strip('/').split('/'))


class _EndsShort(object_storage.CloudStorage):
    """Storage whose reads end a byte short and report no fault, which the worker's own client never lets pass."""

    @override
    def open(self, pinned: object_storage.PinnedObject, *, first: int, last: int) -> object_storage.ObjectRead:
        return super().open(pinned, first=first, last=last - 1)


def test_an_answer_the_server_frames_wrongly_is_logged_and_counted_as_its_own_failure(
    files: Mapping[str, object_storage.PinnedObject],
    endpoint: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    short = _EndsShort(object_storage.connection_pool(connections=4), endpoint=endpoint)
    channel = file_channel.FileChannel(files, short)
    with contextlib.closing(channel), caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch = local_launch.start(channel)
        with contextlib.closing(_Reader(launch.port)) as reader, pytest.raises(http.client.IncompleteRead):
            reader.ask(_NAME, {'Range': 'bytes=0-9'})
        assert _wait_until(lambda: len(_channel_threads()) == 1)
        counts = launch.end()
    assert (counts.requests, counts.failed) == (1, 1)
    (record,) = caplog.records
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], h11.LocalProtocolError)


def test_connections_past_the_bound_wait_and_are_served_when_one_ends(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    storage.hold.set()
    bodies: list[bytes] = []
    with serve(max_connections=2) as channel:

        def read_whole() -> None:
            with contextlib.closing(_Reader(channel.port)) as connection:
                bodies.append(connection.ask(_NAME)[2])

        readers = [threading.Thread(target=read_whole) for _ in range(5)]
        for thread in readers:
            thread.start()
        assert _wait_until(lambda: storage.reading == 2)
        # The other three are connected, wait in the listener's backlog, and have no read from storage.
        time.sleep(0.3)
        assert storage.reading == 2
        assert len(storage.media_requests()) == 2
        storage.release.set()
        for thread in readers:
            thread.join(_WAIT_S)
    assert bodies == [_DATA] * 5


def test_twenty_readers_at_once_each_get_their_own_bytes(channel: _Served) -> None:
    failures: list[str] = []

    def read_ranges(index: int) -> None:
        with contextlib.closing(_Reader(channel.port)) as connection:
            for step in range(20):
                first = (index * 50_021 + step * 7919) % (_SIZE - 5000)
                status, _, body = connection.ask(_NAME, {'Range': f'bytes={first}-{first + 4999}'})
                if status != 206 or body != _DATA[first : first + 5000]:
                    failures.append(f'reader {index}, read {step}: {status}')

    readers = [threading.Thread(target=read_ranges, args=(index,)) for index in range(20)]
    for thread in readers:
        thread.start()
    for thread in readers:
        thread.join(_WAIT_S)
    assert failures == []
    assert channel.launch.end().requests == 400


def test_an_idle_connection_gives_up_its_place_at_the_timeout(serve: Serve) -> None:
    with serve(max_connections=1, request_timeout=0.2) as channel:
        idle = _Reader(channel.port)
        assert idle.ask(_NAME, {'Range': 'bytes=0-0'})[0] == 206
        # The one place is the idle connection's until the channel closes it.
        with contextlib.closing(_Reader(channel.port)) as next_reader:
            assert next_reader.ask(_NAME, {'Range': 'bytes=0-0'})[0] == 206
        assert idle.sock.recv(1) == b''
        idle.close()


def test_a_connection_carries_request_after_request_until_one_asks_for_its_close(channel: _Served) -> None:
    with _dial(channel.port) as connection:
        # Two requests in one write, and a third that ends the connection.
        connection.sendall(_request(_NAME, 'Range: bytes=0-4') + _request(_NAME, 'Range: bytes=5-9'))
        connection.sendall(_request(_NAME, 'Range: bytes=10-14', 'Connection: close'))
        bodies = []
        for _ in range(3):
            response = http.client.HTTPResponse(connection, method='GET')
            response.begin()
            bodies.append(response.read())
        assert bodies == [_DATA[0:5], _DATA[5:10], _DATA[10:15]]
        assert connection.recv(1) == b''


def test_the_counts_of_a_launch_are_of_what_it_was_served(channel: _Served, reader: _Reader) -> None:
    reader.ask(_NAME, {'Range': 'bytes=0-99'})
    reader.ask(_NAME, method='HEAD')
    reader.ask('/data/f-7/not-there.cram')
    counts = channel.launch.end()
    assert (counts.requests, counts.not_found, counts.size, counts.pieces) == (3, 1, 100, 1)
    assert (counts.refused, counts.failed) == (0, 0)
    # Every answer reached its last byte.
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 0)
    assert counts.duration > 0
    assert _divides_the_requests_time(counts)
    # The launch has ended, so a second reading is the same.
    assert channel.launch.served.end() == counts


def test_a_name_that_is_no_file_of_the_session_is_counted_as_not_found_and_not_as_refused(
    channel: _Served, reader: _Reader
) -> None:
    # An index under a suffix that the file map does not hold, as htslib asks for one before the suffix it does hold.
    assert reader.ask(f'{_NAME}.csi')[0] == 404
    counts = channel.launch.end()
    assert (counts.requests, counts.not_found) == (1, 1)
    assert (counts.refused, counts.failed) == (0, 0)


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
def test_a_read_of_the_list_of_names_is_counted_in_none_of_the_three(
    channel: _Served, reader: _Reader, method: str
) -> None:
    assert reader.ask(file_channel.NAMES, method=method)[0] == 200
    counts = channel.launch.end()
    assert (counts.requests, counts.not_found, counts.refused, counts.failed) == (1, 0, 0, 0)


@pytest.mark.parametrize(
    ('refused', 'status'),
    [
        ('a query', 400),
        ('POST', 405),
        ('a request line past the bound', 431),
        ('a transfer coding other than chunked', 501),
        ('HTTP/1.0', 505),
    ],
)
def test_a_request_refused_for_its_form_is_counted_as_refused_whatever_class_its_status_is_of(
    channel: _Served, refused: str, status: int
) -> None:
    assert _raw(channel.port, _REFUSED[refused][0])[0] == status
    counts = channel.launch.end()
    assert (counts.requests, counts.refused) == (1, 1)
    # Neither storage nor the worker failed a request that was refused with a 501 or a 505.
    assert (counts.not_found, counts.failed) == (0, 0)


@pytest.mark.parametrize(
    ('fields', 'status'),
    [({'If-Match': '"0"'}, 412), ({'Range': f'bytes={_SIZE}-'}, 416)],
    ids=['a condition', 'a range'],
)
def test_a_condition_or_a_range_that_the_file_does_not_meet_is_counted_as_refused(
    channel: _Served, reader: _Reader, fields: Mapping[str, str], status: int
) -> None:
    assert reader.ask(_NAME, fields)[0] == status
    counts = channel.launch.end()
    assert (counts.requests, counts.refused) == (1, 1)
    assert (counts.not_found, counts.failed) == (0, 0)


def test_a_file_whose_pinned_generation_storage_no_longer_holds_is_counted_as_failed(
    channel: _Served, reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    storage.remove(_BUCKET, _OBJECT)
    assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[0] == 410
    counts = channel.launch.end()
    # The request named a file of the session in a form that the channel serves, and storage did not have it.
    assert (counts.requests, counts.failed) == (1, 1)
    assert (counts.not_found, counts.refused) == (0, 0)


def test_a_read_that_storage_ends_before_its_first_byte_is_counted_as_failed(
    channel: _Served, reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    storage.truncate_at = 0
    assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[0] == 502
    counts = channel.launch.end()
    assert (counts.requests, counts.failed) == (1, 1)
    assert (counts.not_found, counts.refused) == (0, 0)


@pytest.mark.parametrize(
    ('target', 'fields', 'counted'),
    [
        ('/data/f-7/not-there.cram', [], (1, 0, 0)),
        (_NAME, [f'Range: bytes={_SIZE}-'], (0, 1, 0)),
        (_NAME, ['Range: bytes=0-9'], (0, 0, 1)),
    ],
    ids=['a 404', 'a 416', 'a 502'],
)
def test_an_answer_without_a_body_whose_write_fails_is_in_the_one_count_of_its_status_once(
    channel: _Served,
    writes: _Writes,
    storage: fake_storage.FakeStorage,
    target: str,
    fields: list[str],
    counted: tuple[int, int, int],
) -> None:
    # Storage refuses every read, which the 502 is the answer to. The 404 and the 416 are answered without a read.
    storage.refuse(_BUCKET)
    with _dial(channel.port) as connection:
        connection.sendall(_request(target, *fields))
        # The request is counted before the write of its answer, and counted again when that write has failed.
        writes.then(_no_buffer())
        assert _has_ended(connection)
    counts = channel.launch.end()
    assert (counts.not_found, counts.refused, counts.failed) == counted
    assert (counts.requests, counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0, 1)


class _FaultsWhenAsked(object_storage.CloudStorage):
    """Storage whose client has a fault of its own: asked for a read, it raises an error that its port does not state.

    It calls `asked` first, on the channel's thread, so a test can hold the fault back for as long as it likes.
    """

    def __init__(self, pool: urllib3.PoolManager, *, endpoint: str, asked: Callable[[], None] = lambda: None) -> None:
        super().__init__(pool, endpoint=endpoint)
        self._asked = asked

    @override
    def open(self, pinned: object_storage.PinnedObject, *, first: int, last: int) -> object_storage.ObjectRead:
        self._asked()
        raise RuntimeError('a fault before the first byte')


class _FaultAfterAPiece(object_storage.ObjectRead):
    """A read that gives its first piece and then raises an error that the storage port does not state."""

    def __init__(self, read: object_storage.ObjectRead) -> None:
        super().__init__(read._response)

    @override
    def chunks(self, size: int) -> Iterator[bytes]:
        yield next(super().chunks(size))
        raise RuntimeError('a fault after a piece')


class _FaultsAfterAPiece(object_storage.CloudStorage):
    """Storage whose client has a fault of its own: each of its reads raises after its first piece."""

    @override
    def open(self, pinned: object_storage.PinnedObject, *, first: int, last: int) -> object_storage.ObjectRead:
        return _FaultAfterAPiece(super().open(pinned, first=first, last=last))


def _all_that_is_sent(connection: socket.socket) -> bytes:
    """What the channel sends on `connection` up to its close of it."""
    return b''.join(iter(lambda: connection.recv(1 << 16), b''))


def test_a_fault_of_the_workers_own_code_before_the_first_byte_is_counted_as_failed_and_logged(
    files: Mapping[str, object_storage.PinnedObject], endpoint: str, caplog: pytest.LogCaptureFixture
) -> None:
    faulty = _FaultsWhenAsked(object_storage.connection_pool(connections=4), endpoint=endpoint)
    channel = file_channel.FileChannel(files, faulty)
    with contextlib.closing(channel), caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch = local_launch.start(channel)
        with _dial(launch.port) as connection:
            connection.sendall(_request(_NAME, 'Range: bytes=0-9'))
            # The reader gets no answer: the channel closes the connection and sends nothing on it.
            assert _all_that_is_sent(connection) == b''
        assert _wait_until(lambda: len(_channel_threads()) == 1)
        counts = launch.end()
    assert (counts.requests, counts.failed, counts.size) == (1, 1, 0)
    assert (counts.not_found, counts.refused) == (0, 0)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)


@pytest.mark.parametrize(
    ('asked_for', 'taken'),
    [(2 * _PIECE, _PIECE), (10, 10)],
    ids=['a piece before the last', 'the last piece, with which the request was counted'],
)
def test_a_fault_of_the_workers_own_code_after_a_piece_is_counted_as_failed_with_the_bytes_taken_and_logged(
    files: Mapping[str, object_storage.PinnedObject],
    endpoint: str,
    caplog: pytest.LogCaptureFixture,
    asked_for: int,
    taken: int,
) -> None:
    faulty = _FaultsAfterAPiece(object_storage.connection_pool(connections=4), endpoint=endpoint)
    channel = file_channel.FileChannel(files, faulty)
    with contextlib.closing(channel), caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch = local_launch.start(channel)
        with _dial(launch.port) as connection:
            connection.sendall(_request(_NAME, f'Range: bytes=0-{asked_for - 1}'))
            head, _, body = _all_that_is_sent(connection).partition(b'\r\n\r\n')
        assert _wait_until(lambda: len(_channel_threads()) == 1)
        counts = launch.end()
    # The reader gets the status and the piece, and then the close of its connection where the next piece was due.
    assert head.startswith(b'HTTP/1.1 206 ')
    assert body == _DATA[:taken]
    assert (counts.requests, counts.failed, counts.size, counts.pieces) == (1, 1, taken, 1)
    assert (counts.not_found, counts.refused) == (0, 0)
    # A fault is none of the ways in which a write to a reader ends an answer short.
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 0)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)


def test_a_fault_of_the_workers_own_code_after_its_launchs_end_leaves_the_launchs_counts_as_they_were_read(
    files: Mapping[str, object_storage.PinnedObject], endpoint: str, caplog: pytest.LogCaptureFixture
) -> None:
    asked, released = threading.Event(), threading.Event()

    def hold_the_fault() -> None:
        asked.set()
        released.wait(_WAIT_S)

    pool = object_storage.connection_pool(connections=4)
    faulty = _FaultsWhenAsked(pool, endpoint=endpoint, asked=hold_the_fault)
    channel = file_channel.FileChannel(files, faulty)
    with contextlib.closing(channel), caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch = local_launch.start(channel)
        with _dial(launch.port) as connection:
            connection.sendall(_request(_NAME, 'Range: bytes=0-9'))
            assert asked.wait(_WAIT_S)
            # The launch's end counts the request, which waits for storage, as one whose reader left.
            counts = launch.end()
            released.set()
            assert _wait_until(lambda: _channel_threads() == [])
        assert launch.served.end() == counts
    assert (counts.requests, counts.failed, counts.reader_left) == (1, 0, 1)
    # The fault is logged all the same.
    (record,) = caplog.records
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)


def _divides_the_requests_time(counts: file_channel.Counts) -> bool:
    """Whether the waits for storage and the writes fit into the requests' time, and each longest one into its sum."""
    rounding = 1e-6
    return (
        counts.storage_duration + counts.send_duration <= counts.duration + rounding
        and 0 <= counts.storage_longest <= counts.storage_duration
        and 0 <= counts.send_longest <= counts.send_duration
    )


def test_a_slow_storage_is_counted_as_waits_for_storage_and_not_as_writes(
    channel: _Served, reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    # Storage waits after each of its own pieces, of which a piece of the channel's takes four. The first of the
    # file comes with the answer's head, so the four pieces of the channel's wait for fifteen of storage's.
    storage.pace_s = 0.03
    assert reader.ask(_NAME)[2] == _DATA
    counts = channel.launch.end()
    assert counts.pieces == _SIZE // file_channel._CHUNK_BYTES
    assert counts.storage_duration >= 12 * storage.pace_s
    assert counts.storage_longest >= 2 * storage.pace_s
    # The reader takes each piece at once, so the writes are a small part of the time.
    assert counts.send_duration < counts.storage_duration / 4
    assert _divides_the_requests_time(counts)


def test_the_wait_for_storage_to_begin_its_answer_is_counted_as_a_wait_for_storage_and_not_as_a_write(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    clock = _Clock()
    waited = 7.0

    def take_its_time() -> None:
        clock.now += waited

    with serve(clock=clock) as channel, contextlib.closing(_Reader(channel.port)) as reader:
        # From here on storage is asked for the one read alone, and time passes only before it begins its answer.
        storage.on_request = take_its_time
        assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
        counts = channel.launch.end()
    assert counts.storage_longest == counts.storage_duration == counts.duration == waited
    assert counts.send_duration == 0


def test_a_wait_for_storage_that_the_launchs_end_cut_off_is_counted_as_far_as_it_got(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    asked, answered = threading.Event(), threading.Event()

    def hold_the_answer() -> None:
        asked.set()
        answered.wait(_WAIT_S)

    waited = 0.2
    with serve() as channel:
        storage.on_request = hold_the_answer
        reading = _Reader(channel.port)
        reading.request('GET', _NAME, headers={'Range': 'bytes=0-9'})
        assert asked.wait(_WAIT_S)
        time.sleep(waited)
        counts = channel.launch.end()
        reading.close()
        storage.on_request = None
        answered.set()
        assert _wait_until(lambda: _channel_threads() == [])
        # The thread found its request counted when storage answered, and added nothing to the counts.
        assert channel.launch.served.end() == counts
    assert (counts.requests, counts.pieces, counts.send_duration) == (1, 0, 0)
    # The request is one whose launch ended during its answer, counted as that once, by the launch's end.
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (1, 0, 0)
    assert waited <= counts.storage_longest == counts.storage_duration
    assert _divides_the_requests_time(counts)


@pytest.mark.parametrize('pieces', [1, 2])
def test_a_request_is_counted_before_the_last_bytes_of_its_answer_are_sent(
    channel: _Served, writes: _Writes, pieces: int
) -> None:
    with _dial(channel.port) as reader:
        _asks(reader, pieces=pieces)
        for _ in range(pieces - 1):
            writes.take()
        # The channel is at the send of the answer's last piece, of which the reader's connection has taken no
        # byte. The launch has not ended, and its counts as they stand are read from the serving itself.
        writes.asked()
        counts = channel.launch.served._counts
        assert (counts.requests, counts.size, counts.pieces) == (1, pieces * _PIECE, pieces)
        writes.take()
    # The answer reached its end, and its count is what it was.
    counts = channel.launch.end()
    assert (counts.requests, counts.size, counts.pieces) == (1, pieces * _PIECE, pieces)
    assert (counts.reader_left, counts.stalled, counts.send_failed) == (0, 0, 0)


@pytest.mark.parametrize(
    'storage_sends',
    [600_000, 2 * file_channel._CHUNK_BYTES],
    ids=['storage stops within a piece of the channel', 'storage stops where a piece of the channel ends'],
)
def test_the_counts_at_a_launchs_end_hold_a_request_that_the_end_cut_off_and_it_is_no_failure(
    serve: Serve,
    storage: fake_storage.FakeStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    storage_sends: int,
) -> None:
    # A connection's thread counts its request once it finds its connection ended. Here it is slow to get there, so
    # counts that were read before the thread had ended would be without the request.
    count = file_channel.ServedLaunch._count

    def slow_to_count(
        launch: file_channel.ServedLaunch,
        answer: file_channel._Answer,
        *,
        due_size: int = 0,
        due_pieces: int = 0,
        anew: bool = False,
    ) -> None:
        time.sleep(0.3)
        count(launch, answer, due_size=due_size, due_pieces=due_pieces, anew=anew)

    # Storage sends two pieces of the channel's and then nothing more of the next, or a part of it. Once the reader
    # has the two pieces, the channel waits for the third, and a read that is stopped there ends in a different
    # way with a part of the piece than with none of it.
    passed_on = 2 * file_channel._CHUNK_BYTES
    storage.hold_after = storage_sends
    storage.hold.set()
    with serve() as channel, caplog.at_level(logging.INFO, logger=file_channel.__name__):
        reading = _Reader(channel.port)
        reading.request('GET', _NAME)
        assert reading.getresponse().read(passed_on) == _DATA[:passed_on]
        monkeypatch.setattr(file_channel.ServedLaunch, '_count', slow_to_count)
        counts = channel.launch.end()
        reading.close()
        storage.release.set()
    # The launch's end stopped the read, and storage failed nothing: no failure is counted and none is logged.
    assert (counts.requests, counts.failed, counts.size) == (1, 0, passed_on)
    assert caplog.records == []


def test_a_launch_that_ends_while_a_read_waits_for_storage_is_not_held_up_and_its_request_is_counted(
    serve: Serve, storage: fake_storage.FakeStorage, caplog: pytest.LogCaptureFixture
) -> None:
    asked, answered = threading.Event(), threading.Event()

    def hold_the_answer() -> None:
        asked.set()
        answered.wait(_WAIT_S)

    with serve(max_connections=1) as channel:
        storage.on_request = hold_the_answer
        reading = _Reader(channel.port)
        reading.request('GET', _NAME, headers={'Range': 'bytes=0-9'})
        assert asked.wait(_WAIT_S)
        with caplog.at_level(logging.INFO, logger=file_channel.__name__):
            began = time.monotonic()
            counts = channel.launch.end()
            took = time.monotonic() - began
        # Nothing can end the wait for storage's answer, so the end does not wait for the thread and counts its
        # request itself. It is a launch that ended and no fault, so the log says it and reports no error.
        assert took < file_channel._CLOSE_GRACE_S
        assert (counts.requests, counts.refused, counts.failed, counts.size) == (1, 0, 0, 0)
        assert [record.levelno for record in caplog.records] == [logging.INFO]
        assert _has_ended(reading.sock)
        reading.close()
        # The thread ends once storage answers, and gives the channel's one place back to the next launch.
        storage.on_request = None
        answered.set()
        assert _wait_until(lambda: _channel_threads() == [])
        assert channel.launch.served.end() == counts
        with (
            local_launch.launched(channel.channel) as later,
            contextlib.closing(_Reader(later.port)) as reader,
        ):
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]


def _has_ended(connection: socket.socket) -> bool:
    """Whether the channel has ended `connection`, by closing it or by resetting it."""
    try:
        return connection.recv(1) == b''
    except ConnectionError:
        return True


def test_a_launch_that_ends_with_connections_open_leaves_nothing_of_itself_behind(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    # Storage sends enough for the channel to pass a first piece on, and then nothing.
    storage.hold_after = 600_000
    storage.hold.set()
    with serve(max_connections=2) as channel:
        reading = _Reader(channel.port)
        reading.request('GET', _NAME)
        answer = reading.getresponse()
        assert answer.read(1000) == _DATA[:1000]
        idle = _Reader(channel.port)
        idle.connect()
        assert _wait_until(lambda: storage.reading == 1)
        # postern closes the launch's control connection at the launch's end, and tells the channel nothing else.
        channel.launch.finish()
        assert _wait_until(lambda: _channel_threads() == [])
        # The read from storage ended with its connection, and both readers find their connections ended.
        assert _wait_until(lambda: storage.reading == 0)
        assert _has_ended(idle.sock)
        with pytest.raises((http.client.IncompleteRead, ConnectionError)):
            answer.read()
        # The launch's listener is closed, so nothing connects to its port.
        with pytest.raises(ConnectionRefusedError):
            _dial(channel.port)
        counts = channel.launch.served.end()
        assert (counts.requests, counts.failed) == (1, 0)
        assert 0 < counts.size < _SIZE
        reading.close()
        idle.close()
        # Both places were given back: the next launch has two connections served at once.
        storage.release.set()
        with (
            local_launch.launched(channel.channel) as later,
            contextlib.closing(_Reader(later.port)) as one,
            contextlib.closing(_Reader(later.port)) as other,
        ):
            assert one.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
            assert other.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]


def test_a_launch_whose_listener_fails_gives_its_place_back_and_is_served_no_further(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with serve(max_connections=1) as channel:
        with (
            caplog.at_level(logging.ERROR, logger=file_channel.__name__),
            local_launch.dialled_before_the_taking_fails(
                monkeypatch, channel.port, _no_buffer(), timeout=_WAIT_S
            ) as connection,
        ):
            assert _wait_until(lambda: _channel_threads() == [])
            assert _has_ended(connection)
        (record,) = caplog.records
        assert record.exc_info is not None
        assert isinstance(record.exc_info[1], OSError)
        # The one place was given back: the next launch is served.
        with (
            local_launch.launched(channel.channel) as later,
            contextlib.closing(_Reader(later.port)) as reader,
        ):
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]


def test_a_launch_that_ends_while_a_connection_waits_for_a_place_stops_waiting(serve: Serve) -> None:
    with serve(max_connections=1) as channel, contextlib.closing(_Reader(channel.port)) as holder:
        # The one place is this connection's for as long as it is open.
        assert holder.ask(_NAME, {'Range': 'bytes=0-0'})[0] == 206
        # A second connection waits on the launch's listener, so the launch waits for a place to serve it in.
        with _dial(channel.port) as unserved:
            time.sleep(2 * file_channel._PLACE_POLL_S)
            channel.launch.finish()
            assert _wait_until(lambda: _channel_threads() == [])
            assert _has_ended(unserved)
            assert _has_ended(holder.sock)
        with pytest.raises(ConnectionRefusedError):
            _dial(channel.port)
        assert channel.launch.served.end().requests == 1


def _open_descriptors() -> int:
    return len(os.listdir('/dev/fd'))


def test_many_launches_one_after_the_other_leave_no_thread_and_no_descriptor(
    files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage
) -> None:
    channel = file_channel.FileChannel(files, reads)

    def launch_and_read() -> None:
        with (
            local_launch.launched(channel) as launch,
            _dial(launch.port) as idle,
            contextlib.closing(_Reader(launch.port)) as reader,
        ):
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
            # Both connections are open when the launch ends: one that made a read, and one that sent nothing.
            assert launch.end().requests == 1
            assert _has_ended(idle)

    with contextlib.closing(channel):
        # The first read opens the connection to storage, which the later ones use again.
        launch_and_read()
        before = _open_descriptors()
        for _ in range(200):
            launch_and_read()
        assert _channel_threads() == []
        # No more than before: what an earlier test left open may have been closed meanwhile.
        assert _wait_until(lambda: _open_descriptors() <= before)


def test_a_closed_channel_ends_the_launches_it_serves_and_serves_no_further_one(
    serve: Serve, storage: fake_storage.FakeStorage
) -> None:
    # Storage sends enough for the channel to pass a first piece on, and then nothing.
    storage.hold_after = 600_000
    storage.hold.set()
    with serve() as channel:
        connection = _Reader(channel.port)
        connection.request('GET', _NAME)
        assert connection.getresponse().read(1000) == _DATA[:1000]
        idle = _Reader(channel.port)
        idle.connect()
        assert _wait_until(lambda: storage.reading == 1)
        channel.channel.close()
        assert _channel_threads() == []
        assert _wait_until(lambda: storage.reading == 0)
        with pytest.raises(ConnectionRefusedError):
            _dial(channel.port)
        with pytest.raises(RuntimeError, match='closed'):
            local_launch.start(channel.channel)
        connection.close()
        idle.close()


@pytest.fixture
def unstartable(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The names of the threads that cannot be started, as when the process has no thread left to give."""
    names: set[str] = set()

    class Thread(threading.Thread):
        @override
        def start(self) -> None:
            if self.name in names:
                raise RuntimeError("can't start new thread")
            super().start()

    monkeypatch.setattr(threading, 'Thread', Thread)
    return names


def test_a_connection_that_gets_no_thread_is_closed_and_the_next_is_served(
    serve: Serve, unstartable: set[str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=file_channel.__name__), serve(max_connections=1) as channel:
        unstartable.add('file-channel')
        for _ in range(3):
            with _dial(channel.port) as connection:
                assert connection.recv(1) == b''
        unstartable.clear()
        # The one place was given back each time, and the channel still takes connections.
        with contextlib.closing(_Reader(channel.port)) as reader:
            assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
    # Said once for the run of failures and once when it is over, and the close after it joined no such thread.
    assert [record.levelno for record in caplog.records] == [logging.ERROR, logging.WARNING]
    assert _channel_threads() == []


def test_a_launch_whose_accepting_thread_cannot_start_is_not_served_and_its_listener_is_closed(
    files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage, unstartable: set[str]
) -> None:
    channel = file_channel.FileChannel(files, reads)
    unstartable.add('file-channel-accept')
    handoff, control = local_launch.handed_over()
    with control, pytest.raises(RuntimeError, match='start new thread'):
        channel.serve(handoff)
    assert handoff.listener.fileno() == -1
    channel.close()


@pytest.fixture
def unlaunched(
    files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage
) -> Iterator[file_channel.FileChannel]:
    """A channel that serves no launch until a test starts one, and that is closed after the test."""
    with contextlib.closing(file_channel.FileChannel(files, reads)) as channel:
        yield channel


@dataclasses.dataclass(frozen=True)
class _End:
    """One call of what a channel was given to call at the end of a launch's serving.

    Attributes:
        counts: What the launch was served, as the call was told.
        fault: What the taking of the launch's connections failed with, as the call was told.
        thread: The thread the call was made on.
    """

    counts: file_channel.Counts
    fault: BaseException | None
    thread: threading.Thread


class _Ends:
    """What a channel is given to call at the end of a launch's serving, which keeps every call.

    Attributes:
        calls: The calls made, in order.
    """

    def __init__(self) -> None:
        self.calls: list[_End] = []

    def __call__(self, counts: file_channel.Counts, fault: BaseException | None) -> None:
        self.calls.append(_End(counts, fault, threading.current_thread()))


def _its_control_connection_ends(launch: local_launch.Launch, channel: file_channel.FileChannel) -> None:
    del channel
    launch.finish()


def _its_serving_is_ended(launch: local_launch.Launch, channel: file_channel.FileChannel) -> None:
    del channel
    launch.served.end()


def _the_channel_is_closed(launch: local_launch.Launch, channel: file_channel.FileChannel) -> None:
    del launch
    channel.close()


@pytest.mark.parametrize(
    'end_the_launch',
    [_its_control_connection_ends, _its_serving_is_ended, _the_channel_is_closed],
    ids=['its control connection ends', 'its serving is ended', 'the channel is closed'],
)
def test_the_end_of_a_launchs_serving_is_told_once_with_what_the_launch_was_served(
    unlaunched: file_channel.FileChannel,
    end_the_launch: Callable[[local_launch.Launch, file_channel.FileChannel], None],
) -> None:
    ends = _Ends()
    launch = local_launch.start(unlaunched, ended=ends)
    with contextlib.closing(_Reader(launch.port)) as reader:
        assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
        end_the_launch(launch, unlaunched)
        counts = launch.served.end()
    launch.finish()
    assert (counts.requests, counts.size) == (1, 10)
    (end,) = ends.calls
    assert (end.counts, end.fault) == (counts, None)
    # On the launch's own thread, whoever ended the launch.
    assert end.thread is not threading.current_thread()
    # The serving has ended, so ending it again reads the same counts and tells nothing.
    assert launch.served.end() == counts
    assert len(ends.calls) == 1


def test_the_end_of_a_launchs_serving_is_told_once_its_connections_are_closed_and_its_counts_are_settled(
    unlaunched: file_channel.FileChannel, storage: fake_storage.FakeStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A connection's thread counts its request once it finds its connection ended. Here it is slow to get there, so
    # counts that were read before the thread had ended would be without the request.
    count = file_channel.ServedLaunch._count

    def slow_to_count(
        launch: file_channel.ServedLaunch,
        answer: file_channel._Answer,
        *,
        due_size: int = 0,
        due_pieces: int = 0,
        anew: bool = False,
    ) -> None:
        time.sleep(0.3)
        count(launch, answer, due_size=due_size, due_pieces=due_pieces, anew=anew)

    # Storage sends two pieces of the channel's and then nothing, so the answer is in progress when the launch ends.
    passed_on = 2 * file_channel._CHUNK_BYTES
    storage.hold_after = 600_000
    storage.hold.set()
    ends = _Ends()
    listener_closed: list[bool] = []
    handoff, control = local_launch.handed_over()
    port = handoff.listener.getsockname()[1]

    def ended(counts: file_channel.Counts, fault: BaseException | None) -> None:
        listener_closed.append(handoff.listener.fileno() == -1)
        ends(counts, fault)

    served = unlaunched.serve(handoff, ended=ended)
    reading = _Reader(port)
    reading.request('GET', _NAME)
    assert reading.getresponse().read(passed_on) == _DATA[:passed_on]
    monkeypatch.setattr(file_channel.ServedLaunch, '_count', slow_to_count)
    control.close()
    counts = served.end()
    reading.close()
    storage.release.set()
    (end,) = ends.calls
    # The request that the launch's end cut off is in what the call was told.
    assert (end.counts.requests, end.counts.size) == (1, passed_on)
    assert end.counts == counts
    assert listener_closed == [True]


def test_a_launch_whose_listener_fails_is_told_as_ended_with_what_the_listener_failed_with(
    unlaunched: file_channel.FileChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    ends = _Ends()
    launch = local_launch.start(unlaunched, ended=ends)
    with local_launch.dialled_before_the_taking_fails(
        monkeypatch, launch.port, _no_buffer(), timeout=_WAIT_S
    ) as connection:
        assert _wait_until(lambda: _channel_threads() == [])
        assert _has_ended(connection)
    counts = launch.end()
    (end,) = ends.calls
    assert end.counts == counts
    assert isinstance(end.fault, OSError)
    assert end.fault.errno == errno.ENOBUFS


def test_a_launch_that_has_ended_when_its_serving_starts_is_told_as_ended_with_nothing_served(
    unlaunched: file_channel.FileChannel,
) -> None:
    ends = _Ends()
    handoff, control = local_launch.handed_over()
    control.close()
    served = unlaunched.serve(handoff, ended=ends)
    assert served.end() == file_channel.Counts()
    assert [(end.counts, end.fault) for end in ends.calls] == [(file_channel.Counts(), None)]


def test_a_launch_that_a_closed_channel_does_not_serve_is_not_told_as_ended(
    unlaunched: file_channel.FileChannel,
) -> None:
    ends = _Ends()
    unlaunched.close()
    with pytest.raises(RuntimeError, match='closed'):
        local_launch.start(unlaunched, ended=ends)
    assert ends.calls == []


def test_a_call_at_a_launchs_end_that_raises_is_logged_and_the_channel_serves_the_next_launch(
    unlaunched: file_channel.FileChannel, caplog: pytest.LogCaptureFixture
) -> None:
    def raising(counts: file_channel.Counts, fault: BaseException | None) -> None:
        del counts, fault
        raise LookupError('raised by what the channel was given to call')

    launch = local_launch.start(unlaunched, ended=raising)
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch.end()
    (record,) = caplog.records
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], LookupError)
    with local_launch.launched(unlaunched) as later, contextlib.closing(_Reader(later.port)) as reader:
        assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]


def test_a_channels_close_waits_for_the_call_at_the_end_of_a_launch_that_ended_by_itself(
    unlaunched: file_channel.FileChannel,
) -> None:
    entered, release = threading.Event(), threading.Event()
    returned: list[bool] = []

    def ended(counts: file_channel.Counts, fault: BaseException | None) -> None:
        del counts, fault
        entered.set()
        release.wait(_WAIT_S)
        returned.append(True)

    launch = local_launch.start(unlaunched, ended=ended)
    launch.finish()
    assert entered.wait(_WAIT_S)
    closing = threading.Thread(target=unlaunched.close, daemon=True)
    closing.start()
    # The launch's connections are closed and its call has not returned, which the close waits for. Nothing tells
    # a test that a thread waits, so the close is given a moment in which it would have returned.
    closing.join(0.2)
    assert closing.is_alive()
    release.set()
    closing.join(_WAIT_S)
    assert not closing.is_alive()
    assert returned == [True]


def test_a_fault_of_the_channels_own_code_in_the_taking_of_a_launchs_connections_is_told_as_what_the_taking_failed_with(
    unlaunched: file_channel.FileChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    fault = LookupError("raised by the channel's own code")
    left_the_thread: list[BaseException | None] = []
    monkeypatch.setattr(threading, 'excepthook', lambda args: left_the_thread.append(args.exc_value))
    ends = _Ends()
    launch = local_launch.start(unlaunched, ended=ends)
    with local_launch.dialled_before_the_taking_fails(monkeypatch, launch.port, fault, timeout=_WAIT_S) as connection:
        assert _wait_until(lambda: _channel_threads() == [])
        assert _has_ended(connection)
    counts = launch.end()
    (end,) = ends.calls
    assert end.counts == counts
    assert isinstance(end.fault, LookupError)
    # No error of the listener's, so it leaves the thread as well, as a fault of the code does.
    assert left_the_thread == [end.fault]


def test_the_call_at_a_launchs_end_is_made_while_the_lock_that_every_requests_count_takes_is_free(
    unlaunched: file_channel.FileChannel,
) -> None:
    free: list[bool] = []

    def ended(counts: file_channel.Counts, fault: BaseException | None) -> None:
        del counts, fault
        # A lock that the calling thread holds cannot be taken again, and no other thread is at work on the launch.
        taken = unlaunched._session.lock.acquire(blocking=False)
        if taken:
            unlaunched._session.lock.release()
        free.append(taken)

    launch = local_launch.start(unlaunched, ended=ended)
    with contextlib.closing(_Reader(launch.port)) as reader:
        assert reader.ask(_NAME, {'Range': 'bytes=0-9'})[2] == _DATA[:10]
        launch.end()
    assert free == [True]


class _FailsItsClose(forward.Handoff):
    """A hand-over whose close closes its listener and its control connection and then fails."""

    @override
    def close(self) -> None:
        super().close()
        raise OSError(errno.EIO, os.strerror(errno.EIO))


def _handed_over_and_failing_its_close() -> tuple[forward.Handoff, socket.socket]:
    """A hand-over as `local_launch.handed_over` gives one, whose close fails."""
    handoff, control = local_launch.handed_over()
    return _FailsItsClose(handoff.guest_port, handoff.listener, handoff.control), control


def test_a_launch_whose_hand_over_fails_to_close_is_told_as_ended_with_what_the_close_failed_with_which_is_logged(
    unlaunched: file_channel.FileChannel, caplog: pytest.LogCaptureFixture
) -> None:
    ends = _Ends()
    handoff, control = _handed_over_and_failing_its_close()
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        served = unlaunched.serve(handoff, ended=ends)
        control.close()
        counts = served.end()
    (end,) = ends.calls
    assert end.counts == counts
    assert isinstance(end.fault, OSError)
    assert end.fault.errno == errno.EIO
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert record.exc_info[1] is end.fault


def test_a_launch_whose_listener_fails_and_whose_hand_over_then_fails_to_close_is_told_as_ended_with_the_first_fault(
    unlaunched: file_channel.FileChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    ends = _Ends()
    handoff, control = _handed_over_and_failing_its_close()
    port = handoff.listener.getsockname()[1]
    served = unlaunched.serve(handoff, ended=ends)
    with local_launch.dialled_before_the_taking_fails(monkeypatch, port, _no_buffer(), timeout=_WAIT_S):
        assert _wait_until(lambda: _channel_threads() == [])
    control.close()
    served.end()
    (end,) = ends.calls
    assert isinstance(end.fault, OSError)
    assert end.fault.errno == errno.ENOBUFS


def test_a_launch_whose_hand_over_fails_to_close_is_one_that_the_channel_serves_no_longer(
    unlaunched: file_channel.FileChannel,
) -> None:
    handoff, control = _handed_over_and_failing_its_close()
    served = unlaunched.serve(handoff)
    control.close()
    served.end()
    # The channel keeps a launch for as long as its close has to end it and to wait for it.
    assert unlaunched._launches == set()


def test_a_call_at_a_launchs_end_that_outlasts_the_wait_for_the_launch_is_logged_as_a_call_that_has_not_returned(
    unlaunched: file_channel.FileChannel, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(file_channel, '_CLOSE_GRACE_S', 0.05)
    entered, release = threading.Event(), threading.Event()

    def ended(counts: file_channel.Counts, fault: BaseException | None) -> None:
        del counts, fault
        entered.set()
        release.wait(_WAIT_S)

    launch = local_launch.start(unlaunched, ended=ended)
    launch.finish()
    assert entered.wait(_WAIT_S)
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch.served.end()
    release.set()
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    # The serving had ended, and the line does not say otherwise.
    assert 'still serving' not in record.getMessage()
    assert 'had not returned' in record.getMessage()


def test_a_closing_at_a_launchs_end_that_outlasts_the_wait_for_the_launch_is_logged_as_a_launch_still_served(
    unlaunched: file_channel.FileChannel, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(file_channel, '_CLOSE_GRACE_S', 0.05)
    close = file_channel.ServedLaunch._close_what_was_taken
    entered, release = threading.Event(), threading.Event()

    def held_close(launch: file_channel.ServedLaunch) -> None:
        entered.set()
        release.wait(_WAIT_S)
        close(launch)

    monkeypatch.setattr(file_channel.ServedLaunch, '_close_what_was_taken', held_close)
    launch = local_launch.start(unlaunched)
    launch.finish()
    assert entered.wait(_WAIT_S)
    with caplog.at_level(logging.ERROR, logger=file_channel.__name__):
        launch.served.end()
    release.set()
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert 'still serving' in record.getMessage()


def test_the_names_of_the_file_map_are_read_at_the_channels_own_name(
    reader: _Reader, storage: fake_storage.FakeStorage
) -> None:
    status, fields, body = reader.ask(file_channel.NAMES)
    assert status == 200
    # One name to a line, and nothing of where a file lies in storage.
    assert body.decode('ascii').splitlines() == sorted([_NAME, _EMPTY_NAME])
    assert fields['Content-Type'].startswith('text/plain')
    assert _BUCKET.encode() not in body
    assert _OBJECT.encode() not in body
    assert reader.ask(file_channel.NAMES, method='HEAD')[::2] == (200, b'')
    assert storage.asked == []


def test_no_file_can_have_the_name_the_list_of_names_is_read_at() -> None:
    # A guest path has a family's directory and a file below `/data`, and the reference genome's files a genome's
    # directory below `/reference`: each is three segments or more, and the list's name is one.
    with pytest.raises(guest_paths.GuestPathError):
        guest_paths.require_guest_path(file_channel.NAMES)
    genome = reference_genome.BROAD_HG38
    assert file_channel.NAMES not in (genome.guest_fasta, genome.guest_index)
    assert file_channel.NAMES.count('/') == 1


@pytest.mark.parametrize(
    'name',
    [
        file_channel.NAMES,
        '/data',
        'data/f-7/s-712.cram',
        '/data/f-7/s 712.cram',
        '/data/f-7/s%2D712.cram',
        '/data/f-7/s-712.cram?x',
        '/data//s-712.cram',
        '/data/f-7/s-712.cram/',
        '/data/f-7/ß.cram',
    ],
)
def test_a_file_map_with_a_name_a_reader_could_write_in_two_ways_is_not_served(
    files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage, name: str
) -> None:
    # The lookup is of the bytes as sent, which holds only where a client sends a name's bytes unchanged.
    with pytest.raises(ValueError, match='file map') as refused:
        file_channel.FileChannel({**files, name: files[_NAME]}, reads)
    assert name not in str(refused.value)


def test_the_names_the_guest_layout_and_the_reference_genome_give_are_served_as_they_are(
    files: Mapping[str, object_storage.PinnedObject], reads: object_storage.CloudStorage
) -> None:
    genome = reference_genome.BROAD_HG38
    tables = guest_paths.annotation_tables_paths(
        family_id='f_7-A', file_set_id='57', file_names=['manifest.json', 'variants.v2.parquet']
    )
    reads_paths = guest_paths.per_sample_paths(
        sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, family_id='f_7-A', sample_id='s-712'
    )
    names = [genome.guest_fasta, genome.guest_index, *tables.values(), reads_paths.file, reads_paths.index]
    file_channel.FileChannel(dict.fromkeys(names, files[_NAME]), reads)
