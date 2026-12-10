"""Test doubles for the worker's Anthropic seam and sandbox.

The narrowest real boundary is ``client.beta.sessions.events`` — the transport ``SessionToolRunner`` reads tool-call
events from (``list`` / ``stream``) and posts results to (``send``). Faking it drives the *real* runner + tool dispatch
without a live managed-agents session or credentials. ``FakeSandbox`` stands in for ``postern.Sandbox`` where a real
bwrap guest is not available (the isolation itself is exercised in ``test_session_integration.py`` on a bwrap host);
``HostGitSandbox`` runs the worker's own git commands host-side against the real hatches.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import types
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import Any

import grpc
import postern
from postern import stream

from themis.rpc import literature_pb2
from themis.services.sandbox_worker import git_hatches

# The worker's guest git has the identity and the ext:: allowance from the guest rootfs's /etc/gitconfig; a host
# stand-in supplies them per invocation, and reads no configuration of the developer's own. test_guest_rootfs.py holds
# these to the settings the Dockerfile's guest stage writes.
GIT_CONFIG = [
    '-c',
    'protocol.ext.allow=always',
    '-c',
    'pull.rebase=true',
    '-c',
    f'user.name={git_hatches.AGENT_IDENTITY.name}',
    '-c',
    f'user.email={git_hatches.AGENT_IDENTITY.email}',
]
# An argv for the shell shim where no launch runs it.
SHELL_ARGV = ('python3', '-I', '/guest/shell.py')
_CONNECT = pathlib.Path(stream.__file__).parent / '_stream_connect.py'


def interpreter_binds() -> list[tuple[str, str]]:
    """The required read-only binds that give a guest this test's own interpreter and virtualenv, at their own paths.

    For a real guest that has the host's userland rather than the guest rootfs: it runs `sys.executable`, and
    imports what the test environment installed.
    """
    # uv links a venv's interpreter through a version-alias directory, a symlink beside `sys.base_prefix`.
    linked = pathlib.Path(sys.prefix, 'bin', os.readlink(sys.executable)).parent.parent
    return [(path, path) for path in sorted({sys.prefix, sys.base_prefix, str(linked)})]


def tool_use_event(tool_use_id: str, name: str, tool_input: dict[str, Any]) -> types.SimpleNamespace:
    """An ``agent.custom_tool_use`` event carrying the tool name and input."""
    return types.SimpleNamespace(type='agent.custom_tool_use', id=tool_use_id, name=name, input=tool_input)


def idle_end_turn_event() -> types.SimpleNamespace:
    """A ``session.status_idle`` / ``end_turn`` boundary — arms the runner's idle watchdog."""
    return types.SimpleNamespace(type='session.status_idle', stop_reason=types.SimpleNamespace(type='end_turn'))


def terminated_event() -> types.SimpleNamespace:
    """A ``session.status_terminated`` event — ends the runner's iteration."""
    return types.SimpleNamespace(type='session.status_terminated')


class _StreamCM:
    def __init__(self, events: Sequence[object]) -> None:
        self._events = events

    async def __aenter__(self) -> AsyncIterator[object]:
        async def _iter() -> AsyncIterator[object]:
            for event in self._events:
                yield event

        return _iter()

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class FakeEvents:
    """Fake ``AsyncEvents``: scripted live stream, empty history, recorded sends."""

    def __init__(self, stream_events: Sequence[object]) -> None:
        self._stream_events = stream_events
        self.sent: list[Any] = []

    def list(
        self, _session_id: str, *, limit: int | None = None, extra_headers: object = None
    ) -> AsyncIterator[object]:
        del limit, extra_headers

        async def _empty() -> AsyncIterator[object]:
            return
            yield  # pragma: no cover — makes this an async generator

        return _empty()

    async def stream(self, _session_id: str, *, extra_headers: object = None) -> _StreamCM:
        del extra_headers
        return _StreamCM(self._stream_events)

    async def send(self, _session_id: str, *, events: Sequence[object], extra_headers: object = None) -> None:
        del extra_headers
        self.sent.extend(events)


class FakeClient:
    """Fake ``AsyncAnthropic`` exposing only ``beta.sessions.events`` (what SessionToolRunner touches)."""

    def __init__(self, events: FakeEvents) -> None:
        self.beta = types.SimpleNamespace(sessions=types.SimpleNamespace(events=events))

    def with_options(self, **_kwargs: object) -> FakeClient:
        return self  # SessionToolRunner layers a telemetry header via with_options; state is not mutated


class FakeSandbox:
    """Stands in for ``postern.Sandbox``: ``run`` records the launch's argv and answers it with a callback's result."""

    def __init__(self, workspace: object, run: Callable[[list[str]], postern.ProcResult]) -> None:
        self.workspace = workspace
        self._run = run
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del timeout, max_output
        self.calls.append(argv)
        return self._run(argv)


