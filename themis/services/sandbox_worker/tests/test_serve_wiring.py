"""The worker's serving of one session, end to end, over loopback services and real git.

Runs `worker._serve_until_terminated` and `worker.main` with the real start (`session_files`) against an auth service
that answers as a test tells it, the real sample metadata service over a seeded registry and a stand-in for storage's
API, the real proof of the file channel, and the real `WorkspaceSync`, `GuestGit`, `GitHatches`, `BareRepo`,
`RemoteStore`, loopback `SheafServicer`, `GrpcHatch`, `GuestFileTool`, `make_shell` and `FixtureWorkQueue`.

Three things are stand-ins. `postern.Sandbox` is `_HostSandbox`, which runs a launch's program on this machine (no
`bubblewrap` off Linux). The file channel's process is `_ChannelProcess`, which spawns nothing, keeps the contract of
`channel_supervisor.FileChannelProcess`, and serves the launches that are handed to it in the test's own process with
the code the real one serves them with. The channels' ID-token credentials are plain ones. The session loop is a
stand-in too (`_SessionDriver`) except in the tests that give `_wired_serve` a `_ScriptedApi`: those run the SDK's
own client, work queue and session loop over a transport that answers in this process.

What each step of the start decides is `test_session_files.py`'s, the proof itself `test_channel_proof.py`'s, the
process and its supervisor `test_file_channel_process.py`'s and `test_channel_supervisor.py`'s, and the dispatch
`test_session_dispatch.py`'s. Here the tests hold what the worker makes of them: what is acked, stopped, pushed,
closed and logged, in which order, and what the session's trace shows.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import errno
import io
import json
import logging
import os
import pathlib
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import types
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from typing import Self, override

import anthropic
import anyio
import grpc
import grpc.aio
import httpx2
import postern
import pytest
from anthropic.lib import environments, tools
from anthropic.lib.tools import _beta_session_runner, agent_toolset
from anthropic.types import beta
from anthropic.types.beta import sessions
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward, stream
from postern import grpc as postern_grpc

from themis import sheaf
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.clients.sheaf import store as remote_mod
from themis.clients.sheaf.tests import conftest as remote_conftest
from themis.clients.work_queue.tests import fixture_work_queue
from themis.rpc import auth_pb2, sheaf_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness as registry_harness
from themis.services.sandbox_worker import (
    api_tracing,
    channel_proof,
    channel_supervisor,
    connection_wait,
    event_stream_tracing,
    file_channel,
    file_channel_process,
    file_checks,
    file_request_spans,
    file_tools,
    git_hatches,
    guest_git,
    launch_gate,
    launch_serving,
    object_storage,
    reference_data,
    session_files,
    sync,
    tool_tracing,
    worker,
)
from themis.services.sandbox_worker.guest import file_tool
from themis.services.sandbox_worker.tests import (
    dataset_fakes,
    fake_storage,
    fakes,
    local_launch,
    loopback_event_stream,
)
from themis.services.sheaf import servicer as sheaf_servicer_mod
from themis.services.sheaf.tests import conftest as sheaf_service_conftest
from themis.sheaf import refdoc
from themis.sheaf.wire import bare, protect
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc
from themis.testing import loopback as loopback_ports

_GIT = shutil.which('git') or 'git'

_HELLO_URL = 'https://hello.themis.example'
_EVIDENCE_URL = 'https://evidence.themis.example'
_AUTH_URL = 'https://auth.themis.example'
_SAMPLE_METADATA_URL = 'https://sample-metadata.themis.example'
_HELLO_TARGET = 'hello.themis.example:443'
_EVIDENCE_TARGET = 'evidence.themis.example:443'
_AUTH_TARGET = 'auth.themis.example:443'
_SAMPLE_METADATA_TARGET = 'sample-metadata.themis.example:443'
_WORK_ID = 'work_01ABC'
_ENVIRONMENT_ID = 'env_01ABC'
_SESSION_ID = 'sesn_01ABC'
_ENVIRONMENT_KEY = 'env-key-test'
_SESSION_TOKEN = dataset_fakes.SESSION_TOKEN

_REQUIRED_ENV = (
    'THEMIS_SESSION_TOKEN',
    'ANTHROPIC_ENVIRONMENT_KEY',
    'THEMIS_HELLO_URL',
    'THEMIS_EVIDENCE_URL',
    'THEMIS_SHEAF_URL',
    'THEMIS_AUTH_URL',
    'THEMIS_SAMPLE_METADATA_URL',
    'THEMIS_DATASET_STORAGE_TEMPLATE',
    'THEMIS_RESOURCES_BUCKET',
    'ANTHROPIC_WORK_ID',
    'ANTHROPIC_ENVIRONMENT_ID',
    'ANTHROPIC_SESSION_ID',
)

# The one family of the seeded registry, and the one file set a test's registry holds of it unless the test says
# otherwise: the aligned reads of sample `s-712`, a file and its index.
_FAMILY = 'f-7'
_READS_OBJECT = 'cram/inst-0042.cram'
_READS_INDEX_OBJECT = 'cram/inst-0042.cram.idx'
_READS = registry_harness.indexed('21', registry_harness.ALIGNED_READS, ['s-712'], _READS_OBJECT)
# Where the guest reads those two files.
_READS_GUEST_PATH = '/data/f-7/s-712/s-712.cram'
_READS_INDEX_GUEST_PATH = '/data/f-7/s-712/s-712.cram.crai'
_REFERENCE = dataset_fakes.REFERENCE
_PROJECT_BUCKET = dataset_fakes.STORAGE.name
_RESOURCES_BUCKET = dataset_fakes.RESOURCES_BUCKET
# How long a wait for something that a test has under way lasts before the test fails in place of hanging.
_WAIT_S = 10
# The host's stand-in for the guest's shell shim: the shim's own `main`, in the workspace, with its output directory
# under the workspace's `scratch` as the guest has it.
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_SHIM = f"""\
import os, sys
sys.path.insert(0, {os.fspath(_REPO_ROOT)!r})
from themis.services.sandbox_worker.guest import shell
os.chdir(sys.argv[1])
shell.OUTPUT_DIRECTORY = sys.argv[2]
shell.main(sys.argv[3:])
"""

type _ToolsFactory = Callable[[agent_toolset.AgentToolContext], Sequence[environments.BetaAnyRunnableTool]]
type _ScenarioSetup = Callable[[contextlib.ExitStack, pytest.MonkeyPatch, pathlib.Path], _Harness]
type _Status = int | channel_supervisor.StatusUnknown


def _strip_grpc_fork_noise(stderr: str) -> str:
    """Drop macOS `pthread_atfork` lines gRPC writes onto the child stderr pipe before `execve`."""
    lines = [line for line in stderr.splitlines(keepends=True) if 'ev_poll_posix.cc:' not in line]
    return ''.join(lines)


# Sentinel: the session loop is interrupted by SIGTERM, delivered to this process while it runs.
_SIGTERM = RuntimeError('SIGTERM')
# Sentinel: the session loop runs until something cancels it, as it does while the session has not ended.
_UNTIL_CANCELLED = RuntimeError('nothing cancelled the session loop')


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    pairs = [fakes.GIT_CONFIG[i + 1].split('=', 1) for i in range(0, len(fakes.GIT_CONFIG), 2)]
    config_env: dict[str, str] = {'GIT_CONFIG_COUNT': str(len(pairs))}
    for idx, (key, value) in enumerate(pairs):
        config_env[f'GIT_CONFIG_KEY_{idx}'] = key
        config_env[f'GIT_CONFIG_VALUE_{idx}'] = value
    return {
        'PATH': os.environ['PATH'],
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_CONFIG_SYSTEM': os.devnull,
        **config_env,
        **(extra or {}),
    }


def _registry(*records: object) -> backend_mod.SampleMetadataBackend:
    """The registry of Project `ds-a`: family `f-7`, of the one member whose sample is `s-712`, with `records`."""
    families = {_FAMILY: registry_harness.family('s-712', external_id='fam-19')}
    dataset = registry_harness.dataset(families, records)
    return fixture.backend_from_seed(registry_harness.seed({registry_harness.PROJECT: dataset}), source='test')


def _storage(*records: object) -> fake_storage.FakeStorage:
    """Storage that holds an object for every file `records` register, and the reference data."""
    storage = fake_storage.FakeStorage()
    dataset_fakes.put_objects(storage, registry_harness.dataset({}, records))
    dataset_fakes.put_reference(storage)
    return storage


class _NotingRegistry(registry_harness.FilesOnlyBackend):
    """A registry that notes each request for file locations and leaves the answer to another."""

    def __init__(self, registry: backend_mod.SampleMetadataBackend, asked: list[Sequence[str]]) -> None:
        self._registry = registry
        self._asked = asked

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        self._asked.append(family_ids)
        return await self._registry.list_family_file_locations(project_id, family_ids)


class _Auth(dataset_fakes.AuthService):
    """The auth service of `dataset_fakes`, which also notes the deadline each call arrived with.

    Attributes:
        deadlines: The seconds each `ResolveSession` had left when it arrived, in order.
    """

    def __init__(self, answer: dataset_fakes.Answer) -> None:
        super().__init__(answer)
        self.deadlines: list[float] = []

    @override
    async def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.SessionContext:
        self.deadlines.append(context.time_remaining())
        return await super().ResolveSession(request, context)


@dataclasses.dataclass(frozen=True)
class _Moment:
    """What a test can see of the execution at one moment of it.

    Attributes:
        refs: The refs the repository's store held.
        acked: The work items acknowledged so far.
        closed: Everything of the execution that was closed so far (`_Harness.closed`).
        control_directory: Whether the directory of the file channel's control socket was there.
        restored: Whether the workspace held its clone.
        git_launched: The git subcommand of each launch of the worker's own git so far, `clone` and `push` among
            them.
    """

    refs: dict[str, str]
    acked: list[str]
    closed: list[str]
    control_directory: bool
    restored: bool
    git_launched: list[str]


@dataclasses.dataclass
class _Harness:
    """Observable state across one run of the worker.

    Attributes:
        workspace: The host directory the stand-in sandboxes run their programs in.
        backend: Where the Sheaf service keeps the repository.
        store: The repository's store, read past the service.
        auth: The auth service, whose answer a test may change before or during the run.
        storage: The stand-in for storage, which a test may change before the run.
        work_queue: The work queue, unless the run is over a `_ScriptedApi`.
        registry_asked: The families each request to the registry named.
        sandboxes: Every sandbox the worker built, in order: the boot gate's first.
        processes: What stands in for each file channel's process that the worker started.
        process_starts: How often the worker started a file channel's process, whether or not the start returned.
        closed: What the worker closed, in order: a channel by its target, `'hatch'`, `'git hatches'`, a sandbox
            by its name, `'storage client'`.
        opened: The target of each channel the worker opened, one entry per channel.
        audiences: The URL the ID token of each channel was minted for, by the channel's target.
        channel_options: The options each channel was opened with, by its target; `None` for none.
        forwarders: The target of the channel under each forwarder of the service hatch.
        storage_connections: How many connections each storage client of the worker's own was built for.
        guest_owners: Whom the worker told each restore the guest's files belong to.
        client_arguments: What the worker built its Anthropic client from.
        loop: The event loop the worker serves on, once its client is built.
        loop_left_cancelled: Whether the stand-in session loop, once cancelled, got as far as raising the
            cancellation itself, which the SDK's loop does once it has stopped its work item.
        guest_port: The port of this machine's loopback that stands for the file channel's in the guest
            (`file_channel.GUEST_PORT` for the length of the run).
    """

    workspace: pathlib.Path
    backend: sheaf.LocalBackend
    store: sheaf.Store
    auth: _Auth
    storage: fake_storage.FakeStorage
    work_queue: fixture_work_queue.FixtureWorkQueue = dataclasses.field(
        default_factory=lambda: fixture_work_queue.FixtureWorkQueue([])
    )
    registry_asked: list[Sequence[str]] = dataclasses.field(default_factory=list)
    sandboxes: list[_HostSandbox] = dataclasses.field(default_factory=list)
    processes: list[_ChannelProcess] = dataclasses.field(default_factory=list)
    process_starts: int = 0
    verified: bool = False
    request_dirs: list[pathlib.Path] = dataclasses.field(default_factory=list)
    request_dirs_present_at_verify: list[bool] = dataclasses.field(default_factory=list)
    socket_dirs: list[pathlib.Path] = dataclasses.field(default_factory=list)
    grpc_hatches: list[postern_grpc.GrpcHatch] = dataclasses.field(default_factory=list)
    stream_hatches: list[stream.StreamHatch] = dataclasses.field(default_factory=list)
    closed: list[str] = dataclasses.field(default_factory=list)
    opened: list[str] = dataclasses.field(default_factory=list)
    audiences: dict[str, str] = dataclasses.field(default_factory=dict)
    channel_options: dict[str, object] = dataclasses.field(default_factory=dict)
    forwarders: dict[str, str] = dataclasses.field(default_factory=dict)
    storage_connections: list[int] = dataclasses.field(default_factory=list)
    guest_owners: list[tuple[int, int] | None] = dataclasses.field(default_factory=list)
    memory_sync_intervals: list[float | None] = dataclasses.field(default_factory=list)
    at_restored: list[_Moment] = dataclasses.field(default_factory=list)
    at_session_start: list[_Moment] = dataclasses.field(default_factory=list)
    gitignore_at_session_start: list[bool] = dataclasses.field(default_factory=list)
    sessions_served: int = 0
    mirrors: list[bare.BareRepo] = dataclasses.field(default_factory=list)
    token_modes: list[int] = dataclasses.field(default_factory=list)
    client_arguments: dict[str, object] = dataclasses.field(default_factory=dict)
    loop: asyncio.AbstractEventLoop | None = None
    loop_left_cancelled: bool = False
    guest_port: int = 0

    @property
    def named(self) -> dict[str, _HostSandbox]:
        """The worker's sandboxes by name: `gate`, `sandbox`, `file_sandbox` and `git_sandbox`."""
        return {sandbox.name: sandbox for sandbox in self.sandboxes}

    @property
    def process(self) -> _ChannelProcess:
        """What stands in for the one file channel's process that the worker started."""
        (process,) = self.processes
        return process

    def moment(self) -> _Moment:
        """What a test can see of the execution now."""
        control = [pathlib.Path(sandbox.forwards[0].handler).parent for sandbox in self.sandboxes if sandbox.forwards]
        control += [process.control.parent for process in self.processes]
        return _Moment(
            refs=dict(self.store.read().refs),
            acked=list(self.work_queue.acked),
            closed=list(self.closed),
            control_directory=bool(control) and control[0].is_dir(),
            restored=(self.workspace / '.git').exists(),
            git_launched=[argv[1] for git in self.sandboxes if git.name == 'git_sandbox' for argv in git.launches],
        )

    def torn_down(self, moment: _Moment | None = None) -> list[str]:
        """The git subcommand of each launch of the worker's own git since the restore ended: the teardown's.

        Up to `moment`, or all of them. The restore pushes too, where it makes the repository's first commit, so
        a `push` among these is the teardown's.
        """
        (restored,) = self.at_restored
        launched = self.moment().git_launched if moment is None else moment.git_launched
        return launched[len(restored.git_launched) :]

    def on_loop(self, action: Callable[[], Awaitable[None]]) -> None:
        """Have the worker's event loop run `action`, from another thread, and return once it has."""
        assert self.loop is not None
        asyncio.run_coroutine_threadsafe(_awaited(action), self.loop).result(_WAIT_S)


async def _awaited(action: Callable[[], Awaitable[None]]) -> None:
    await action()


class _ChannelProcess:
    """Stands in for `channel_supervisor.FileChannelProcess`: nothing is spawned.

    The launches that the worker's sandbox with the port hands over are served in the test's own process, by what
    the real process serves them with (`launch_serving.Launches`), over the test's stand-in for storage.

    An exit that nothing asked for is told as the supervisor tells one: once, on a thread of its own, and a reap
    returns only after that thread has ended, with that exit's status. A process that stops because it was asked
    to is reaped with the status the test gave.

    Attributes:
        files: The file map the process was started with.
        control: The path of the control socket the process was started with.
        environment: The environment the process was started with.
        gone: Whether the process has exited, after which nothing takes a launch's hand-over.
        channel: The file channel the process serves its launches with, once a launch was handed over.
        stops: What the execution looked like each time the process was asked to stop.
        reaps: What the execution looked like at each reap.
    """

    def __init__(
        self,
        harness: _Harness,
        files: Mapping[str, object_storage.PinnedObject],
        control: pathlib.Path,
        environment: Mapping[str, str],
        died: Callable[[channel_supervisor.FileChannelDiedError], None],
        *,
        stop_status: _Status,
    ) -> None:
        self.files = dict(files)
        self.control = control
        self.environment = dict(environment)
        self.gone = False
        self.channel: file_channel.FileChannel | None = None
        self.stops: list[_Moment] = []
        self.reaps: list[_Moment] = []
        self._harness = harness
        self._died = died
        self._stop_status = stop_status
        self._serving = contextlib.ExitStack()
        self._launches: launch_serving.Launches | None = None
        self._exit: _Status | None = None
        self._telling: threading.Thread | None = None

    def launch(
        self, argv: list[str], token: bytes, program: Callable[[list[str], int], postern.ProcResult]
    ) -> postern.ProcResult:
        """Take a launch's hand-over as the process does, and serve the launch while `program` runs.

        Raises:
            ConnectionError: The process has exited. postern hands a launch's listener over before its guest runs,
                and fails the launch so where it cannot.
        """
        if self.gone:
            raise ConnectionError(f'port forward {file_channel.GUEST_PORT}: cannot hand the listener over')
        if self._launches is None:
            reads = self._serving.enter_context(dataset_fakes.reading(self._harness.storage))
            self.channel = file_channel.FileChannel(self.files, reads)
            self._launches, _ = local_launch.launches_of(self.channel)
            self._serving.callback(self._launches.close)
        guest = local_launch.LocalSandbox(self._launches, program, port=file_channel.GUEST_PORT)
        return guest.run(argv, launch_token=token)

    def exit_unasked(self, status: _Status, *, told_at_the_reap: bool = False) -> None:
        """Exit with `status` while nothing has asked for it, which the supervisor tells on a thread of its own.

        The call that tells of it has returned when this does. With `told_at_the_reap` it is made during the
        reap instead: the supervisor had found the exit and was about to tell of it when the worker asked for
        the stop.
        """
        self.gone = True
        self._exit = status
        self._telling = threading.Thread(target=self._died, args=(channel_supervisor.FileChannelDiedError(status),))
        if not told_at_the_reap:
            self._telling.start()
            self._telling.join()

    def stop(self) -> None:
        self.stops.append(self._harness.moment())

    def reap(self, within: float = channel_supervisor.STOP_WITHIN_S) -> _Status:
        del within
        self.reaps.append(self._harness.moment())
        self.gone = True
        self._serving.close()
        if self._telling is not None:
            if self._telling.ident is None:
                self._telling.start()
            self._telling.join()
        return self._stop_status if self._exit is None else self._exit


