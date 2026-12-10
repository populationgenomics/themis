"""The file channel's process: the line that carries its file map, and its start, its serving and its exits.

`file_channel_process.run` is the whole process but for its command line's source and its logging's set-up. Here it
runs on a test's own thread, over a stand-in for the receiver of the control socket (`_Receiver`), which gives the
process hand-overs built on this machine's loopback (`local_launch.handed_over`), so these tests bind no control
socket and run wherever the suite does. The process's standard input and its readiness descriptor are pipes, and
what a test does while the process serves runs on a second thread. The process behind a real control socket is
`test_channel_process_launches.py`'s to show.

The last tests start the module as the program it is.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import datetime
import errno
import http.client
import json
import logging
import os
import pathlib
import queue
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import override

import pytest
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward

from themis.services.sandbox_worker import file_channel_process, object_storage
from themis.services.sandbox_worker.tests import local_launch
from themis.telemetry import tracing

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_MODULE = 'themis.services.sandbox_worker.file_channel_process'
_WAIT_S = 10  # a process that does not get ready, serve or end fails a test and never hangs the suite
_PROGRAM_WAIT_S = 60  # the same for the module started as a program, whose interpreter has its imports to make

_CRAM = object_storage.PinnedObject('example-session-files', 'f-7/s-712/s-712.cram', 1700000000000001, 4096)
_GENOME = object_storage.PinnedObject('example-resources', 'reference/genome.fa', 1700000000000002, 3100000000)
_FILES = {'/data/f-7/s-712/s-712.cram': _CRAM, '/reference/genome.fa': _GENOME}
_NAMES = b'/data/f-7/s-712/s-712.cram\n/reference/genome.fa\n'
_ENTRY = '{"bucket":"example-session-files","name":"f-7/a.cram","generation":1700000000000001,"size":4096}'

_TRACE_ID = 0x4BF92F3577B34DA6A3CE929D0E0E4736
_TOKEN = b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'


def test_a_file_map_is_read_back_from_its_line_as_it_was() -> None:
    line = file_channel_process.encoded(_FILES)

    assert line.count(b'\n') == 1
    assert file_channel_process.decoded(line) == _FILES


def test_a_file_maps_line_states_each_file_under_its_name_with_the_four_facts_of_its_pinned_object() -> None:
    line = file_channel_process.encoded({'/data/f-7/s-712/s-712.cram': _CRAM})

    assert json.loads(line) == {
        'files': {
            '/data/f-7/s-712/s-712.cram': {
                'bucket': 'example-session-files',
                'name': 'f-7/s-712/s-712.cram',
                'generation': 1700000000000001,
                'size': 4096,
            }
        }
    }


def test_a_line_written_by_hand_in_the_form_is_read_as_its_file_map() -> None:
    line = b'{"files":{"/data/f-7/a.cram":' + _ENTRY.encode() + b'}}\n'

    assert file_channel_process.decoded(line) == {
        '/data/f-7/a.cram': object_storage.PinnedObject('example-session-files', 'f-7/a.cram', 1700000000000001, 4096)
    }


def test_an_object_name_outside_ascii_is_carried_in_ascii_and_read_back() -> None:
    files = {'/data/f-7/a.cram': object_storage.PinnedObject('example-session-files', 'f-7/prøve ☃.cram', 7, 1)}

    line = file_channel_process.encoded(files)

    assert line.isascii()
    assert file_channel_process.decoded(line) == files


@pytest.mark.parametrize(
    ('line', 'refused_as'),
    [
        (b'', 'not one line'),
        (b'{"files":{}}', 'not one line'),
        (b'{"files":{}}\n{"files":{}}\n', 'not one line'),
        (b'{"files":{}}\nmore', 'not one line'),
        (b'nonsense\n', 'not JSON'),
        (b'{"files":{}}\xc3\xb8\n', 'not JSON'),
        (b'[]\n', 'not an object'),
        (b'{"files":[]}\n', 'not an object'),
        (b'{}\n', 'not an object'),
        (b'{"files":{},"more":1}\n', 'not an object'),
        (b'{"files":{},"files":{}}\n', 'a name twice'),
        (f'{{"files":{{"/a/b":{_ENTRY},"/a/b":{_ENTRY}}}}}\n'.encode(), 'a name twice'),
        (b'{"files":{"/a/b":{"bucket":"b","bucket":"b","name":"n","generation":1,"size":1}}}\n', 'a name twice'),
        (b'{"files":{"/a/b":[]}}\n', 'not an object of'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":1}}}\n', 'not an object of'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":1,"size":1,"md5":"x"}}}\n', 'not an object of'),
        (b'{"files":{"/a/b":{"bucket":7,"name":"n","generation":1,"size":1}}}\n', 'no string'),
        (b'{"files":{"/a/b":{"bucket":"b","name":null,"generation":1,"size":1}}}\n', 'no string'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":"1","size":1}}}\n', 'no integer'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":1,"size":1.0}}}\n', 'no integer'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":true,"size":1}}}\n', 'no integer'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":1,"size":true}}}\n', 'no integer'),
        (b'{"files":{"/a/b":{"bucket":"","name":"n","generation":1,"size":1}}}\n', 'empty'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"","generation":1,"size":1}}}\n', 'empty'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":0,"size":1}}}\n', 'not above 0'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":-1,"size":1}}}\n', 'not above 0'),
        (b'{"files":{"/a/b":{"bucket":"b","name":"n","generation":1,"size":-1}}}\n', 'below 0'),
    ],
    ids=[
        'no byte',
        'no newline',
        'two lines',
        'bytes after the line',
        'no JSON',
        'bytes outside ASCII',
        'an array',
        'files as an array',
        'no files',
        'a member beside files',
        'files twice',
        'a file twice',
        'a fact twice',
        'an entry as an array',
        'an entry without its size',
        'an entry with a fifth fact',
        'a bucket as a number',
        'a name as null',
        'a generation as a string',
        'a size as a fraction',
        'a generation as true',
        'a size as true',
        'an empty bucket',
        'an empty name',
        'a generation of 0',
        'a generation below 0',
        'a size below 0',
    ],
)
def test_a_line_outside_the_form_is_refused(line: bytes, refused_as: str) -> None:
    with pytest.raises(file_channel_process.MalformedFileMapError, match=refused_as):
        file_channel_process.decoded(line)


def test_a_line_that_states_a_file_of_no_bytes_is_read() -> None:
    line = b'{"files":{"/data/f-7/a.cram":{"bucket":"b","name":"n","generation":1,"size":0}}}\n'

    assert file_channel_process.decoded(line) == {'/data/f-7/a.cram': object_storage.PinnedObject('b', 'n', 1, 0)}


@pytest.mark.parametrize(
    ('pinned', 'refused_as'),
    [
        (object_storage.PinnedObject('b', 'n', generation=True, size=1), 'no integer'),
        (object_storage.PinnedObject('b', 'n', generation=1, size=True), 'no integer'),
        (object_storage.PinnedObject('', 'n', generation=1, size=1), 'empty'),
        (object_storage.PinnedObject('b', '', generation=1, size=1), 'empty'),
        (object_storage.PinnedObject('b', 'n', generation=0, size=1), 'not above 0'),
        (object_storage.PinnedObject('b', 'n', generation=1, size=-1), 'below 0'),
    ],
    ids=[
        'a generation as True',
        'a size as True',
        'an empty bucket',
        'an empty name',
        'a generation of 0',
        'a size below 0',
    ],
)
def test_a_pinned_object_that_no_line_may_state_is_not_encoded(
    pinned: object_storage.PinnedObject, refused_as: str
) -> None:
    with pytest.raises(file_channel_process.MalformedFileMapError, match=refused_as):
        file_channel_process.encoded({'/data/f-7/a.cram': pinned})


def test_a_refusal_repeats_nothing_of_the_line() -> None:
    line = b'{"files":{"/data/f-7/a.cram":{"bucket":"example-session-files","name":"f-7/a.cram","size":1}}}\n'

    with pytest.raises(file_channel_process.MalformedFileMapError) as refused:
        file_channel_process.decoded(line)

    assert 'f-7' not in str(refused.value)
    assert 'example-session-files' not in str(refused.value)


def test_a_line_of_exactly_the_most_bytes_is_read_and_one_byte_more_is_refused() -> None:
    padding = file_channel_process.MAX_FILE_MAP_BYTES - len(b'{"files":{}}\n')

    assert file_channel_process.decoded(b'{"files":{}}' + b' ' * padding + b'\n') == {}
    with pytest.raises(file_channel_process.MalformedFileMapError, match='more than 8388608 bytes'):
        file_channel_process.decoded(b'{"files":{}}' + b' ' * (padding + 1) + b'\n')


def test_a_file_map_too_long_for_its_line_is_not_encoded() -> None:
    megabyte = 'n' * (1024 * 1024)
    files = {f'/data/f-7/{index}.cram': object_storage.PinnedObject('b', megabyte, 1, 1) for index in range(8)}

    with pytest.raises(file_channel_process.MalformedFileMapError, match='may have 8388608'):
        file_channel_process.encoded(files)


class _Receiver:
    """Stands in for `postern.forward.Receiver`: gives what a test queued, and once closed fails as postern's does.

    Attributes:
        path: The path the receiver was bound at.
        given: The hand-overs it has given, in order.
        closed: Set once the receiver was closed.
        open_at_close: Those of `given` that their handler had not closed when the receiver was closed; `None`
            while the receiver is open.
    """

    def __init__(self, path: str, close_error: OSError | None = None) -> None:
        """Receive at `path`. A `close_error` is what `close` raises once it has ended the receiving."""
        self.path = path
        self.given: list[forward.Handoff] = []
        self.closed = threading.Event()
        self.open_at_close: list[forward.Handoff] | None = None
        self._close_error = close_error
        self._queued: queue.SimpleQueue[forward.Handoff | OSError | None] = queue.SimpleQueue()

    def then(self, outcome: forward.Handoff | OSError) -> None:
        """Have the next call of `receive` return `outcome`, or raise it."""
        self._queued.put(outcome)

    def receive(self) -> forward.Handoff:
        if self.closed.is_set():
            raise OSError(errno.EBADF, 'the receiver is closed')
        outcome = self._queued.get()
        if outcome is None:
            # Closed during the wait: postern's receiver raises what the system gave its accept.
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
        if isinstance(outcome, OSError):
            raise outcome
        self.given.append(outcome)
        return outcome

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.open_at_close = [handoff for handoff in self.given if handoff.listener.fileno() != -1]
        self.closed.set()
        self._queued.put(None)
        if self._close_error is not None:
            raise self._close_error


class _Storage(object_storage.CloudStorage):
    """A storage client that asks storage for nothing here, and says whether it was closed.

    Attributes:
        closed: Whether `close` was called.
    """

    def __init__(self, connections: int, close_error: Exception | None) -> None:
        super().__init__(object_storage.connection_pool(connections=connections), endpoint='https://storage.invalid')
        self.closed = False
        self._close_error = close_error

    @override
    def close(self) -> None:
        super().close()
        self.closed = True
        if self._close_error is not None:
            raise self._close_error


class _LastSteps:
    """Stands in for what the last two steps of the process's stop call, and keeps what they did.

    Attributes:
        flushes: How many times the trace pipeline was flushed.
        flush_error: What a flush raises, once it is counted.
        storage_close_error: What the close of the storage client raises, once it has closed.
        storage: The storage client the process built, once it has built one.
    """

    def __init__(self) -> None:
        self.flushes = 0
        self.flush_error: Exception | None = None
        self.storage_close_error: Exception | None = None
        self.storage: _Storage | None = None

    def flush(self, timeout: datetime.timedelta) -> None:
        del timeout
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error

    def as_instance_account(self, *, connections: int) -> _Storage:
        self.storage = _Storage(connections, self.storage_close_error)
        return self.storage

    @property
    def storage_closed(self) -> bool:
        """Whether the process built a storage client and closed it."""
        return self.storage is not None and self.storage.closed


@pytest.fixture
def last_steps(monkeypatch: pytest.MonkeyPatch) -> _LastSteps:
    """What the process's stop exports its spans with and closes its storage client on, held by the test."""
    steps = _LastSteps()
    monkeypatch.setattr(tracing, 'flush', steps.flush)
    monkeypatch.setattr(object_storage, 'as_instance_account', steps.as_instance_account)
    return steps


