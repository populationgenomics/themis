"""The file channel's process: one execution's files, served to its launches from a process of their own.

Run as ``python -m themis.services.sandbox_worker.file_channel_process --control <path> --ready-fd <n>``, once for
an execution. The process holds what the serving of the files takes: the session's file map, a storage client of
the instance's account, and the control socket of the file channel's port forward, which it binds at ``<path>``
(`postern.forward.Receiver`). It is given no session token and no key, and it imports neither the Anthropic SDK
nor the worker.

Its standard input carries the file map as one line (`encoded`, `decoded`) and nothing after it. The input stays
open for as long as the files are to be served, and its end is the request to stop, which is also what the process
reads once the process that started it is gone. SIGTERM is the same request.

The process decodes the map, installs the trace pipeline under the execution's service name, builds the storage
client, the file channel and its launches (`launch_serving`), and binds the control socket. Only then does it
write `READY` to the descriptor ``<n>``, which it inherited, and close it. A reader that finds the descriptor's
end without the line knows that the process did not start. From then on a thread gives each launch's hand-over to
the launches, and the main thread waits for the first thing that ends the serving: a signal's handler runs on the
main thread alone, and a handler that ran inside the receiving loop could not close what the loop holds a lock of.

Whatever ends the serving, the process stops in one place and one order (`_stop`). It closes the launches, which
ends every launch in progress and records its span, and only when that close has returned the receiver
(`launch_serving.receive_until_closed` says why in that order). It then waits for the thread that receives,
exports what the trace pipeline still holds and closes the storage client. Each of these steps is made whatever
the steps before it did: one that fails is logged in one line at ERROR, and the next is made. Nothing bounds the
stop here: whoever asked for it bounds its wait for the exit.

The exit status states the first thing that ended the serving. It is 0 for a request to stop, `COULD_NOT_START`
where the process ended before it was ready, and `SERVING_FAILED` for a fault: a launch token of no known form, a
receiver that failed while nothing had closed it, or standard input that carried bytes after the map or could
not be read. A fault is logged in one line at ERROR, and none is tried again. `STOPPING_FAILED` is the status of
a stop that was asked for and of which a step failed. A step that fails in the stop after a fault leaves the
fault's status.

A start also fails where the environment names a level of logging that is none, and where the platform does not
state the peak of the process's resident memory, which the process reads once before anything else to find that
out. The last line of every exit with one of these statuses, at INFO, states the status, how many hand-overs the
process received, and that peak. Where the peak cannot be read at the exit, one line at ERROR says so, the last
line is without it, and the status is what it was.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import enum
import functools
import json
import logging
import os
import queue
import resource
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import BinaryIO, Protocol

from opentelemetry import trace
from postern import forward

from themis.services.sandbox_worker import (
    file_channel,
    launch_serving,
    launch_token,
    object_storage,
    service_name,
)
from themis.telemetry import tracing

# The most bytes the file map's line may have, its newline included.
MAX_FILE_MAP_BYTES = 8 * 1024 * 1024
# What the process writes to its readiness descriptor once it serves.
READY = b'ready\n'
# Names the level the process logs from, as it does for the worker. A value that names no level fails the start.
LOG_LEVEL_ENV = 'THEMIS_LOG'
# The exit statuses of the process's own faults. An interpreter that ends on an exception exits with 1, and one
# that a signal ended has no status of its own, so neither is taken for one of these.
COULD_NOT_START = 3
SERVING_FAILED = 4
STOPPING_FAILED = 5
# Short: a launch's flush runs within the 10 s its end is waited for, after 5 s for connections, behind other flushes.
FLUSH_TIMEOUT = datetime.timedelta(seconds=2)

_STDIN = 0
_READ_BYTES = 64 * 1024
_DEFAULT_LOG_LEVEL = 'INFO'
# The facts of one file's entry in the map, which are those of `object_storage.PinnedObject`.
_ENTRY_KEYS = frozenset({'bucket', 'name', 'generation', 'size'})
# Where Linux states what a process has had resident at the most, in kilobytes, under this name.
_LINUX_STATUS = '/proc/self/status'
_LINUX_PEAK_RESIDENT = 'VmHWM:'

# The name the module is imported by. Run with `-m` its `__name__` is `__main__`, and its spec keeps the name it
# was found by, which is what its log lines and its spans are read under.
_MODULE = __name__ if __spec__ is None else __spec__.name
_logger = logging.getLogger(_MODULE)


class MalformedFileMapError(ValueError):
    """Bytes given as a file map's line are not one, or a file map is too long for a line or states what none may.

    The message repeats nothing of the map.
    """


class Receiver(Protocol):
    """Where the process receives each launch's hand-over, as a `postern.forward.Receiver` gives it."""

    def receive(self) -> forward.Handoff:
        """Wait for the next launch's hand-over."""
        ...

    def close(self) -> None:
        """Stop receiving, and end a `receive` that waits."""
        ...