class _HostSandbox:
    """Off-Linux stand-in for ``postern.Sandbox``: a launch's program runs on this machine, in ``workspace``.

    It runs the three programs the worker launches: git, the file tools' entry point (`file_tool.run`) and the
    shell shim. A launch of the sandbox built with the file channel's port forward is handed over first, to what
    stands in for the file channel's process, and is served for as long as its program runs. That sandbox's
    self-test hands a listener over like any launch of it.

    Attributes:
        profile: The profile it was built from.
        name: Which of the worker's sandboxes it is: `gate` for the boot gate's, `sandbox` for the one with the
            port forward, `file_sandbox` for the file tools', `git_sandbox` for the worker's own git's.
        hatches: The hatches it was built with.
        forwards: The port forwards it was built with.
        launches: The argv of each launch.
        at_launch: What the execution looked like as each launch began.
        file_tools_run: The file tool each launch of the file tools' entry point ran.
        python_runs: The code of each `run_python`.
        tokens: The token each launch was given.
        self_tests: How often it was self-tested.
        closed: Whether it was closed.
    """

    def __init__(
        self,
        harness: _Harness,
        profile: postern.SandboxProfile,
        script: _Script,
        *,
        hatch: Sequence[object] | object | None = None,
        forwards: Sequence[forward.PortForward] = (),
    ) -> None:
        self._harness = harness
        self._script = script
        self.profile = profile
        self.workspace = harness.workspace
        if hatch is None:
            self.hatches: list[object] = []
        elif isinstance(hatch, (list, tuple)):
            self.hatches = list(hatch)
        else:
            self.hatches = [hatch]
        self.forwards = list(forwards)
        if self.forwards:
            self.name = 'sandbox'
        elif self.hatches:
            self.name = 'git_sandbox'
        else:
            self.name = 'file_sandbox' if harness.sandboxes else 'gate'
        self.launches: list[list[str]] = []
        self.at_launch: list[_Moment] = []
        self.file_tools_run: list[str] = []
        self.python_runs: list[str] = []
        self.tokens: list[bytes] = []
        self.self_tests = 0
        self.closed = False
        harness.sandboxes.append(self)

    def verify(self, *, timeout: float = 30) -> None:
        assert timeout == worker._SELF_TEST_TIMEOUT_S
        self.self_tests += 1
        if self.forwards:
            if self._script.during_forwarded_self_test is not None:
                self._script.during_forwarded_self_test(self._harness)
            if self._script.forwarded_verify_error is not None:
                raise self._script.forwarded_verify_error
            self._harness.process.launch([], b'', lambda _argv, _port: postern.ProcResult(0, '', ''))
            return
        if self._script.verify_error is not None:
            raise self._script.verify_error
        self._harness.verified = True
        for host, guest in self.profile.required_ro_binds:
            if guest == file_tools.GUEST_REQUESTS:
                host_path = pathlib.Path(host)
                self._harness.request_dirs.append(host_path)
                self._harness.request_dirs_present_at_verify.append(host_path.is_dir())

    def _rewrite_git_arg(self, arg: str) -> str:
        for attached in self.hatches:
            if isinstance(attached, stream.StreamHatch):
                suffix = f' {stream.guest_socket_path(attached.guest_name)}'
                if arg.startswith('ext::') and arg.endswith(suffix):
                    return fakes.HostGitSandbox.url(attached)
        return arg

    @contextlib.contextmanager
    def _serving_hatches(self) -> Iterator[dict[str, str]]:
        extra_env: dict[str, str] = {'POSTERN_HATCH': ''}
        with contextlib.ExitStack() as stack:
            for attached in self.hatches:
                if isinstance(attached, postern_grpc.GrpcHatch):
                    stack.enter_context(attached.accepting())
                    extra_env['POSTERN_HATCH'] = os.fspath(attached.socket_path)
                elif isinstance(attached, stream.StreamHatch):
                    stack.enter_context(attached.accepting())
            yield extra_env

    def run(
        self, argv: list[str], *, timeout: float = 60, max_output: int | None = None, launch_token: bytes = b''
    ) -> postern.ProcResult:
        del max_output
        assert self._harness.verified
        assert not self.closed
        self.at_launch.append(self._harness.moment())
        self.launches.append(argv)
        self.tokens.append(launch_token)
        if not self.forwards or not self._script.hands_over:
            return self._program(argv, timeout)
        process = self._harness.process
        return process.launch(argv, launch_token, lambda launched, _port: self._program(launched, timeout))

    def _program(self, argv: list[str], timeout: float) -> postern.ProcResult:
        if self._script.on_launch is not None:
            self._script.on_launch(self._harness, self, argv)
        if tuple(argv[:3]) == worker._GUEST_FILE_TOOL:
            assert self.hatches == []
            guest_request = pathlib.PurePosixPath(argv[-1])
            binds = {guest: host for host, guest in self.profile.required_ro_binds}
            host_request = pathlib.Path(binds[str(guest_request.parent)]) / guest_request.name
            self.file_tools_run.append(str(json.loads(host_request.read_text('utf-8'))['tool']))
            reply = file_tool.run(host_request, str(self.workspace))
            return postern.ProcResult(0, json.dumps(reply), '')
        if tuple(argv[:3]) == worker._GUEST_SHELL:
            output = self.workspace / 'scratch' / 'shell-output'
            # `python3` in a command is this interpreter, as it is the guest's own in a guest.
            path = f'{pathlib.Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'
            return self._spawned(
                [sys.executable, '-c', _SHIM, os.fspath(self.workspace), os.fspath(output), *argv[3:]],
                timeout,
                {'PATH': path},
            )
        if argv[0] != 'git':
            raise ValueError(f'unexpected guest command: {argv!r}')
        rewritten = [self._rewrite_git_arg(part) for part in argv[1:]]
        return self._spawned([_GIT, '-C', os.fspath(self.workspace), *rewritten], timeout, {})

    def _spawned(self, argv: list[str], timeout: float, env: dict[str, str]) -> postern.ProcResult:
        with self._serving_hatches() as extra_env:
            # No `cwd=`: that keeps CPython on `posix_spawn` rather than `fork`, avoiding gRPC atfork noise.
            result = subprocess.run(  # noqa: S603 — the worker's own argv, in the test's workspace
                argv, env=_git_env(extra_env | env), capture_output=True, text=True, timeout=timeout, check=False
            )
            return postern.ProcResult(result.returncode, result.stdout, _strip_grpc_fork_noise(result.stderr))

    def run_python(self, code: str, *, timeout: float = 60) -> postern.ProcResult:
        assert self._harness.verified
        assert not self.closed
        self.python_runs.append(code)
        chdir_shim = f'import os\nos.chdir({os.fspath(self.workspace)!r})\n{code}'
        return self._spawned([sys.executable, '-c', chdir_shim], timeout, {})

    def close(self) -> None:
        self.closed = True
        self._harness.closed.append(self.name)


@dataclasses.dataclass(frozen=True)
class _Script:
    """What a test has the stand-ins do in one run; `_wired_serve` documents each part."""

    build_error: Exception | None
    verify_error: Exception | None
    forwarded_verify_error: Exception | None
    during_forwarded_self_test: Callable[[_Harness], None] | None
    on_launch: Callable[[_Harness, _HostSandbox, list[str]], None] | None
    hands_over: bool


@dataclasses.dataclass(frozen=True)
class _ProcessScript:
    """What a test has the file channel's process do in one run; `_wired_serve` documents each part."""

    during_start: Callable[[_Harness], None] | None
    start_error: Exception | None
    exits_as_it_starts: _Status | None
    stop_status: _Status


def _commit_in_workspace(workspace: pathlib.Path, rel_path: str, content: str) -> str:
    target = workspace / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, 'utf-8')
    ws = os.fspath(workspace)
    subprocess.run([_GIT, '-C', ws, 'add', '-f', rel_path], env=_git_env(), check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [_GIT, '-C', ws, 'commit', '-q', '-m', f'add {rel_path}'], env=_git_env(), check=True
    )
    rev = subprocess.run(  # noqa: S603
        [_GIT, '-C', ws, 'rev-parse', 'HEAD'], env=_git_env(), capture_output=True, text=True, check=True
    )
    return rev.stdout.strip()


def _detach_and_commit(workspace: pathlib.Path, rel_path: str, content: str) -> str:
    ws = os.fspath(workspace)
    subprocess.run([_GIT, '-C', ws, 'checkout', '-q', '--detach'], env=_git_env(), check=True)  # noqa: S603
    return _commit_in_workspace(workspace, rel_path, content)


def _sigterm() -> None:
    """Send this process SIGTERM, which the event loop hands to the worker's handler in a later turn."""
    # Only under the worker's own handler: with the default disposition this would kill pytest.
    assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
    os.kill(os.getpid(), signal.SIGTERM)


async def _sigterm_was_handled() -> None:
    """Send this process SIGTERM, and return once the event loop has run the worker's handler for it.

    A second signal follows the first. The loop runs the handlers of the signals it received in the order they
    arrived, so once the second one's has run, the worker's has.
    """
    loop, handled = asyncio.get_running_loop(), asyncio.Event()
    loop.add_signal_handler(signal.SIGUSR1, handled.set)
    try:
        _sigterm()
        os.kill(os.getpid(), signal.SIGUSR1)
        await handled.wait()
    finally:
        loop.remove_signal_handler(signal.SIGUSR1)


async def _end_session(serve_error: Exception | None) -> None:
    """End the stand-in session loop the way `serve_error` says: normally, by raising, or by being cancelled."""
    if serve_error is _SIGTERM:
        _sigterm()
    if serve_error is _SIGTERM or serve_error is _UNTIL_CANCELLED:
        await asyncio.sleep(_WAIT_S)  # what ends the session cancels this task long before
    if serve_error is not None:
        raise serve_error


@contextlib.contextmanager
def _serving_sheaf(
    backend: sheaf.Backend,
    session: auth_pb2.SessionContext | None,
    *,
    servicer_class: type[sheaf_servicer_mod.Servicer] = sheaf_servicer_mod.Servicer,
    admitted: bool = True,
) -> Iterator[str]:
    """Serve `backend` through the Sheaf servicer behind its gate on loopback; yield the target.

    Args:
        backend: Where the repository is kept.
        session: What the gate resolves the worker's session token to; `None` for a gate that resolves no token.
        servicer_class: A subclass that fails a call the way a deployment would.
        admitted: Whether the gate takes the caller for the sandbox job's account, or for nobody.
    """

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        if session is None or session_token != _SESSION_TOKEN:
            raise session_mod.UnresolvedSessionError
        return session

    async def no_caller(_ctx: grpc.aio.ServicerContext) -> str | None:
        return None

    verify_caller = auth_fixture.caller_presumed(auth_fixture.SANDBOX_JOB_EMAIL) if admitted else no_caller
    authorizer = dataclasses.replace(sheaf_service_conftest.authorizer(session_resolver), verify_caller=verify_caller)
    servicer = servicer_class(backend, sheaf_service_conftest.LIMITS)
    with in_process_grpc.serving_in_thread(
        lambda server: sheaf_pb2_grpc.add_SheafServicer_to_server(servicer, server),
        server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
    ) as target:
        yield target


class _Client(anthropic.AsyncAnthropic):
    """The SDK's client, which gives the event loop a turn as its block ends.

    The worker's client closes its connections there, and waits for each close. A client that sent no request
    over a connection has none to close, so the turn is given here: what was handed to the loop before the
    worker's client closed has run by the time the worker ends.
    """

    @override
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, exc_tb: types.TracebackType | None
    ) -> None:
        await asyncio.sleep(0)
        await super().__aexit__(exc_type, exc, exc_tb)


@contextlib.contextmanager
def _wired_serve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    *,
    session: dataset_fakes.Answer | None = None,
    records: Sequence[object] = (_READS,),
    registry: backend_mod.SampleMetadataBackend | None = None,
    sheaf_target: str | None = None,
    build_error: Exception | None = None,
    verify_error: Exception | None = None,
    forwarded_verify_error: Exception | None = None,
    hands_over: bool = True,
    hatch_error: Exception | None = None,
    channel_start_error: Exception | None = None,
    exits_as_it_starts: _Status | None = None,
    stop_status: _Status = 0,
    serve_error: Exception | None = None,
    on_session: Callable[[_Harness, _ToolsFactory], Coroutine[object, object, None]] | None = None,
    when_cancelled: Callable[[_Harness], None] | None = None,
    on_mirror: Callable[[bare.BareRepo], None] | None = None,
    on_restored: Callable[[_Harness], None] | None = None,
    on_launch: Callable[[_Harness, _HostSandbox, list[str]], None] | None = None,
    during_channel_start: Callable[[_Harness], None] | None = None,
    during_forwarded_self_test: Callable[[_Harness], None] | None = None,
    client_class: type[anthropic.AsyncAnthropic] = _Client,
    postern_itself: bool = False,
    api: _ScriptedApi | None = None,
    traced: bool = True,
) -> Iterator[_Harness]:
    """Wire the worker to loopback services and the stand-ins for one run, and give what a test can see of it.

    Args:
        monkeypatch: Patched for the length of the block only, so one test can serve several sessions.
        tmp_path: A directory of the run's own.
        session: What the auth service answers the worker's `ResolveSession` with: a session, or the status it
            fails with. Unstated, a session of the empty scope.
        records: The file sets the registry holds of family `f-7`. Storage holds an object for each of their
            files, and the reference data.
        registry: The registry, in place of the seeded one over `records`.
        sheaf_target: Where the worker reaches the Sheaf service, in place of one that serves the run's repository.
        build_error: What building a sandbox raises.
        verify_error: What the boot gate's self-test raises.
        forwarded_verify_error: What the self-test of the sandbox with the file channel's port raises.
        hands_over: Whether a launch of the sandbox with the file channel's port hands a listener over. Without
            one it stands for a launch that was started without the port forward, whose program still runs.
        hatch_error: What building the hatch to the services raises.
        channel_start_error: What the start of the file channel's process raises.
        exits_as_it_starts: The status the file channel's process exits with once it serves, while nothing has
            asked for it and before its start returns. `None` for a process that stays.
        stop_status: What a file channel's process that stops because it was asked to is reaped with.
        serve_error: How the stand-in session loop ends: `None` normally, `_SIGTERM` and `_UNTIL_CANCELLED` by
            being cancelled, anything else by raising it.
        on_session: Awaited inside the stand-in session loop, with the factory of the session's tools.
        when_cancelled: Runs when the stand-in session loop is cancelled, before it lets the cancellation out.
        on_mirror: Runs when the hatches are built over the mirror.
        on_restored: Runs at the end of the workspace's restore, on the event loop's thread and with no turn of
            the loop before the restore returns.
        on_launch: Runs at the start of every launch of every sandbox, on the launch's thread.
        during_channel_start: Runs inside the start of the file channel's process, on the start's thread, before
            the start returns or raises.
        during_forwarded_self_test: Runs inside the self-test of the sandbox with the file channel's port, on the
            thread the worker runs that self-test on.
        client_class: The Anthropic client the worker builds.
        postern_itself: Whether the worker builds its sandboxes with `postern.Sandbox` itself, for a test of what
            postern refuses before any launch.
        api: Answers the worker's requests to the Anthropic API. With one, the client, the work queue and the
            session loop are the SDK's own, and `serve_error`, `on_session` and `when_cancelled` have no part.
        traced: Whether the client over `api` keeps the middleware the worker gives it.
    """
    workspace = tmp_path / 'workspace'
    workspace.mkdir(parents=True, exist_ok=True)
    backend = sheaf.LocalBackend(tmp_path / 'sheaf-store')
    answer = session if session is not None else registry_harness.empty_scope_session()
    resolved = answer if isinstance(answer, auth_pb2.SessionContext) else registry_harness.empty_scope_session()
    harness = _Harness(
        workspace=workspace,
        backend=backend,
        store=remote_conftest.direct(backend, resolved.analysis_id),
        auth=_Auth(answer),
        storage=_storage(*records),
    )
    script = _Script(
        build_error, verify_error, forwarded_verify_error, during_forwarded_self_test, on_launch, hands_over
    )
    process = _ProcessScript(during_channel_start, channel_start_error, exits_as_it_starts, stop_status)
    with contextlib.ExitStack() as stack, monkeypatch.context() as patch:
        endpoint = stack.enter_context(fake_storage.serving(harness.storage))
        noting = _NotingRegistry(registry or _registry(*records), harness.registry_asked)
        loopback = {
            _AUTH_TARGET: stack.enter_context(dataset_fakes.auth_server(harness.auth)),
            _SAMPLE_METADATA_TARGET: stack.enter_context(dataset_fakes.sample_metadata_server(noting, resolved)),
        }
        target = sheaf_target if sheaf_target is not None else stack.enter_context(_serving_sheaf(backend, resolved))
        patch.setenv('THEMIS_SHEAF_URL', target)
        # The proof's program asks the port by its number, so each run has one of this machine's loopback, held
        # for the run: every launch listens on it in turn, and no other process is given it in between.
        harness.guest_port = stack.enter_context(loopback_ports.held_port())
        patch.setattr(file_channel, 'GUEST_PORT', harness.guest_port)
        if not postern_itself:
            _wire_sandboxes(patch, harness, script)
        _wire_channels(patch, harness, loopback, hatch_error)
        _wire_client(patch, harness, client_class, api, traced=traced)
        _wire_dataset(patch, harness, endpoint, process)
        _wire_repository(patch, harness, on_mirror, on_restored)
        if api is None:
            _wire_session_loop(patch, harness, client_class, serve_error, on_session, when_cancelled)
        else:
            # How long the SDK's loop waits before it attaches again to a stream that dropped.
            patch.setattr(_beta_session_runner, 'STREAM_BACKOFF_START', 0.0)
        yield harness


def _wire_sandboxes(patch: pytest.MonkeyPatch, harness: _Harness, script: _Script) -> None:
    """Have the worker build `_HostSandbox` in the place of `postern.Sandbox`."""

    def sandbox_factory(
        profile: postern.SandboxProfile, *, hatch: object = None, forwards: Sequence[forward.PortForward] = ()
    ) -> _HostSandbox:
        if script.build_error is not None:
            raise script.build_error
        return _HostSandbox(harness, profile, script, hatch=hatch, forwards=forwards)

    patch.setattr(worker.postern, 'Sandbox', sandbox_factory)


def _wire_channels(
    patch: pytest.MonkeyPatch, harness: _Harness, loopback: Mapping[str, str], hatch_error: Exception | None
) -> None:
    """Give the worker's channels plain credentials, lead those in `loopback` there, and note what it does with each."""
    real_secure_channel = grpc.secure_channel
    real_build_hatch = worker.hatch_mod.build_hatch
    urls: dict[grpc.ChannelCredentials, str] = {}
    targets: dict[grpc.Channel, str] = {}

    def channel_credentials(url: str) -> grpc.ChannelCredentials:
        creds = grpc.ssl_channel_credentials()
        urls[creds] = url
        return creds

    def secure_channel(
        target: str, credentials: grpc.ChannelCredentials, options: Sequence[tuple[str, object]] | None = None
    ) -> grpc.Channel:
        # A service that the worker calls is on loopback, where a channel presents no credentials.
        if target in loopback:
            channel = grpc.insecure_channel(loopback[target], options=options)
        else:
            channel = real_secure_channel(target, credentials, options)
        harness.opened.append(target)
        harness.audiences[target] = urls[credentials]
        harness.channel_options[target] = options
        targets[channel] = target
        real_close = channel.close

        def close() -> None:
            harness.closed.append(target)
            real_close()

        channel.close = close
        return channel

    def build_hatch(
        *,
        hello_channel: grpc.Channel,
        evidence_channel: grpc.Channel,
        sample_metadata_channel: grpc.Channel,
        session_token: str,
        socket_path: str | os.PathLike[str] | None = None,
    ) -> postern_grpc.GrpcHatch:
        if hatch_error is not None:
            raise hatch_error
        assert session_token == os.environ['THEMIS_SESSION_TOKEN']
        harness.forwarders.update(
            {
                'hello': targets[hello_channel],
                'evidence': targets[evidence_channel],
                'sample metadata': targets[sample_metadata_channel],
            }
        )
        hatch = real_build_hatch(
            hello_channel=hello_channel,
            evidence_channel=evidence_channel,
            sample_metadata_channel=sample_metadata_channel,
            session_token=session_token,
            socket_path=socket_path,
        )
        harness.grpc_hatches.append(hatch)
        real_start, real_close = hatch.start, hatch.close
        # postern's start looks whether the hatch is started and then starts it, with nothing held in between. A
        # launch starts the hatch on its own thread, and the close below starts it on the event loop's while a
        # launch of a serving that was cancelled may still run: the two starts take their turns here.
        starting = threading.Lock()

        def start() -> None:
            with starting:
                real_start()

        def close() -> None:
            harness.closed.append('hatch')
            # A gRPC server holds the descriptors of its completion queue until it is collected, and one that was
            # never started is not stopped by the hatch's close: while it is there, every fork in this process
            # leaves two more open. The hatch outlives the run here, since the SDK's function tool keeps the
            # frames of whatever built it and an injected error keeps its traceback. So the hatch is started
            # where no launch started it, closed, and made to let go of its server.
            with starting:
                real_start()
                real_close()
                hatch._server = None  # pyright: ignore[reportAttributeAccessIssue]

        hatch.start = start
        hatch.close = close
        return hatch

    patch.setattr(worker.id_token, 'channel_credentials', channel_credentials)
    patch.setattr(worker.grpc, 'secure_channel', secure_channel)
    patch.setattr(worker.hatch_mod, 'build_hatch', build_hatch)


def _wire_client(
    patch: pytest.MonkeyPatch,
    harness: _Harness,
    client_class: type[anthropic.AsyncAnthropic],
    api: _ScriptedApi | None,
    *,
    traced: bool,
) -> None:
    """Have the worker build its client over `api` where there is one, and the fixture work queue where there is not."""

    def build_work_queue(
        client: anthropic.AsyncAnthropic, *, environment_id: str
    ) -> fixture_work_queue.FixtureWorkQueue:
        assert isinstance(client, client_class)
        assert environment_id == os.environ['ANTHROPIC_ENVIRONMENT_ID']
        return harness.work_queue

    def build_client(**arguments: object) -> anthropic.AsyncAnthropic:
        harness.client_arguments.update(arguments)
        harness.loop = asyncio.get_running_loop()
        if api is None:
            return client_class(**arguments)  # pyright: ignore[reportArgumentType]
        if not traced:
            del arguments['middleware']
        answering = httpx2.AsyncClient(transport=httpx2.MockTransport(api.answered))
        return client_class(**arguments, http_client=answering)  # pyright: ignore[reportArgumentType]

    patch.setattr(worker.anthropic, 'AsyncAnthropic', build_client)
    if api is None:
        patch.setattr(worker.work_queue_mod, 'AnthropicWorkQueue', build_work_queue)