@dataclasses.dataclass(frozen=True)
class _Serving:
    """The process while it serves, as the test's second thread has it.

    Attributes:
        receiver: The receiver the process bound.
        write_to_input: Writes bytes to the process's standard input, after the file map's line.
        end_input: Ends the process's standard input, as a stop does and as the death of its starter does.
    """

    receiver: _Receiver
    write_to_input: Callable[[bytes], object]
    end_input: Callable[[], None]

    def launch(self, token: bytes = b'') -> tuple[int, socket.socket]:
        """Hand the process a launch that was given `token`: its loopback port, and the launch's own end."""
        handoff, of_the_launch = local_launch.handed_over(token=token)
        port = handoff.listener.getsockname()[1]
        self.receiver.then(handoff)
        return port, of_the_launch

    def ended_by_itself(self) -> bool:
        """Wait for the process to stop while its input is open, and say whether it did."""
        return self.receiver.closed.wait(_WAIT_S)


@dataclasses.dataclass(frozen=True)
class _Ran:
    """One run of the process, once it has returned.

    Attributes:
        status: The exit status the process gave.
        said: What the process wrote to its readiness descriptor before it closed it.
        receivers: The receivers the process bound, of which there is one or none.
        readable_at_bind: Whether the readiness descriptor held bytes when the process bound its receiver.
        records: What the process logged, by any logger.
    """

    status: int
    said: bytes
    receivers: list[_Receiver]
    readable_at_bind: list[bool]
    records: list[logging.LogRecord]

    @property
    def errors(self) -> list[str]:
        """The messages logged at ERROR or above."""
        return [record.getMessage() for record in self.records if record.levelno >= logging.ERROR]

    @property
    def exit_line(self) -> tuple[object, ...]:
        """What the process's last line states: its status, its hand-overs and its peak resident memory."""
        last = self.records[-1]
        assert (last.levelno, last.name) == (logging.INFO, _MODULE)
        assert isinstance(last.args, tuple)
        return last.args


