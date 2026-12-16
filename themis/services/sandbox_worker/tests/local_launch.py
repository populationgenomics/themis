"""postern's part of a launch that has the file channel's port, done on this machine without a guest.

For a launch of a sandbox with the port forward, postern opens a listening socket in the guest's network namespace,
hands it over at the forward's control socket, and closes the launch's control connection when the launch has ended.
Here the listening socket is an ordinary one on this machine's loopback, so a test's own process is the reader.
What only a real guest shows, a listener opened inside a guest's namespace from outside it, is
`test_session_integration.py`'s and `test_guest_reads.py`'s to show.

`handed_over` gives what the handler at the control socket receives, a `forward.Handoff`, built from the listener
and one end of a socket pair, with no control socket: the other end is the launch's, and its close is the launch's
end. `start` and `launched` are such a launch, served by a file channel, and `dialled_before_the_taking_fails` is a
connection to one whose channel fails to take it. `LocalSandbox` stands in for the
`postern.Sandbox` that `channel_sandbox.ChannelSandbox` launches through: each of its launches gives such a
hand-over to a `launch_serving.Launches`, which is what the file channel's process gives each hand-over to, and
runs the launch's program in a callable a test gives it. A launch that it starts and does not wait for is a
`LocalProcess`. All of these run on every platform the suite runs on.

A guest's port is its own, and this machine's loopback is every launch's. A test that states the port before a
launch exists, as a number in a command, gives every launch of a `LocalSandbox` that one port. Two things then
hold that a guest needs neither. The port is held for as long as the sandbox launches (`loopback.held_port`), so
no other process is given it between two launches. And a launch ends only once its handler has closed the
launch's listener, which a handler does on a thread of its own after the launch's end, so the next launch's
listener is opened on a port that nothing listens on.

A control socket itself is an `AF_UNIX` socket of the type `SOCK_SEQPACKET`, which macOS does not have. A test
that binds one, at a `control_path`, takes the `seqpacket` fixture.
"""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
import queue
import shutil
import socket
import tempfile
import threading
from collections.abc import Callable, Iterator
from typing import override

import postern
import pytest
from opentelemetry import trace
from postern import forward

from themis.services.sandbox_worker import file_channel, launch_serving

# How long a handler may take to close a launch's listener after the launch's end. The file channel bounds its own
# closing of a launch at twice its grace for the launch's connections, which is 10 s.
_LISTENER_CLOSED_WITHIN_S = 30.0


class _Listener(socket.socket):
    """A launch's listener, which says when it was closed: its handler closes it, on a thread of the handler's."""

    def __init__(self) -> None:
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.closed = threading.Event()

    @override
    def close(self) -> None:
        super().close()
        self.closed.set()


def _listening(port: int) -> _Listener:
    """A listener on `port` of this machine's loopback, as a handler receives one."""
    listener = _Listener()
    try:
        # As `socket.create_server` sets it, so a port that is held for its launches is listened on again.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen()
        # A handler receives its listener non-blocking (`forward.Handoff.listener`).
        listener.setblocking(False)
    except BaseException:
        listener.close()
        raise
    return listener


def _handed_over(listener: socket.socket, token: bytes) -> tuple[forward.Handoff, socket.socket]:
    try:
        of_the_launch, of_the_handler = socket.socketpair()
    except BaseException:
        listener.close()
        raise
    return forward.Handoff(file_channel.GUEST_PORT, listener, of_the_handler, token), of_the_launch


# What a launch that was killed before its program ran exits with: the launcher's status for SIGKILL.
KILLED = -9


def handed_over(*, port: int = 0, token: bytes = b'') -> tuple[forward.Handoff, socket.socket]:
    """Open a listener on this machine's loopback and give it as a handler receives a launch's listener.

    Args:
        port: The port to listen on; 0 has the system choose one.
        token: The token the launch was given, which its hand-over carries.

    Returns:
        The hand-over, which the caller owns, and the launch's end of its control connection, whose close is the
        launch's end.
    """
    return _handed_over(_listening(port), token)


@contextlib.contextmanager
def control_path() -> Iterator[pathlib.Path]:
    """A path for a control socket, short enough for one: pytest's own temporary paths can be too long."""
    directory = pathlib.Path(tempfile.mkdtemp(prefix='forward-', dir='/tmp'))
    try:
        yield directory / 'control.sock'
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@dataclasses.dataclass
class Launch:
    """One launch that a file channel serves, with this machine's loopback in the place of the guest's.

    Attributes:
        port: The loopback port the launch's listener is on.
        served: The channel's serving of the launch.
    """

    port: int
    served: file_channel.ServedLaunch
    _control: socket.socket

    def finish(self) -> None:
        """End the launch as postern does: its control connection closes, and nothing tells the channel besides."""
        self._control.close()

    def end(self) -> file_channel.Counts:
        """End the launch, wait for the channel to have closed what it took of it, and give what it was served."""
        self.finish()
        return self.served.end()


