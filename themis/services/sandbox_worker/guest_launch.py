"""One launch that serves the agent: started behind the gate, read while it runs, ended at its deadline or on request.

See sandbox-worker.md §"A shell call has a time limit and streams its output" and §"The session is resolved again
before each launch". A tool call is one launch of a fresh guest. `Launch` starts it and gives its output as the
guest writes it, so the worker can pass a command's output on while the command runs. Two things end a launch from
outside: its deadline, and a request to cancel it, which comes when the harness cancels the call or when the
execution ends. Either kills the guest's init, and the kernel ends everything in the guest's process namespace
with it. The launch is over once its process has exited, which `Launch.end` waits for: a guest that is still
writing would race whatever uses ``/workspace`` next.

Every launch is a span, from the spawn of its guest to the guest's exit. The span carries the exit status of the
launch and the size of what it printed, and never what it was asked to run or what it printed. A launch whose
guest can read through the file channel is served by the file channel's process, which records what it served the
launch as a span of its own under this one (`launch_serving`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import threading
from collections.abc import Callable, Iterator
from typing import Protocol

import postern
from opentelemetry import trace

from themis.services.sandbox_worker import launch_gate, span_failure, tool_tracing

# What marks a launch's span failed, by how the launch ended.
TIMED_OUT = 'timed_out'
CANCELLED = 'cancelled'
OUTPUT_TRUNCATED = 'output_truncated'
NONZERO_EXIT = 'nonzero_exit'
# What is kept of a launch's stderr: the start line of its program and, for the log, what bubblewrap or the
# program said of a failure.
_STDERR_KEPT_BYTES = 64 * 1024
_STDOUT = 'stdout'


class NotLaunchedError(Exception):
    """The request to cancel a launch came before the launch was started, so nothing was launched."""


class Process(Protocol):
    """What a launch uses of a started guest: `postern.Process` in the worker."""

    def output(self) -> Iterator[tuple[str, bytes]]: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def close(self) -> None: ...


class Starter(Protocol):
    """What starts a guest and returns at once: `postern.Sandbox`, or `channel_sandbox.ChannelSandbox`."""

    def start(self, argv: list[str]) -> Process: ...


class Cancel:
    """A request to end something, made once from any thread, and what it calls when it is made."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._set = False
        self._watchers: list[Callable[[], None]] = []

    @property
    def is_set(self) -> bool:
        """Whether the request was made."""
        return self._set

    def set(self) -> None:
        """Make the request. Each watcher is called once, on this thread. A second call does nothing."""
        with self._lock:
            if self._set:
                return
            self._set = True
            watchers, self._watchers = self._watchers, []
        for watcher in watchers:
            watcher()

    def watch(self, watcher: Callable[[], None]) -> None:
        """Have `watcher` called when the request is made, or at once where it was made already."""
        with self._lock:
            if not self._set:
                self._watchers.append(watcher)
                return
        watcher()

    def unwatch(self, watcher: Callable[[], None]) -> None:
        """Stop calling `watcher`. A watcher that is not there, or was called already, is left out silently."""
        with self._lock, contextlib.suppress(ValueError):
            self._watchers.remove(watcher)


@dataclasses.dataclass(frozen=True)
class Ended:
    """How a launch ended.

    Attributes:
        returncode: The launch's exit status; negative for a launcher that a signal killed.
        stderr: What the launch wrote to stderr, cut at a bound, decoded with undecodable bytes replaced.
        timed_out: Whether the launch was killed at its deadline.
        cancelled: Whether the launch was killed on a request to cancel it.
    """

    returncode: int
    stderr: str
    timed_out: bool
    cancelled: bool

    def as_result(self, stdout: str = '', *, truncated: bool = False) -> postern.ProcResult:
        """The launch as postern reports a launch that it read whole, for the code that reads one."""
        return postern.ProcResult(
            124 if self.timed_out else self.returncode, stdout, self.stderr, self.timed_out, truncated
        )


