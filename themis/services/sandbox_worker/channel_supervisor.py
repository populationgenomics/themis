"""The worker's side of the file channel's process: the process started, watched, asked to stop, and reaped.

The file channel serves an execution's files from a process of its own (`file_channel_process`), which
`FileChannelProcess.started` starts and which lives until the execution ends. The process is handed three things
and no more. Its environment is built from nothing (`environment`), so it is given none of the credentials in the
worker's environment and none of its service addresses. It runs as the worker's uid, which does not keep it from
reading them. Its descriptors are standard input, output and error and the one it says it is ready on: every
other descriptor of the worker is closed in it. Its working directory is the root.

Standard input carries the session's file map as one line and then stays open: its close is the request to stop
(`FileChannelProcess.stop`), and the process reads the same once the worker is gone, so it does not outlive the
worker. The process says that it serves by one line on the readiness descriptor, and a start waits for that line
for a bounded time. A process that does not say it is killed and reaped before the start raises.

A thread waits for the process's exit, and it is the one place that reaps it: no handler of ``SIGCHLD`` and no
wait for any child, which would take the exit of a process that another part of the worker started. The thread
waits without reaping, and reaps under the lock that a kill is sent under, so a kill reaches the process or
nothing (`FileChannelProcess.reap`). An exit that nothing asked for is told once, on that thread, to what the
start was given. The status is the one that the wait without reaping saw. Where something else in the worker has
reaped the process before that wait, the thread finds no child to wait for: it records an exit whose status is not
known (`StatusUnknown`), so a wait for the exit returns and no kill is sent to a number that has stopped being the
process's.

The process is started by `subprocess.Popen` with no function to run before the exec and no change of user or
groups, each of which makes the interpreter fork. Without them the interpreter starts the child by ``vfork`` on
Linux and runs none of the handlers registered for a fork, neither the interpreter's own nor those of
``pthread_atfork``, which is what lets a process with gRPC channels open start it. The interpreter forks instead
where the kernel fails the ``vfork``. `tests/test_git_guard.py` holds the call to the arguments it has, which
are the ones the spawn was checked with, and `tests/test_channel_supervisor.py` to the interpreter's handlers.
"""

from __future__ import annotations

import contextlib
import enum
import logging
import os
import pathlib
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import IO, Self

from themis.services.sandbox_worker import file_channel_process, object_storage
from themis.telemetry import tracing

_logger = logging.getLogger(__name__)

# This interpreter, running the entry module under the name it is imported by here. `-P` keeps the working
# directory off the import path and `-s` the per-user site directory, and neither turns `PYTHONPATH` off.
COMMAND: tuple[str, ...] = (sys.executable, '-P', '-s', '-m', file_channel_process.__name__)
# How long a start waits for the process to say that it serves.
READY_WITHIN_S = 30.0
# How long `FileChannelProcess.reap` waits for the exit of a process that was asked to stop, before it kills it.
STOP_WITHIN_S = 30.0


class FileChannelStartError(Exception):
    """The file channel's process did not say that it serves, and is gone.

    Attributes:
        status: What the process was reaped with: its exit status where it exited, and the negative of a
            signal's number where the signal ended it, the kill of a start that gave it up included. `None`
            where no process was started.
    """

    def __init__(self, message: str, status: int | None) -> None:
        super().__init__(message)
        self.status = status


class StatusUnknown(enum.Enum):
    """What stands for the status of an exit that the supervisor could not read.

    A value of its own and no number: 0 would read as a clean stop, and a negative number as a signal's.
    """

    # Something else in the worker waited for the process first, and took its status.
    REAPED_ELSEWHERE = enum.auto()


class FileChannelDiedError(Exception):
    """The file channel's process exited while nothing had asked it to stop.

    Attributes:
        status: The process's exit status, or the negative of the number of the signal that ended it, or
            `StatusUnknown` where the supervisor could not read it.
    """

    def __init__(self, status: int | StatusUnknown) -> None:
        super().__init__(f"the file channel's process {how_it_ended(status)} while nothing had asked it to stop")
        self.status = status


