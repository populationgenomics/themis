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
runs the launch's program in a callable a test gives it. All of these run on every platform the suite runs on.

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

import postern
import pytest
from opentelemetry import trace
from postern import forward

from themis.services.sandbox_worker import file_channel, launch_serving


def handed_over(*, port: int = 0, token: bytes = b'') -> tuple[forward.Handoff, socket.socket]:
    """Open a listener on this machine's loopback and give it as a handler receives a launch's listener.

    Args:
        port: The port to listen on; 0 has the system choose one.
        token: The token the launch was given, which its hand-over carries.

    Returns:
        The hand-over, which the caller owns, and the launch's end of its control connection, whose close is the
        launch's end.
    """
    listener = socket.create_server(('127.0.0.1', port))
    try:
        # A handler receives its listener non-blocking (`forward.Handoff.listener`).
        listener.setblocking(False)
        of_the_launch, of_the_handler = socket.socketpair()
    except BaseException:
        listener.close()
        raise
    return forward.Handoff(file_channel.GUEST_PORT, listener, of_the_handler, token), of_the_launch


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
            port: The loopback port of each launch's listener; 0 has the system choose one for each.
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
        """Run a launch's program on this machine, between its hand-over and the close of its control connection."""
        del timeout, max_output
        self.launches.append(argv)
        self.tokens.append(launch_token)
        if not self.hands_over:
            return self._program(argv, self._port)
        handoff, of_the_launch = handed_over(port=self._port, token=launch_token)
        # postern closes the launch's control connection when the launch has ended, however it ended.
        with of_the_launch:
            port = handoff.listener.getsockname()[1]
            self._handler.take(handoff)
            if self.start_error is not None:
                raise self.start_error
            return self._program(argv, port)

    def close(self) -> None:
        self.closed = True