def _read_to_the_end(descriptor: int) -> bytes:
    """What `descriptor` gives until its end, which has to come within the suite's wait."""
    read = b''
    deadline = time.monotonic() + _WAIT_S
    while True:
        ready, _, _ = select.select([descriptor], [], [], max(deadline - time.monotonic(), 0))
        assert ready, 'the readiness descriptor was not closed'
        piece = os.read(descriptor, 64)
        if not piece:
            return read
        read += piece


def _wait_for_no_thread(name: str) -> None:
    deadline = time.monotonic() + _WAIT_S
    while any(thread.name == name for thread in threading.enumerate()):
        assert time.monotonic() < deadline, f'a thread {name} is left'
        time.sleep(0.01)


def _nothing(serving: _Serving) -> None:
    del serving


def _usual_command_line(ready: int) -> list[str]:
    return ['--control', '/nowhere/control.sock', '--ready-fd', str(ready)]


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[Callable[..., _Ran]]:
    """Runs the process on the test's thread, and the test's own part on another once the process says it is ready.

    A run takes the bytes for the process's standard input and what to do while the process serves. The input
    ends when that part returns or raises, unless the part ended it, and at once where the run says so. A run may
    also give the command line, from the number of the readiness descriptor; an error for the binding of the
    receiver to raise, and one for its close; an input whose reads fail once the line is read; and what reads the
    peak of the resident memory.
    """
    monkeypatch.setenv(tracing.SAMPLE_RATIO_VAR, '0')
    opened: list[int] = []

    def run(
        line: bytes,
        while_serving: Callable[[_Serving], None] = _nothing,
        *,
        input_ends_at_once: bool = False,
        input_fails_after_the_line: bool = False,
        argv: Callable[[int], list[str]] = _usual_command_line,
        bind_error: OSError | None = None,
        close_error: OSError | None = None,
        peak_resident: Callable[[], int] = file_channel_process._peak_resident_bytes,
    ) -> _Ran:
        stdin, to_stdin = os.pipe()
        ready, ready_of_the_process = os.pipe()
        opened.extend([stdin, ready])
        os.write(to_stdin, line)
        if input_fails_after_the_line:
            # A read that does not wait fails where the pipe holds nothing and has not ended, which is how this
            # pipe is once the line is read.
            os.set_blocking(stdin, False)
        input_ended = threading.Event()
        receivers: list[_Receiver] = []
        readable_at_bind: list[bool] = []

        def end_input() -> None:
            if not input_ended.is_set():
                input_ended.set()
                os.close(to_stdin)

        def bind(path: str) -> _Receiver:
            readable_at_bind.append(bool(select.select([ready], [], [], 0)[0]))
            if bind_error is not None:
                raise bind_error
            receivers.append(_Receiver(path, close_error))
            return receivers[-1]

        def second_thread() -> bytes:
            try:
                said = _read_to_the_end(ready)
                if said == file_channel_process.READY:
                    while_serving(_Serving(receivers[0], lambda data: os.write(to_stdin, data), end_input))
                return said
            finally:
                end_input()

        if input_ends_at_once:
            end_input()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as second, caplog.at_level(logging.DEBUG):
            caplog.clear()
            doing = second.submit(second_thread)
            status = file_channel_process.run(
                argv(ready_of_the_process), stdin=stdin, bind=bind, peak_resident=peak_resident
            )
            records = list(caplog.records)
            said = doing.result(timeout=_WAIT_S)
        return _Ran(status, said, receivers, readable_at_bind, records)

    yield run
    # The process's thread on its standard input ends at the input's end, which every run has brought about.
    _wait_for_no_thread('file-channel-stdin')
    for descriptor in opened:
        os.close(descriptor)


