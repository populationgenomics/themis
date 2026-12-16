"""The harness's launch: a postern sandbox of its own for the whole execution, and what the harness is told in it.

See agent-harness.md §"The launch". The harness is the process that runs the agent loop. The worker launches it
once it holds the writer lease, in a sandbox that has nothing of the agent's world: a root file system of its own,
an empty directory as its working directory, no file channel and none of the agent's hatches. It runs as a host
user of its own, so a fork bomb in an agent's guest cannot use up the harness's process limit, and without a cap
on its address space, which a JavaScript runtime reserves far more of than it uses.

What the harness is told
------------------------
The harness's command line is the one its manifest states (`harness_manifest`), with no argument added. Everything
else reaches it through its environment, and this table is the whole of it:

===========================  ==========================================================================
``POSTERN_HATCH``            The path of the Unix socket of the harness's hatch, which postern sets. The
                             harness dials ``unix:`` and this path, with stubs for ``HarnessHost`` and for
                             the storage rpcs of ``SessionStore``, and takes replies of up to
                             `harness_hatch.MAX_MESSAGE_BYTES`.
``THEMIS_MODEL_EXIT_URL``    The base URL of the model exit, ``http://127.0.0.1:`` and `MODEL_EXIT_PORT`,
                             which the harness gives pi-ai as each model's base URL.
``TRACEPARENT``              The W3C trace context of the execution's span, under which the harness records
                             its own spans. Absent where the execution records no trace.
``THEMIS_TRACE_SAMPLE_RATIO``  The fraction of traces the deployment records, which the harness applies by
                             the trace id as the worker does.
``THEMIS_ANTHROPIC_AGENT_MODEL_IDS``  The ids of the models the deployment offers, as the JSON list that the
                             worker's own environment states under the same name. The harness serves a kickoff
                             for a model of this list and no other.
``PATH``                     ``/usr/local/bin:/usr/bin:/bin``.
===========================  ==========================================================================

The harness's two exits are served by the worker's own process. The hatch is a gRPC server (`harness_hatch`). The
model exit is a port on the sandbox's loopback: postern opens it inside the sandbox's network namespace when the
launch starts and hands its listening socket over at a control socket, which `PosternLauncher` receives it at for
`model_exit.ModelExit` to serve.

The launch lasts until the worker stops it. `Running.wait` tells when the harness has exited, whoever asked.
"""

from __future__ import annotations

import abc
import asyncio
import logging
import pathlib
import socket
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import override

import postern
from opentelemetry import context as otel_context
from opentelemetry.trace.propagation import tracecontext
from postern import forward
from postern import grpc as postern_grpc

from themis.telemetry import tracing

# The port of the harness's loopback that the model exit answers on. The file channel's port is the agent's
# guests' (`file_channel.GUEST_PORT`), and no sandbox has both.
MODEL_EXIT_PORT = 7376
MODEL_EXIT_URL_ENV = 'THEMIS_MODEL_EXIT_URL'
HATCH_ENV = 'POSTERN_HATCH'
TRACEPARENT_ENV = 'TRACEPARENT'
TRACE_SAMPLE_RATIO_ENV = tracing.SAMPLE_RATIO_VAR
# The name under which the web tier reads the same list.
MODEL_IDS_ENV = 'THEMIS_ANTHROPIC_AGENT_MODEL_IDS'
# The status that the harness exits with when it cannot start on what the worker told it, and how its last line on
# stderr begins then. The rest of that line is the reason, in words for a curator and an operator
# (``EXIT.misconfigured`` and ``CANNOT_START`` in ``apps/harness/src/main.ts``).
CANNOT_START_STATUS = 2
CANNOT_START_PREFIX = 'harness: cannot start: '
# How long the launch's listener may take to arrive at the control socket once postern has started the launch,
# which hands it over before the launch's start returns.
_HANDOFF_WITHIN_S = 10.0
# The longest line of the harness's output that is logged whole.
_MAX_LINE_BYTES = 8 * 1024
_TRACEPARENT = 'traceparent'

_logger = logging.getLogger(__name__)


