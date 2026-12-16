"""Stand-ins for a started guest and for what starts one, where a test states how a launch goes.

`FakeProcess` is what `guest_launch.Launch` uses of a `postern.Process`: it prints the chunks a test gives it and
then exits with a stated status, or runs until it is killed. `FakeStarter` is the sandbox that `guest_launch.Guest`
starts launches in. Neither starts a process, so a test of a deadline or of a cancellation waits for nothing but
the kill itself.
"""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Iterator, Sequence

from opentelemetry import trace

# What a process that was killed exits with: the launcher's status for SIGKILL.
KILLED = -9
# How long a process that runs until its kill waits for the kill before it fails the test.
_WAIT_S = 10.0


class FakeProcess:
    """A started guest that prints what a test gives it.

    Attributes:
        killed: Set by the first kill.
        kills: How many times the process was killed.
        closed: Whether the process was closed.
    """

    def __init__(self, chunks: Sequence[tuple[str, bytes]] = (), *, returncode: int | None = 0) -> None:
        """Print `chunks` in their order, each from the stream it names, ``stdout`` or ``stderr``.

        Args:
            chunks: What the process prints.
            returncode: The status the process exits with once it has printed. None for a process that keeps its
                output open until it is killed and exits with `KILLED` then.
        """
        self._chunks = list(chunks)
        self._returncode = returncode
        self._waited = False
        self.killed = threading.Event()
        self.kills = 0
        self.closed = False

    def output(self) -> Iterator[tuple[str, bytes]]:
        yield from self._chunks
        if self._returncode is None and not self.killed.wait(_WAIT_S):
            raise AssertionError('the process was read to its end and nothing killed it')

    def kill(self) -> None:
        self.kills += 1
        self.killed.set()

    def wait(self, timeout: float | None = None) -> int:
        if self._returncode is None and not self.killed.wait(_WAIT_S if timeout is None else timeout):
            raise subprocess.TimeoutExpired(['a-guest'], _WAIT_S if timeout is None else timeout)
        self._waited = True
        return KILLED if self._returncode is None else self._returncode

    def close(self) -> None:
        if not self._waited:
            raise AssertionError('the process was closed before its exit was waited for')
        self.closed = True


class FakeStarter:
    """Stands in for the sandbox that launches start in: each start gives the next of the processes it holds.

    Attributes:
        started: The argv of each launch, in the order of the starts.
        spans: The context of the span in progress at each start.
    """

    def __init__(self, *processes: FakeProcess, error: Exception | None = None) -> None:
        """Hold `processes` for the starts to come, or raise `error` out of every start.

        A start past the last process fails the test.
        """
        self._processes = list(processes)
        self._error = error
        self.started: list[list[str]] = []
        self.spans: list[trace.SpanContext] = []

    def start(self, argv: list[str]) -> FakeProcess:
        self.started.append(argv)
        self.spans.append(trace.get_current_span().get_span_context())
        if self._error is not None:
            raise self._error
        if not self._processes:
            raise AssertionError(f'a launch was started that the test gave no process for: {argv}')
        return self._processes.pop(0)
