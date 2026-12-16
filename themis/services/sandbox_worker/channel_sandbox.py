"""The sandbox the agent's commands run in, whose every launch has the file channel's port.

See family-data.md §"The guest reads its files through a channel that the worker serves". The sandbox is built with
a port forward for the file channel's port (`postern.forward`), which names the control socket that the file
channel's process listens at (`file_channel_process`). For each launch of it, postern holds the guest before its
first program runs, opens a listening socket on the port inside the guest's network namespace from the host, hands
the socket over at the control socket, and then lets the guest run. The process serves the launch from that socket
until postern closes the launch's control connection, which it does when the launch has ended.

A hand-over carries the token that its launch was given, and `ChannelSandbox` gives each launch the token of the
span in progress where the launch starts (`launch_token`). The process reads it and records what it served the
launch as a span under that one, so the worker itself learns nothing of a launch's requests.

postern raises `ConnectionError` out of a launch whose listener it could not hand over, before the guest runs.
That is what a launch meets once the file channel's process is gone, so no launch is checked for the process
beforehand.
"""

from __future__ import annotations

import pathlib
from typing import Protocol

import postern
from postern import forward

from themis.services.sandbox_worker import file_channel, guest_launch, launch_token


class Launchable(Protocol):
    """What of a sandbox `ChannelSandbox` launches through: `postern.Sandbox` in the worker."""

    @property
    def workspace(self) -> pathlib.Path: ...

    def run(
        self, argv: list[str], *, timeout: float = 60, max_output: int | None = None, launch_token: bytes = b''
    ) -> postern.ProcResult: ...

    def start(self, argv: list[str], *, launch_token: bytes = b'') -> guest_launch.Process: ...

    def close(self) -> None: ...


def port_forward(control: pathlib.Path) -> forward.PortForward:
    """The forward a sandbox is built with for its launches to have the file channel's port.

    Args:
        control: The path of the control socket that each launch's listener is handed over at.
    """
    return forward.PortForward(file_channel.GUEST_PORT, control)


class ChannelSandbox:
    """A sandbox whose every launch tells the file channel's process which span it started under."""

    def __init__(self, sandbox: Launchable) -> None:
        """Launch through `sandbox`, which was built with `port_forward`."""
        self._sandbox = sandbox

    @property
    def workspace(self) -> pathlib.Path:
        """The host directory every launch has as its ``/workspace``."""
        return self._sandbox.workspace

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        """Run `argv` in a fresh guest, as `postern.Sandbox.run` does, with the token of the span in progress.

        Raises:
            postern.IsolationError: The launch could not be started, or its port could not be opened.
            ConnectionError: The launch's listener could not be handed over at the control socket.
        """
        return self._sandbox.run(
            argv, timeout=timeout, max_output=max_output, launch_token=launch_token.of_span_in_progress()
        )

    def start(self, argv: list[str]) -> guest_launch.Process:
        """Start `argv` in a fresh guest, as `postern.Sandbox.start` does, with the token of the span in progress.

        Raises:
            postern.IsolationError: The launch could not be started, or its port could not be opened.
            ConnectionError: The launch's listener could not be handed over at the control socket.
        """
        return self._sandbox.start(argv, launch_token=launch_token.of_span_in_progress())

    def close(self) -> None:
        """Close the sandbox the launches go through."""
        self._sandbox.close()