def start(channel: file_channel.FileChannel, *, port: int = 0, ended: file_channel.Ended | None = None) -> Launch:
    """Start a launch that `channel` serves, which the caller ends.

    Args:
        channel: Serves the launch.
        port: The loopback port of the launch's listener; 0 has the system choose one.
        ended: What the channel calls once the serving of the launch has ended.
    """
    handoff, control = handed_over(port=port)
    try:
        return Launch(handoff.listener.getsockname()[1], channel.serve(handoff, ended=ended), control)
    except BaseException:
        control.close()
        raise


@contextlib.contextmanager
def launched(channel: file_channel.FileChannel, *, port: int = 0) -> Iterator[Launch]:
    """A launch that `channel` serves for the block, and that ends with it."""
    launch = start(channel, port=port)
    try:
        yield launch
    finally:
        launch.end()


@contextlib.contextmanager
def dialled_before_the_taking_fails(
    monkeypatch: pytest.MonkeyPatch, port: int, fault: BaseException, *, timeout: float
) -> Iterator[socket.socket]:
    """A connection to a launch's port for the block, in which the launch's taking of a connection fails with `fault`.

    The taking waits for the dial to have returned and fails then. The channel closes the launch's listener at the
    fault, which resets a connection that still waits on the listener, and a dial that has not returned by then
    fails with that reset.

    Args:
        monkeypatch: Replaces the taking for the block.
        port: The loopback port of the launch's listener.
        fault: What the taking fails with.
        timeout: The seconds the dial may take, which is the connection's timeout as well.
    """
    dialled = threading.Event()

    def failing(launch: file_channel.ServedLaunch) -> socket.socket | None:
        del launch
        dialled.wait()
        raise fault

    with monkeypatch.context() as patch:
        patch.setattr(file_channel.ServedLaunch, '_accepted', failing)
        try:
            connection = socket.create_connection(('127.0.0.1', port), timeout=timeout)
        finally:
            # Where the dial failed as well, so the channel's thread does not wait for ever.
            dialled.set()
        with connection:
            yield connection


class SpansEnded:
    """Stands in for the flush that a `launch_serving.Launches` is given, and says when a launch's span has ended.

    The launches call their flush once for each launch that has a span, after the span has ended, on a thread of
    that launch. A launch's span ends after the launch does, so a test waits here before it reads the span.
    """

    def __init__(self) -> None:
        self._ended: queue.SimpleQueue[None] = queue.SimpleQueue()

    def __call__(self) -> None:
        self._ended.put(None)

    def wait(self, timeout: float) -> None:
        """Wait for the span of one more launch to have ended.

        Raises:
            queue.Empty: None ended within `timeout` seconds.
        """
        self._ended.get(timeout=timeout)


def launches_of(channel: file_channel.FileChannel) -> tuple[launch_serving.Launches, SpansEnded]:
    """The launches that `channel` serves as the file channel's process serves them, and their spans' ends.

    The launches own the channel from here on: closing them closes it.
    """
    spans_ended = SpansEnded()
    return launch_serving.Launches(channel, tracer=trace.get_tracer(__name__), flush=spans_ended), spans_ended


class LocalProcess:
    """A launch that `LocalSandbox.start` started: what a `postern.Process` gives of one, on this machine.

    The launch's program runs when the launch's output is first read or its exit is first waited for, on the
    thread that does so. A launch that was killed before then runs no program and exits with `KILLED`. Closing the
    process closes the launch's control connection, as postern closes it when the launch has ended.

    Attributes:
        killed: Whether the launch was killed.
    """

    def __init__(
        self,
        program: Callable[[], postern.ProcResult],
        of_the_launch: socket.socket | None,
        listener_closed: threading.Event | None = None,
    ) -> None:
        """Hold a launch that runs `program`.

        Args:
            program: Runs the launch's program and gives what it printed and its exit status.
            of_the_launch: The launch's end of its control connection, or None for a launch that handed
                nothing over.
            listener_closed: Set once the handler has closed the launch's listener, for a launch on a port of the
                caller's, whose close waits for it so that the next launch can listen there. None otherwise.
        """
        self._program = program
        self._of_the_launch = of_the_launch
        self._listener_closed = listener_closed
        self._result: postern.ProcResult | None = None
        self.killed = False

    def _ran(self) -> postern.ProcResult:
        if self._result is None:
            self._result = postern.ProcResult(KILLED, '', '') if self.killed else self._program()
        return self._result

    def output(self) -> Iterator[tuple[str, bytes]]:
        """What the program printed, its stdout before its stderr, each as one chunk."""
        result = self._ran()
        if result.stdout:
            yield 'stdout', result.stdout.encode('utf-8')
        if result.stderr:
            yield 'stderr', result.stderr.encode('utf-8')

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return self._ran().returncode

    def close(self) -> None:
        """End the launch, as postern does when it closes one.

        Raises:
            RuntimeError: The launch is on a port of the caller's, and the handler had not closed its listener
                `_LISTENER_CLOSED_WITHIN_S` seconds after the launch's end.
        """
        if self._of_the_launch is not None:
            self._of_the_launch.close()
        if self._listener_closed is not None and not self._listener_closed.wait(_LISTENER_CLOSED_WITHIN_S):
            raise RuntimeError(
                f"the handler had not closed a launch's listener {_LISTENER_CLOSED_WITHIN_S:g} s after the launch's "
                'end, so the next launch cannot listen on its port'
            )


