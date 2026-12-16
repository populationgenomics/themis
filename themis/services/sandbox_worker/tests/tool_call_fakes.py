"""Guest launches that a test runs by hand, for the tests of the worker's tool calls.

A tool call is one launch of a guest (`guest_launch`), and what the worker does with a call depends on when its
launch prints, is killed and exits. `Starter` stands in for the sandbox that the launches start in. Every start
records the launch's argv and makes a `Process`, and the test then runs that process itself: it feeds the output
with `Process.write`, ends the process with `Process.exit`, and waits on `Process.killed` where the worker has
to kill it. A killed process exits with `KILLED` at once, unless the test holds its exit (`Process.hold_exit`).

`Starter.launch` gives the process of a launch once that launch has started. A `Starter` that is given a script
runs every launch without the test: the script is called with the new process before the start returns, and what
it raises is raised out of the start. `shim_answers` and `file_tool_answers` write what the shell shim
(``guest/shell.py``) and the file tools' entry point (``guest/file_tool.py``) write, the start line on stderr
included, and they take the names of the members from those two programs.

Nothing here waits without a bound. A process that is read and never ended, and a launch that never starts, fail
the test after `WAIT_S` seconds.

`Cancel` is the request to cancel a call, and it also tells a test when its call waits for a place among the
guests. `Guest` records the deadline that each launch was given, and can replace it with a short one that comes
within a test. `guests` builds what `tool_calls.ToolCalls` launches through from two starters.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import json
import pathlib
import queue
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import override

from themis.services.sandbox_worker import guest_launch, launch_gate, tool, tool_calls
from themis.services.sandbox_worker.guest import file_tool as guest_file_tool
from themis.services.sandbox_worker.guest import shell as guest_shell

STDOUT = 'stdout'
STDERR = 'stderr'
# What a killed launch exits with: the launcher's status for SIGKILL.
KILLED = -9
# How long a wait for the test's next step, or for the worker's, lasts before it fails the test.
WAIT_S = 10.0
# The commands that run the two guest programs, where no launch runs them.
SHIM = ('python3', '-I', '/themis/agent/shell.py')
FILE_TOOL = ('python3', '-I', '/themis/agent/file_tool.py')
# What a guest program says of a start that took 0.25 s and a run that took 1.5 s.
TIMINGS = {'startup_s': 0.25, 'run_s': 1.5}

Script = Callable[['Process'], None]


class Process:
    """A started guest that prints and exits when the test says so.

    Attributes:
        killed: Set when the worker kills the process.
        closed: Whether the worker released the process, which it may do only after the process's exit.
    """

    def __init__(self) -> None:
        """Start with both pipes open and nothing printed."""
        self._chunks: queue.Queue[tuple[str, bytes] | None] = queue.Queue()
        self._lock = threading.Lock()
        self._exited = threading.Event()
        self._status = 0
        self._held = False
        self.killed = threading.Event()
        self.closed = False

    @property
    def exited(self) -> bool:
        """Whether the process has exited."""
        return self._exited.is_set()

    def write(self, data: bytes, *, stream: str = STDOUT) -> None:
        """Print `data` as one chunk of `stream`, `STDOUT` or `STDERR`."""
        self._chunks.put((stream, data))

    def exit(self, status: int) -> None:
        """Close both pipes and exit with `status`. An exit after the first one changes nothing."""
        with self._lock:
            if self._exited.is_set():
                return
            self._status = status
            self._chunks.put(None)
            self._exited.set()

    def hold_exit(self) -> None:
        """Keep the process running when it is killed, until the test calls `exit`."""
        self._held = True

    def output(self) -> Iterator[tuple[str, bytes]]:
        """What `guest_launch.Launch` reads: each chunk as the test writes it, until the process exits."""
        while True:
            try:
                chunk = self._chunks.get(timeout=WAIT_S)
            except queue.Empty:
                raise AssertionError('the output of a launch was read, and the test never ended the launch') from None
            if chunk is None:
                return
            yield chunk

    def kill(self) -> None:
        """What the worker calls to end the launch."""
        self.killed.set()
        if not self._held:
            self.exit(KILLED)

    def wait(self, timeout: float | None = None) -> int:
        """The exit status, once the process has exited.

        Raises:
            subprocess.TimeoutExpired: The process did not exit within `timeout` seconds.
            AssertionError: No timeout was given and the test never let the process exit.
        """
        if self._exited.wait(WAIT_S if timeout is None else timeout):
            return self._status
        if timeout is None:
            raise AssertionError("a launch's exit was waited for, and the test never let the launch exit")
        raise subprocess.TimeoutExpired(['a-guest'], timeout)

    def close(self) -> None:
        """What the worker calls to release the launch."""
        if not self._exited.is_set():
            raise AssertionError('a launch was released before its process had exited')
        self.closed = True


class Starter:
    """Stands in for the sandbox that launches start in, and keeps each launch for the test.

    Attributes:
        argvs: The argv of every start that was asked for, in order, those that raised included.
        most_at_once: The most launches that were running at the same moment.
    """

    def __init__(self, script: Script | None = None) -> None:
        """Start launches that the test runs, or that `script` runs.

        Args:
            script: Called with each new process before its start returns. What it raises is raised out of
                the start, and that launch then never started.
        """
        self._script = script
        self._changed = threading.Condition()
        self._processes: list[Process] = []
        self.argvs: list[list[str]] = []
        self.most_at_once = 0

    def start(self, argv: list[str]) -> Process:
        """What `guest_launch.Guest` calls to start a launch."""
        process = Process()
        with self._changed:
            self.argvs.append(argv)
        if self._script is not None:
            self._script(process)
        with self._changed:
            self._processes.append(process)
            running = sum(1 for started in self._processes if not started.exited)
            self.most_at_once = max(self.most_at_once, running)
            self._changed.notify_all()
        return process

    def has_started(self, count: int, *, within: float = WAIT_S) -> bool:
        """Whether `count` launches have started, waiting at most `within` seconds for them."""
        with self._changed:
            return self._changed.wait_for(lambda: len(self._processes) >= count, within)

    def launch(self, index: int) -> Process:
        """The process of the launch that started as number `index`, counted from 0, once it has started.

        Raises:
            AssertionError: Fewer launches than that started within `WAIT_S` seconds.
        """
        if not self.has_started(index + 1):
            raise AssertionError(f'launch {index} never started: {len(self._processes)} launches did')
        return self._processes[index]


def piece_line(data: bytes, *, skipped: tool.Skipped | None = None) -> bytes:
    """The line of the shim's stdout that passes on `data`, a piece of the command's output."""
    members: dict[str, object] = {guest_shell.DATA: base64.b64encode(data).decode('ascii')}
    if skipped is not None:
        members[guest_shell.SKIPPED] = dataclasses.asdict(skipped)
    return json.dumps(members).encode('ascii') + b'\n'


def reply_line(output: str, *, status: int = 0, killed: bool = False) -> bytes:
    """The last line of the shim's stdout for a command that ended with `status` and the model's text `output`.

    With `killed`, the line is that of a command that the shim killed at its time limit.
    """
    reply: guest_shell.Reply = {'exit': status, 'output': output}
    if killed:
        reply['killed'] = True
    return json.dumps({**reply, guest_shell.TIMINGS: TIMINGS}).encode('ascii') + b'\n'


def shim_started(process: Process) -> None:
    """Write what the shim writes to stderr just before it starts the command."""
    process.write(guest_shell.STARTED.encode('utf-8'), stream=STDERR)


def shim_answers(
    process: Process, output: str, *, status: int = 0, killed: bool = False, pieces: Sequence[bytes] = ()
) -> None:
    """Run `process` to its end as the shim runs a command that ended with `status`.

    Args:
        process: The launch.
        output: The text for the model.
        status: The command's exit status. The shim itself exits 0 whatever this is.
        killed: Whether the shim killed the command at its time limit.
        pieces: Pieces of the command's output, each passed on in a line of its own before the reply.
    """
    shim_started(process)
    for piece in pieces:
        process.write(piece_line(piece))
    process.write(reply_line(output, status=status, killed=killed))
    process.exit(0)


def file_tool_started(process: Process) -> None:
    """Write what the file tools' entry point writes to stderr just before it runs a tool."""
    process.write(guest_file_tool.STARTED.encode('utf-8'), stream=STDERR)