def _ask(port: int, name: str) -> tuple[int, bytes]:
    """What a reader on a launch's port is answered for `name`: the status and the body."""
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=_WAIT_S)) as connection:
        connection.request('GET', name)
        response = connection.getresponse()
        return response.status, response.read()


def test_the_process_says_it_is_ready_once_it_has_bound_its_receiver_at_the_path_it_was_given(
    process: Callable[..., _Ran],
) -> None:
    ran = process(file_channel_process.encoded(_FILES))

    assert ran.said == b'ready\n'
    assert [receiver.path for receiver in ran.receivers] == ['/nowhere/control.sock']
    assert ran.readable_at_bind == [False]


def test_a_launch_handed_to_the_process_reads_the_names_of_the_map_and_finds_no_file_under_another_name(
    process: Callable[..., _Ran],
) -> None:
    answers = []

    def read(serving: _Serving) -> None:
        port, of_the_launch = serving.launch()
        with of_the_launch:
            answers.append(_ask(port, '/files'))
            answers.append(_ask(port, '/data/f-7/s-712/another.cram'))

    ran = process(file_channel_process.encoded(_FILES), read)

    assert answers == [(200, _NAMES), (404, b'')]
    assert ran.status == 0
    assert ran.errors == []


def test_the_end_of_standard_input_stops_the_process_with_status_0_and_no_error(process: Callable[..., _Ran]) -> None:
    ran = process(file_channel_process.encoded(_FILES), lambda serving: serving.end_input())

    assert ran.status == 0
    assert ran.errors == []