def environment(of_the_worker: Mapping[str, str]) -> dict[str, str]:
    """The environment of the file channel's process: built from nothing, and never a copy of the worker's.

    It holds the directory the worker's own modules are imported from, as the one entry of the import path
    beside the interpreter's own; unbuffered output and no bytecode written; the fraction of traces recorded,
    which has to be the worker's for the two to agree about a trace (`themis.telemetry.tracing`); and the level
    logged from, where the worker has one set.

    The trace exporter and the storage client need no variable: with none set, google-auth finds the instance's
    account and its project at the metadata server's own address, as it does in the worker.

    Args:
        of_the_worker: The worker's environment, of which the two settings named above are read.

    Raises:
        ValueError: `of_the_worker` lacks the fraction of traces recorded.
    """
    ratio = of_the_worker.get(tracing.SAMPLE_RATIO_VAR)
    if ratio is None:
        raise ValueError(f"{tracing.SAMPLE_RATIO_VAR} is unset, and the file channel's process needs the worker's")
    built = {
        'PYTHONPATH': str(_import_root()),
        # Standard error with no buffer has no buffer's lock, which a daemon thread that logs when the
        # interpreter exits could hold: the interpreter ends on a fatal error where it cannot take that lock.
        'PYTHONUNBUFFERED': '1',
        'PYTHONDONTWRITEBYTECODE': '1',
        tracing.SAMPLE_RATIO_VAR: ratio,
    }
    level = of_the_worker.get(file_channel_process.LOG_LEVEL_ENV)
    if level is not None:
        built[file_channel_process.LOG_LEVEL_ENV] = level
    return built


def _import_root() -> pathlib.Path:
    """The directory that the entry module's dotted name resolves under to the file it was imported from."""
    module = pathlib.Path(file_channel_process.__file__).resolve()
    return module.parents[file_channel_process.__name__.count('.')]