def environment(*, sample_ratio: str, model_ids: str, span: otel_context.Context) -> dict[str, str]:
    """What the worker adds to the harness's environment, beside what postern sets.

    Args:
        sample_ratio: The deployment's trace sample ratio, as the worker's own environment states it.
        model_ids: The deployment's list of model ids, as the worker's own environment states it. The harness
            parses it, so the text is passed on unread.
        span: The context that holds the execution's span.
    """
    carrier: dict[str, str] = {}
    tracecontext.TraceContextTextMapPropagator().inject(carrier, span)
    told = {
        MODEL_EXIT_URL_ENV: f'http://127.0.0.1:{MODEL_EXIT_PORT}',
        TRACE_SAMPLE_RATIO_ENV: sample_ratio,
        MODEL_IDS_ENV: model_ids,
    }
    if _TRACEPARENT in carrier:
        told[TRACEPARENT_ENV] = carrier[_TRACEPARENT]
    return told


def profile(
    rootfs: pathlib.Path | None,
    host_identity: tuple[int, int] | None,
    told: Mapping[str, str],
    *,
    required_ro_binds: Sequence[tuple[str, str]] = (),
) -> postern.SandboxProfile:
    """The profile of the harness's sandbox.

    Args:
        rootfs: The harness's root file system, whose system directories postern binds read-only. None binds
            the host's own, for a test that runs a stand-in for the harness from the host's userland.
        host_identity: The host ``(uid, gid)`` bubblewrap runs the harness as, which is not the agent guests'.
            None leaves it at the worker's own.
        told: The harness's environment beside postern's (`environment`).
        required_ro_binds: Further ``(host, guest)`` read-only binds, which a stand-in's interpreter needs.
    """
    uid, gid = host_identity if host_identity is not None else (None, None)
    made = postern.SandboxProfile(
        rootfs=rootfs,
        # None gives the launch a private empty directory as its working directory. The Analysis's repository is
        # bound into no launch of this profile.
        workspace=None,
        required_ro_binds=list(required_ro_binds),
        host_uid=uid,
        host_gid=gid,
        rlimit_as=None,
    )
    made.env.update(told)
    return made


class Running(abc.ABC):
    """The harness of one execution while its launch lasts.

    Attributes:
        listener: The listening socket of the model exit's port, in the launch's network namespace. Whoever
            serves it owns it.
    """

    listener: socket.socket

    @abc.abstractmethod
    def output(self) -> AsyncIterator[tuple[str, bytes]]:
        """What the harness writes, as ``(stream, bytes)`` with the stream ``stdout`` or ``stderr``, until it ends."""

    @abc.abstractmethod
    async def wait(self) -> int:
        """Wait for the harness to exit, and return its status."""

    @abc.abstractmethod
    def terminate(self, *, grace: float) -> None:
        """Ask the harness to stop: SIGTERM now, and a kill if it outlives `grace` seconds. Returns at once."""

    @abc.abstractmethod
    async def aclose(self) -> None:
        """End the launch if it still runs, and release everything of it but `listener`."""


class Launcher(abc.ABC):
    """What launches the harness: postern in the worker."""

    @abc.abstractmethod
    async def launch(self, hatch: postern_grpc.GrpcHatch, told: Mapping[str, str]) -> Running:
        """Launch the harness with `hatch` as its hatch and `told` in its environment.

        Raises:
            Exception: The launch could not be started, or its port could not be opened or handed over.
        """