def encoded(files: Mapping[str, object_storage.PinnedObject]) -> bytes:
    """The line that carries `files` to the process: one JSON object in ASCII, and a newline.

    The object has one member, ``files``, which holds for each name of the map an object of the four facts of
    its pinned object: ``bucket``, ``name``, ``generation`` and ``size``.

    Raises:
        MalformedFileMapError: A pinned object states a fact that `decoded` refuses, or the line would have more
            than `MAX_FILE_MAP_BYTES` bytes.
    """
    document = {
        'files': {
            name: dataclasses.asdict(_pinned_of(pinned.bucket, pinned.name, pinned.generation, pinned.size))
            for name, pinned in files.items()
        }
    }
    line = json.dumps(document, separators=(',', ':')).encode('ascii') + b'\n'
    if len(line) > MAX_FILE_MAP_BYTES:
        raise MalformedFileMapError(
            f'the file map is a line of {len(line)} bytes, and one may have {MAX_FILE_MAP_BYTES}'
        )
    return line


def decoded(line: bytes) -> dict[str, object_storage.PinnedObject]:
    """The file map that `line` carries, which is read strictly: nothing is passed over and nothing is assumed.

    Whether a name can be a file's name is the file channel's to say (`file_channel.FileChannel`).

    Raises:
        MalformedFileMapError: `line` has more than `MAX_FILE_MAP_BYTES` bytes, is not one line with its newline,
            is not JSON in ASCII, states a name twice, has a member the form does not have or lacks one it has,
            or states a fact as another type than the fact's or outside its range: a bucket and an object's name
            are not empty, a generation is above 0, and a size is 0 or above.
    """
    if len(line) > MAX_FILE_MAP_BYTES:
        raise MalformedFileMapError(f'the file map is a line of more than {MAX_FILE_MAP_BYTES} bytes')
    if line.count(b'\n') != 1 or not line.endswith(b'\n'):
        raise MalformedFileMapError('the file map is not one line that ends in a newline')
    try:
        document = json.loads(line.decode('ascii'), object_pairs_hook=_members)
    except _RepeatedNameError:
        raise MalformedFileMapError('the file map states a name twice') from None
    except (ValueError, RecursionError) as error:
        # The type alone: a parser's message quotes what it read.
        raise MalformedFileMapError(f'the file map is not JSON in ASCII ({type(error).__name__})') from None
    if not isinstance(document, dict) or document.keys() != {'files'} or not isinstance(document['files'], dict):
        raise MalformedFileMapError('the file map is not an object whose one member, "files", is an object')
    return {name: _pinned(entry) for name, entry in document['files'].items()}


class _RepeatedNameError(ValueError):
    """An object of the file map's line states a name twice."""


def _members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """One object of the line, which states each of its names once."""
    members = dict(pairs)
    if len(members) != len(pairs):
        raise _RepeatedNameError
    return members


def _pinned(entry: object) -> object_storage.PinnedObject:
    """The pinned object that one file's entry states."""
    if not isinstance(entry, dict) or entry.keys() != _ENTRY_KEYS:
        raise MalformedFileMapError("a file's entry is not an object of bucket, name, generation and size")
    return _pinned_of(entry['bucket'], entry['name'], entry['generation'], entry['size'])


def _pinned_of(bucket: object, name: object, generation: object, size: object) -> object_storage.PinnedObject:
    """The pinned object of four facts, each of its type and in its range: what a line may state, written or read.

    Raises:
        MalformedFileMapError: A fact is of another type than its own, or outside its range.
    """
    if not isinstance(bucket, str) or not isinstance(name, str):
        raise MalformedFileMapError("a file's entry states its bucket or its name as no string")
    # `bool` is an `int` to `isinstance`, and JSON's `true` is no number.
    if type(generation) is not int or type(size) is not int:
        raise MalformedFileMapError("a file's entry states its generation or its size as no integer")
    if not bucket or not name:
        raise MalformedFileMapError("a file's entry states an empty bucket or an empty name")
    if generation <= 0 or size < 0:
        raise MalformedFileMapError("a file's entry states a generation that is not above 0, or a size below 0")
    return object_storage.PinnedObject(bucket=bucket, name=name, generation=generation, size=size)