def test_a_stop_ends_a_launch_in_progress_before_the_receiver_is_closed(process: Callable[..., _Ran]) -> None:
    launches = []

    def stop_with_a_launch_in_progress(serving: _Serving) -> None:
        port, of_the_launch = serving.launch()
        launches.append(of_the_launch)
        # Answered, so the process has taken the launch's hand-over.
        assert _ask(port, '/files') == (200, _NAMES)
        serving.end_input()

    ran = process(file_channel_process.encoded(_FILES), stop_with_a_launch_in_progress)
    launches[0].close()

    (receiver,) = ran.receivers
    (handoff,) = receiver.given
    assert receiver.open_at_close == []
    assert handoff.listener.fileno() == -1
    assert ran.status == 0
    assert ran.errors == []


def test_sigterm_stops_the_process_as_the_end_of_its_input_does_and_leaves_the_handler_that_was_there(
    process: Callable[..., _Ran],
) -> None:
    before = signal.getsignal(signal.SIGTERM)
    stopped = []

    def terminate(serving: _Serving) -> None:
        # Without the process's own handler the signal would end the suite.
        assert signal.getsignal(signal.SIGTERM) not in (before, signal.SIG_DFL, signal.SIG_IGN)
        os.kill(os.getpid(), signal.SIGTERM)
        stopped.append(serving.ended_by_itself())

    ran = process(file_channel_process.encoded(_FILES), terminate)

    assert stopped == [True]
    assert ran.status == 0
    assert ran.errors == []
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_launch_token_of_no_known_form_ends_the_process_with_one_error_and_ends_the_launches_in_progress(
    process: Callable[..., _Ran],
) -> None:
    launches = []
    stopped = []

    def hand_over_a_malformed_token(serving: _Serving) -> None:
        port, of_the_launch = serving.launch()
        launches.append(of_the_launch)
        assert _ask(port, '/files') == (200, _NAMES)
        launches.append(serving.launch(b'themis-launch-1 hunter2')[1])
        stopped.append(serving.ended_by_itself())

    ran = process(file_channel_process.encoded(_FILES), hand_over_a_malformed_token)
    for of_a_launch in launches:
        of_a_launch.close()

    assert stopped == [True]
    assert ran.status == file_channel_process.SERVING_FAILED
    (error,) = ran.errors
    assert '23' in error
    assert 'hunter2' not in error
    (receiver,) = ran.receivers
    assert [handoff.listener.fileno() for handoff in receiver.given] == [-1, -1]
    assert receiver.open_at_close == []


def test_a_receiver_that_fails_while_nothing_closed_it_ends_the_process_with_one_error(
    process: Callable[..., _Ran],
) -> None:
    stopped = []

    def fail(serving: _Serving) -> None:
        serving.receiver.then(OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS)))
        stopped.append(serving.ended_by_itself())

    ran = process(file_channel_process.encoded(_FILES), fail)

    assert stopped == [True]
    assert ran.status == file_channel_process.SERVING_FAILED
    (error,) = ran.errors
    assert 'OSError' in error


def test_bytes_on_standard_input_after_the_map_end_the_process_with_one_error(process: Callable[..., _Ran]) -> None:
    stopped = []

    def write_more(serving: _Serving) -> None:
        serving.write_to_input(b'{"files":{}}\n')
        stopped.append(serving.ended_by_itself())

    ran = process(file_channel_process.encoded(_FILES), write_more)

    assert stopped == [True]
    assert ran.status == file_channel_process.SERVING_FAILED
    (error,) = ran.errors
    assert 'after the file map' in error