class FileChannelProcess:
    """One file channel's process that said it serves, until it is reaped.

    `stop` and `wait` may be called from any thread, and `reap` from any but the one that `died` is called on,
    which it waits for.
    """

    def __init__(self, child: subprocess.Popen[bytes], died: Callable[[FileChannelDiedError], None]) -> None:
        """Watch `child`, which has said that it serves. `started` is what makes one."""
        self._child = child
        self._died = died
        # Held to read or set `_stop_asked` and `_status`, over the reaping of the process, and over a kill.
        self._lock = threading.Lock()
        self._stop_asked = False
        # The exit's status, which is `None` for exactly as long as no exit of the process is recorded.
        self._status: int | StatusUnknown | None = None
        self._recorded = threading.Condition(self._lock)
        self._waiter = threading.Thread(target=self._await_exit, name='file-channel-wait', daemon=True)

    @classmethod
    def started(
        cls,
        files: Mapping[str, object_storage.PinnedObject],
        control: str | os.PathLike[str],
        *,
        environment: Mapping[str, str],
        died: Callable[[FileChannelDiedError], None],
        command: Sequence[str] = COMMAND,
        ready_within: float = READY_WITHIN_S,
    ) -> Self:
        """Start a process that serves `files` to the launches handed over at `control`, and wait until it serves.

        The call blocks for up to `ready_within`, so it is for a thread other than an event loop's.

        Args:
            files: The session's file map.
            control: The path the process binds the control socket of the file channel's port forward at. One
                start is made at a path: a process that is killed leaves the socket's file there, where a second
                process could not bind, and whoever made the path removes it.
            environment: The whole environment of the process (`environment`).
            died: Called at most once, with the exit's status in an error, if the process is found to have
                exited while neither `stop` nor `reap` had been called. The call is made on the thread that
                waits for the exit. It can be made before this method returns, and it can be in progress or
                about to start when `stop` returns: only `reap` returns after it. An exception that it raises
                is logged and goes no further. It hands the news on and does not call `reap`.
            command: The program and its first arguments, which the control socket's path and the readiness
                descriptor's number follow.
            ready_within: The seconds the process has to say that it serves, its own exit after a failed start
                included.

        Raises:
            FileChannelStartError: The process could not be spawned, did not say that it serves in time, or
                ended its readiness descriptor without saying so. It is killed where it had not exited, and
                reaped, and no descriptor and no thread of the start is left.
            file_channel_process.MalformedFileMapError: `files` is too long for its line. Nothing was started.
        """
        line = file_channel_process.encoded(files)
        deadline = time.monotonic() + ready_within
        ready, childs_ready = os.pipe()
        try:
            try:
                child = subprocess.Popen(  # noqa: S603 - the worker's own interpreter and module, or a caller's
                    [*command, '--control', os.fspath(control), '--ready-fd', str(childs_ready)],
                    stdin=subprocess.PIPE,
                    bufsize=0,
                    pass_fds=(childs_ready,),
                    close_fds=True,
                    cwd='/',
                    env=dict(environment),
                )
            except OSError as error:
                raise FileChannelStartError(
                    f"the file channel's process could not be spawned ({type(error).__name__})", None
                ) from error
            finally:
                os.close(childs_ready)
            return cls._watched_once_ready(child, line, ready, deadline, died)
        finally:
            os.close(ready)

    @classmethod
    def _watched_once_ready(
        cls,
        child: subprocess.Popen[bytes],
        line: bytes,
        ready: int,
        deadline: float,
        died: Callable[[FileChannelDiedError], None],
    ) -> Self:
        """Give `child` the map's `line` and wait for it to say that it serves, or kill and reap it.

        Raises:
            FileChannelStartError: As `started` raises it.
        """
        assert child.stdin is not None  # noqa: S101 - `started` asks for the pipe
        writer = _MapWriter(child.stdin, line)
        try:
            # On a thread: the line can be longer than a pipe holds, and the process reads when it has started.
            writer.start()
            failure = _failure_to_serve(child, writer, ready, deadline)
            if failure is None:
                process = cls(child, died)
                process._waiter.start()
                return process
        except BaseException:
            _abandoned(child, writer)
            raise
        killed = child.poll() is None
        status = _abandoned(child, writer)
        raise FileChannelStartError(
            f"the file channel's process {failure}, and {'was killed' if killed else how_it_ended(status)}", status
        )

    @property
    def pid(self) -> int:
        """The process's id, which names it for as long as it has not been reaped."""
        return self._child.pid

    def wait(self) -> int | StatusUnknown:
        """Wait for the process's exit, however long it takes, and give its status as `reap` gives it."""
        with self._recorded:
            return self._status_once_recorded()

    def stop(self) -> None:
        """Ask the process to stop, by the end of its standard input. A second call does nothing.

        No call of `died` is made for an exit that is found after this returns. A call for an exit that was
        found before it can be in progress, or about to start, when this returns.
        """
        with self._lock:
            self._stop_asked = True
            assert self._child.stdin is not None  # noqa: S101 - `started` asks for the pipe
            self._child.stdin.close()

    def reap(self, within: float = STOP_WITHIN_S) -> int | StatusUnknown:
        """Ask the process to stop if nothing has, wait for its exit, and kill it if it takes longer than `within`.

        This returns only after the thread that waits for the exit has ended, and with it any call of `died`.

        The kill at `within` is what bounds a stop: the process bounds none of its own. A stop ends the launches
        in progress and exports their spans, and at the interpreter's exit the shutdown of the trace pipeline
        waits for its export thread, behind each export in flight. Measured in the worker's image with an
        exporter that takes its whole 10 s for every export, a stop took 0.1 s with no launch in progress,
        10.0 s with one, and 20.1 s with two and with three.

        The kill is sent under the lock the process is reaped under, and only while no exit is recorded: the
        process is then running or not yet reaped, and either way the number the signal goes to is its own.

        Returns:
            The process's exit status, or the negative of the number of the signal that ended it, which is that
            of the kill where the process outlasted the wait. `StatusUnknown` where something else in the worker
            had reaped the process, which is then sent no kill.
        """
        self.stop()
        with self._recorded:
            if not self._recorded.wait_for(self._is_recorded, within):
                os.kill(self._child.pid, signal.SIGKILL)
            status = self._status_once_recorded()
        self._waiter.join()
        return status

    def _is_recorded(self) -> bool:
        return self._status is not None

    def _status_once_recorded(self) -> int | StatusUnknown:
        """Wait until the exit's status is recorded, and give it. The caller holds the lock."""
        self._recorded.wait_for(self._is_recorded)
        assert self._status is not None  # noqa: S101 - what the wait above ends on
        return self._status

    def _await_exit(self) -> None:
        """Wait for the exit, reap the process and record its status, and tell of an exit that nothing asked for.

        The wait is `os.waitid` with ``WNOWAIT``, which leaves the process unreaped and so with its number.
        `Popen.wait` reaps inside its wait, where no lock of this object is held: between that reaping and the
        recording of the status here, a kill would go to a number that the system may have given to another
        process.

        The status is the one that wait saw. `Popen.wait` then reaps the process, and its answer is not read:
        where something else in the worker reaped the process between the two, it answers 0.

        The wait raises `ChildProcessError` where something else in the worker has reaped the process before it.
        That is recorded as an exit of unknown status, and told like any other exit that nothing asked for.
        """
        status: int | StatusUnknown
        try:
            seen = os.waitid(os.P_PID, self._child.pid, os.WEXITED | os.WNOWAIT)
        except ChildProcessError:
            _logger.error(
                "the file channel's process was reaped by something else in the worker, so its exit status is not known"
            )
            status = StatusUnknown.REAPED_ELSEWHERE
        else:
            assert seen is not None  # noqa: S101 - the wait blocks until the process has exited
            status = seen.si_status if seen.si_code == os.CLD_EXITED else -seen.si_status
        with self._recorded:
            if not isinstance(status, StatusUnknown):
                self._child.wait()
            self._status = status
            asked = self._stop_asked
            self._recorded.notify_all()
        if asked:
            return
        try:
            self._died(FileChannelDiedError(status))
        except Exception:
            _logger.exception("the call that tells of the exit of the file channel's process raised")