class _Stop(enum.Enum):
    """What asked the process to stop."""

    INPUT_ENDED = 'the end of its standard input'
    SIGTERM = 'SIGTERM'


class _InputError(Exception):
    """Standard input carried bytes after the file map's line, or could not be read."""


@dataclasses.dataclass(frozen=True)
class _Arguments:
    """The command line: the control socket's path, and the descriptor the process says it is ready on."""

    control: str
    ready_fd: int


class _Received:
    """The receiving call of a receiver, which counts the hand-overs it gave.

    Attributes:
        count: How many hand-overs the call has given. The thread that receives writes it, and it is read once
            that thread has ended.
    """

    def __init__(self, receive: Callable[[], forward.Handoff]) -> None:
        self._receive = receive
        self.count = 0

    def __call__(self) -> forward.Handoff:
        handoff = self._receive()
        self.count += 1
        return handoff


@dataclasses.dataclass(frozen=True)
class _Serving:
    """What the process serves with.

    Attributes:
        reads: The storage client the channel reads over.
        launches: The channel's launches.
        receiver: Where the hand-overs arrive.
        received: The receiver's receiving call, with its count.
        receiving: The thread that gives each hand-over to the launches.
    """

    reads: object_storage.CloudStorage
    launches: launch_serving.Launches
    receiver: Receiver
    received: _Received
    receiving: threading.Thread


def _peak_resident_bytes() -> int:
    """The most memory the process has had resident, in bytes.

    On Linux it is read off the process's own address space. What `resource.getrusage` states there for a process
    that another one started is no less than what its starter had resident when it started it, so it would state
    the worker's memory for this process. On macOS, which has no such file, `resource.getrusage` states the
    process's own, in bytes.

    Raises:
        OSError: Linux's statement of the process cannot be read.
        RuntimeError: Linux states no peak for the process.
    """
    if sys.platform != 'linux':
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with open(_LINUX_STATUS, encoding='ascii') as status:
        for line in status:
            if line.startswith(_LINUX_PEAK_RESIDENT):
                return int(line.split()[1]) * 1024
    raise RuntimeError(f'{_LINUX_STATUS} states no {_LINUX_PEAK_RESIDENT} for the process')


def run(
    argv: Sequence[str],
    *,
    stdin: int = _STDIN,
    bind: Callable[[str], Receiver] = forward.Receiver,
    peak_resident: Callable[[], int] = _peak_resident_bytes,
) -> int:
    """Serve the files of the map that `stdin` carries until something ends the serving, and give the exit status.

    The calling thread has to be the main one, which is the one that can take the handler of SIGTERM. The
    handler that was installed before is installed again when this returns.

    Args:
        argv: The command line after the program's name: ``--control <path> --ready-fd <n>``.
        stdin: The descriptor that carries the file map's line and whose end is the request to stop.
        bind: Binds the control socket at a path and gives its receiver.
        peak_resident: Reads the most memory the process has had resident, in bytes. It is called once before
            the start, where its failure fails the start, and once for the exit's last line.

    Returns:
        0 after a stop that was asked for, else `COULD_NOT_START`, `SERVING_FAILED` or `STOPPING_FAILED`.
    """
    try:
        peak_resident()
    except Exception as fault:  # noqa: BLE001 - whatever keeps the figure from being read is stated, and ends the start
        return _ended(_could_not_start(fault), received=0, peak=None)
    reports: queue.SimpleQueue[_Stop | BaseException] = queue.SimpleQueue()
    # Installed before the start, so a signal during it is a request to stop that is kept until the process serves.
    previous = signal.signal(signal.SIGTERM, lambda _signal, _frame: reports.put(_Stop.SIGTERM))
    try:
        status, received = _served(argv, stdin, bind, reports)
    finally:
        signal.signal(signal.SIGTERM, previous)
    return _ended(status, received=received, peak=_peak_at_the_exit(peak_resident))