def test_a_standard_input_that_cannot_be_read_ends_the_process_with_one_error(process: Callable[..., _Ran]) -> None:
    ran = process(file_channel_process.encoded(_FILES), input_fails_after_the_line=True)

    assert ran.status == file_channel_process.SERVING_FAILED
    (error,) = ran.errors
    assert 'could not be read' in error


def test_a_stop_exports_the_spans_the_process_holds_and_closes_its_storage_client(
    process: Callable[..., _Ran], last_steps: _LastSteps
) -> None:
    ran = process(file_channel_process.encoded(_FILES))

    assert ran.status == 0
    # The one flush of the stop: no launch was served, so none is a launch's.
    assert last_steps.flushes == 1
    assert last_steps.storage_closed


def test_a_receiver_whose_close_fails_is_one_error_and_the_stop_makes_its_other_steps_and_has_its_own_status(
    process: Callable[..., _Ran], last_steps: _LastSteps
) -> None:
    ran = process(
        file_channel_process.encoded(_FILES), close_error=FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
    )

    assert ran.status == file_channel_process.STOPPING_FAILED
    (error,) = ran.errors
    assert 'receiver' in error
    assert 'FileNotFoundError' in error
    assert last_steps.flushes == 1
    assert last_steps.storage_closed
    assert ran.exit_line[:2] == (file_channel_process.STOPPING_FAILED, 0)


def test_a_last_export_of_spans_that_fails_is_one_error_and_the_storage_client_is_closed_all_the_same(
    process: Callable[..., _Ran], last_steps: _LastSteps
) -> None:
    last_steps.flush_error = RuntimeError('the export failed')

    ran = process(file_channel_process.encoded(_FILES))

    assert ran.status == file_channel_process.STOPPING_FAILED
    (error,) = ran.errors
    assert 'spans' in error
    assert 'RuntimeError' in error
    assert last_steps.storage_closed
    assert ran.exit_line[:2] == (file_channel_process.STOPPING_FAILED, 0)


def test_a_storage_client_whose_close_fails_is_one_error_and_the_last_line_states_the_stops_own_status(
    process: Callable[..., _Ran], last_steps: _LastSteps
) -> None:
    last_steps.storage_close_error = OSError(errno.EIO, os.strerror(errno.EIO))

    ran = process(file_channel_process.encoded(_FILES))

    assert ran.status == file_channel_process.STOPPING_FAILED
    (error,) = ran.errors
    assert 'storage client' in error
    assert 'OSError' in error
    assert ran.exit_line[:2] == (file_channel_process.STOPPING_FAILED, 0)


def test_a_step_of_the_stop_that_fails_after_a_fault_of_the_serving_leaves_the_faults_status(
    process: Callable[..., _Ran],
) -> None:
    stopped = []

    def fail(serving: _Serving) -> None:
        serving.receiver.then(OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS)))
        stopped.append(serving.ended_by_itself())

    ran = process(
        file_channel_process.encoded(_FILES),
        fail,
        close_error=FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT)),
    )

    assert stopped == [True]
    assert ran.status == file_channel_process.SERVING_FAILED
    assert len(ran.errors) == 2
    assert ran.exit_line[:2] == (file_channel_process.SERVING_FAILED, 0)


def test_the_last_line_states_the_status_the_hand_overs_received_and_the_peak_resident_memory_in_bytes(
    process: Callable[..., _Ran],
) -> None:
    def launch_twice(serving: _Serving) -> None:
        for _ in range(2):
            port, of_the_launch = serving.launch()
            with of_the_launch:
                assert _ask(port, '/files') == (200, _NAMES)

    ran = process(file_channel_process.encoded(_FILES), launch_twice)

    status, received, peak = ran.exit_line
    assert (status, received) == (0, 2)
    # Of this suite's process: megabytes by the tens at the least, and a unit taken wrongly is off by 1024.
    assert isinstance(peak, int)
    assert 16 * 1024 * 1024 < peak < 16 * 1024 * 1024 * 1024