class PosternLauncher(Launcher):
    """Launches the harness in a postern sandbox of its own, with the model exit's port forwarded."""

    def __init__(
        self,
        *,
        rootfs: pathlib.Path | None,
        command: Sequence[str],
        host_identity: tuple[int, int] | None,
        control: pathlib.Path,
        required_ro_binds: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Prepare the launch.

        Args:
            rootfs: The harness's root file system (`profile`).
            command: The harness's command line inside the sandbox.
            host_identity: The host ``(uid, gid)`` the harness runs as (`profile`).
            control: Where the control socket of the model exit's port forward is bound for the launch, in a
                directory that only the worker's user can enter.
            required_ro_binds: Further read-only binds (`profile`).
        """
        self._rootfs = rootfs
        self._command = list(command)
        self._host_identity = host_identity
        self._control = control
        self._required_ro_binds = required_ro_binds

    @override
    async def launch(self, hatch: postern_grpc.GrpcHatch, told: Mapping[str, str]) -> Running:
        made = profile(self._rootfs, self._host_identity, told, required_ro_binds=self._required_ro_binds)
        with forward.Receiver(self._control) as receiver:
            sandbox = postern.Sandbox(made, hatch=hatch, forwards=[forward.PortForward(MODEL_EXIT_PORT, self._control)])
            receiving = asyncio.ensure_future(asyncio.to_thread(receiver.receive))
            try:
                process = await sandbox.astart(self._command)
            except BaseException:
                # Wakes the thread that waits for a hand-over which now never comes.
                receiver.close()
                await asyncio.wait([receiving], timeout=_HANDOFF_WITHIN_S)
                sandbox.close()
                raise
            try:
                handoff = await _handed_over(receiving, process)
            except BaseException:
                receiver.close()
                await asyncio.wait([receiving], timeout=_HANDOFF_WITHIN_S)
                await process.aclose()
                sandbox.close()
                raise
        return _PosternRunning(sandbox, process, handoff)


class LaunchEndedError(Exception):
    """The harness's launch ended before its port was handed over: bubblewrap could not set the sandbox up.

    The message has the launch's status. What the launch printed can name host paths, so it goes to the log.
    """


async def _handed_over(receiving: asyncio.Future[forward.Handoff], process: postern.AsyncProcess) -> forward.Handoff:
    """The hand-over of the launch's listener, which postern makes before the harness runs.

    postern hands the listener over once the sandbox's network namespace exists, while bubblewrap still sets the
    rest of the sandbox up. A launch that bubblewrap could not set up therefore exits before the hand-over or after
    it, whichever of the two comes first. The wait ends at the first of the hand-over and the exit: an exit
    without a hand-over is raised here, and an exit after one reaches the caller as any exit of the launch does
    (`Running.wait`, with bubblewrap's account on `Running.output`).

    Raises:
        LaunchEndedError: The launch exited without a hand-over.
        TimeoutError: Neither came within `_HANDOFF_WITHIN_S`.
    """
    exited = asyncio.ensure_future(process.wait())
    try:
        await asyncio.wait({receiving, exited}, timeout=_HANDOFF_WITHIN_S, return_when=asyncio.FIRST_COMPLETED)
        if receiving.done():
            return receiving.result()
        if not exited.done():
            raise TimeoutError(f"the harness's port was not handed over within {_HANDOFF_WITHIN_S:g} s")
        said = await process.communicate(1)
        _logger.error("the harness's launch ended with status %d before it ran: %s", exited.result(), said.stderr)
        raise LaunchEndedError(f"the harness's launch ended with status {exited.result()} before the harness ran")
    finally:
        exited.cancel()


class _PosternRunning(Running):
    def __init__(self, sandbox: postern.Sandbox, process: postern.AsyncProcess, handoff: forward.Handoff) -> None:
        self._sandbox = sandbox
        self._process = process
        self._handoff = handoff
        self.listener = handoff.listener

    @override
    def output(self) -> AsyncIterator[tuple[str, bytes]]:
        return self._process.output()

    @override
    async def wait(self) -> int:
        return await self._process.wait()

    @override
    def terminate(self, *, grace: float) -> None:
        self._process.terminate(grace=grace)

    @override
    async def aclose(self) -> None:
        try:
            await self._process.aclose()
        finally:
            # Closes the launch's control connection. The listener is closed by whoever serves it, and a second
            # close of it here changes nothing.
            self._handoff.close()
            self._sandbox.close()


async def log_output(running: Running) -> str | None:
    """Write what the harness prints to the job's log, a line of its output for each record, until its output ends.

    A line longer than `_MAX_LINE_BYTES` is logged in pieces of that length.

    Returns:
        Why the harness could not start, where the last record of its stderr says so (`CANNOT_START_PREFIX`), and
        None after any other.
    """
    last = {'stdout': '', 'stderr': ''}

    def record(stream: str, text: bytes) -> None:
        last[stream] = text.decode('utf-8', 'replace')
        _logger.info('harness %s: %s', stream, last[stream])

    pending = {'stdout': bytearray(), 'stderr': bytearray()}
    # Whether the last record of a stream was a piece of a line that has not ended, so that the line feed which
    # ends it starts no record of its own.
    in_long_line = {'stdout': False, 'stderr': False}
    async for stream, chunk in running.output():
        held = pending[stream]
        held += chunk
        while held:
            end = held.find(b'\n')
            if end == 0 and in_long_line[stream]:
                del held[:1]
                in_long_line[stream] = False
            elif 0 <= end <= _MAX_LINE_BYTES:
                record(stream, bytes(held[:end]))
                del held[: end + 1]
                in_long_line[stream] = False
            elif len(held) >= _MAX_LINE_BYTES:
                record(stream, bytes(held[:_MAX_LINE_BYTES]))
                del held[:_MAX_LINE_BYTES]
                in_long_line[stream] = True
            else:
                break
    for stream, held in pending.items():
        if held:
            record(stream, bytes(held))
    said = last['stderr']
    return said.removeprefix(CANNOT_START_PREFIX) if said.startswith(CANNOT_START_PREFIX) else None