def _wire_dataset(patch: pytest.MonkeyPatch, harness: _Harness, endpoint: str, process: _ProcessScript) -> None:
    """Have the worker read storage's stand-in at `endpoint`, and start `_ChannelProcess` as `process` says."""

    def as_instance_account(*, connections: int) -> object_storage.CloudStorage:
        harness.storage_connections.append(connections)
        reads = object_storage.CloudStorage(object_storage.connection_pool(connections=connections), endpoint=endpoint)
        real_close = reads.close

        def close() -> None:
            harness.closed.append('storage client')
            real_close()

        reads.close = close
        return reads

    def started(
        files: Mapping[str, object_storage.PinnedObject],
        control: pathlib.Path,
        *,
        environment: Mapping[str, str],
        died: Callable[[channel_supervisor.FileChannelDiedError], None],
    ) -> _ChannelProcess:
        harness.process_starts += 1
        if process.during_start is not None:
            process.during_start(harness)
        if process.start_error is not None:
            raise process.start_error
        serving = _ChannelProcess(harness, files, control, environment, died, stop_status=process.stop_status)
        harness.processes.append(serving)
        if process.exits_as_it_starts is not None:
            serving.exit_unasked(process.exits_as_it_starts)
        return serving

    patch.setattr(worker.object_storage, 'as_instance_account', as_instance_account)
    patch.setattr(worker.channel_supervisor.FileChannelProcess, 'started', staticmethod(started))


def _wire_repository(
    patch: pytest.MonkeyPatch,
    harness: _Harness,
    on_mirror: Callable[[bare.BareRepo], None] | None,
    on_restored: Callable[[_Harness], None] | None,
) -> None:
    """Have the worker's own git hatches and workspace sync note what a test can see of them."""

    class _ObservedGitHatches(git_hatches.GitHatches):
        def __init__(
            self,
            mirror: bare.BareRepo,
            *,
            protection: protect.Protection,
            socket_dir: pathlib.Path,
        ) -> None:
            assert harness.verified
            harness.mirrors.append(mirror)
            harness.socket_dirs.append(socket_dir)
            token_path = pathlib.Path(mirror.store.descriptor()['token_file'])
            harness.token_modes.append(stat.S_IMODE(token_path.stat().st_mode))
            if on_mirror is not None:
                on_mirror(mirror)
            super().__init__(mirror, protection=protection, socket_dir=socket_dir)
            harness.stream_hatches.extend(self.hatches)

        @override
        def close(self) -> None:
            harness.closed.append('git hatches')
            super().close()

    class _ObservedWorkspaceSync(sync.WorkspaceSync):
        def __init__(
            self, *, workspace: pathlib.Path, repository: guest_git.GuestGit, guest_owner: tuple[int, int] | None
        ) -> None:
            harness.guest_owners.append(guest_owner)
            super().__init__(workspace=workspace, repository=repository, guest_owner=guest_owner)

        @override
        async def restore(self) -> None:
            await super().restore()
            harness.at_restored.append(harness.moment())
            if on_restored is not None:
                on_restored(harness)

    patch.setattr(worker.git_hatches, 'GitHatches', _ObservedGitHatches)
    patch.setattr(worker.sync_mod, 'WorkspaceSync', _ObservedWorkspaceSync)


def _wire_session_loop(
    patch: pytest.MonkeyPatch,
    harness: _Harness,
    client_class: type[anthropic.AsyncAnthropic],
    serve_error: Exception | None,
    on_session: Callable[[_Harness, _ToolsFactory], Coroutine[object, object, None]] | None,
    when_cancelled: Callable[[_Harness], None] | None,
) -> None:
    """Have the worker serve the session with a stand-in for the SDK's loop."""
    workspace = harness.workspace

    class _SessionDriver:
        def __init__(
            self,
            client: anthropic.AsyncAnthropic,
            *,
            tools: _ToolsFactory,
            workdir: pathlib.Path,
            memory_sync_interval: float | None = environments.DEFAULT_MEMORY_SYNC_INTERVAL,
        ) -> None:
            assert isinstance(client, client_class)
            assert workdir == workspace
            self._tools = tools
            harness.memory_sync_intervals.append(memory_sync_interval)

        async def handle_item(self) -> None:
            harness.sessions_served += 1
            harness.at_session_start.append(harness.moment())
            harness.gitignore_at_session_start.append((workspace / '.gitignore').is_file())
            try:
                if on_session is not None:
                    await on_session(harness, self._tools)
                await _end_session(serve_error)
            except asyncio.CancelledError:
                # The SDK's loop stops the work item it holds before it lets a cancellation out, inside a shielded
                # scope of anyio's. One turn of the event loop inside such a scope stands for that here: a
                # cancellation of the task in that turn would cut the stop short.
                if when_cancelled is not None:
                    when_cancelled(harness)
                with anyio.CancelScope(shield=True):
                    await asyncio.sleep(0)
                harness.loop_left_cancelled = True
                raise

    patch.setattr(worker.environments, 'EnvironmentWorker', _SessionDriver)


def _assert_cleaned_up(harness: _Harness) -> None:
    """Assert every resource the worker opens for a session's sandboxes is closed and unlinked on exit."""
    _assert_cleaned_up_around_the_mirror(harness)
    assert len(harness.mirrors) == 1
    assert not harness.mirrors[0].path.parent.exists()


def _assert_cleaned_up_around_the_mirror(harness: _Harness) -> None:
    """Assert the same of every such resource but the directory of the mirror."""
    assert len(harness.sandboxes) == 4
    assert sorted(harness.closed) == sorted(
        [
            'sandbox',
            'file_sandbox',
            'git_sandbox',
            'hatch',
            'git hatches',
            _HELLO_TARGET,
            _EVIDENCE_TARGET,
            _AUTH_TARGET,
            _SAMPLE_METADATA_TARGET,
            'storage client',
        ]
    )
    # The file channel's process was reaped once, before anything a launch used was closed.
    assert [reaped.closed for reaped in harness.process.reaps] == [[]]
    assert not harness.process.control.parent.exists()
    assert not pathlib.Path(harness.grpc_hatches[0].socket_path).exists()
    assert len(harness.stream_hatches) == 2
    for stream_hatch in harness.stream_hatches:
        with pytest.raises(RuntimeError), stream_hatch.accepting():
            pass
    assert len(harness.socket_dirs) == 1
    assert not harness.socket_dirs[0].exists()
    assert len(harness.request_dirs) == 1
    assert not harness.request_dirs[0].exists()


def _assert_start_cleaned_up(harness: _Harness) -> None:
    """Assert what a start that ended before the session's sandboxes leaves: none built, and what it opened closed."""
    assert [sandbox.name for sandbox in harness.sandboxes] == ['gate']
    assert sorted(harness.closed) == sorted([_AUTH_TARGET, _SAMPLE_METADATA_TARGET, 'storage client'])
    assert harness.grpc_hatches == []
    assert harness.mirrors == []
    assert len(harness.request_dirs) == 1
    assert not harness.request_dirs[0].exists()


@pytest.fixture
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SESSION_TOKEN', _SESSION_TOKEN)
    monkeypatch.setenv('ANTHROPIC_ENVIRONMENT_KEY', _ENVIRONMENT_KEY)
    monkeypatch.setenv('THEMIS_HELLO_URL', _HELLO_URL)
    monkeypatch.setenv('THEMIS_EVIDENCE_URL', _EVIDENCE_URL)
    monkeypatch.setenv('THEMIS_SHEAF_URL', '127.0.0.1:1')
    monkeypatch.setenv('THEMIS_AUTH_URL', _AUTH_URL)
    monkeypatch.setenv('THEMIS_SAMPLE_METADATA_URL', _SAMPLE_METADATA_URL)
    monkeypatch.setenv('THEMIS_DATASET_STORAGE_TEMPLATE', dataset_fakes.TEMPLATE.template)
    monkeypatch.setenv('THEMIS_RESOURCES_BUCKET', _RESOURCES_BUCKET)
    monkeypatch.setenv('ANTHROPIC_WORK_ID', _WORK_ID)
    monkeypatch.setenv('ANTHROPIC_ENVIRONMENT_ID', _ENVIRONMENT_ID)
    monkeypatch.setenv('ANTHROPIC_SESSION_ID', _SESSION_ID)
    # `main` installs the trace pipeline from it before it serves, and the file channel's process is given it.
    monkeypatch.setenv('THEMIS_TRACE_SAMPLE_RATIO', '0')
    monkeypatch.delenv(worker._HOST_UID_ENV, raising=False)
    monkeypatch.delenv(worker._HOST_GID_ENV, raising=False)


def _under_a_host_identity(monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """Have the worker run bubblewrap as a mapped uid and gid, and give the pair.

    The pair is this process's own: the restore hands the guest's scratch directory to the mapped uid, which only
    root can do for another's.
    """
    identity = (os.getuid(), os.getgid())
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(worker._HOST_UID_ENV, str(identity[0]))
    monkeypatch.setenv(worker._HOST_GID_ENV, str(identity[1]))
    return identity


def _session_with(*resources: object) -> beta.BetaManagedAgentsSession:
    return beta.BetaManagedAgentsSession.model_construct(id='sesn_1', resources=list(resources))


def _session_tools(
    harness: _Harness, factory: _ToolsFactory, *resources: object
) -> dict[str, tools.BetaAsyncBuiltinFunctionTool]:
    """The tools the worker gives the SDK for a session with `resources`, by name."""
    ctx = agent_toolset.AgentToolContext(workdir=harness.workspace, session=_session_with(*resources))
    by_name: dict[str, tools.BetaAsyncBuiltinFunctionTool] = {}
    for tool in factory(ctx):
        assert isinstance(tool, tools.BetaAsyncBuiltinFunctionTool)
        by_name[tool.name] = tool
    return by_name


def _shown(spans: Sequence[sdk_trace.ReadableSpan]) -> str:
    """Everything a reader of the trace is shown of ``spans``."""
    return repr([(span.name, dict(span.attributes or {}), span.status.description, span.events) for span in spans])


def _session_and_its_children(
    recorded: in_memory_span_exporter.InMemorySpanExporter,
) -> tuple[sdk_trace.ReadableSpan, list[sdk_trace.ReadableSpan]]:
    """The session's span and the spans directly under it, in the order they started."""
    spans = recorded.get_finished_spans()
    (session,) = (span for span in spans if span.name == 'sandbox session')
    assert session.context is not None
    children = [span for span in spans if span.parent is not None and span.parent.span_id == session.context.span_id]
    return session, sorted(children, key=lambda span: span.start_time or 0)


# The steps of a served session of the empty scope, as the session's trace names them, in the design's order: the
# boot gate, the start, the file channel's process and its proof, the restore, the SDK's loop and the push.
_SERVED_STEPS = [
    'sandbox.self_test',
    'sandbox.resolve_session',
    'sandbox.probe_resources_bucket',
    'sandbox.check_reference_files',
    'sandbox.start_file_channel',
    'sandbox.self_test_port_forward',
    'sandbox.prove_file_channel',
    'sandbox.restore',
    'sandbox.sdk_start',
    'sandbox.teardown',
]


@pytest.mark.usefixtures('_env')
def test_serve_orders_verify_resolve_restore_ack_serve_teardown_then_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    committed_sha: list[str] = []
    detached_sha: list[str] = []
    store_refs_mid_session: list[dict[str, str]] = []

    async def during_session(harness: _Harness, _factory: _ToolsFactory) -> None:
        committed_sha.append(_commit_in_workspace(harness.workspace, 'report.md', 'agent finding\n'))
        detached_sha.append(_detach_and_commit(harness.workspace, 'detached.md', 'stranded on head\n'))
        store_refs_mid_session.append(dict(harness.store.read().refs))

    with _wired_serve(monkeypatch, tmp_path, on_session=during_session) as harness:
        asyncio.run(worker._serve_until_terminated())

    # Each step once, in the order the worker ran them.
    _, children = _session_and_its_children(recorded_spans)
    assert [span.name for span in children if span.name in _SERVED_STEPS] == _SERVED_STEPS
    # The item was unacked when the restore ended. Before the session ran, `/workspace` was hydrated with
    # `.gitignore` and the work item (not session id) was acked.
    assert [restored.acked for restored in harness.at_restored] == [[]]
    assert harness.gitignore_at_session_start == [True]
    assert [started.acked for started in harness.at_session_start] == [[_WORK_ID]]
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []
    # Unpushed commits landed in the store only on teardown, with stranded HEAD keyed on `session_id` (not `work_id`).
    assert store_refs_mid_session[0]['refs/heads/main'] != committed_sha[0]
    refs_after = harness.store.read().refs
    assert refs_after['refs/heads/main'] == committed_sha[0]
    assert refs_after[f'{protect.STRANDED_NAMESPACE}/{_SESSION_ID}/HEAD'] == detached_sha[0]
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_the_mirror_runs_over_the_sheaf_service_with_a_token_file_of_the_workers_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The worker's one credential for the repository is the session token, presented to the Sheaf service; the
    # hook finds it by the path in the store's descriptor, never in an environment or the sync state itself.
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())
        (mirror,) = harness.mirrors
        assert isinstance(mirror.store, remote_mod.RemoteStore)
        descriptor = mirror.store.descriptor()
        assert descriptor['target'] == os.environ['THEMIS_SHEAF_URL']
        token_file = pathlib.Path(descriptor['token_file'])
        # Under the mirror root, which is never bound into the guest; in particular nowhere under /workspace.
        assert token_file.parent == mirror.path.parent
        assert not token_file.is_relative_to(harness.workspace)
        assert harness.token_modes == [0o600]
        assert _SESSION_TOKEN not in bare.SyncState(generation=None, store=descriptor).to_json()
        # Gone with the mirror once the session is over.
        assert not token_file.exists()
        assert not mirror.path.parent.exists()


_HELD = 'held'


@pytest.fixture
def hold_an_entry_of_the_mirror_directory() -> Iterator[Callable[[bare.BareRepo], None]]:
    """What puts an entry the worker cannot remove beside a mirror: a file in a directory that takes no write.

    Whatever the worker left of such a mirror's directory is removed once the test has ended.
    """
    roots: list[pathlib.Path] = []

    def hold(mirror: bare.BareRepo) -> None:
        root = mirror.path.parent
        roots.append(root)
        (root / _HELD).mkdir()
        (root / _HELD / 'entry').write_text('held\n', 'utf-8')
        (root / _HELD).chmod(stat.S_IRUSR | stat.S_IXUSR)

    yield hold
    for root in roots:
        if (root / _HELD).exists():
            (root / _HELD).chmod(stat.S_IRWXU)
        if root.exists():
            shutil.rmtree(root)


@pytest.mark.skipif(os.geteuid() == 0, reason='root removes a file from a directory it cannot write')
@pytest.mark.usefixtures('_env')
def test_a_mirror_directory_that_cannot_be_removed_is_logged_as_an_error_and_the_execution_ends_as_it_would_have(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    hold_an_entry_of_the_mirror_directory: Callable[[bare.BareRepo], None],
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, on_mirror=hold_an_entry_of_the_mirror_directory) as harness,
    ):
        asyncio.run(worker._serve_until_terminated())

    (mirror,) = harness.mirrors
    reported = [record for record in caplog.records if record.name == worker.__name__]
    assert [record.levelno for record in reported] == [logging.ERROR]
    assert str(mirror.path.parent) in reported[0].getMessage()
    # The session was served to its end and pushed, and everything around the mirror was cleaned up all the same.
    assert harness.sessions_served == 1
    assert 'push' in harness.torn_down()
    _assert_cleaned_up_around_the_mirror(harness)
    # Of the directory, everything that could be removed was: the token file and the mirror are gone.
    assert [left.name for left in mirror.path.parent.iterdir()] == [_HELD]


@pytest.mark.skipif(os.geteuid() == 0, reason='root removes a file from a directory it cannot write')
@pytest.mark.usefixtures('_env')
def test_what_ended_the_session_is_what_the_worker_ends_on_when_the_mirror_directory_cannot_be_removed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    hold_an_entry_of_the_mirror_directory: Callable[[bare.BareRepo], None],
) -> None:
    with (
        _wired_serve(
            monkeypatch,
            tmp_path,
            serve_error=RuntimeError('lease lost'),
            on_mirror=hold_an_entry_of_the_mirror_directory,
        ) as harness,
        pytest.raises(RuntimeError, match='lease lost'),
    ):
        asyncio.run(worker._serve_until_terminated())

    # The removal did fail in this run.
    (mirror,) = harness.mirrors
    assert [left.name for left in mirror.path.parent.iterdir()] == [_HELD]


def _name_a_pack_that_is_gone(harness: _Harness, directory: pathlib.Path) -> None:
    """Have the ref document of the run in `directory` name a pack its store no longer holds: a restore's verdict."""
    harness.store.publish(
        harness.store.read(),
        sheaf.Intent(
            ref_updates={
                'refs/heads/main': sheaf.RefUpdate(old=None, new='1' * 40),
                refdoc.REFLOG_REF: sheaf.RefUpdate(old=None, new='2' * 40),
            },
            packs=(b'PACK',),
        ),
    )
    packs = list((directory / 'sheaf-store').rglob('*.pack'))
    assert packs
    for pack in packs:
        pack.unlink()


def _verdict_corrupt_repository(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    harness = stack.enter_context(_wired_serve(monkeypatch, tmp_path))
    _name_a_pack_that_is_gone(harness, tmp_path)
    return harness


def _verdict_token_refused(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    # The auth service resolves the session at the start, and the Sheaf service's gate then resolves no token.
    refusing_backend = sheaf.LocalBackend(tmp_path / 'refusing-store')
    target = stack.enter_context(_serving_sheaf(refusing_backend, None))
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target))


def _verdict_caller_unauthenticated(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    unauth_backend = sheaf.LocalBackend(tmp_path / 'unauth-store')
    target = stack.enter_context(_serving_sheaf(unauth_backend, registry_harness.empty_scope_session(), admitted=False))
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target))


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'prepare',
    [_verdict_corrupt_repository, _verdict_token_refused, _verdict_caller_unauthenticated],
    ids=[
        'repository store',
        'token refused by the sheaf service',
        'caller unauthenticated at the sheaf service',
    ],
)
def test_serve_acks_and_stops_the_item_on_a_repository_verdict_without_serving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # A verdict at restore is terminal: ack (stop reclaim) + stop (end the item) and never serve, else the
    # item would sit unacked and be reclaimed into the same failure on the next drain.
    with contextlib.ExitStack() as stack:
        harness = prepare(stack, monkeypatch, tmp_path)
        asyncio.run(worker._serve_until_terminated())

    assert harness.sessions_served == 0
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == [_WORK_ID]
    # Nothing was pushed, and the file channel's process that was started for the execution is reaped all the same.
    assert harness.process.stops == []
    _assert_cleaned_up(harness)
    # The session never served, so its trace says it failed rather than ending clean.
    [session] = [span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session']
    assert session.status.status_code is trace.StatusCode.ERROR
    assert session.attributes is not None
    assert session.attributes['error.type'] == worker._RESTORE_REFUSED


@pytest.mark.usefixtures('_env')
def test_a_failed_session_loop_still_tears_down_before_the_error_propagates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # What the agent committed is not the SDK's to lose: the push runs on the way out, then the failure surfaces.
    committed_sha: list[str] = []
    detached_sha: list[str] = []

    async def commit_before_crash(harness: _Harness, _factory: _ToolsFactory) -> None:
        committed_sha.append(_commit_in_workspace(harness.workspace, 'saved.md', 'survives crash\n'))
        detached_sha.append(_detach_and_commit(harness.workspace, 'detached.md', 'stranded on crash\n'))

    with (
        _wired_serve(
            monkeypatch, tmp_path, serve_error=RuntimeError('lease lost'), on_session=commit_before_crash
        ) as harness,
        pytest.raises(RuntimeError, match='lease lost'),
    ):
        asyncio.run(worker._serve_until_terminated())

    refs_after = harness.store.read().refs
    assert refs_after['refs/heads/main'] == committed_sha[0]
    assert refs_after[f'{protect.STRANDED_NAMESPACE}/{_SESSION_ID}/HEAD'] == detached_sha[0]
    _assert_cleaned_up(harness)


def _fault_guest_git(stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> _Harness:
    (tmp_path / 'workspace').mkdir(exist_ok=True)
    (tmp_path / 'workspace' / 'dirty.txt').write_text('blocks git clone\n', 'utf-8')
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path))


def _fault_sheaf_unreachable(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    class _AlwaysDown(remote_conftest.Flaky):
        unavailable_reads = 999

    down_backend = sheaf.LocalBackend(tmp_path / 'down-store')
    target = stack.enter_context(
        _serving_sheaf(down_backend, registry_harness.empty_scope_session(), servicer_class=_AlwaysDown)
    )
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target))