def test_a_platform_that_states_no_peak_of_resident_memory_ends_the_process_before_it_is_ready_with_one_error(
    process: Callable[..., _Ran],
) -> None:
    def no_peak() -> int:
        raise RuntimeError('the platform states no peak')

    def closed_by_the_test(ready: int) -> list[str]:
        # The process ends before it opens the descriptor, which the exit of a program closes: here the test does.
        os.close(ready)
        return _usual_command_line(ready)

    ran = process(file_channel_process.encoded(_FILES), argv=closed_by_the_test, peak_resident=no_peak)

    assert ran.status == file_channel_process.COULD_NOT_START
    assert ran.said == b''
    assert ran.receivers == []
    (error,) = ran.errors
    assert 'RuntimeError' in error
    assert ran.exit_line == (file_channel_process.COULD_NOT_START, 0)


def test_a_peak_that_cannot_be_read_at_the_exit_is_one_error_and_leaves_the_status_and_a_last_line_without_it(
    process: Callable[..., _Ran],
) -> None:
    reads = []

    def readable_once() -> int:
        reads.append(None)
        if len(reads) > 1:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return 64 * 1024 * 1024

    ran = process(file_channel_process.encoded(_FILES), peak_resident=readable_once)

    assert ran.status == 0
    (error,) = ran.errors
    assert 'OSError' in error
    assert ran.exit_line == (0, 0)