class Launch:
    """One launch in progress. `stdout` is read through once, and `end` is called on every way out.

    The deadline counts from the start of the launch. `timed_out` and `cancelled` are set by the thread that
    kills the launch, before the kill, so a reader that sees the output end finds them set.
    """

    def __init__(self, process: Process, *, timeout: float, cancel: Cancel) -> None:
        """Take over `process`, which was just started, and arm its deadline of `timeout` seconds."""
        self._process = process
        self._cancel = cancel
        self._timed_out = False
        self._cancelled = False
        self._stderr = bytearray()
        self._printed = 0
        self._deadline = threading.Timer(timeout, self._expire)
        self._deadline.daemon = True
        self._deadline.start()
        cancel.watch(self._on_cancel)

    def _expire(self) -> None:
        self._timed_out = True
        self._process.kill()

    def _on_cancel(self) -> None:
        self._cancelled = True
        self._process.kill()

    def kill(self) -> None:
        """End the launch now, as one that is neither out of time nor cancelled: its reader gave up on it."""
        self._process.kill()

    def stdout(self) -> Iterator[bytes]:
        """What the guest writes to stdout, as it arrives, until both of its pipes have closed."""
        for stream, chunk in self._process.output():
            self._printed += len(chunk)
            if stream == _STDOUT:
                yield chunk
            else:
                self._stderr += chunk[: _STDERR_KEPT_BYTES - len(self._stderr)]

    def end(self) -> Ended:
        """Wait for the launch's process to exit, release it, and say how it ended.

        A launch whose output was not read to its end is killed first. Blocking, for as long as the guest takes
        to exit, which the deadline bounds.
        """
        try:
            returncode = self._process.wait()
        finally:
            self._deadline.cancel()
            self._cancel.unwatch(self._on_cancel)
            self._process.close()
        return Ended(
            returncode=returncode,
            stderr=bytes(self._stderr).decode('utf-8', 'replace'),
            # A launch that had exited by itself when its deadline or the request came was not ended by either.
            timed_out=self._timed_out and returncode != 0,
            cancelled=self._cancelled and not self._timed_out and returncode != 0,
        )

    @property
    def printed(self) -> int:
        """How many bytes the launch has written to stdout and stderr so far."""
        return self._printed


def _failure(ended: Ended, *, truncated: bool) -> str | None:
    if ended.timed_out:
        return TIMED_OUT
    if ended.cancelled:
        return CANCELLED
    if truncated:
        return OUTPUT_TRUNCATED
    return None if ended.returncode == 0 else NONZERO_EXIT


@dataclasses.dataclass(frozen=True)
class Guest:
    """Where the launches of one tool go: a sandbox, and the gate in front of it where the execution has one.

    Attributes:
        starter: Starts each launch in a fresh guest.
        gate: The check that has to pass before each launch, or None in an execution without one.
    """

    starter: Starter
    gate: launch_gate.LaunchGate | None

    @contextlib.contextmanager
    def launched(self, argv: list[str], *, timeout: float, cancel: Cancel) -> Iterator[Running]:
        """Pass the gate, start `argv` in a fresh guest, and end the launch when the block is left.

        The launch is a span, which is the span in progress inside the block and where the launch starts. The
        block reads the launch's stdout and then calls `Running.end`. A block that is left without that call,
        by an exception or because its reader was closed, kills the launch and waits for its exit.

        Args:
            argv: What the guest runs.
            timeout: postern's deadline for the launch, in seconds from its start.
            cancel: The request that kills the launch when it is made.

        Raises:
            launch_gate.NoLaunchError: The gate did not pass and nothing was launched.
            NotLaunchedError: `cancel` was requested before the launch started, and nothing was launched.
            postern.IsolationError: The launch could not be started, or its port could not be opened.
            ConnectionError: The launch's listener could not be handed over at the control socket.
        """
        if self.gate is not None:
            self.gate.check()
        # The gate can take as long as the auth service takes to answer, and the request may have come meanwhile.
        if cancel.is_set:
            raise NotLaunchedError
        with tool_tracing.step('sandbox.launch') as span:
            process = self.starter.start(argv)
            try:
                launch = Launch(process, timeout=timeout, cancel=cancel)
            except BaseException:
                process.kill()
                process.wait()
                process.close()
                raise
            running = Running(launch, span)
            try:
                yield running
            finally:
                running.abandon()


class Running:
    """A launch inside `Guest.launched`: its stdout, and its end, which the launch's span records."""

    def __init__(self, launch: Launch, span: trace.Span) -> None:
        self._launch = launch
        self._span = span
        self._ended: Ended | None = None

    def stdout(self) -> Iterator[bytes]:
        """What the guest writes to stdout, as it arrives, until both of its pipes have closed."""
        return self._launch.stdout()

    def kill(self) -> None:
        """End the launch now, because its reader gave up on what it printed."""
        self._launch.kill()

    def end(self, *, truncated: bool = False) -> Ended:
        """Wait for the launch's exit and record how it ended on its span. A second call returns the first's answer.

        Args:
            truncated: Whether the reader stopped taking the launch's stdout at its bound.
        """
        if self._ended is None:
            self._ended = self._launch.end()
            self._span.set_attribute(tool_tracing.EXIT_CODE, self._ended.returncode)
            self._span.set_attribute(tool_tracing.LAUNCH_OUTPUT_SIZE, self._launch.printed)
            failure = _failure(self._ended, truncated=truncated)
            if failure is not None:
                span_failure.mark_failed(self._span, failure)
        return self._ended

    def abandon(self) -> None:
        """End a launch that the block did not end: kill it, and wait for its exit."""
        if self._ended is None:
            self._launch.kill()
            self.end()