def _fault_token_unreadable(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    def break_token(mirror: bare.BareRepo) -> None:
        pathlib.Path(mirror.store.descriptor()['token_file']).unlink()

    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, on_mirror=break_token))


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'expected_exc'),
    [
        (_fault_guest_git, guest_git.GitError),
        (_fault_sheaf_unreachable, sheaf.ServiceFault),
        (_fault_token_unreadable, sheaf.CredentialsUnusable),
    ],
    ids=['guest git', 'sheaf service unreachable', 'token file unreadable'],
)
def test_serve_leaves_the_item_unacked_on_a_fault_that_is_not_a_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    expected_exc: type[Exception],
) -> None:
    # Not a verdict: a fresh spawn may clear it or outlive an outage, so the item stays reclaimable and the
    # error propagates.
    with contextlib.ExitStack() as stack:
        harness = prepare(stack, monkeypatch, tmp_path)
        with pytest.raises(expected_exc):
            asyncio.run(worker._serve_until_terminated())

    assert harness.sessions_served == 0
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_cleaned_up(harness)
    assert not pathlib.Path(harness.mirrors[0].store.descriptor()['token_file']).exists()


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('missing', _REQUIRED_ENV)
def test_serve_fails_loud_on_a_missing_env_var(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    # a required value absent at boot must raise before any sandbox launch, not fail deep in the SDK
    monkeypatch.delenv(missing)
    with pytest.raises(SystemExit, match=missing):
        asyncio.run(worker._serve_until_terminated())


# What stops the boot gate, as (the error building the sandbox, the error in the self-test, how the exit names it).
# A verdict is postern's answer; a fault is the host or this process failing before there is an answer.
_GATE_VERDICTS = [
    pytest.param(
        ValueError('SandboxProfile.host_uid must be a non-root uid'),
        None,
        'invalid sandbox profile',
        id='profile rejected',
    ),
    pytest.param(
        None,
        postern.IsolationError('sandbox failed to launch: no user namespace'),
        'isolation self-test failed',
        id='isolation not enforced',
    ),
    pytest.param(None, RuntimeError('bwrap not found on PATH'), 'isolation self-test failed', id='no bubblewrap'),
]
_GATE_FAULTS = [
    pytest.param(
        PermissionError(errno.EACCES, 'Permission denied', '/workspace'),
        None,
        'isolation self-test did not complete',
        id='workspace not creatable',
    ),
    pytest.param(
        None,
        ChildProcessError('bwrap (pid 7) was reaped by something else in this process'),
        'isolation self-test did not complete',
        id='child reaped elsewhere',
    ),
    pytest.param(
        None,
        OSError(errno.EMFILE, 'Too many open files'),
        'isolation self-test did not complete',
        id='no descriptor left',
    ),
]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(('build_error', 'verify_error', 'outcome'), [*_GATE_VERDICTS, *_GATE_FAULTS])
def test_serve_refuses_unless_the_isolation_self_test_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    build_error: Exception | None,
    verify_error: Exception | None,
    outcome: str,
) -> None:
    with (
        _wired_serve(monkeypatch, tmp_path, build_error=build_error, verify_error=verify_error) as harness,
        pytest.raises(SystemExit) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    error = verify_error if build_error is None else build_error
    message = str(raised.value)
    assert message.startswith(f'{outcome}, refusing to serve: ')
    assert message.endswith(str(error))
    assert raised.value.__cause__ is error
    # Nothing past the gate ran: the session was not resolved, the worker closed the storage client it opens before
    # the gate, and the item is left unacked for a fresh spawn to take.
    assert harness.auth.calls == 0
    assert harness.closed == ['storage client']
    assert harness.processes == []
    assert harness.grpc_hatches == []
    assert harness.mirrors == []
    assert harness.sessions_served == 0
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(('build_error', 'verify_error', 'outcome'), _GATE_FAULTS)
def test_a_fault_in_the_self_test_is_reported_with_its_type_and_its_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    build_error: Exception | None,
    verify_error: Exception | None,
    outcome: str,
) -> None:
    # An OSError's text does not say what raised it, and an exit prints no traceback.
    with (
        _wired_serve(monkeypatch, tmp_path, build_error=build_error, verify_error=verify_error),
        pytest.raises(SystemExit) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    error = verify_error if build_error is None else build_error
    assert str(raised.value) == f'{outcome}, refusing to serve: {type(error).__name__}: {error}'
    assert [record.exc_info[1] for record in caplog.records if record.exc_info] == [error]


@pytest.mark.usefixtures('_env')
def test_a_value_error_out_of_the_self_test_is_not_taken_for_a_rejected_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Only building the sandbox checks the profile; the same type out of a launch is a defect, and keeps its traceback.
    error = ValueError('poll() on a closed, unreaped Launch')
    with (
        _wired_serve(monkeypatch, tmp_path, verify_error=error),
        pytest.raises(ValueError, match='unreaped') as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value is error


@pytest.mark.usefixtures('_env')
def test_postern_rejects_a_root_host_uid_and_the_gate_reports_the_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # postern itself rather than a stand-in: it checks the uid when the sandbox is built, before any launch.
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(worker._HOST_UID_ENV, '0')
    monkeypatch.setenv(worker._HOST_GID_ENV, '61000')
    with (
        _wired_serve(monkeypatch, tmp_path, postern_itself=True),
        pytest.raises(SystemExit, match=r'invalid sandbox profile, refusing to serve: .*host_uid'),
    ):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'present',
    [worker._HOST_UID_ENV, worker._HOST_GID_ENV],
)
def test_serve_requires_host_uid_and_gid_together(monkeypatch: pytest.MonkeyPatch, present: str) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(present, '61000')
    with pytest.raises(SystemExit, match='set together'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(('uid', 'gid'), [('nobody', '61000'), ('61000', 'nobody')])
def test_serve_requires_integer_host_uid_and_gid(monkeypatch: pytest.MonkeyPatch, uid: str, gid: str) -> None:
    monkeypatch.setenv(worker._HOST_UID_ENV, uid)
    monkeypatch.setenv(worker._HOST_GID_ENV, gid)
    with pytest.raises(SystemExit, match='integers'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_serve_leaves_host_identity_unset_in_the_profile_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4
    assert {(sandbox.profile.host_uid, sandbox.profile.host_gid) for sandbox in harness.sandboxes} == {(None, None)}


@pytest.mark.usefixtures('_env')
def test_serve_carries_the_configured_host_identity_into_the_sandbox_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    host_identity = _under_a_host_identity(monkeypatch)
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4
    assert {(sandbox.profile.host_uid, sandbox.profile.host_gid) for sandbox in harness.sandboxes} == {host_identity}


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('mapped', [False, True], ids=['no mapping', 'a mapped uid'])
def test_the_restore_is_told_the_uid_the_guest_writes_as(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, mapped: bool
) -> None:
    host_identity = _under_a_host_identity(monkeypatch) if mapped else None
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The directory the restore makes for the guest has to end up owned by the uid bwrap runs as.
    assert harness.guest_owners == [host_identity]


@pytest.mark.usefixtures('_env')
def test_serve_requires_the_file_tools_request_directory_in_the_sandbox_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A required bind, not a -try one: a launch without the directory fails instead of the tool failing in the guest.
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4
    bound = {tuple(sandbox.profile.required_ro_binds) for sandbox in harness.sandboxes}
    [(required_binds,)] = [[b for b in binds if b[1] == file_tools.GUEST_REQUESTS] for binds in bound]
    host_requests = required_binds[0]
    assert all(
        file_tools.GUEST_REQUESTS not in dict(sandbox.profile.ro_binds).values() for sandbox in harness.sandboxes
    )
    assert harness.request_dirs_present_at_verify == [True]
    assert not pathlib.Path(host_requests).exists()


@pytest.mark.usefixtures('_env')
def test_serve_requires_the_guest_roots_alternatives_directory_in_the_sandbox_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A required bind, not a -try one: a guest root without the directory fails the launch instead of leaving every
    # command linked through it, `awk` and `which` among them, missing from the guest.
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4
    alternatives = ('/opt/guest-root/etc/alternatives', '/etc/alternatives')
    assert all(alternatives in sandbox.profile.required_ro_binds for sandbox in harness.sandboxes)
    assert all('/etc/alternatives' not in dict(sandbox.profile.ro_binds).values() for sandbox in harness.sandboxes)


@pytest.mark.usefixtures('_env')
def test_serve_runs_each_session_file_tool_in_the_hatchless_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    file = sessions.BetaManagedAgentsFileResource.model_construct(type='file', file_id='file_1')
    served_names: list[str] = []
    results: dict[str, object] = {}

    calls: dict[str, dict[str, object]] = {
        'write': {'file_path': 'notes.txt', 'content': 'alpha\nbeta\n'},
        'edit': {'file_path': 'notes.txt', 'old_string': 'beta', 'new_string': 'delta'},
        'read': {'file_path': 'notes.txt'},
        'glob': {'pattern': '*.txt'},
        'grep': {'pattern': 'delta'},
    }

    async def call_file_tools(harness: _Harness, factory: _ToolsFactory) -> None:
        by_name = _session_tools(harness, factory, file)
        served_names.extend(by_name)
        for name in ('write', 'edit', 'read', 'glob', 'grep'):
            results[name] = await by_name[name].call(calls[name])

    with _wired_serve(monkeypatch, tmp_path, on_session=call_file_tools) as harness:
        asyncio.run(worker._serve_until_terminated())

    expected_names = {'read', 'write', 'edit', 'glob', 'grep'}
    assert len(served_names) == 6
    assert set(served_names) == expected_names | {'shell'}
    assert (harness.workspace / 'notes.txt').read_text('utf-8') == 'alpha\ndelta\n'
    assert 'delta' in str(results['read'])
    assert 'notes.txt' in str(results['glob'])
    assert 'notes.txt' in str(results['grep'])
    file_sandbox = harness.named['file_sandbox']
    assert set(file_sandbox.file_tools_run) == expected_names
    assert {tuple(launched[:3]) for launched in file_sandbox.launches} == {worker._GUEST_FILE_TOOL}
    assert (file_sandbox.hatches, file_sandbox.forwards) == ([], [])
    # Only the proof of the file channel launched in the sandbox with the port, and only `GuestGit._first_commit`'s
    # `.gitignore` write ran Python in a hatched one; no file tool touched either.
    assert len(harness.named['sandbox'].launches) == 1
    assert harness.named['sandbox'].python_runs == []
    assert len(harness.named['git_sandbox'].python_runs) == 1
    assert '.gitignore' in harness.named['git_sandbox'].python_runs[0]


@pytest.mark.usefixtures('_env')
def test_serve_runs_the_session_shell_tool_in_the_hatched_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    outputs: list[object] = []
    command = 'printf "shell ok\\n" && printf "written\\n" > from_shell.txt'

    async def call_shell(harness: _Harness, factory: _ToolsFactory) -> None:
        shell_tool = _session_tools(harness, factory)['shell']
        outputs.append(await shell_tool.call({'command': command, 'intent': 'greet'}))

    with _wired_serve(monkeypatch, tmp_path, on_session=call_shell) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert outputs == ['shell ok']
    assert (harness.workspace / 'from_shell.txt').read_text('utf-8') == 'written\n'
    # In the sandbox with the service hatch, the git hatches and the file channel's port, after the proof's launch.
    sandbox = harness.named['sandbox']
    assert [launched[-1] for launched in sandbox.launches[1:]] == [command]
    assert tuple(sandbox.launches[1][:3]) == worker._GUEST_SHELL
    assert len(sandbox.hatches) == 3
    assert harness.named['file_sandbox'].launches == []


@pytest.mark.usefixtures('_env')
def test_serve_records_each_session_tool_call_as_a_child_span(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    inputs: dict[str, dict[str, object]] = {
        'write': {'file_path': 'notes.txt', 'content': 'line\n'},
        'edit': {'file_path': 'notes.txt', 'old_string': 'line', 'new_string': 'updated'},
        'read': {'file_path': 'notes.txt'},
        'glob': {'pattern': '*.txt'},
        'grep': {'pattern': 'updated'},
        'shell': {'command': 'echo hi', 'intent': 'greet'},
    }

    async def call_every_tool(harness: _Harness, factory: _ToolsFactory) -> None:
        by_name = _session_tools(harness, factory)
        for name in ('write', 'edit', 'read', 'glob', 'grep', 'shell'):
            await by_name[name].call(inputs[name])

    with _wired_serve(monkeypatch, tmp_path, on_session=call_every_tool):
        asyncio.run(worker._serve_until_terminated())

    spans = recorded_spans.get_finished_spans()
    [session_span] = [span for span in spans if span.name == 'sandbox session']
    assert session_span.context is not None
    tool_spans = [span for span in spans if span.name.startswith('execute_tool ')]
    assert {span.name for span in tool_spans} == {
        'execute_tool read',
        'execute_tool write',
        'execute_tool edit',
        'execute_tool glob',
        'execute_tool grep',
        'execute_tool shell',
    }
    assert all(span.parent is not None and span.parent.span_id == session_span.context.span_id for span in tool_spans)


@pytest.mark.usefixtures('_env')
def test_serve_refuses_a_toolset_the_guest_does_not_serve(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk_toolset = agent_toolset.beta_agent_toolset_20260401
    monkeypatch.setattr(agent_toolset, 'beta_agent_toolset_20260401', lambda ctx: sdk_toolset(ctx)[:-1])

    async def build(harness: _Harness, factory: _ToolsFactory) -> None:
        _session_tools(harness, factory)

    with _wired_serve(monkeypatch, tmp_path, on_session=build), pytest.raises(RuntimeError, match='not the file tools'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_serve_disables_worker_memory_sync(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert harness.memory_sync_intervals == [None]


@pytest.mark.usefixtures('_env')
def test_serve_refuses_a_session_with_a_memory_store(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = sessions.BetaManagedAgentsMemoryStoreResource.model_construct(type='memory_store', memory_store_id='m_1')

    async def build(harness: _Harness, factory: _ToolsFactory) -> None:
        _session_tools(harness, factory, store)

    with _wired_serve(monkeypatch, tmp_path, on_session=build), pytest.raises(ValueError, match='memory store'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_serve_refuses_a_tool_context_without_a_session(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def build(harness: _Harness, factory: _ToolsFactory) -> None:
        factory(agent_toolset.AgentToolContext(workdir=harness.workspace))

    with _wired_serve(monkeypatch, tmp_path, on_session=build), pytest.raises(ValueError, match='no session'):
        asyncio.run(worker._serve_until_terminated())


async def _build_tools_over_downloaded_skills(harness: _Harness, factory: _ToolsFactory) -> None:
    skills = harness.workspace / 'skills'
    skills.mkdir(mode=0o700)  # as the SDK downloads them, after restore and before it asks for the tools
    skills.chmod(0o700)
    _session_tools(harness, factory)


@pytest.mark.usefixtures('_env')
def test_serve_leaves_skills_permissions_untouched_without_a_host_identity(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _wired_serve(monkeypatch, tmp_path, on_session=_build_tools_over_downloaded_skills) as harness:
        asyncio.run(worker._serve_until_terminated())
    assert stat.S_IMODE((harness.workspace / 'skills').stat().st_mode) == 0o700


@pytest.mark.usefixtures('_env')
def test_serve_opens_skills_to_reading_under_a_host_identity(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _under_a_host_identity(monkeypatch)
    with _wired_serve(monkeypatch, tmp_path, on_session=_build_tools_over_downloaded_skills) as harness:
        asyncio.run(worker._serve_until_terminated())
    assert stat.S_IMODE((harness.workspace / 'skills').stat().st_mode) == 0o755


@pytest.mark.usefixtures('_env')
def test_a_host_identity_needs_a_root_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.setenv(worker._HOST_UID_ENV, '61000')
    monkeypatch.setenv(worker._HOST_GID_ENV, '61000')
    with pytest.raises(SystemExit, match='not root'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_sigterm_cancels_the_session_and_teardown_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Cloud Run's task timeout and cancellation arrive as SIGTERM; the push has to fit in before SIGKILL.
    committed_sha: list[str] = []

    async def commit_before_sigterm(harness: _Harness, _factory: _ToolsFactory) -> None:
        committed_sha.append(_commit_in_workspace(harness.workspace, 'partial.md', 'saved on sigterm\n'))

    with (
        _wired_serve(monkeypatch, tmp_path, serve_error=_SIGTERM, on_session=commit_before_sigterm) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert harness.store.read().refs['refs/heads/main'] == committed_sha[0]
    _assert_cleaned_up(harness)


_EITHER_SCOPE = pytest.mark.parametrize(
    'session',
    [registry_harness.empty_scope_session(), registry_harness.family_session(_FAMILY)],
    ids=['the empty scope', 'a family scope'],
)
# A session whose guest reads the reference data alone: its scope lists no family, or its families have no files.
_NO_DATASET_FILE = pytest.mark.parametrize(
    ('session', 'records'),
    [(registry_harness.empty_scope_session(), (_READS,)), (registry_harness.family_session(_FAMILY), ())],
    ids=['the empty scope', 'a scope whose families have no files'],
)


def _git_launched(harness: _Harness) -> list[str]:
    """The git subcommand of each launch of the worker's own git."""
    return [argv[1] for argv in harness.named['git_sandbox'].launches]


async def _call_shell_and_a_file_tool(harness: _Harness, factory: _ToolsFactory) -> None:
    by_name = _session_tools(harness, factory)
    await by_name['shell'].call({'command': 'true', 'intent': 'nothing'})
    await by_name['write'].call({'file_path': 'notes.txt', 'content': 'alpha\n'})


@pytest.mark.usefixtures('_env')
def test_the_boot_gates_self_test_has_no_port_forward_and_the_forwarded_sandbox_is_tested_once_the_process_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The gate's launch opens no port and hands no listener over, so it runs before there is a process to take one.
    # The self-test of the sandbox with the forward hands one over, so it follows the process's start, and it is
    # the first launch through the forward: the proof comes after it.
    serving_at_the_self_test: list[tuple[int, int]] = []

    def note(harness: _Harness) -> None:
        serving_at_the_self_test.append((len(harness.processes), len(harness.named['sandbox'].launches)))

    with _wired_serve(monkeypatch, tmp_path, during_forwarded_self_test=note) as harness:
        asyncio.run(worker._serve_until_terminated())

    gate, sandbox = harness.named['gate'], harness.named['sandbox']
    assert (gate.forwards, gate.self_tests) == ([], 1)
    assert [forwarded.guest_port for forwarded in sandbox.forwards] == [harness.guest_port]
    assert sandbox.self_tests == 1
    assert serving_at_the_self_test == [(1, 0)]
    assert harness.named['file_sandbox'].self_tests == harness.named['git_sandbox'].self_tests == 0


@pytest.mark.usefixtures('_env')
def test_a_family_scope_asks_checks_and_proves_between_the_self_test_and_the_restore(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []
    assert harness.registry_asked == [[_FAMILY]]
    # The file channel's process was started with the whole of the session's file map, and the channel was proven
    # by a read through it, before the workspace was restored and the item acked.
    assert set(harness.process.files) == {
        _READS_GUEST_PATH,
        _READS_INDEX_GUEST_PATH,
        *dataset_fakes.REFERENCE_GUEST_PATHS,
    }
    proof = harness.named['sandbox'].at_launch[0]
    assert (proof.restored, proof.acked) == (False, [])
    own_read, read_through_the_channel = harness.storage.media_requests()
    assert own_read.path == read_through_the_channel.path
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_the_file_map_names_each_file_by_its_guest_path_at_the_generation_storage_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        reads = harness.storage.put(_PROJECT_BUCKET, _READS_OBJECT, b'reads of s-712')
        asyncio.run(worker._serve_until_terminated())

    files = harness.process.files
    assert files[_READS_GUEST_PATH] == object_storage.PinnedObject(_PROJECT_BUCKET, _READS_OBJECT, reads, 14)
    reference = files[_REFERENCE.guest_fasta]
    assert (reference.bucket, reference.name) == (_RESOURCES_BUCKET, _REFERENCE.fasta_object)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('mapped', [False, True], ids=['no mapping', 'a mapped uid'])
def test_the_file_channels_port_is_forwarded_into_the_sandbox_the_agents_commands_run_in_and_into_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, mapped: bool
) -> None:
    if mapped:
        _under_a_host_identity(monkeypatch)
    control_modes: list[int] = []

    async def during_session(harness: _Harness, _factory: _ToolsFactory) -> None:
        (forwarded,) = harness.named['sandbox'].forwards
        control_modes.append(stat.S_IMODE(pathlib.Path(forwarded.handler).parent.stat().st_mode))

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), on_session=during_session
    ) as harness:
        asyncio.run(worker._serve_until_terminated())

    (forwarded,) = harness.named['sandbox'].forwards
    assert forwarded.guest_port == harness.guest_port
    # Each launch's listener is handed over at the control socket that the file channel's process was started with.
    assert harness.process.control == pathlib.Path(forwarded.handler)
    # A file tool reaches nothing beyond /workspace, and git reads none of the session's files.
    assert harness.named['file_sandbox'].hatches == []
    assert harness.named['file_sandbox'].forwards == []
    assert harness.named['git_sandbox'].forwards == []
    # The control socket lies in a directory of its own, which only the worker's uid can enter whatever uid
    # bubblewrap runs as. It is there until the process is reaped, and gone with the execution. No launch binds it.
    control_dir = pathlib.Path(forwarded.handler).parent
    assert control_dir.name.startswith('themis-forward-')
    assert control_modes == [0o700]
    assert [reaped.control_directory for reaped in harness.process.reaps] == [True]
    assert not control_dir.exists()
    profiles = [sandbox.profile for sandbox in harness.sandboxes]
    bound = [source for profile in profiles for source, _ in profile.required_ro_binds + profile.ro_binds]
    assert not any(pathlib.Path(source).is_relative_to(control_dir) for source in bound)
    # No file of a dataset or of the reference genome is in any guest's file system.
    guest_paths = [guest_path for profile in profiles for _, guest_path in profile.required_ro_binds]
    assert not any(guest_path.startswith(('/data', '/reference')) for guest_path in guest_paths)


@pytest.mark.usefixtures('_env')
def test_the_workers_own_git_launches_without_the_file_channel_and_without_the_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Git reads none of the session's files, and a repository's hooks and config are the agent's: with no port
    # of the channel in its guest they can read no dataset file through the worker's clone or push.
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    git = harness.named['git_sandbox']
    assert 'clone' in _git_launched(harness)
    assert 'push' in harness.torn_down()
    assert git.forwards == []
    # The hatches of the agent's sandbox, and none of them is the channel's.
    assert len(git.hatches) == 3
    assert git.hatches == harness.named['sandbox'].hatches
    # The start resolved the session, and no launch of git asked the auth service again.
    assert harness.auth.calls == 1


def _the_auth_service_refuses_the_session(harness: _Harness) -> None:
    harness.auth.answer = grpc.StatusCode.PERMISSION_DENIED


def _the_auth_service_cannot_answer(harness: _Harness) -> None:
    harness.auth.answer = grpc.StatusCode.UNAVAILABLE


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'break_it',
    [_the_auth_service_refuses_the_session, _the_auth_service_cannot_answer],
    ids=['the auth service refuses the session', 'the auth service cannot answer'],
)
def test_what_stops_the_agents_launches_does_not_stop_the_teardown_push(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, break_it: Callable[[_Harness], None]
) -> None:
    committed_sha: list[str] = []

    async def during_session(harness: _Harness, factory: _ToolsFactory) -> None:
        break_it(harness)
        by_name = _session_tools(harness, factory)
        with pytest.raises(launch_gate.NoLaunchError):
            await by_name['shell'].call({'command': 'ls scratch', 'intent': 'list'})
        with pytest.raises(launch_gate.NoLaunchError):
            await by_name['write'].call({'file_path': 'notes.txt', 'content': 'alpha\n'})
        committed_sha.append(_commit_in_workspace(harness.workspace, 'report.md', 'agent finding\n'))

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), on_session=during_session
    ) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The work the agent committed is still pushed, from the guest that has no port of the file channel.
    assert harness.store.read().refs['refs/heads/main'] == committed_sha[0]
    assert harness.named['git_sandbox'].forwards == []
    # Neither sandbox that serves the agent launched anything for it: the one launch with the port was the proof's.
    assert len(harness.named['sandbox'].launches) == 1
    assert harness.named['file_sandbox'].launches == []


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_no_profile_binds_anything_of_a_dataset_whatever_the_sessions_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=session) as harness:
        asyncio.run(worker._serve_until_terminated())

    (requests,) = harness.request_dirs
    # Field for field: the guest's file system is the same with and without a family's files to read.
    unbound = postern.SandboxProfile(
        rootfs=pathlib.Path('/opt/guest-root'),
        workspace=pathlib.Path('/workspace'),
        ro_binds=[('/opt/guest-root/etc/gitconfig', '/etc/gitconfig')],
        required_ro_binds=[
            ('/opt/guest-root/etc/alternatives', '/etc/alternatives'),
            (str(requests), '/run/themis/file-tool-requests'),
        ],
        env={
            'PATH': '/usr/local/bin:/usr/bin:/bin',
            'PYTHONNOUSERSITE': '1',
            'RIPGREP_CONFIG_PATH': '/usr/local/share/themis/ripgreprc',
        },
        host_uid=None,
        host_gid=None,
    )
    # The file tools' differs in the one variable: ripgrep reads the `grep` tool's config there.
    grep_tool = {'RIPGREP_CONFIG_PATH': '/usr/local/share/themis/ripgreprc-grep-tool'}
    assert {sandbox.name: sandbox.profile for sandbox in harness.sandboxes} == {
        'gate': unbound,
        'sandbox': unbound,
        'file_sandbox': dataclasses.replace(unbound, env=unbound.env | grep_tool),
        'git_sandbox': unbound,
    }


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_no_interpreter_in_any_guest_reads_a_per_user_site_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # The guest has no HOME, so that directory would lie in /workspace, where the agent writes: a `.pth` file
    # there would run at the start of every later launch, before the program the worker launched.
    with _wired_serve(monkeypatch, tmp_path, session=session) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4  # the self-test and three sandboxes
    assert all(sandbox.profile.env.get('PYTHONNOUSERSITE') == '1' for sandbox in harness.sandboxes)


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_ripgrep_reads_the_grep_tools_config_in_the_file_tools_guest_and_the_general_one_in_every_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # The `grep` tool's config names the file before a match and cuts a long line, also where `rg` reads a pipe:
    # in the guest that runs the agent's commands it would change what the agent's own `rg` prints.
    with _wired_serve(monkeypatch, tmp_path, session=session) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert {sandbox.name: sandbox.profile.env['RIPGREP_CONFIG_PATH'] for sandbox in harness.sandboxes} == {
        'gate': '/usr/local/share/themis/ripgreprc',
        'sandbox': '/usr/local/share/themis/ripgreprc',
        'file_sandbox': '/usr/local/share/themis/ripgreprc-grep-tool',
        'git_sandbox': '/usr/local/share/themis/ripgreprc',
    }


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_no_guest_is_pointed_at_a_reference_cache_or_a_reference_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # htslib looks a CRAM's references up by checksum along REF_PATH and keeps a copy of each one it fetches under
    # REF_CACHE, or under HOME. In the guest such a copy would lie in memory or in the Analysis's repository, so a
    # reader is handed the served FASTA by name and the environment names none of the three.
    with _wired_serve(monkeypatch, tmp_path, session=session) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.sandboxes) == 4
    assert not any({'REF_CACHE', 'REF_PATH', 'HOME'} & set(sandbox.profile.env) for sandbox in harness.sandboxes)


@pytest.mark.usefixtures('_env')
def test_with_a_familys_files_in_the_map_every_launch_that_serves_the_agent_goes_through_the_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(
        monkeypatch,
        tmp_path,
        session=registry_harness.family_session(_FAMILY),
        on_session=_call_shell_and_a_file_tool,
    ) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The start's call, and one before the launch of each of the two tool calls.
    assert harness.auth.calls == 3
    assert len(harness.named['sandbox'].launches) == 2
    assert len(harness.named['file_sandbox'].launches) == 1


@pytest.mark.usefixtures('_env')
@_NO_DATASET_FILE
def test_with_the_reference_data_alone_in_the_map_no_launch_is_gated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    session: auth_pb2.SessionContext,
    records: Sequence[object],
) -> None:
    # The gate asks whether the session still resolves, and no session's access decides who reads reference data.
    with _wired_serve(
        monkeypatch, tmp_path, session=session, records=records, on_session=_call_shell_and_a_file_tool
    ) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert harness.auth.calls == 1
    assert len(harness.named['sandbox'].launches) == 2
    assert len(harness.named['file_sandbox'].launches) == 1


@pytest.mark.usefixtures('_env')
@_NO_DATASET_FILE
def test_with_no_dataset_file_the_file_channel_serves_the_reference_data_alone_and_is_proven_before_the_ack(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    session: auth_pb2.SessionContext,
    records: Sequence[object],
) -> None:
    # Reference data is no family's, so a session reads it whatever its scope lists.
    with _wired_serve(monkeypatch, tmp_path, session=session, records=records) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The map the file channel's process serves, whose names are what it lists to a guest that asks for them.
    assert set(harness.process.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    proof = harness.named['sandbox'].at_launch[0]
    assert (proof.restored, proof.acked) == (False, [])
    assert len(harness.storage.media_requests()) == 2
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []


@pytest.mark.usefixtures('_env')
def test_a_session_of_the_empty_scope_asks_neither_the_registry_nor_a_projects_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert harness.registry_asked == []
    # The requests to storage are those of the reference data: one for the bucket, one that lists the snapshots of
    # PanelApp Australia, one for each file, and the two reads of the proof.
    assert all(f'/b/{_RESOURCES_BUCKET}/' in asked.path for asked in harness.storage.asked)
    reads = harness.storage.media_requests()
    assert len(reads) == 2
    assert len(harness.storage.asked) - len(reads) == dataset_fakes.REFERENCE_REQUESTS


def _starting(
    session: dataset_fakes.Answer | None = None,
    change: Callable[[_Harness], None] | None = None,
    *,
    records: Sequence[object] = (_READS,),
    channel_start_error: Exception | None = None,
) -> _ScenarioSetup:
    """A start whose auth service answers `session`, over storage that `change` has changed."""

    def prepare(stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> _Harness:
        harness = stack.enter_context(
            _wired_serve(
                monkeypatch, tmp_path, session=session, records=records, channel_start_error=channel_start_error
            )
        )
        if change is not None:
            change(harness)
        return harness

    return prepare


def _the_projects_storage_refuses(harness: _Harness) -> None:
    harness.storage.refuse(_PROJECT_BUCKET)


def _the_resources_bucket_refuses(harness: _Harness) -> None:
    harness.storage.refuse(_RESOURCES_BUCKET)


def _storage_fails(harness: _Harness) -> None:
    harness.storage.failing.append(501)


def _the_reads_have_no_index(harness: _Harness) -> None:
    harness.storage.remove(_PROJECT_BUCKET, _READS_INDEX_OBJECT)


def _the_genome_has_no_fasta(harness: _Harness) -> None:
    harness.storage.remove(_RESOURCES_BUCKET, _REFERENCE.fasta_object)


def _the_genome_has_no_index(harness: _Harness) -> None:
    harness.storage.remove(_RESOURCES_BUCKET, _REFERENCE.index_object)


_A_FAMILY = registry_harness.family_session(_FAMILY)
_TWO_ACTIVE_CRAMS = (
    _READS,
    registry_harness.indexed('24', registry_harness.ALIGNED_READS, ['s-712'], 'cram/inst-0042-rerun.cram'),
)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'verdict'),
    [
        (_starting(grpc.StatusCode.PERMISSION_DENIED), session_files.Verdict.SESSION_TOKEN),
        (_starting(grpc.StatusCode.INTERNAL), session_files.Verdict.SESSION_RECORD),
        (_starting(registry_harness.scopeless_session()), session_files.Verdict.NO_DATA_SCOPE),
        (_starting(_A_FAMILY, _the_projects_storage_refuses), session_files.Verdict.PROJECT_STORAGE),
        (_starting(_A_FAMILY, records=_TWO_ACTIVE_CRAMS), session_files.Verdict.REGISTRY_RECORDS),
        (_starting(_A_FAMILY, _the_reads_have_no_index), session_files.Verdict.FILE_CHECK),
    ],
    ids=lambda value: value.name if isinstance(value, session_files.Verdict) else '',
)
def test_a_verdict_at_the_start_acks_and_stops_the_item_without_restoring_or_serving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    verdict: session_files.Verdict,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with contextlib.ExitStack() as stack:
        harness = prepare(stack, monkeypatch, tmp_path)
        asyncio.run(worker._serve_until_terminated())

    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == [_WORK_ID]
    # No sandbox was built for the session, so no guest can have run, and no file channel's process was started.
    _assert_start_cleaned_up(harness)
    assert harness.process_starts == 0
    assert harness.at_restored == []
    assert harness.sessions_served == 0
    # The verdict is in the session's trace by its name; its message, which names ids, stays in the log.
    (session,) = (span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session')
    assert session.status.status_code is trace.StatusCode.ERROR
    assert session.attributes is not None
    assert session.attributes['error.type'] == verdict.value


class _RecordTwiceRegistry(registry_harness.FilesOnlyBackend):
    """A registry adapter that breaks the port's contract, which the service answers with INTERNAL."""

    def __init__(self) -> None:
        self._registry = _registry(_READS)

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        answered = await self._registry.list_family_file_locations(project_id, family_ids)
        return {
            family_id: dataclasses.replace(family, records=family.records * 2) for family_id, family in answered.items()
        }


def _the_registry_adapter_is_broken(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Harness:
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, session=_A_FAMILY, registry=_RecordTwiceRegistry()))


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'prepare',
    [
        _starting(grpc.StatusCode.UNAVAILABLE),
        _starting(dataset_fakes.Unmarked(grpc.StatusCode.PERMISSION_DENIED)),
        _starting(_A_FAMILY, _storage_fails),
        _the_registry_adapter_is_broken,
        # The reference data is the deployment's own to hold and to grant, so every way of failing to read it
        # leaves the item for a retry: a session's work item is never ended over it. Every session reads it, so
        # the fault is the same for one whose scope lists no family.
        _starting(_A_FAMILY, _the_resources_bucket_refuses),
        _starting(_A_FAMILY, _the_genome_has_no_fasta),
        _starting(_A_FAMILY, _the_genome_has_no_index),
        _starting(None, _the_resources_bucket_refuses),
        _starting(None, _the_genome_has_no_fasta),
        _starting(None, _the_genome_has_no_index),
    ],
    ids=[
        'the auth service cannot answer',
        "the platform refuses the worker's call to the auth service",
        'storage fails',
        'the sample metadata service fails',
        'the resources bucket refuses the sandbox account',
        'no FASTA of the reference genome',
        'no index of the reference genome',
        'the empty scope: the resources bucket refuses the sandbox account',
        'the empty scope: no FASTA of the reference genome',
        'the empty scope: no index of the reference genome',
    ],
)
def test_a_fault_at_the_start_leaves_the_item_unacked_and_builds_no_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, prepare: _ScenarioSetup
) -> None:
    faults = (grpc.RpcError, object_storage.StorageFaultError, reference_data.ReferenceFaultError)
    with contextlib.ExitStack() as stack:
        harness = prepare(stack, monkeypatch, tmp_path)
        with pytest.raises(faults):
            asyncio.run(worker._serve_until_terminated())

    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_start_cleaned_up(harness)
    assert harness.process_starts == 0


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_a_file_channel_that_cannot_be_proven_is_a_fault_before_the_restore_and_the_ack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # Every file passed its check, and a guest still cannot read one: found here, before the ack, and not by the
    # first tool call of an execution that is no longer retried. The proof's launch has no listener on its port.
    with (
        _wired_serve(monkeypatch, tmp_path, session=session, hands_over=False) as harness,
        pytest.raises(channel_proof.ChannelProofError, match='nothing listens'),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert harness.at_restored == []
    assert not (harness.workspace / '.git').exists()
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    # The channel's process and everything built beside it is taken down again.
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_each_client_is_built_on_the_channel_to_its_own_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The start's two calls arrived at the services they are for.
    assert harness.auth.calls == 1
    assert harness.registry_asked == [[_FAMILY]]
    assert harness.forwarders == {
        'hello': _HELLO_TARGET,
        'evidence': _EVIDENCE_TARGET,
        'sample metadata': _SAMPLE_METADATA_TARGET,
    }
    # One channel per service: the start's call for the file locations and the hatch's forwarder share theirs.
    assert sorted(harness.opened) == sorted([_HELLO_TARGET, _EVIDENCE_TARGET, _AUTH_TARGET, _SAMPLE_METADATA_TARGET])
    # Each channel presents a token minted for the service it dials: the platform refuses any other audience.
    assert harness.audiences == {
        _AUTH_TARGET: 'https://auth.themis.example',
        _SAMPLE_METADATA_TARGET: 'https://sample-metadata.themis.example',
        _HELLO_TARGET: 'https://hello.themis.example',
        _EVIDENCE_TARGET: 'https://evidence.themis.example',
    }


@pytest.mark.usefixtures('_env')
def test_the_channels_of_the_starts_two_calls_bound_the_wait_between_two_attempts_to_connect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Each of the two calls waits for its connection, which comes at one of its channel's attempts to connect.
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    bounded = connection_wait.reconnecting_within(session_files.RECONNECT_WAIT_S)
    assert harness.channel_options[_AUTH_TARGET] == bounded
    assert harness.channel_options[_SAMPLE_METADATA_TARGET] == bounded


@pytest.mark.usefixtures('_env')
def test_the_start_and_each_launch_give_the_auth_service_the_deadline_that_fits_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    async def during_session(harness: _Harness, factory: _ToolsFactory) -> None:
        await _session_tools(harness, factory)['shell'].call({'command': 'true', 'intent': 'nothing'})

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), on_session=during_session
    ) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The start can wait for an auth service that has to start first; a launch has what a tool call leaves it.
    of_the_start, of_the_launch = harness.auth.deadlines
    assert of_the_start == pytest.approx(session_files.RESOLVE_TIMEOUT_S, abs=5)
    assert of_the_launch == pytest.approx(launch_gate.RESOLVE_TIMEOUT_S, abs=5)
    assert launch_gate.RESOLVE_TIMEOUT_S + 10 < session_files.RESOLVE_TIMEOUT_S


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_each_tool_launches_in_its_own_sandbox_with_the_hatches_that_sandbox_is_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=session, on_session=_call_shell_and_a_file_tool) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert [sandbox.name for sandbox in harness.sandboxes] == ['gate', 'sandbox', 'file_sandbox', 'git_sandbox']
    sandbox, file_sandbox, git_sandbox = harness.sandboxes[1:]
    # After the proof's launch, the `shell` call's; the file tool's; and the worker's own git's.
    assert [(tuple(launched[:3]), launched[-1]) for launched in sandbox.launches[1:]] == [(worker._GUEST_SHELL, 'true')]
    assert [tuple(launched[:3]) for launched in file_sandbox.launches] == [worker._GUEST_FILE_TOOL]
    assert {launched[0] for launched in git_sandbox.launches} == {'git'}
    assert 'clone' in _git_launched(harness)
    assert 'push' in harness.torn_down()
    # A file tool reaches nothing beyond /workspace; the agent's commands and the worker's git reach the service
    # hatch and both git hatches, and the agent's commands the file channel's port, whatever the session's scope.
    assert file_sandbox.hatches == []
    assert len(git_sandbox.hatches) == 3
    assert sandbox.hatches == git_sandbox.hatches
    assert [forwarded.guest_port for forwarded in sandbox.forwards] == [harness.guest_port]
    assert file_sandbox.forwards == git_sandbox.forwards == []
    # The service hatch is the one built over the sample metadata forwarder with the others.
    (service_hatch,) = harness.grpc_hatches
    assert service_hatch in sandbox.hatches


@pytest.mark.usefixtures('_env')
def test_the_settings_keep_the_two_credentials_out_of_their_repr() -> None:
    shown = repr(worker._settings())
    assert _SESSION_TOKEN not in shown
    assert _ENVIRONMENT_KEY not in shown
    assert _SESSION_ID in shown


@pytest.mark.usefixtures('_env')
def test_a_start_that_outruns_its_deadline_is_a_fault(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    # A start that ran past the reclaim window would be dispatched again underneath itself.
    monkeypatch.setattr(session_files, 'START_TIMEOUT_S', 0.2)
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        harness.auth.stall_s = 1.0
        with pytest.raises(TimeoutError):
            asyncio.run(worker._serve_until_terminated())

    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    assert harness.at_restored == []
    _assert_start_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'serve_error',
    [None, RuntimeError('lease lost'), _SIGTERM],
    ids=['the session ends', 'the session loop raises', 'SIGTERM'],
)
def test_the_file_channels_process_is_stopped_before_the_push_and_reaped_after_it_on_every_way_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, serve_error: Exception | None
) -> None:
    ends_as = {None: None, _SIGTERM: worker.TerminatedError}.get(serve_error, RuntimeError)
    with (
        _wired_serve(
            monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), serve_error=serve_error
        ) as harness,
        contextlib.nullcontext() if ends_as is None else pytest.raises(ends_as),
    ):
        asyncio.run(worker._serve_until_terminated())

    # The stop is asked as soon as the session's loop has ended: the push launches without the process's port. The
    # process's exit is waited for once the push is done, and before anything a launch used is closed.
    assert harness.sessions_served == 1
    (stopped,) = harness.process.stops
    (reaped,) = harness.process.reaps
    assert stopped.acked == [_WORK_ID]
    assert 'push' not in harness.torn_down(stopped)
    assert 'push' in harness.torn_down(reaped)
    assert reaped.closed == []
    # The process unlinks its control socket as it stops, so the socket's directory outlasts the reap.
    assert reaped.control_directory
    assert not harness.process.control.parent.exists()
    # The storage client outlasts every sandbox, and is closed once.
    assert harness.closed.count('storage client') == 1
    closed_at = harness.closed.index
    assert max(closed_at(name) for name in ('sandbox', 'file_sandbox', 'git_sandbox')) < closed_at('storage client')
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_the_file_channels_process_is_started_with_none_of_the_workers_credentials_or_addresses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The environment the supervisor builds from nothing, and not the worker's own: none of the names the worker
    # requires for itself is in it, so neither credential and no address of a service is.
    environment = harness.process.environment
    assert not set(_REQUIRED_ENV) & set(environment)
    held = ' '.join(environment.values())
    assert _SESSION_TOKEN not in held
    assert _ENVIRONMENT_KEY not in held
    # The fraction of traces recorded is the worker's, so the two agree about a trace.
    assert environment['THEMIS_TRACE_SAMPLE_RATIO'] == '0'