def _peak_at_the_exit(peak_resident: Callable[[], int]) -> int | None:
    """What `peak_resident` reads, or `None`, with one line at ERROR, where it cannot be read."""
    try:
        return peak_resident()
    except Exception as fault:  # noqa: BLE001 - whatever keeps the figure from being read is stated, and the exit goes on
        _logger.error(
            "the file channel's process could not read the peak of its resident memory (%s)", type(fault).__name__
        )
        return None


def _ended(status: int, *, received: int, peak: int | None) -> int:
    """Write the last line of an exit, and give `status`.

    Args:
        status: The exit status.
        received: How many hand-overs the process received.
        peak: The most memory the process has had resident, in bytes; `None` where it could not be read.
    """
    if peak is None:
        _logger.info("the file channel's process ends with status %d: it received %d hand-overs", status, received)
    else:
        _logger.info(
            "the file channel's process ends with status %d: it received %d hand-overs, and its resident memory "
            'peaked at %d bytes',
            status,
            received,
            peak,
        )
    return status


def _served(
    argv: Sequence[str],
    stdin: int,
    bind: Callable[[str], Receiver],
    reports: queue.SimpleQueue[_Stop | BaseException],
) -> tuple[int, int]:
    """Start, serve until the first report, and stop: the exit status, and how many hand-overs were received.

    The status is that of what ended the serving, and `STOPPING_FAILED` where that was a request to stop and a
    step of the stop failed.

    A start that fails is logged before the readiness descriptor is closed: the descriptor's reader may end the
    process once it finds the descriptor's end.
    """
    try:
        arguments = _arguments(argv)
        ready = open(arguments.ready_fd, 'wb', buffering=0)  # noqa: SIM115 - closed by the block below
    except (argparse.ArgumentError, OSError) as fault:
        return _could_not_start(fault), 0
    with ready:
        try:
            serving = _built(arguments.control, stdin, bind, reports.put)
        except (Exception, SystemExit) as fault:  # noqa: BLE001 - whatever stops the start is stated, and ends it
            return _could_not_start(fault), 0
        # The one place the process stops from, on every way out of the serving.
        try:
            status = _until_ended(serving, ready, reports)
        finally:
            stopped = _stop(serving)
        if status == 0 and not stopped:
            status = STOPPING_FAILED
        return status, serving.received.count


def _could_not_start(fault: BaseException) -> int:
    _logger.error("the file channel's process could not start: %s", _described(fault))
    return COULD_NOT_START


def _arguments(argv: Sequence[str]) -> _Arguments:
    """The command line as read.

    Raises:
        argparse.ArgumentError: It lacks an option, states one that is none, or names no descriptor's number.
    """
    parser = argparse.ArgumentParser(prog=_MODULE, exit_on_error=False, add_help=False)
    parser.add_argument('--control', required=True)
    parser.add_argument('--ready-fd', required=True, type=int)
    parsed = parser.parse_args(list(argv))
    return _Arguments(control=parsed.control, ready_fd=parsed.ready_fd)


def _built(
    control: str, stdin: int, bind: Callable[[str], Receiver], report: Callable[[_Stop | BaseException], None]
) -> _Serving:
    """What the process serves with, in the order it is built in. Nothing receives yet.

    Raises:
        Exception: A step failed. The storage client is closed where it was built.
        SystemExit: The trace pipeline's setting is unset or malformed (`tracing.install_from_env`).
    """
    files = decoded(_first_line(stdin))
    threading.Thread(target=_watch, args=(stdin, report), name='file-channel-stdin', daemon=True).start()
    # No detector, as in the worker: a Job sets none of the markers the detector reads to recognise Cloud Run.
    tracing.install_from_env(service_name.SERVICE_NAME, detectors=())
    reads = object_storage.as_instance_account(connections=file_channel.MAX_CONNECTIONS)
    try:
        launches = launch_serving.Launches(
            file_channel.FileChannel(files, reads),
            tracer=trace.get_tracer(_MODULE),
            flush=functools.partial(tracing.flush, FLUSH_TIMEOUT),
        )
        receiver = bind(control)
    except BaseException:
        reads.close()
        raise
    received = _Received(receiver.receive)
    receiving = threading.Thread(
        target=_receive, args=(received, launches, report), name='file-channel-receive', daemon=True
    )
    return _Serving(reads=reads, launches=launches, receiver=receiver, received=received, receiving=receiving)