# What a guest program says of a start that took 0.25 s and a run that took 1.5 s.
TIMINGS = {'startup_s': 0.25, 'run_s': 1.5}


def shell_reply(output: str, *, status: int = 0) -> postern.ProcResult:
    """The launch of a shell shim whose command ended with ``status`` and whose text for the model is ``output``."""
    return postern.ProcResult(0, json.dumps({'exit': status, 'output': output, 'timings': TIMINGS}), '')


class HostGitSandbox:
    """A `guest_git.Guest` for hosts without bubblewrap: the commands run host-side in `workspace`.

    Where the real guest reaches a hatch at ``/run/postern/<name>.sock`` through the bound-in connector, this runs
    the same connector against the hatch's host-side socket (`url`), so everything but the isolation is the
    production path: the ``ext::`` transport, the sync-before-serve handler, the hook. Only the two commands the
    worker itself issues — ``git`` and Python — are runnable.
    """

    def __init__(self, workspace: pathlib.Path) -> None:
        self.workspace = workspace
        self.calls: list[list[str]] = []

    @staticmethod
    def url(hatch: stream.StreamHatch) -> str:
        """The ``ext::`` URL a host-side git reaches `hatch` by."""
        return f'ext::{sys.executable} {_CONNECT} {hatch.socket_path}'

    def run(self, argv: list[str], *, timeout: float = 60) -> postern.ProcResult:
        if argv[0] != 'git':
            raise ValueError(f'the worker runs only git in the guest, not {argv[0]!r}')
        self.calls.append(argv)
        return self._run(['git', *GIT_CONFIG, *argv[1:]], timeout=timeout)

    def run_python(self, code: str, *, timeout: float = 60) -> postern.ProcResult:
        return self._run([sys.executable, '-c', code], timeout=timeout)

    def _run(self, argv: list[str], *, timeout: float) -> postern.ProcResult:
        env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull}
        result = subprocess.run(  # noqa: S603 — a test double for the sandbox; argv is the worker's own
            argv, cwd=self.workspace, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
        return postern.ProcResult(result.returncode, result.stdout, result.stderr)


@dataclasses.dataclass(frozen=True)
class StreamAttempt:
    """What one `ReadMarkdown` call answers: these messages, then — if `fail` is set — that status."""

    responses: tuple[literature_pb2.ReadMarkdownResponse, ...] = ()
    fail: grpc.StatusCode | None = None


class ScriptedReadMarkdown:
    """A real `Literature.ReadMarkdown` upstream answering each call with the next scripted attempt.

    Served through a generic handler, so no other literature rpc needs a stand-in. Records how many calls it saw,
    and for each, an event set once the call ended without completing — its caller cancelled it or went away.
    """

    def __init__(self, attempts: Sequence[StreamAttempt]) -> None:
        self._attempts = list(attempts)
        self.calls = 0
        self.abandoned: list[threading.Event] = []

    def __call__(
        self, request: literature_pb2.ReadMarkdownRequest, context: grpc.ServicerContext
    ) -> Iterator[literature_pb2.ReadMarkdownResponse]:
        del request
        self.calls += 1
        abandoned = threading.Event()
        self.abandoned.append(abandoned)
        attempt = self._attempts.pop(0)
        try:
            yield from attempt.responses
        except GeneratorExit:
            abandoned.set()  # grpc closes a response generator whose call ended before it was read through
            raise
        if attempt.fail is not None:
            context.abort(attempt.fail, 'scripted failure')


@contextlib.contextmanager
def serving_read_markdown(upstream: ScriptedReadMarkdown) -> Iterator[str]:
    """Serve `upstream` on a Unix socket, as the hatch is served; yield the socket's path."""
    # An AF_UNIX path is capped near 104 characters, which pytest's `tmp_path` alone overruns.
    directory = pathlib.Path(tempfile.mkdtemp(prefix='hatch-', dir='/tmp'))
    server = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=2))
    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                'themis.rpc.literature.Literature',
                {
                    'ReadMarkdown': grpc.unary_stream_rpc_method_handler(
                        upstream,
                        request_deserializer=literature_pb2.ReadMarkdownRequest.FromString,
                        response_serializer=literature_pb2.ReadMarkdownResponse.SerializeToString,
                    )
                },
            ),
        )
    )
    socket = directory / 's'
    server.add_insecure_port(f'unix:{socket}')
    server.start()
    try:
        yield str(socket)
    finally:
        server.stop(None).wait()
        shutil.rmtree(directory, ignore_errors=True)