@pytest.mark.usefixtures('_env')
def test_the_workers_own_storage_client_is_built_for_the_starts_checks_and_no_more(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The checks make that many requests at once and the proof's own read is one. The connections that the guest's
    # reads take are those of the file channel's process.
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    assert harness.storage_connections == [file_checks.REQUESTS_AT_ONCE]


@pytest.mark.usefixtures('_env')
def test_the_worker_builds_no_file_channel_in_its_own_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    built: list[file_channel.FileChannel] = []

    class _Recorded(file_channel.FileChannel):
        def __init__(self, *args: object, **kwargs: object) -> None:
            built.append(self)
            super().__init__(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(file_channel, 'FileChannel', _Recorded)
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as harness:
        asyncio.run(worker._serve_until_terminated())

    # The one channel is that of what stands in for the file channel's process, which served the proof's launch.
    assert built == [harness.process.channel]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'start_error',
    [
        channel_supervisor.FileChannelStartError(
            "the file channel's process did not say that it serves in time, and was killed", -signal.SIGKILL
        ),
        channel_supervisor.FileChannelStartError(
            "the file channel's process ended its readiness descriptor without saying that it serves, and exited "
            'with status 3',
            file_channel_process.COULD_NOT_START,
        ),
        file_channel_process.MalformedFileMapError('the file map is a line of 9000000 bytes, and one may have 8388608'),
    ],
    ids=['the process was not ready in time', 'the process could not start', 'the file map is too long for its line'],
)
def test_a_file_channel_process_that_does_not_start_is_a_fault_before_the_ack_and_builds_no_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, start_error: Exception
) -> None:
    with (
        _wired_serve(
            monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), channel_start_error=start_error
        ) as harness,
        pytest.raises(type(start_error)) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    # The error leaves the worker as it is, so the execution's log has its message and the item stays for a retry.
    assert raised.value is start_error
    assert harness.process_starts == 1
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_start_cleaned_up(harness)