class LocalSandbox:
    """Stands in for a `postern.Sandbox` built with the file channel's port forward: a launch runs on this machine.

    Attributes:
        workspace: What the sandbox gives as its workspace.
        launches: What each launch was asked to run.
        tokens: The token each launch was given.
        hands_over: Whether a launch hands a listener over. Without one it stands for a guest that bubblewrap
            could not set up, for which postern hands nothing over and whose launch still runs to its end.
        start_error: What a launch raises once it has handed its listener over, before its program runs; `None`
            for a launch that starts.
        closed: Whether the sandbox was closed.
    """

    def __init__(
        self,
        handler: launch_serving.Launches,
        program: Callable[[list[str], int], postern.ProcResult],
        *,
        port: int = 0,
        workspace: pathlib.Path = pathlib.Path('/workspace'),
    ) -> None:
        """Launch with `handler` in the place of the file channel's process.

        Args:
            handler: Takes each launch's hand-over, as the process's own launches take it from the control socket.
            program: Runs a launch's program: its arguments are the launch's argv and the loopback port its
                listener is on.
            port: The loopback port of each launch's listener; 0 has the system choose one for each. A port that
                is given here is every launch's, so the caller holds it for as long as the sandbox launches
                (`loopback.held_port`), and `run` returns only once the handler has closed its launch's listener.
            workspace: What the sandbox gives as its workspace.
        """
        self._handler = handler
        self._program = program
        self._port = port
        self.workspace = workspace
        self.launches: list[list[str]] = []
        self.tokens: list[bytes] = []
        self.hands_over = True
        self.start_error: Exception | None = None
        self.closed = False

    def run(
        self, argv: list[str], *, timeout: float = 60, max_output: int | None = None, launch_token: bytes = b''
    ) -> postern.ProcResult:
        """Run a launch's program on this machine, between its hand-over and the close of its control connection.

        Raises:
            RuntimeError: The sandbox launches on a port of the caller's, and the handler had not closed the
                launch's listener `_LISTENER_CLOSED_WITHIN_S` seconds after the launch's end.
        """
        del timeout, max_output
        self.launches.append(argv)
        self.tokens.append(launch_token)
        if not self.hands_over:
            return self._program(argv, self._port)
        listener = _listening(self._port)
        handoff, of_the_launch = _handed_over(listener, launch_token)
        try:
            # postern closes the launch's control connection when the launch has ended, however it ended.
            with of_the_launch:
                port = listener.getsockname()[1]
                self._handler.take(handoff)
                if self.start_error is not None:
                    raise self.start_error
                return self._program(argv, port)
        finally:
            if self._port and not listener.closed.wait(_LISTENER_CLOSED_WITHIN_S):
                raise RuntimeError(
                    f'the handler had not closed the listener of a launch on port {self._port} '
                    f"{_LISTENER_CLOSED_WITHIN_S:g} s after the launch's end, so the next launch cannot listen there"
                )

    def start(self, argv: list[str], *, launch_token: bytes = b'') -> LocalProcess:
        """Start a launch as `run` runs one and return at once. The launch ends when its process is closed."""
        self.launches.append(argv)
        self.tokens.append(launch_token)
        if not self.hands_over:
            process = LocalProcess(lambda: self._program(argv, self._port), None)
        else:
            listener = _listening(self._port)
            handoff, of_the_launch = _handed_over(listener, launch_token)
            try:
                port = listener.getsockname()[1]
                self._handler.take(handoff)
                if self.start_error is not None:
                    raise self.start_error
            except BaseException:
                of_the_launch.close()
                raise
            process = LocalProcess(
                lambda: self._program(argv, port), of_the_launch, listener.closed if self._port else None
            )
        return process

    def close(self) -> None:
        self.closed = True