def _first_line(stdin: int) -> bytes:
    """What `stdin` carries up to its first newline, its end, or more bytes than a file map's line may have.

    The descriptor is read as it is and through no buffer of the interpreter's: a thread that waits in a
    buffered read at the interpreter's exit ends the process on a fatal error.
    """
    received = bytearray()
    while len(received) <= MAX_FILE_MAP_BYTES:
        piece = os.read(stdin, _READ_BYTES)
        received += piece
        if not piece or b'\n' in piece:
            break
    return bytes(received)


def _watch(stdin: int, report: Callable[[_Stop | BaseException], None]) -> None:
    """Report the end of `stdin` as a request to stop, and anything else that `stdin` gives as a fault."""
    try:
        more = os.read(stdin, 1)
    except OSError as error:
        report(_InputError(f'standard input could not be read ({type(error).__name__})'))
        return
    report(_InputError('standard input carried bytes after the file map') if more else _Stop.INPUT_ENDED)


def _receive(
    receive: Callable[[], forward.Handoff],
    launches: launch_serving.Launches,
    report: Callable[[_Stop | BaseException], None],
) -> None:
    """Give each hand-over to `launches` until they are closed, and report what else ends the loop."""
    try:
        launch_serving.receive_until_closed(receive, launches)
    except BaseException as fault:  # noqa: BLE001 - whatever ends the loop ends the process, which states it
        report(fault)


def _until_ended(serving: _Serving, ready: BinaryIO, reports: queue.SimpleQueue[_Stop | BaseException]) -> int:
    """Receive, say so on `ready`, and wait for the first report: the exit status that the report stands for."""
    try:
        serving.receiving.start()
        ready.write(READY)
        ready.close()
    except (RuntimeError, OSError) as fault:
        return _could_not_start(fault)
    first = reports.get()
    if isinstance(first, _Stop):
        _logger.info("the file channel's process stops at %s", first.value)
        return 0
    # `launch_serving.Launches.take` has logged a launch token of no known form.
    if not isinstance(first, launch_token.MalformedTokenError):
        _logger.error("the file channel's process ends on a fault of its serving: %s", _described(first))
    return SERVING_FAILED


def _stop(serving: _Serving) -> bool:
    """End every launch, then the receiving, and give back what the process holds: whether every step was made.

    Each step is made whatever the steps before it did. One that raises is logged in one line at ERROR, with
    what it was to do and the type of what it raised, and the next step is made.
    """
    steps: tuple[tuple[str, Callable[[], None]], ...] = (
        ('close its launches', serving.launches.close),
        ('close its receiver', serving.receiver.close),
        ('wait for the thread that receives', functools.partial(_joined, serving.receiving)),
        ('export the spans it holds', functools.partial(tracing.flush, FLUSH_TIMEOUT)),
        ('close its storage client', serving.reads.close),
    )
    failed = 0
    for to_do, step in steps:
        try:
            step()
        except Exception as fault:  # noqa: BLE001 - whatever a step raises is stated, and the next step is made
            _logger.error("the file channel's process failed to %s as it stopped (%s)", to_do, type(fault).__name__)
            failed += 1
    return failed == 0


def _joined(thread: threading.Thread) -> None:
    """Wait for `thread` to end, where it was started."""
    if thread.ident is not None:
        thread.join()


def _described(fault: BaseException) -> str:
    """A fault in one line: its type, and its message where it has one."""
    message = str(fault)
    return f'{type(fault).__name__}: {message}' if message else type(fault).__name__


def main() -> None:
    """Run the process for the command line it was started with, and exit with its status.

    A level of logging that is none ends the process as a start that failed, which it states at the default level.
    """
    try:
        logging.basicConfig(level=os.environ.get(LOG_LEVEL_ENV, _DEFAULT_LOG_LEVEL))
    except ValueError as fault:
        # `force`: the call that raised may have installed its handler, and a second call adds none beside one.
        logging.basicConfig(level=_DEFAULT_LOG_LEVEL, force=True)
        _logger.error(
            "the file channel's process could not start: %s names no level of logging (%s)", LOG_LEVEL_ENV, fault
        )
        sys.exit(_ended(COULD_NOT_START, received=0, peak=_peak_at_the_exit(_peak_resident_bytes)))
    sys.exit(run(sys.argv[1:]))


if __name__ == '__main__':
    main()