def file_tool_answers(process: Process, reply: Mapping[str, object]) -> None:
    """Run `process` to its end as the file tools' entry point runs a tool.

    Args:
        process: The launch.
        reply: The reply without its timings: ``{'content': ...}`` for what the tool returned, or
            ``{'error': ...}`` for what it raised.
    """
    file_tool_started(process)
    process.write(json.dumps({**reply, guest_file_tool.TIMINGS: TIMINGS}).encode('utf-8'))
    process.exit(0)


class Cancel(guest_launch.Cancel):
    """A request to cancel a call that also tells when the call waits for a place.

    Attributes:
        queued: Set once the call is in the worker's queue.
    """

    def __init__(self) -> None:
        """Hold a request that was not made."""
        super().__init__()
        self.queued = threading.Event()

    @property
    @override
    def is_set(self) -> bool:
        # `tool_calls.GuestSlots.acquire` reads this under its lock, after it queued the call, before each wait.
        self.queued.set()
        return super().is_set


@dataclasses.dataclass(frozen=True)
class Guest(guest_launch.Guest):
    """A guest that records the deadline of each launch.

    Attributes:
        timeouts: The deadline that each launch was asked for, in seconds, in the order of the launches.
        deadline_s: Where set, the deadline that every launch gets in place of the one asked for, so that a
            test can let a launch reach it.
    """

    timeouts: list[float] = dataclasses.field(default_factory=list)
    deadline_s: float | None = None

    @contextlib.contextmanager
    @override
    def launched(
        self, argv: list[str], *, timeout: float, cancel: guest_launch.Cancel
    ) -> Iterator[guest_launch.Running]:
        self.timeouts.append(timeout)
        given = timeout if self.deadline_s is None else self.deadline_s
        with super().launched(argv, timeout=given, cancel=cancel) as running:
            yield running


def guests(
    requests: pathlib.Path, *, shell: Starter, files: Starter, gate: launch_gate.LaunchGate | None = None
) -> tool_calls.Guests:
    """What `tool_calls.ToolCalls` launches through: `shell` runs `SHIM`, and `files` runs `FILE_TOOL`.

    Args:
        requests: An empty directory for the file tools' request files.
        shell: Starts the launches of ``shell`` calls.
        files: Starts the launches of the file tools' calls.
        gate: The check in front of every launch, or None for an execution without one.
    """
    return tool_calls.Guests(
        shell=guest_launch.Guest(shell, gate),
        shim=SHIM,
        files=guest_launch.Guest(files, gate),
        file_tool=FILE_TOOL,
        requests=requests,
    )
