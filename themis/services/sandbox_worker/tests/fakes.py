"""Test doubles for the worker's sandbox and for what a guest reaches through the hatch.

``FakeSandbox`` stands in for ``postern.Sandbox`` where a real bwrap guest is not available (the isolation itself is
exercised in ``test_session_integration.py`` on a bwrap host), and ``shell_reply`` is what the shell shim prints for a
command. ``HostGitSandbox`` runs the worker's own git commands host-side against the real hatches.
``ScriptedReadMarkdown`` is a ``Literature.ReadMarkdown`` upstream that answers as a test scripts it.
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
from collections.abc import Callable, Iterator, Sequence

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
    return postern.ProcResult(0, json.dumps({'exit': status, 'output': output, 'timings': TIMINGS}) + '\n', '')


class HostGitSandbox:
    """A `guest_git.Guest` for hosts without bubblewrap: the commands run host-side in `workspace`.

    Where the real guest reaches a hatch at ``/run/postern/<name>.sock`` through the bound-in connector, this runs
    the same connector against the hatch's host-side socket (`url`), so everything but the isolation is the
    production path: the ``ext::`` transport, the sync-before-serve handler, the hook. Only the two commands the
    worker itself issues, ``git`` and Python, are runnable.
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
        result = subprocess.run(  # noqa: S603 - a test double for the sandbox; argv is the worker's own
            argv, cwd=self.workspace, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
        return postern.ProcResult(result.returncode, result.stdout, result.stderr)


@dataclasses.dataclass(frozen=True)
class StreamAttempt:
    """What one `ReadMarkdown` call answers: these messages, then that status if `fail` is set."""

    responses: tuple[literature_pb2.ReadMarkdownResponse, ...] = ()
    fail: grpc.StatusCode | None = None


class ScriptedReadMarkdown:
    """A real `Literature.ReadMarkdown` upstream answering each call with the next scripted attempt.

    Served through a generic handler, so no other literature rpc needs a stand-in. Records how many calls it saw,
    and for each, an event set once the call ended without completing: its caller cancelled it or went away.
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