def _sigterm_during_the_start(times: int = 1) -> Callable[[_Harness], None]:
    """Have SIGTERM arrive while the file channel's process starts, `times` over, and nowhere else.

    The start's thread has the event loop send each signal and waits until the loop has run the worker's handler
    for it, so every request for the serving's end is made before the start returns or raises.
    """

    def sigterm_and_wait(harness: _Harness) -> None:
        for _ in range(times):
            harness.on_loop(_sigterm_was_handled)

    return sigterm_and_wait


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('times', [1, 2], ids=['one cancellation', 'a second cancellation'])
def test_a_cancellation_while_the_file_channels_process_starts_waits_for_the_start_and_reaps_the_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, times: int
) -> None:
    # The start runs on a thread that a cancellation does not reach. Nothing after the cancelled wait holds what
    # that thread starts, so the wait itself reaps it. A wait for the start that a second cancellation ended would
    # leave what the start's thread goes on to start with nothing that stops or reaps it.
    with (
        _wired_serve(monkeypatch, tmp_path, during_channel_start=_sigterm_during_the_start(times)) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert len(harness.process.reaps) == 1
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_start_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_a_start_that_fails_while_a_cancellation_waits_for_it_is_logged_and_the_cancellation_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    start_error = channel_supervisor.FileChannelStartError(
        "the file channel's process did not say that it serves in time, and was killed", -signal.SIGKILL
    )
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(
            monkeypatch,
            tmp_path,
            channel_start_error=start_error,
            during_channel_start=_sigterm_during_the_start(),
        ) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert [record.exc_info[1] for record in caplog.records if record.exc_info] == [start_error]
    assert harness.processes == []
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []


@pytest.mark.usefixtures('_env')
def test_a_process_that_does_not_stop_cleanly_after_a_cancelled_start_is_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(
            monkeypatch, tmp_path, stop_status=-signal.SIGKILL, during_channel_start=_sigterm_during_the_start()
        ),
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    logged = [record.getMessage() for record in caplog.records if record.name == worker.__name__]
    assert logged == ["the file channel's process did not stop cleanly: it was ended by signal 9"]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('error', 'message'),
    [
        (
            postern.IsolationError('port opener /opt/venv/postern-listen was built from postern 0.7.0, not 0.8.0'),
            (
                "self-test of the file channel's port forward failed, refusing to serve: port opener "
                '/opt/venv/postern-listen was built from postern 0.7.0, not 0.8.0'
            ),
        ),
        (
            ConnectionError('port forward 7375: cannot hand the listener over: [Errno 111] Connection refused'),
            (
                "self-test of the file channel's port forward did not complete, refusing to serve: ConnectionError: "
                'port forward 7375: cannot hand the listener over: [Errno 111] Connection refused'
            ),
        ),
    ],
    ids=['a port opener of another version', 'a control socket that takes no connection'],
)
def test_a_forwarded_sandbox_that_does_not_pass_its_self_test_is_refused_before_the_proof_and_the_ack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, error: Exception, message: str
) -> None:
    with (
        _wired_serve(monkeypatch, tmp_path, forwarded_verify_error=error) as harness,
        pytest.raises(SystemExit) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert str(raised.value) == message
    assert raised.value.__cause__ is error
    # Nothing was proven or restored, and the process that was started for the execution is reaped all the same.
    assert harness.named['sandbox'].launches == []
    assert harness.at_restored == []
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_cleaned_up(harness)


async def _the_process_fails_serving(harness: _Harness, _factory: _ToolsFactory) -> None:
    harness.process.exit_unasked(file_channel_process.SERVING_FAILED)


@pytest.mark.usefixtures('_env')
def test_a_file_channel_process_that_dies_under_a_session_cancels_its_loop_and_the_push_still_runs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # No later launch could read a file. The execution ends as it does under SIGTERM: the session loop is
    # cancelled, which is what lets the SDK stop the work item it holds, and the push runs before the worker ends.
    with (
        _wired_serve(
            monkeypatch, tmp_path, serve_error=_UNTIL_CANCELLED, on_session=_the_process_fails_serving
        ) as harness,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value.status == file_channel_process.SERVING_FAILED
    assert harness.loop_left_cancelled
    assert 'push' in harness.torn_down()
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []
    _assert_cleaned_up(harness)
    # The session's trace says what ended it.
    (session,) = (span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session')
    assert session.attributes is not None
    assert session.attributes['error.type'] == f'{channel_supervisor.__name__}.FileChannelDiedError'


def _is_the_proof(sandbox: _HostSandbox) -> bool:
    """Whether the launch that `sandbox` has just begun is the proof of the file channel."""
    return sandbox.name == 'sandbox' and len(sandbox.launches) == 1


@pytest.mark.usefixtures('_env')
def test_a_file_channel_process_that_dies_before_the_ack_leaves_the_item_unacked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def dies_during_the_proof(harness: _Harness, sandbox: _HostSandbox, _argv: list[str]) -> None:
        if _is_the_proof(sandbox):
            harness.process.exit_unasked(-signal.SIGKILL)

    with (
        _wired_serve(monkeypatch, tmp_path, on_launch=dies_during_the_proof) as harness,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value.status == -signal.SIGKILL
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    assert harness.at_restored == []
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_an_exit_of_the_process_that_is_reported_once_the_worker_is_stopping_it_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The process exits as the session ends, before the stop is asked, and the report reaches the event loop while
    # the push runs. Cancelling then would end the push's wait for nothing.
    async def exits_as_the_session_ends(harness: _Harness, _factory: _ToolsFactory) -> None:
        harness.process.exit_unasked(0)

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, on_session=exits_as_the_session_ends) as harness,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert 'push' in harness.torn_down()
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []
    _assert_cleaned_up(harness)
    (reported,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert 'exited with status 0 while nothing had asked it to stop' in reported


@pytest.mark.usefixtures('_env')
def test_an_exit_of_the_process_under_a_sigterms_cancellation_does_not_cancel_the_session_loop_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # SIGTERM came first, and the worker ends on it.
    with (
        _wired_serve(
            monkeypatch,
            tmp_path,
            serve_error=_SIGTERM,
            when_cancelled=lambda harness: harness.process.exit_unasked(0),
        ) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    # The session loop got to the end of what it does when it is cancelled, which a second cancellation would cut
    # short.
    assert harness.loop_left_cancelled
    assert 'push' in harness.torn_down()
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'status',
    [5, -signal.SIGKILL, channel_supervisor.StatusUnknown.REAPED_ELSEWHERE],
    ids=['a fault while it stopped', 'killed after the wait', 'reaped by something else, so with no status'],
)
def test_a_file_channel_process_that_does_not_stop_cleanly_fails_the_execution_once_everything_else_has_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    status: _Status,
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, stop_status=status) as harness,
        pytest.raises(worker.FileChannelStopError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value.status == status
    # The session was served to its end, pushed and cleaned up before the worker failed.
    assert harness.sessions_served == 1
    assert 'push' in harness.torn_down()
    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == []
    _assert_cleaned_up(harness)
    (logged,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert logged == str(raised.value)


@pytest.mark.usefixtures('_env')
def test_what_ended_the_session_first_is_what_the_worker_ends_on_when_the_process_also_stops_uncleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(
            monkeypatch, tmp_path, stop_status=-signal.SIGKILL, serve_error=RuntimeError('lease lost')
        ) as harness,
        pytest.raises(RuntimeError, match='lease lost'),
    ):
        asyncio.run(worker._serve_until_terminated())

    _assert_cleaned_up(harness)
    # The process's own end is in the log and changes nothing else.
    (logged,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert 'did not stop cleanly: it was ended by signal 9' in logged


@pytest.mark.usefixtures('_env')
def test_a_process_that_died_under_a_session_is_in_the_log_once_as_the_exit_that_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, serve_error=_UNTIL_CANCELLED, on_session=_the_process_fails_serving),
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    # The reap gives that exit's status, which is no stop that failed.
    logged = [record.getMessage() for record in caplog.records if record.name == worker.__name__]
    assert logged == [f'{raised.value}; cancelling the serving of the session']


@pytest.mark.usefixtures('_env')
def test_an_exit_that_is_told_while_the_worker_reaps_the_process_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The process had exited, with status 0, when the restore ended on a verdict, and the supervisor tells of it
    # only during the reap, which no stop preceded. The worker was ending the process itself by then, so the
    # execution ends as any other whose restore was refused.
    def exits_and_is_told_at_the_reap(harness: _Harness, sandbox: _HostSandbox, _argv: list[str]) -> None:
        if _is_the_proof(sandbox):
            harness.process.exit_unasked(0, told_at_the_reap=True)

    refusing_backend = sheaf.LocalBackend(tmp_path / 'refusing-store')
    with (
        _serving_sheaf(refusing_backend, None) as target,
        _wired_serve(monkeypatch, tmp_path, sheaf_target=target, on_launch=exits_and_is_told_at_the_reap) as harness,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert harness.work_queue.acked == [_WORK_ID]
    assert harness.work_queue.stopped == [_WORK_ID]


@pytest.mark.usefixtures('_env')
def test_an_exit_told_before_the_acknowledgement_keeps_the_item_unacked_before_the_event_loop_has_acted_on_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The supervisor's thread has told of the exit, and the event loop has had no turn to act on the report when
    # the restore returns. The worker looks at the report itself before it acknowledges.
    with (
        _wired_serve(
            monkeypatch,
            tmp_path,
            on_restored=lambda harness: harness.process.exit_unasked(file_channel_process.SERVING_FAILED),
        ) as harness,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value.status == file_channel_process.SERVING_FAILED
    assert len(harness.at_restored) == 1
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []


@pytest.mark.usefixtures('_env')
def test_a_sigterm_during_the_push_lets_the_push_end_and_is_what_the_worker_ends_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    committed_sha: list[str] = []

    async def commit(harness: _Harness, _factory: _ToolsFactory) -> None:
        committed_sha.append(_commit_in_workspace(harness.workspace, 'report.md', 'agent finding\n'))

    def sigterm_during_the_push(harness: _Harness, sandbox: _HostSandbox, argv: list[str]) -> None:
        # The restore pushes the repository's first commit: the teardown's push is the one after it.
        if sandbox.name == 'git_sandbox' and argv[1] == 'push' and harness.at_restored:
            harness.on_loop(_sigterm_was_handled)

    with (
        _wired_serve(monkeypatch, tmp_path, on_session=commit, on_launch=sigterm_during_the_push) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert harness.store.read().refs['refs/heads/main'] == committed_sha[0]
    _assert_cleaned_up(harness)


@pytest.mark.usefixtures('_env')
def test_a_sigterm_before_the_start_ends_the_execution_before_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    class _ClientThatOpensSlowly(_Client):
        @override
        async def __aenter__(self) -> Self:
            await _sigterm_was_handled()
            return await super().__aenter__()

    with (
        _wired_serve(monkeypatch, tmp_path, client_class=_ClientThatOpensSlowly) as harness,
        pytest.raises(worker.TerminatedError),
    ):
        asyncio.run(worker._serve_until_terminated())

    assert harness.auth.calls == 0
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []


@pytest.mark.usefixtures('_env')
def test_a_fault_between_the_start_of_the_process_and_the_sessions_sandboxes_reaps_the_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    hatch_error = RuntimeError('the hatch could not bind its socket')
    with (
        _wired_serve(monkeypatch, tmp_path, hatch_error=hatch_error) as harness,
        pytest.raises(RuntimeError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value is hatch_error
    assert len(harness.process.reaps) == 1
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    assert [sandbox.name for sandbox in harness.sandboxes] == ['gate']


@pytest.mark.usefixtures('_env')
def test_a_process_that_exits_before_its_start_returns_ends_the_execution_as_its_death(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The supervisor can tell of an exit before the start has returned the process to the worker.
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, exits_as_it_starts=file_channel_process.SERVING_FAILED) as harness,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    assert raised.value.status == file_channel_process.SERVING_FAILED
    assert len(harness.process.reaps) == 1
    assert harness.work_queue.acked == []
    assert harness.work_queue.stopped == []
    _assert_start_cleaned_up(harness)
    logged = [record.getMessage() for record in caplog.records if record.name == worker.__name__]
    assert logged == [f'{raised.value}; cancelling the serving of the session']


def _the_process_dies(harness: _Harness) -> None:
    harness.process.exit_unasked(file_channel_process.SERVING_FAILED)


def _sigterm_arrives_now(_harness: _Harness) -> None:
    _sigterm()


@pytest.mark.parametrize(
    ('asked_by', 'ends_as'),
    [(_the_process_dies, channel_supervisor.FileChannelDiedError), (_sigterm_arrives_now, worker.TerminatedError)],
    ids=["the process's exit", 'SIGTERM'],
)
@pytest.mark.usefixtures('_env')
def test_what_the_session_loop_raises_while_it_is_ended_is_the_cause_of_the_error_the_worker_ends_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    asked_by: Callable[[_Harness], None],
    ends_as: type[Exception],
) -> None:
    # A task group raises what its tasks raised while it was cancelled, as a group and in place of the
    # cancellation. The SDK's loop is such a group: a task of it that fails as the loop is cancelled leaves so.
    failure = RuntimeError('a task of the session loop failed as it was cancelled')

    async def fails_when_cancelled() -> None:
        try:
            await anyio.sleep_forever()
        except asyncio.CancelledError:
            raise failure from None

    async def a_loop_with_a_task_that_fails(harness: _Harness, _factory: _ToolsFactory) -> None:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(fails_when_cancelled)
            asked_by(harness)
            await anyio.sleep(_WAIT_S)  # what asks for the end cancels this long before
            raise _UNTIL_CANCELLED

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, on_session=a_loop_with_a_task_that_fails) as harness,
        pytest.raises(ends_as) as raised,
    ):
        asyncio.run(worker._serve_until_terminated())

    raised_meanwhile = raised.value.__cause__
    assert isinstance(raised_meanwhile, ExceptionGroup)
    assert raised_meanwhile.exceptions == (failure,)
    assert [record.exc_info[1] for record in caplog.records if record.exc_info] == [raised_meanwhile]
    assert 'push' in harness.torn_down()
    # The session's trace names what asked for the end, and not what the loop raised on its way out.
    (session,) = (span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session')
    assert session.attributes is not None
    assert session.attributes['error.type'] == f'{ends_as.__module__}.{ends_as.__qualname__}'


@pytest.mark.usefixtures('_env')
def test_the_event_loop_runs_while_the_sandbox_with_the_port_is_self_tested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The report of an exit of the file channel's process reaches the worker through the event loop.
    turned: list[bool] = []

    def a_turn_of_the_loop(harness: _Harness) -> None:
        assert harness.loop is not None
        turn = threading.Event()
        harness.loop.call_soon_threadsafe(turn.set)
        turned.append(turn.wait(_WAIT_S))

    with _wired_serve(monkeypatch, tmp_path, during_forwarded_self_test=a_turn_of_the_loop):
        asyncio.run(worker._serve_until_terminated())

    assert turned == [True]


@pytest.mark.usefixtures('_env')
def test_a_failed_self_test_of_the_sandbox_with_the_port_is_a_span_with_the_type_of_what_postern_raised(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    error = ConnectionError('port forward 7375: cannot hand the listener over: [Errno 111] Connection refused')
    with _wired_serve(monkeypatch, tmp_path, forwarded_verify_error=error), pytest.raises(SystemExit):
        asyncio.run(worker._serve_until_terminated())

    (self_test,) = (
        span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox.self_test_port_forward'
    )
    assert self_test.status.status_code is trace.StatusCode.ERROR
    assert self_test.attributes is not None
    # What the launch raised, and not the exit that the worker makes of it.
    assert self_test.attributes['error.type'] == 'builtins.ConnectionError'


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('status', 'message'),
    [
        (
            file_channel_process.SERVING_FAILED,
            (
                "the file channel's process exited with status 4 while nothing had asked it to stop; the execution "
                'was ended'
            ),
        ),
        (
            -signal.SIGKILL,
            (
                "the file channel's process was ended by signal 9 while nothing had asked it to stop; the execution "
                'was ended'
            ),
        ),
        (
            channel_supervisor.StatusUnknown.REAPED_ELSEWHERE,
            (
                "the file channel's process ended with an unknown status (something else in the worker reaped it) "
                'while nothing had asked it to stop; the execution was ended'
            ),
        ),
    ],
    ids=['it exited by itself', 'a signal ended it', 'something else reaped it'],
)
def test_the_worker_exits_on_a_dead_file_channel_process_with_a_message_that_names_it_and_its_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, status: _Status, message: str
) -> None:
    async def the_process_exits(harness: _Harness, _factory: _ToolsFactory) -> None:
        harness.process.exit_unasked(status)

    with (
        _wired_serve(monkeypatch, tmp_path, serve_error=_UNTIL_CANCELLED, on_session=the_process_exits),
        pytest.raises(SystemExit) as exited,
    ):
        worker.main()

    # An exit with a message prints it and has the status 1.
    assert exited.value.code == message


@pytest.mark.usefixtures('_env')
def test_the_worker_exits_on_sigterm_with_a_message_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, serve_error=_SIGTERM), pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == 'terminated by SIGTERM; teardown attempted'


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('status', 'message'),
    [
        (-signal.SIGKILL, "the file channel's process did not stop cleanly: it was ended by signal 9"),
        (
            channel_supervisor.StatusUnknown.REAPED_ELSEWHERE,
            (
                "the file channel's process did not stop cleanly: it ended with an unknown status (something else "
                'in the worker reaped it)'
            ),
        ),
    ],
    ids=['it had to be killed', 'something else reaped it'],
)
def test_the_worker_exits_non_zero_on_a_file_channel_process_that_did_not_stop_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, status: _Status, message: str
) -> None:
    with _wired_serve(monkeypatch, tmp_path, stop_status=status), pytest.raises(SystemExit) as exited:
        worker.main()

    assert exited.value.code == message


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'template',
    ['gs://site-ds-a-test', 'gs://{project}-{project}', 'site-{project}-test', 'gs://site-{project}-test/tables'],
    ids=['no placeholder', 'the placeholder twice', 'no scheme', 'below a bucket'],
)
def test_a_storage_template_that_names_no_projects_bucket_fails_at_boot(
    monkeypatch: pytest.MonkeyPatch, template: str
) -> None:
    # Whatever the session's scope turns out to be: a template without the placeholder would give every Project
    # the same storage.
    monkeypatch.setenv('THEMIS_DATASET_STORAGE_TEMPLATE', template)
    with pytest.raises(SystemExit, match='THEMIS_DATASET_STORAGE_TEMPLATE'):
        asyncio.run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'name',
    ['gs://example-resources', 'example-resources/reference', '--resources', 'Example-Resources'],
    ids=['a URI', 'below a bucket', 'a leading dash', 'not lowercase'],
)
def test_a_resources_bucket_setting_that_is_no_bucket_name_fails_at_boot(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # Before the session is resolved, as for the template: every session's start asks storage about the bucket.
    monkeypatch.setenv('THEMIS_RESOURCES_BUCKET', name)
    with pytest.raises(SystemExit, match='THEMIS_RESOURCES_BUCKET'):
        asyncio.run(worker._serve_until_terminated())


# The steps of a start whose scope lists a family, in the design's order, as the session's trace names them.
_START_STEPS = [
    'sandbox.self_test',
    'sandbox.resolve_session',
    'sandbox.probe_dataset_storage',
    'sandbox.list_file_locations',
    'sandbox.check_dataset_files',
    'sandbox.probe_resources_bucket',
    'sandbox.check_reference_files',
    'sandbox.start_file_channel',
    'sandbox.self_test_port_forward',
]
# The steps a session of the empty scope has none of: those that ask about a family's files.
_FAMILY_STEPS = {'sandbox.probe_dataset_storage', 'sandbox.list_file_locations', 'sandbox.check_dataset_files'}
# Every attribute a span of the start may carry: the session's id on its own span, counts, and an error's type.
_START_KEYS = {
    'gen_ai.conversation.id',
    tool_tracing.FILE_SETS_COUNT,
    tool_tracing.FILES_COUNT,
    'error.type',
}


@pytest.mark.usefixtures('_env')
def test_each_step_of_a_start_with_files_is_a_span_under_the_sessions_that_shows_counts_and_no_data(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)):
        asyncio.run(worker._serve_until_terminated())

    session, children = _session_and_its_children(recorded_spans)
    steps = {span.name: span for span in children if span.name in _START_STEPS}
    # Each step once, the isolation self-test among them, in the order the start ran them.
    assert [span.name for span in children if span.name in _START_STEPS] == _START_STEPS
    assert all(span.status.status_code is trace.StatusCode.UNSET for span in steps.values())
    assert steps['sandbox.list_file_locations'].attributes == {
        tool_tracing.FILE_SETS_COUNT: 1,
        tool_tracing.FILES_COUNT: 2,
    }
    assert steps['sandbox.check_dataset_files'].attributes == {tool_tracing.FILES_COUNT: 2}
    assert steps['sandbox.check_reference_files'].attributes == {
        tool_tracing.FILES_COUNT: len(dataset_fakes.REFERENCE_GUEST_PATHS)
    }
    # The session's id is on the session's own span, which was open before the first step, and on no other.
    assert session.attributes == {'gen_ai.conversation.id': _SESSION_ID}
    assert _SESSION_ID not in _shown(children)
    assert all(set(span.attributes or {}) <= _START_KEYS for span in steps.values())
    never_shown = (
        str(tmp_path),
        _PROJECT_BUCKET,
        _RESOURCES_BUCKET,
        registry_harness.PROJECT,
        _FAMILY,
        's-712',
        'inst-0042',
        _SESSION_TOKEN,
        _WORK_ID,
        _ENVIRONMENT_KEY,
    )
    shown = _shown(recorded_spans.get_finished_spans())
    assert not [never for never in never_shown if never in shown]


@pytest.mark.usefixtures('_env')
def test_a_start_of_the_empty_scope_has_a_span_for_the_reference_data_and_none_for_a_step_it_did_not_take(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with _wired_serve(monkeypatch, tmp_path):
        asyncio.run(worker._serve_until_terminated())

    _, children = _session_and_its_children(recorded_spans)
    steps = {span.name: span for span in children if span.name in _START_STEPS}
    assert [span.name for span in children if span.name in _START_STEPS] == [
        step for step in _START_STEPS if step not in _FAMILY_STEPS
    ]
    assert steps['sandbox.check_reference_files'].attributes == {
        tool_tracing.FILES_COUNT: len(dataset_fakes.REFERENCE_GUEST_PATHS)
    }


_START_ERROR = channel_supervisor.FileChannelStartError(
    "the file channel's process did not say that it serves in time, and was killed", -signal.SIGKILL
)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'failed', 'error_type'),
    [
        (
            _starting(grpc.StatusCode.PERMISSION_DENIED),
            'sandbox.resolve_session',
            'themis.clients.auth.session.UnresolvedSessionError',
        ),
        (
            _starting(_A_FAMILY, _storage_fails),
            'sandbox.probe_dataset_storage',
            'themis.services.sandbox_worker.object_storage.StorageFaultError',
        ),
        (
            _starting(_A_FAMILY, _the_reads_have_no_index),
            'sandbox.check_dataset_files',
            'themis.services.sandbox_worker.file_checks.FileCheckError',
        ),
        (
            _starting(_A_FAMILY, _the_resources_bucket_refuses),
            'sandbox.probe_resources_bucket',
            'themis.services.sandbox_worker.reference_data.ReferenceFaultError',
        ),
        (
            _starting(None, _storage_fails),
            'sandbox.probe_resources_bucket',
            'themis.services.sandbox_worker.object_storage.StorageFaultError',
        ),
        (
            _starting(_A_FAMILY, _the_genome_has_no_index),
            'sandbox.check_reference_files',
            'themis.services.sandbox_worker.reference_data.ReferenceFaultError',
        ),
        (
            _starting(None, _the_genome_has_no_index),
            'sandbox.check_reference_files',
            'themis.services.sandbox_worker.reference_data.ReferenceFaultError',
        ),
        (
            _starting(None, channel_start_error=_START_ERROR),
            'sandbox.start_file_channel',
            'themis.services.sandbox_worker.channel_supervisor.FileChannelStartError',
        ),
    ],
    ids=[
        'the session does not resolve',
        'storage fails',
        'a file fails its check',
        'the resources bucket refuses the sandbox account',
        'storage fails, for the empty scope',
        'the reference genome lacks a file',
        'the reference genome lacks a file, for the empty scope',
        "the file channel's process does not start",
    ],
)
def test_a_step_of_the_start_that_fails_marks_its_span_and_no_later_step_has_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    prepare: _ScenarioSetup,
    failed: str,
    error_type: str,
) -> None:
    # A verdict ends the work item and returns, and a fault propagates: the trace has the step either way.
    faults = (
        object_storage.StorageFaultError,
        reference_data.ReferenceFaultError,
        channel_supervisor.FileChannelStartError,
    )
    with contextlib.ExitStack() as stack, contextlib.suppress(*faults):
        prepare(stack, monkeypatch, tmp_path)
        asyncio.run(worker._serve_until_terminated())

    session, children = _session_and_its_children(recorded_spans)
    steps = {span.name: span for span in children}
    attributes = steps[failed].attributes
    assert steps[failed].status.status_code is trace.StatusCode.ERROR
    assert attributes is not None
    assert attributes['error.type'] == error_type
    assert not steps[failed].events
    assert not set(_START_STEPS[_START_STEPS.index(failed) + 1 :]) & set(steps)
    assert session.status.status_code is trace.StatusCode.ERROR
    # The error's message names storage and the file, and stays in the log.
    shown = _shown(recorded_spans.get_finished_spans())
    assert _PROJECT_BUCKET not in shown
    assert _RESOURCES_BUCKET not in shown
    assert _READS_INDEX_OBJECT not in shown