def test_a_launch_whose_token_names_a_span_leaves_a_span_of_its_requests_in_that_trace(
    process: Callable[..., _Ran], recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    def read(serving: _Serving) -> None:
        port, of_the_launch = serving.launch(_TOKEN)
        with of_the_launch:
            assert _ask(port, '/files') == (200, _NAMES)

    process(file_channel_process.encoded(_FILES), read)

    (span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox.file_requests']
    assert span.context is not None
    assert span.context.trace_id == _TRACE_ID
    assert (span.attributes or {})['themis.sandbox.file_requests.count'] == 1


@pytest.mark.parametrize(
    ('line', 'input_ends_at_once', 'cause'),
    [
        (b'nonsense\n', False, 'MalformedFileMapError'),
        (b'{"files":{}}', True, 'MalformedFileMapError'),
        (b'{"files":{"/files":' + _ENTRY.encode() + b'}}\n', False, 'ValueError'),
    ],
    ids=['a line that is no file map', 'an input that ends within the line', 'a name the file channel refuses'],
)
def test_a_map_that_cannot_be_served_ends_the_process_before_it_is_ready_with_one_error(
    process: Callable[..., _Ran], line: bytes, input_ends_at_once: bool, cause: str
) -> None:
    ran = process(line, input_ends_at_once=input_ends_at_once)

    assert ran.status == file_channel_process.COULD_NOT_START
    assert ran.said == b''
    assert ran.receivers == []
    (error,) = ran.errors
    assert cause in error
    assert ran.exit_line[:2] == (file_channel_process.COULD_NOT_START, 0)


def test_a_control_socket_that_cannot_be_bound_ends_the_process_before_it_is_ready_with_one_error(
    process: Callable[..., _Ran],
) -> None:
    ran = process(
        file_channel_process.encoded(_FILES), bind_error=OSError(errno.EADDRINUSE, os.strerror(errno.EADDRINUSE))
    )

    assert ran.status == file_channel_process.COULD_NOT_START
    assert ran.said == b''
    (error,) = ran.errors
    assert 'OSError' in error


def test_no_fraction_of_traces_to_record_ends_the_process_before_it_is_ready_with_one_error(
    process: Callable[..., _Ran], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(tracing.SAMPLE_RATIO_VAR)

    ran = process(file_channel_process.encoded(_FILES))

    assert ran.status == file_channel_process.COULD_NOT_START
    assert ran.said == b''
    (error,) = ran.errors
    assert 'THEMIS_TRACE_SAMPLE_RATIO' in error


def test_a_command_line_without_its_control_socket_ends_the_process_with_one_error(
    process: Callable[..., _Ran],
) -> None:
    def without_control(ready: int) -> list[str]:
        # The process opens no descriptor it could not read the whole command line for, so the test closes it.
        os.close(ready)
        return ['--ready-fd', str(ready)]

    ran = process(file_channel_process.encoded(_FILES), argv=without_control)

    assert ran.status == file_channel_process.COULD_NOT_START
    assert ran.receivers == []
    (error,) = ran.errors
    assert '--control' in error


def _started_as_a_program(
    line: bytes, control: pathlib.Path, *, log_level: str | None = None, input_stays_open: bool = False
) -> tuple[subprocess.CompletedProcess[bytes], bytes]:
    """Start the module as the program it is, with `line` as its input: how it ended, and what it said.

    Args:
        line: What the program's standard input carries.
        control: The path the program is to bind its control socket at.
        log_level: What the program's environment names as the level it logs from, where it names one.
        input_stays_open: Whether the input stays open after `line` until the program has ended. Otherwise it
            ends with `line`.
    """
    ready, ready_of_the_program = os.pipe()
    program = [sys.executable, '-P', '-s', '-m', _MODULE]
    environment = {'PYTHONPATH': str(_REPO_ROOT), tracing.SAMPLE_RATIO_VAR: '0'}
    if log_level is not None:
        environment[file_channel_process.LOG_LEVEL_ENV] = log_level
    try:
        try:
            started = subprocess.Popen(  # noqa: S603 - the interpreter running this suite, a fixed argv
                [*program, '--control', str(control), '--ready-fd', str(ready_of_the_program)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(ready_of_the_program,),
                cwd='/',
                env=environment,
            )
        finally:
            os.close(ready_of_the_program)
        with started:
            assert started.stdin is not None
            assert started.stdout is not None
            assert started.stderr is not None
            try:
                # The program reads the line before it ends, and writes less than a pipe holds before it is read.
                started.stdin.write(line)
                started.stdin.flush()
                if not input_stays_open:
                    started.stdin.close()
                status = started.wait(timeout=_PROGRAM_WAIT_S)
            finally:
                # Signals nothing where the program has ended.
                started.kill()
            completed = subprocess.CompletedProcess(started.args, status, started.stdout.read(), started.stderr.read())
        return completed, _read_to_the_end(ready)
    finally:
        os.close(ready)


def test_the_program_ends_on_a_line_that_is_no_file_map_with_its_status_and_one_error_line_under_its_name(
    tmp_path: pathlib.Path,
) -> None:
    completed, said = _started_as_a_program(b'nonsense\n', tmp_path / 'control.sock')

    assert completed.returncode == file_channel_process.COULD_NOT_START
    assert said == b''
    assert completed.stdout == b''
    lines = completed.stderr.decode().splitlines()
    (error,) = [line for line in lines if line.startswith('ERROR:')]
    assert error.startswith(f'ERROR:{_MODULE}:')
    assert 'MalformedFileMapError' in error
    assert lines[-1].startswith(f'INFO:{_MODULE}:')


def test_the_program_refuses_a_line_longer_than_a_file_maps_may_be_while_its_input_is_open(
    tmp_path: pathlib.Path,
) -> None:
    one_byte_too_long = b' ' * (file_channel_process.MAX_FILE_MAP_BYTES + 1)

    completed, said = _started_as_a_program(one_byte_too_long, tmp_path / 'control.sock', input_stays_open=True)

    assert completed.returncode == file_channel_process.COULD_NOT_START
    assert said == b''
    (error,) = [line for line in completed.stderr.decode().splitlines() if line.startswith('ERROR:')]
    assert 'MalformedFileMapError' in error


def test_the_program_ends_on_a_level_of_logging_that_is_none_as_a_start_that_failed_with_one_error_line(
    tmp_path: pathlib.Path,
) -> None:
    completed, said = _started_as_a_program(
        file_channel_process.encoded(_FILES), tmp_path / 'control.sock', log_level='nonsense'
    )

    assert completed.returncode == file_channel_process.COULD_NOT_START
    assert said == b''
    lines = completed.stderr.decode().splitlines()
    (error,) = [line for line in lines if line.startswith('ERROR:')]
    assert 'THEMIS_LOG' in error
    assert [line for line in lines if line.startswith('Traceback')] == []


def _kept_out_and_loaded_by(module: str) -> list[str]:
    """Which modules of the Anthropic SDK, and whether the worker's own module, a fresh interpreter loads for `module`.

    The interpreter is this suite's, started in the repository's root and told nothing else, so what it loads is
    what the import of `module` loads there.
    """
    probe = (
        'import importlib, json, sys\n'
        'importlib.import_module(sys.argv[1])\n'
        'kept_out = [name for name in sys.modules\n'
        "            if name.partition('.')[0] == 'anthropic' or name == 'themis.services.sandbox_worker.worker']\n"
        'print(json.dumps(sorted(kept_out)))\n'
    )
    completed = subprocess.run(  # noqa: S603 - the interpreter running this suite, a fixed argv
        [sys.executable, '-c', probe, module], cwd=_REPO_ROOT, check=True, capture_output=True, text=True, timeout=60
    )
    return json.loads(completed.stdout)


def test_the_process_loads_neither_the_anthropic_sdk_nor_the_worker() -> None:
    assert _kept_out_and_loaded_by(_MODULE) == []


def test_the_check_of_what_the_process_loads_finds_the_sdk_and_the_worker_where_they_are_imported() -> None:
    loaded = _kept_out_and_loaded_by('themis.services.sandbox_worker.worker')

    assert 'anthropic' in loaded
    assert 'themis.services.sandbox_worker.worker' in loaded