class _MapWriter:
    """Writes the file map's line to the process's standard input, on a thread, and leaves the input open."""

    def __init__(self, pipe: IO[bytes], line: bytes) -> None:
        self._pipe = pipe
        self._line = line
        self._failed = False
        self._thread = threading.Thread(target=self._write, name='file-channel-map', daemon=True)

    def start(self) -> None:
        """Start to write.

        Raises:
            RuntimeError: The thread could not be started.
        """
        self._thread.start()

    def wrote_all_within(self, seconds: float) -> bool:
        """Wait for the writing to end, for up to `seconds`, and say whether it has written the whole line."""
        self._thread.join(seconds)
        return not self._thread.is_alive() and not self._failed

    def end(self) -> None:
        """Wait for the writing to end, which it does once the pipe has no reader left."""
        if self._thread.ident is not None:
            self._thread.join()

    def _write(self) -> None:
        rest = memoryview(self._line)
        try:
            while rest:
                rest = rest[self._pipe.write(rest) :]
        except OSError:
            # The process went away before it had read the line, which the wait for its readiness finds too.
            self._failed = True


def _failure_to_serve(child: subprocess.Popen[bytes], writer: _MapWriter, ready: int, deadline: float) -> str | None:
    """Wait until `child` says that it serves, and give `None`, or what it did instead by `deadline`."""
    said = _said(ready, deadline)
    if said is None:
        return 'did not say that it serves in time'
    if said != file_channel_process.READY:
        # A process that failed to start exits by itself, with a status that says more than a kill's.
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=max(deadline - time.monotonic(), 0))
        return 'ended its readiness descriptor without saying that it serves'
    if not writer.wrote_all_within(max(deadline - time.monotonic(), 0)):
        return 'said that it serves and had not read the file map'
    return None


def _said(ready: int, deadline: float) -> bytes | None:
    """What a process wrote to its readiness descriptor, up to the length of the line that says it serves.

    Returns:
        The bytes, which are fewer than the line's where the descriptor ended first, or `None` where `deadline`
        passed first.
    """
    waiting = select.poll()
    waiting.register(ready, select.POLLIN)
    said = b''
    while len(said) < len(file_channel_process.READY):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not waiting.poll(remaining * 1000):
            return None
        piece = os.read(ready, len(file_channel_process.READY) - len(said))
        if not piece:
            break
        said += piece
    return said


def _abandoned(child: subprocess.Popen[bytes], writer: _MapWriter) -> int:
    """Kill `child` where it has not exited, reap it, and end what the start holds of it: its exit's status."""
    # Nothing else waits for this child yet, so its number is its own until the wait below.
    if child.poll() is None:
        child.kill()
    status = child.wait()
    writer.end()
    assert child.stdin is not None  # noqa: S101 - `started` asks for the pipe
    child.stdin.close()
    return status


def how_it_ended(status: int | StatusUnknown) -> str:
    """How a process with `status` ended, as the rest of a sentence about it."""
    if isinstance(status, StatusUnknown):
        return 'ended with an unknown status (something else in the worker reaped it)'
    return f'exited with status {status}' if status >= 0 else f'was ended by signal {-status}'