@pytest.mark.usefixtures('_env')
def test_a_failed_isolation_self_test_is_in_the_sessions_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    unisolated = postern.IsolationError(f'no user namespace under {tmp_path}')
    with (
        _wired_serve(monkeypatch, tmp_path, verify_error=unisolated),
        pytest.raises(SystemExit, match='isolation self-test failed'),
    ):
        asyncio.run(worker._serve_until_terminated())

    session, (self_test,) = _session_and_its_children(recorded_spans)
    assert self_test.name == 'sandbox.self_test'
    # The step says what the launcher raised, and the session that the worker refused to serve.
    failed_as = {
        self_test: f'{postern.IsolationError.__module__}.IsolationError',
        session: 'builtins.SystemExit',
    }
    for span, error_type in failed_as.items():
        assert span.status.status_code is trace.StatusCode.ERROR
        assert span.attributes is not None
        assert span.attributes['error.type'] == error_type
    assert str(tmp_path) not in _shown([session, self_test])


@pytest.mark.usefixtures('_env')
def test_the_sdks_start_is_a_span_that_ends_when_the_sdk_asks_for_the_sessions_tools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The SDK retrieves the session and downloads its skills before it asks, and serves the session after."""
    ended: dict[str, bool] = {}

    def sdk_start_ended() -> bool:
        return any(span.name == 'sandbox.sdk_start' for span in recorded_spans.get_finished_spans())

    async def asks_for_tools(harness: _Harness, factory: _ToolsFactory) -> None:
        ended['before the tools were asked for'] = sdk_start_ended()
        _session_tools(harness, factory)
        ended['once they were'] = sdk_start_ended()
        with tool_tracing.step('sandbox.serving'):
            pass

    with _wired_serve(monkeypatch, tmp_path, on_session=asks_for_tools):
        asyncio.run(worker._serve_until_terminated())

    assert ended == {'before the tools were asked for': False, 'once they were': True}
    # What the session does after the start is the session's, not the start's.
    _, children = _session_and_its_children(recorded_spans)
    names = [span.name for span in children]
    assert names.index('sandbox.sdk_start') < names.index('sandbox.serving')


@pytest.mark.usefixtures('_env')
def test_the_client_the_worker_builds_makes_every_request_a_span(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())
    recorded_spans.clear()

    async def retrieve() -> None:
        answering = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, json={})))
        async with anthropic.AsyncAnthropic(
            **harness.client_arguments,  # pyright: ignore[reportArgumentType]
            http_client=answering,
        ) as client:
            await client.beta.sessions.retrieve(_SESSION_ID)

    asyncio.run(retrieve())

    (request,) = recorded_spans.get_finished_spans()
    assert request.name == 'GET /v1/sessions/{id}'
    assert _SESSION_ID not in _shown([request])


# The keepalive options a platform has names for; the SDK sets them on the connections of its default client.
_KEEPALIVE_OPTIONS = (
    (socket.SOL_SOCKET, socket.SO_KEEPALIVE),
    *(
        (socket.IPPROTO_TCP, getattr(socket, name))
        for name in ('TCP_KEEPIDLE', 'TCP_KEEPINTVL', 'TCP_KEEPCNT')
        if hasattr(socket, name)
    ),
)


@pytest.mark.usefixtures('_env')
def test_the_event_streams_connection_of_the_client_the_worker_builds_has_the_sdks_keepalive_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The worker hands the SDK no HTTP client, so the stream's socket is set up as the SDK sets its own up."""
    with _wired_serve(monkeypatch, tmp_path) as harness:
        asyncio.run(worker._serve_until_terminated())
    recorded_spans.clear()
    for proxy in ('HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(proxy, raising=False)

    async def options_of(client: anthropic.AsyncAnthropic) -> list[int]:
        async with client, client.beta.sessions.events.with_streaming_response.stream(_SESSION_ID) as response:
            connection = response.http_response.extensions['network_stream'].get_extra_info('socket')
            return [connection.getsockopt(level, option) for level, option in _KEEPALIVE_OPTIONS]

    async def of_both_clients() -> tuple[list[int], list[int]]:
        async def body(writer: asyncio.StreamWriter) -> None:
            await writer.drain()

        async with loopback_event_stream.serving(body) as base_url:
            timeout = loopback_event_stream.CLIENT_TIMEOUT_S
            plain = anthropic.AsyncAnthropic(auth_token='a-credential', base_url=base_url, timeout=timeout)
            built_as_the_worker_does = anthropic.AsyncAnthropic(  # pyright: ignore[reportCallIssue]
                **harness.client_arguments,  # pyright: ignore[reportArgumentType]
                base_url=base_url,
                timeout=timeout,
            )
            return await options_of(plain), await options_of(built_as_the_worker_does)

    the_sdks, the_workers = asyncio.run(of_both_clients())

    assert the_workers == the_sdks
    # Off on a socket nobody set up, so the options compared are ones the SDK set.
    assert the_workers[0] != 0
    # The connection compared was the event stream's, read through the span that counts it.
    assert [span.name for span in recorded_spans.get_finished_spans() if span.kind is trace.SpanKind.INTERNAL] == [
        event_stream_tracing.SPAN_NAME
    ]


_SKILL_ID = 'skill_test0001'
_SKILL_VERSION = '1700000000000001'
# Every id that the path of one of a session's requests holds.
_PATH_IDS = (_SESSION_ID, _WORK_ID, _ENVIRONMENT_ID, _SKILL_ID, _SKILL_VERSION)
# The one command the scripted session's agent runs, and what it prints. The command's own text does not hold what
# it prints, so a posted body that holds it is the command's output.
_OUTPUT = 'summary.md'
_COMMAND = "printf '%s.md\\n' summary"
# The API's answer to a heartbeat of a work item that the worker holds and that nothing is stopping.
_LEASE = {'last_heartbeat': 't1', 'ttl_seconds': 60, 'state': 'active', 'lease_extended': True}


@dataclasses.dataclass(frozen=True)
class _Request:
    """One request the scripted API received: its method, its path and query, and the body it carried."""

    method: str
    path: str
    query: str
    body: str

    @property
    def route(self) -> str:
        """The path with each id the session's requests carry replaced as a span's route replaces one."""
        return '/'.join('{id}' if part in _PATH_IDS else part for part in self.path.split('/'))

    @property
    def call(self) -> str:
        """The method and the last part of the path, which says what a request to the work queue asks for."""
        return f'{self.method} {self.path.rsplit("/", 1)[-1]}'


def _json(payload: object) -> httpx2.Response:
    return httpx2.Response(200, json=payload)


def _not_found() -> httpx2.Response:
    """The API's answer for what it does not hold, which the SDK raises at once and does not send again."""
    return httpx2.Response(404, json={'type': 'error', 'error': {'type': 'not_found_error', 'message': ''}})


def _sse(event: dict[str, object]) -> bytes:
    return f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'.encode()


def _skill_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('a-skill/SKILL.md', '# A skill\n')
    return buffer.getvalue()


class _ScriptedApi:
    """Stands in for the Anthropic API over one session, as the transport of the worker's client.

    The session's agent has one skill. The event stream asks for one ``shell`` call and says that the session
    has terminated once the call's result is posted, so the session lasts as long as the worker's own work.

    A test can have something happen while a request is on its way, received by the API and not yet answered
    (`answered`), which is where a cancellation of the task that sent it leaves the request without its answer.

    Attributes:
        requests: Each request received, in the order they arrived.
        unscripted: The requests among them that the script has no answer for, each answered with a 404.
        unanswered: The requests among them whose sender was cancelled before the answer.
        events: What a read of the event stream that holds yields, in place of the one ``shell`` call; `None`
            for that call. A test whose events need the run's harness sets it once it has the harness.
        meanwhile: What happens while a request is on its way, by the request's `_Request.call`. A test whose
            entry needs the run's harness adds it once it has the harness.
    """

    def __init__(
        self,
        *,
        drops: int,
        events: Callable[[], AsyncIterator[bytes]] | None = None,
        meanwhile: Mapping[str, Callable[[], Awaitable[object]]] | None = None,
        answers: Mapping[str, Callable[[], httpx2.Response]] | None = None,
    ) -> None:
        """Script the session.

        Args:
            drops: How many times the event stream breaks off after one event before one holds.
            events: What a read of the event stream that holds yields, in place of the one ``shell`` call.
            meanwhile: What happens while a request is on its way, by the request's `_Request.call`.
            answers: The answer to a request, by its `_Request.call`, in place of the scripted one.
        """
        self.requests: list[_Request] = []
        self.unscripted: list[_Request] = []
        self.unanswered: list[_Request] = []
        self.events = events
        self.meanwhile: dict[str, Callable[[], Awaitable[object]]] = {} if meanwhile is None else dict(meanwhile)
        self._drops_left = drops
        self._answers_of_a_test = {} if answers is None else dict(answers)
        self._result_posted = asyncio.Event()
        work = f'/v1/environments/{_ENVIRONMENT_ID}/work/{_WORK_ID}'
        session = f'/v1/sessions/{_SESSION_ID}'
        version = f'/v1/skills/{_SKILL_ID}/versions/{_SKILL_VERSION}'
        skill = {'skill_id': _SKILL_ID, 'type': 'custom', 'version': _SKILL_VERSION}
        self._answers: dict[tuple[str, str], Callable[[], httpx2.Response]] = {
            ('POST', f'{work}/ack'): lambda: _json({'id': _WORK_ID}),
            ('POST', f'{work}/heartbeat'): lambda: _json(_LEASE),
            ('POST', f'{work}/stop'): lambda: _json({'id': _WORK_ID}),
            ('GET', session): lambda: _json(
                {'id': _SESSION_ID, 'type': 'session', 'resources': [], 'agent': {'id': 'agent_1', 'skills': [skill]}}
            ),
            ('GET', version): lambda: _json({'id': 'skver_1', 'name': 'a-skill', **skill}),
            ('GET', f'{version}/content'): lambda: httpx2.Response(
                200, headers={'content-type': 'application/zip'}, content=_skill_archive()
            ),
            ('GET', f'{session}/events/stream'): self._attach,
            ('GET', f'{session}/events'): lambda: _json({'data': []}),
            ('POST', f'{session}/events'): self._take_result,
        }

    async def answered(self, request: httpx2.Request) -> httpx2.Response:
        """Receive `request`, let what the test has happen meanwhile happen, and answer it.

        Raises:
            asyncio.CancelledError: The task that sent the request was cancelled meanwhile: no answer is given.
        """
        received = _Request(request.method, request.url.path, request.url.query.decode(), request.content.decode())
        self.requests.append(received)
        meanwhile = self.meanwhile.get(received.call)
        if meanwhile is not None:
            try:
                await meanwhile()
            except asyncio.CancelledError:
                self.unanswered.append(received)
                raise
        answer = self._answers_of_a_test.get(received.call) or self._answers.get((received.method, received.path))
        if answer is None:
            self.unscripted.append(received)
            return _not_found()
        return answer()

    def _attach(self) -> httpx2.Response:
        drops = self._drops_left > 0
        if drops:
            self._drops_left -= 1
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=self._events(drops=drops))

    async def _events(self, *, drops: bool) -> AsyncIterator[bytes]:
        if drops:
            yield _sse({'type': 'session.status_running', 'id': 'sevt_running'})
            raise httpx2.ReadError('the stream dropped')
        if self.events is not None:
            async for event in self.events():
                yield event
            return
        call = {'command': _COMMAND, 'intent': 'list the reports'}
        yield _sse({'type': 'agent.custom_tool_use', 'id': 'sevt_shell', 'name': 'shell', 'input': call})
        await self._result_posted.wait()
        yield _sse({'type': 'session.status_terminated', 'id': 'sevt_terminated'})

    def _take_result(self) -> httpx2.Response:
        self._result_posted.set()
        return _json({'data': []})


def _commands(harness: _Harness) -> list[str]:
    """The command of each launch of the shell shim for the agent: all but the first, the worker's proof's."""
    return [launched[-1] for launched in harness.named['sandbox'].launches[1:]]


@dataclasses.dataclass(frozen=True)
class _ServedSession:
    """What serving one scripted session left behind.

    Attributes:
        requests: Each request the API received, in the order they arrived.
        spans: Every span of the run.
        commands: The command of each launch of the shell shim for the agent.
    """

    requests: Sequence[_Request]
    spans: Sequence[sdk_trace.ReadableSpan]
    commands: Sequence[str]

    @property
    def request_spans(self) -> list[sdk_trace.ReadableSpan]:
        """The spans of the client's requests."""
        return [span for span in self.spans if api_tracing.METHOD in (span.attributes or {})]

    @property
    def in_turn(self) -> list[_Request]:
        """The requests the worker and the session's loop send one after another: all but the lease's heartbeats."""
        return [request for request in self.requests if not request.path.endswith('/heartbeat')]

    @property
    def heartbeats(self) -> list[_Request]:
        """The lease's heartbeats, which a task of their own sends beside the rest."""
        return [request for request in self.requests if request.path.endswith('/heartbeat')]

    @property
    def posted_results(self) -> list[str]:
        """The body of each post to the session's events."""
        return [request.body for request in self.requests if request.method == 'POST' and '/events' in request.path]


def _serve_scripted_session(
    monkeypatch: pytest.MonkeyPatch,
    directory: pathlib.Path,
    recorded: in_memory_span_exporter.InMemorySpanExporter,
    *,
    traced: bool,
    drops: int = 0,
) -> _ServedSession:
    """Run the worker's serving with the SDK's own client and session loop, over a `_ScriptedApi`.

    The session has run to its end on the reply of its one launch when this returns, and not on a launch's fault:
    the agent's command was launched, and what it printed was posted.

    Args:
        monkeypatch: Patched for the length of the run only, so one test can serve several sessions.
        directory: A directory of the run's own.
        recorded: The span recorder, cleared before the run.
        traced: Whether the client keeps the middleware the worker gives it.
        drops: How many times the event stream breaks off before one holds.
    """
    api = _ScriptedApi(drops=drops)
    with _wired_serve(monkeypatch, directory, api=api, traced=traced) as harness:
        recorded.clear()
        asyncio.run(worker._serve_until_terminated())
    assert not api.unscripted
    served = _ServedSession(api.requests, recorded.get_finished_spans(), _commands(harness))
    assert served.commands == [_COMMAND]
    assert [body for body in served.posted_results if _OUTPUT in body]
    return served


def _method_and_route(span: sdk_trace.ReadableSpan) -> tuple[str, str]:
    attributes = span.attributes or {}
    return str(attributes[api_tracing.METHOD]), str(attributes[api_tracing.ROUTE])


def _route_parts(span: sdk_trace.ReadableSpan) -> set[str]:
    return set(_method_and_route(span)[1].split('/'))


def _recorded_for_the_worker(span: sdk_trace.ReadableSpan) -> bool:
    """Whether a module of the worker's package recorded `span`, what stands in for the file channel's process too."""
    scope = span.instrumentation_scope
    return scope is not None and scope.name.startswith(f'{worker.__package__}.')


def _start_and_end(span: sdk_trace.ReadableSpan) -> tuple[int, int]:
    assert span.start_time is not None
    assert span.end_time is not None
    return span.start_time, span.end_time


_HOLDS_OR_DROPS = pytest.mark.parametrize('drops', [0, 1], ids=['the stream holds', 'the stream drops once'])


@_HOLDS_OR_DROPS
@pytest.mark.usefixtures('_env')
def test_the_spans_of_its_requests_change_nothing_that_a_session_sends_the_api(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    drops: int,
) -> None:
    plain = _serve_scripted_session(monkeypatch, tmp_path / 'plain', recorded_spans, traced=False, drops=drops)
    traced = _serve_scripted_session(monkeypatch, tmp_path / 'traced', recorded_spans, traced=True, drops=drops)

    assert not plain.request_spans
    assert traced.request_spans
    assert traced.in_turn == plain.in_turn
    assert traced.heartbeats == plain.heartbeats
    assert traced.commands == plain.commands


@_HOLDS_OR_DROPS
@pytest.mark.usefixtures('_env')
def test_every_request_of_a_session_is_one_client_span_whose_route_holds_no_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    drops: int,
) -> None:
    served = _serve_scripted_session(monkeypatch, tmp_path, recorded_spans, traced=True, drops=drops)

    spans = served.request_spans
    requested = collections.Counter((request.method, request.route) for request in served.requests)
    assert collections.Counter(_method_and_route(span) for span in spans) == requested
    assert all(span.kind is trace.SpanKind.CLIENT for span in spans)
    assert all(span.name == ' '.join(_method_and_route(span)) for span in spans)
    # Every request's path held an id, and the session's own span is the one span that shows one.
    assert all(request.route != request.path for request in served.requests)
    shown = _shown([span for span in served.spans if span.name != 'sandbox session'])
    assert not [held for held in _PATH_IDS if held in shown]


@pytest.mark.usefixtures('_env')
def test_every_span_of_a_session_descends_from_the_sessions_span_in_one_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    served = _serve_scripted_session(monkeypatch, tmp_path, recorded_spans, traced=True)

    # The services on loopback run in this process too, and each of their calls starts a trace of its own.
    spans = [span for span in served.spans if _recorded_for_the_worker(span)]
    contexts = [span.context for span in spans if span.context is not None]
    span_ids = {context.span_id for context in contexts}
    assert len(span_ids) == len(spans)
    assert len({context.trace_id for context in contexts}) == 1
    # One span has no parent and the parent of every other is a span of the run, so each one's ancestry ends at it.
    (session,) = (span for span in spans if span.parent is None)
    assert session.name == 'sandbox session'
    assert all(span.parent.span_id in span_ids for span in spans if span.parent is not None)
    # The run's work is spread over the worker's own task, the SDK's tasks, a launch's thread and what stands in
    # for the file channel's process, which knows the launch's span by the launch's token alone.
    by_name = {span.name: span for span in spans}
    assert {'sandbox.sdk_start', 'execute_tool shell', 'sandbox.launch', 'sandbox.file_requests'} <= set(by_name)
    proof, launch = by_name['sandbox.prove_file_channel'], by_name['sandbox.launch']
    assert proof.context is not None
    assert launch.context is not None
    # Two launches had the file channel's port: the one of the worker's proof, and the one of the agent's command.
    file_requests = {
        span.parent.span_id: span
        for span in spans
        if span.name == file_request_spans.SPAN_NAME and span.parent is not None
    }
    assert set(file_requests) == {proof.context.span_id, launch.context.span_id}
    of_the_command = file_requests[launch.context.span_id]
    assert not [key for key in launch.attributes or {} if key.startswith('themis.sandbox.file_requests.')]
    assert (of_the_command.attributes or {})[file_request_spans.FILE_REQUESTS_COUNT] == 0
    assert {'ack', 'heartbeat', 'stream', 'stop'} <= set().union(*map(_route_parts, served.request_spans))


@pytest.mark.usefixtures('_env')
def test_the_sdks_start_covers_what_the_sdk_requests_before_it_asks_for_the_sessions_tools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The SDK retrieves the session and downloads its skill, asks for the tools, and attaches to the stream after."""
    served = _serve_scripted_session(monkeypatch, tmp_path, recorded_spans, traced=True)

    (sdk_start,) = (span for span in served.spans if span.name == 'sandbox.sdk_start')
    (tool_call,) = (span for span in served.spans if span.name == 'execute_tool shell')
    started, ended = _start_and_end(sdk_start)
    # Neither the work item's requests, which the worker and the lease send, nor the ones for the session's events.
    of_the_start = [span for span in served.request_spans if not {'work', 'events'} & _route_parts(span)]
    of_the_events = [span for span in served.request_spans if 'events' in _route_parts(span)]
    assert {'sessions', 'skills'} <= set().union(*map(_route_parts, of_the_start))
    assert of_the_events
    for span in of_the_start:
        assert started <= _start_and_end(span)[0]
        assert _start_and_end(span)[1] <= ended
    for span in (*of_the_events, tool_call):
        assert ended <= _start_and_end(span)[0]
    assert sdk_start.status.status_code is trace.StatusCode.UNSET


@pytest.mark.usefixtures('_env')
def test_a_stream_that_drops_is_attached_to_again_and_the_session_runs_as_one_whose_stream_held(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    held = _serve_scripted_session(monkeypatch, tmp_path / 'held', recorded_spans, traced=True)
    dropped = _serve_scripted_session(monkeypatch, tmp_path / 'dropped', recorded_spans, traced=True, drops=1)

    def attachments(served: _ServedSession) -> list[sdk_trace.ReadableSpan]:
        return [span for span in served.request_spans if 'stream' in _route_parts(span)]

    assert len(attachments(held)) == 1
    assert len(attachments(dropped)) == 2
    # The stream had answered before it dropped, so neither attachment's span is a failed one.
    for span in attachments(dropped):
        assert span.status.status_code is trace.StatusCode.UNSET
        assert span.attributes is not None
        assert span.attributes[api_tracing.STREAMED] is True
    # The call reached the session's loop once and its result was posted once, as when the stream held.
    assert dropped.commands == held.commands == [_COMMAND]
    assert dropped.posted_results == held.posted_results
    assert len(dropped.posted_results) == 1


@pytest.mark.usefixtures('_env')
def test_each_connection_of_a_sessions_event_stream_is_a_span_over_its_attachment_that_says_how_it_ended(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    served = _serve_scripted_session(monkeypatch, tmp_path, recorded_spans, traced=True, drops=1)

    connections = sorted(
        (span for span in served.spans if span.name == event_stream_tracing.SPAN_NAME),
        key=lambda span: _start_and_end(span)[0],
    )
    # The first connection broke off in a read, and the SDK left the second at the event that ended the session.
    ends = [(span.attributes or {})[event_stream_tracing.END] for span in connections]
    assert ends == [event_stream_tracing.Ending.ERROR.value, event_stream_tracing.Ending.CLIENT_CLOSE.value]
    dropped, held = connections
    assert (dropped.attributes or {})['error.type'] == 'httpx2.ReadError'
    assert dropped.status.status_code is trace.StatusCode.ERROR
    assert held.status.status_code is trace.StatusCode.UNSET
    attachments = [span for span in served.request_spans if 'stream' in _route_parts(span)]
    parents = [span.parent.span_id for span in attachments if span.parent is not None]
    assert sorted(parents) == sorted(span.context.span_id for span in connections if span.context is not None)
    assert len(parents) == 2


_TERMINATED = 'terminated by SIGTERM; teardown attempted'
_DIED_SERVING = (
    "the file channel's process exited with status 4 while nothing had asked it to stop; the execution was ended"
)


def _session_that_waits(then: Callable[[], None]) -> Callable[[], AsyncIterator[bytes]]:
    """An event stream on which the session runs and its agent asks for nothing.

    `then` is called once the SDK's loop has read the stream's first event, and the stream then stays open until
    its read is cancelled.
    """

    async def events() -> AsyncIterator[bytes]:
        yield _sse({'type': 'session.status_running', 'id': 'sevt_running'})
        then()
        await asyncio.sleep(_WAIT_S)  # what ends the session cancels this read long before
        raise _UNTIL_CANCELLED

    return events


def _dies_and_is_reported(harness: _Harness) -> Callable[[], Awaitable[None]]:
    """The file channel's process exits while a request is on its way, and the worker has the report by its answer."""

    async def dies() -> None:
        harness.process.exit_unasked(file_channel_process.SERVING_FAILED)
        # The report is with the event loop by here, which runs it in the turn that this gives up.
        await asyncio.sleep(0)

    return dies


def _sigterm_arrives(_harness: _Harness) -> Callable[[], Awaitable[None]]:
    return _sigterm_was_handled


def _calls(api: _ScriptedApi) -> list[str]:
    return [request.call for request in api.requests]


@pytest.mark.usefixtures('_env')
def test_a_process_that_dies_during_a_tool_call_lets_the_call_end_and_the_sdk_stop_the_item(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The SDK's loop finishes a call in progress and posts its result before it lets a cancellation out, and it
    # stops the work item after that. The worker's push follows, and the reap of the process comes last.
    api = _ScriptedApi(drops=0)

    def the_process_dies(harness: _Harness, sandbox: _HostSandbox, argv: list[str]) -> None:
        # The launch of the agent's command alone: the proof of the file channel is that sandbox's launch too.
        if sandbox.name == 'sandbox' and argv[-1] == _COMMAND:
            harness.process.exit_unasked(file_channel_process.SERVING_FAILED)

    with (
        _wired_serve(monkeypatch, tmp_path, api=api, on_launch=the_process_dies) as harness,
        pytest.raises(SystemExit) as exited,
    ):
        worker.main()

    assert exited.value.code == _DIED_SERVING
    posted = [position for position, request in enumerate(api.requests) if _OUTPUT in request.body]
    assert len(posted) == 1
    assert posted[0] < _calls(api).index('POST stop')
    assert api.unanswered == []
    (reaped,) = harness.process.reaps
    assert 'push' in harness.torn_down(reaped)


@pytest.mark.usefixtures('_env')
def test_a_process_that_dies_while_the_session_waits_for_an_event_has_the_sdk_stop_the_item(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = _ScriptedApi(drops=0)

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, api=api) as harness,
    ):
        api.events = _session_that_waits(lambda: harness.process.exit_unasked(-signal.SIGKILL))
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert exited.value.code == (
        "the file channel's process was ended by signal 9 while nothing had asked it to stop; the execution was ended"
    )
    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    (reaped,) = harness.process.reaps
    assert 'push' in harness.torn_down(reaped)
    # The exit cancelled the stream's read. A read that nothing cancels ends by raising, which the worker logs.
    assert [record.getMessage() for record in caplog.records if record.exc_info] == []


@pytest.mark.usefixtures('_env')
def test_a_process_that_dies_while_the_sdk_stops_the_item_under_sigterm_cancels_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # SIGTERM has cancelled the session's loop, and the SDK's request that stops the work item is on its way when
    # the process dies. A second cancellation would end that request before its answer.
    api = _ScriptedApi(drops=0, events=_session_that_waits(_sigterm))

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        api.meanwhile['POST stop'] = _dies_and_is_reported(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    assert 'push' in harness.torn_down()
    assert exited.value.code == _TERMINATED


@pytest.mark.usefixtures('_env')
def test_a_sigterm_while_the_sdk_stops_the_item_for_a_dead_process_cancels_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    api = _ScriptedApi(drops=0, meanwhile={'POST stop': _sigterm_was_handled})

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        api.events = _session_that_waits(lambda: harness.process.exit_unasked(file_channel_process.SERVING_FAILED))
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    assert 'push' in harness.torn_down()
    # The process's exit came first, and the worker ends on it.
    assert exited.value.code == _DIED_SERVING


@pytest.mark.usefixtures('_env')
def test_a_second_sigterm_while_the_sdk_stops_the_item_cancels_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    api = _ScriptedApi(drops=0, events=_session_that_waits(_sigterm), meanwhile={'POST stop': _sigterm_was_handled})

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness, pytest.raises(SystemExit) as exited:
        worker.main()

    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    assert 'push' in harness.torn_down()
    assert exited.value.code == _TERMINATED


@pytest.mark.parametrize(
    ('asked_by', 'exit_text'),
    [(_the_process_dies, _DIED_SERVING), (_sigterm_arrives_now, _TERMINATED)],
    ids=["the process's exit", 'SIGTERM'],
)
@pytest.mark.usefixtures('_env')
def test_what_asks_for_the_end_while_the_sdk_ends_the_session_for_the_api_is_what_the_worker_ends_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    asked_by: Callable[[_Harness], None],
    exit_text: str,
) -> None:
    # A heartbeat's answer says that the work item is stopping, so the SDK cancels its own tasks, the one that
    # serves the session among them. That cancellation is none that the worker asked for: what asks for the end
    # while it is under way is the first cause, and the worker ends on it.
    attached = asyncio.Event()
    api = _ScriptedApi(
        drops=0,
        meanwhile={'POST heartbeat': attached.wait},
        answers={'POST heartbeat': lambda: _json({**_LEASE, 'state': 'stopping'})},
    )

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:

        async def events() -> AsyncIterator[bytes]:
            yield _sse({'type': 'session.status_running', 'id': 'sevt_running'})
            attached.set()
            try:
                await asyncio.sleep(_WAIT_S)
            except asyncio.CancelledError:
                asked_by(harness)
                raise
            raise _UNTIL_CANCELLED

        api.events = events
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert exited.value.code == exit_text
    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    assert 'push' in harness.torn_down()


@pytest.mark.parametrize(
    ('asked_by', 'exit_text'),
    [(_dies_and_is_reported, _DIED_SERVING), (_sigterm_arrives, _TERMINATED)],
    ids=["the process's exit", 'SIGTERM'],
)
@pytest.mark.usefixtures('_env')
def test_the_first_request_for_the_end_while_the_sdk_stops_the_item_of_a_session_that_ended_leaves_the_stop_its_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    asked_by: Callable[[_Harness], Callable[[], Awaitable[None]]],
    exit_text: str,
) -> None:
    # The session ended by itself, and the SDK's request that stops the work item is on its way when the first
    # cause asks for the end. The SDK makes that request inside a shielded scope, which a cancellation through a
    # scope waits at and a cancellation of the task would pass.
    api = _ScriptedApi(drops=0)

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        api.meanwhile['POST stop'] = asked_by(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert 'POST stop' in _calls(api)
    assert api.unanswered == []
    assert 'push' in harness.torn_down()
    assert exited.value.code == exit_text


@pytest.mark.parametrize(
    ('cancelled_by', 'exit_text'),
    [(_dies_and_is_reported, _DIED_SERVING), (_sigterm_arrives, _TERMINATED)],
    ids=["the process's exit", 'SIGTERM'],
)
@pytest.mark.usefixtures('_env')
def test_an_item_that_was_acknowledged_as_a_cancellation_arrived_is_stopped_by_the_worker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    cancelled_by: Callable[[_Harness], Callable[[], Awaitable[None]]],
    exit_text: str,
) -> None:
    # The API has taken the acknowledgement when the cancellation arrives, before the answer. The SDK's loop then
    # never starts, so nothing but the worker can stop the item, which no other execution is handed.
    api = _ScriptedApi(drops=0)

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        api.meanwhile['POST ack'] = cancelled_by(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert _calls(api) == ['POST ack', 'POST stop']
    assert api.unanswered == []
    # The stop that the SDK's loop makes of the item it ends with.
    assert json.loads(api.requests[-1].body) == {'force': True}
    assert exited.value.code == exit_text
    assert len(harness.process.reaps) == 1


@pytest.mark.usefixtures('_env')
def test_an_acknowledgement_that_failed_as_a_cancellation_arrived_is_followed_by_no_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The item is unacknowledged, so a fresh execution is handed it: a stop would end the session instead.
    api = _ScriptedApi(drops=0, answers={'POST ack': _not_found})

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, api=api) as harness,
    ):
        api.meanwhile['POST ack'] = _dies_and_is_reported(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert _calls(api) == ['POST ack']
    assert exited.value.code == _DIED_SERVING
    assert [type(record.exc_info[1]) for record in caplog.records if record.exc_info] == [anthropic.NotFoundError]


@pytest.mark.usefixtures('_env')
def test_a_stop_of_the_acknowledged_item_that_fails_is_logged_and_the_cancellation_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = _ScriptedApi(drops=0, answers={'POST stop': _not_found})

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, api=api) as harness,
    ):
        api.meanwhile['POST ack'] = _dies_and_is_reported(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert _calls(api) == ['POST ack', 'POST stop']
    assert exited.value.code == _DIED_SERVING
    assert [type(record.exc_info[1]) for record in caplog.records if record.exc_info] == [anthropic.NotFoundError]


@pytest.mark.parametrize('on_its_way', ['POST ack', 'POST stop'])
@pytest.mark.usefixtures('_env')
def test_a_cancellation_while_a_verdicts_item_is_acked_and_stopped_leaves_neither_request_without_its_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, on_its_way: str
) -> None:
    api = _ScriptedApi(drops=0)

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        _name_a_pack_that_is_gone(harness, tmp_path)
        api.meanwhile[on_its_way] = _dies_and_is_reported(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert _calls(api) == ['POST ack', 'POST stop']
    assert api.unanswered == []
    assert exited.value.code == _DIED_SERVING


def _already_stopped() -> httpx2.Response:
    """The API's answer to the stop of a work item that is stopped already. Nothing reads its body."""
    return httpx2.Response(409, json={'type': 'error', 'error': {'type': 'error', 'message': ''}})


def _stops_that_found_it_stopped(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The level of each line of the worker's log that says a work item was stopped already."""
    of_the_worker = [record for record in caplog.records if record.name == worker.__name__]
    return [record.levelname for record in of_the_worker if 'was stopped already' in record.getMessage()]


@pytest.mark.usefixtures('_env')
def test_a_verdicts_item_is_stopped_by_the_request_that_stops_it_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Without the flag the queue only marks the item as stopping and waits for a worker's heartbeat, which the
    # item of a session that is never served gets from nobody.
    api = _ScriptedApi(drops=0)

    with _wired_serve(monkeypatch, tmp_path, api=api) as harness:
        _name_a_pack_that_is_gone(harness, tmp_path)
        worker.main()

    assert _calls(api) == ['POST ack', 'POST stop']
    assert json.loads(api.requests[-1].body) == {'force': True}


@pytest.mark.usefixtures('_env')
def test_a_verdicts_item_that_is_stopped_already_ends_the_execution_as_any_other_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = _ScriptedApi(drops=0, answers={'POST stop': _already_stopped})

    with (
        caplog.at_level(logging.INFO, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, api=api) as harness,
    ):
        _name_a_pack_that_is_gone(harness, tmp_path)
        worker.main()

    # The SDK's client sends a request that was answered so again before it raises, so the stop may be there twice.
    assert _calls(api)[:2] == ['POST ack', 'POST stop']
    assert set(_calls(api)[1:]) == {'POST stop'}
    assert _stops_that_found_it_stopped(caplog) == ['INFO']


@pytest.mark.usefixtures('_env')
def test_a_stop_of_the_acknowledged_item_that_finds_it_stopped_already_is_no_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = _ScriptedApi(drops=0, answers={'POST stop': _already_stopped})

    with (
        caplog.at_level(logging.INFO, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, api=api) as harness,
    ):
        api.meanwhile['POST ack'] = _dies_and_is_reported(harness)
        with pytest.raises(SystemExit) as exited:
            worker.main()

    assert _calls(api)[:2] == ['POST ack', 'POST stop']
    assert exited.value.code == _DIED_SERVING
    assert _stops_that_found_it_stopped(caplog) == ['INFO']
    assert not [record for record in caplog.records if record.exc_info]
