"""The worker's serving of one execution, end to end, over loopback services and real git.

Runs `worker._serve`, `worker._serve_until_terminated` and `worker.main` with the real start (`session_files`)
against an auth service that answers as a test tells it, the real sample metadata service over a seeded registry
and a stand-in for storage's API, the real proof of the file channel, and the real `WorkspaceSync`, `GuestGit`,
`GitHatches`, `BareRepo`, `RemoteStore`, loopback `SheafServicer`, both hatches, `ToolCalls`, `HeldLease`,
`RunEnd`, `ModelExit` and the telemetry relay.

Three things of the worker's own side are stand-ins. `postern.Sandbox` is `_HostSandbox`, which runs a launch's
program on this machine (no `bubblewrap` off Linux). The file channel's process is `_ChannelProcess`, which spawns
nothing, keeps the contract of `channel_supervisor.FileChannelProcess`, and serves the launches that are handed to
it in the test's own process with the code the real one serves them with. The channels' ID-token credentials are
plain ones.

The harness's side is `worker.HarnessSide`, which every test hands the worker as stand-ins: the scripted lease
port of `lease_fakes` or the real one over an in-process session store, a launcher that starts the hatch it is
given as postern does at a launch (`_Launcher`), a sink that records what the relay exports, and a token source
and a counter that no test reaches. The harness itself is a function of the test (`_FakeHarness`), run on a
thread of its own. It dials the socket of the hatch it was launched with and calls `HarnessHost` and the session
store's storage rpcs through the generated stubs, as the harness does, and its return value is the status the
harness exits with. The side that the worker builds on the platform (`worker._harness_side`) is entered by itself,
with stand-in credentials and channels that lead nowhere (`_platform_harness_side`).

What each step of the start decides is `test_session_files.py`'s, the proof itself `test_channel_proof.py`'s, the
process and its supervisor `test_file_channel_process.py`'s and `test_channel_supervisor.py`'s, the lease
`test_lease.py`'s, and the end of a run `test_execution.py`'s. Here the tests hold what the worker makes of them:
what is recorded, launched, pushed, released, closed and logged, in which order, and what the session's trace
shows.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import datetime
import errno
import functools
import json
import logging
import os
import pathlib
import queue
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from typing import Self, override

import grpc
import grpc.aio
import postern
import pytest
from google.auth import credentials as google_credentials
from opentelemetry import trace
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from opentelemetry.proto.common.v1 import common_pb2
from opentelemetry.proto.metrics.v1 import metrics_pb2
from opentelemetry.proto.resource.v1 import resource_pb2
from opentelemetry.proto.trace.v1 import trace_pb2
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward, stream
from postern import grpc as postern_grpc

from themis import sheaf
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.clients.sheaf import store as remote_mod
from themis.clients.sheaf.tests import conftest as remote_conftest
from themis.harness.rpc import harness_host_pb2, harness_host_pb2_grpc
from themis.rpc import auth_pb2, sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc, sheaf_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness as registry_harness
from themis.services.sandbox_worker import (
    channel_proof,
    channel_supervisor,
    connection_wait,
    execution,
    file_channel,
    file_channel_process,
    file_checks,
    file_tools,
    git_hatches,
    guest_git,
    harness_hatch,
    harness_launch,
    launch_gate,
    launch_serving,
    lease,
    model_exit_usage,
    object_storage,
    reference_data,
    session_files,
    survived_failures,
    sync,
    telemetry_relay,
    tool_tracing,
    worker,
)
from themis.services.sandbox_worker.guest import file_tool
from themis.services.sandbox_worker.tests import (
    dataset_fakes,
    fake_storage,
    fakes,
    lease_fakes,
    local_launch,
    model_exit_serving,
)
from themis.services.session_store import fixture as session_store_fixture
from themis.services.session_store import servicer as session_store_servicer
from themis.services.session_store.tests import harness as session_store_harness
from themis.services.sheaf import servicer as sheaf_servicer_mod
from themis.services.sheaf.tests import conftest as sheaf_service_conftest
from themis.sheaf import refdoc
from themis.sheaf.wire import bare, protect
from themis.telemetry import request_tokens
from themis.telemetry.tests import otlp_loopback
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc
from themis.testing import loopback as loopback_ports

_GIT = shutil.which('git') or 'git'

_HELLO_URL = 'https://hello.themis.example'
_EVIDENCE_URL = 'https://evidence.themis.example'
_AUTH_URL = 'https://auth.themis.example'
_SAMPLE_METADATA_URL = 'https://sample-metadata.themis.example'
_SESSION_STORE_URL = 'https://session-store.themis.example'
_HELLO_TARGET = 'hello.themis.example:443'
_EVIDENCE_TARGET = 'evidence.themis.example:443'
_AUTH_TARGET = 'auth.themis.example:443'
_SAMPLE_METADATA_TARGET = 'sample-metadata.themis.example:443'
_SESSION_ID = 'session-under-test'
_EXECUTION = 'execution-under-test'
_LOCATION = 'test-region1'
_SESSION_TOKEN = dataset_fakes.SESSION_TOKEN
# What the image's harness manifest states in a test.
_STORAGE_FORMAT = 3
_HARNESS_COMMAND = '/usr/local/bin/harness-under-test'
# The lease that the scripted session store grants.
_EPOCH = 7
_GRANT = lease.Grant(epoch=_EPOCH, expires_at=lease_fakes.EXPIRES_AT)

# Every variable the worker needs for itself and hands to nothing else.
_REQUIRED_ENV = (
    'THEMIS_SESSION_TOKEN',
    'THEMIS_SESSION_ID',
    'CLOUD_RUN_EXECUTION',
    'THEMIS_HELLO_URL',
    'THEMIS_EVIDENCE_URL',
    'THEMIS_SHEAF_URL',
    'THEMIS_AUTH_URL',
    'THEMIS_SAMPLE_METADATA_URL',
    'THEMIS_SESSION_STORE_URL',
    'THEMIS_DATASET_STORAGE_TEMPLATE',
    'THEMIS_RESOURCES_BUCKET',
    'THEMIS_SANDBOX_LOCATION',
    'THEMIS_HARNESS_ROOTFS',
    'THEMIS_HARNESS_MANIFEST',
    'THEMIS_SKILLS_DIR',
    'ANTHROPIC_FEDERATION_RULE_ID',
    'ANTHROPIC_ORGANIZATION_ID',
    'ANTHROPIC_SERVICE_ACCOUNT_ID',
    'ANTHROPIC_WORKSPACE_ID',
)
# The one the file channel's process is given too.
_SAMPLE_RATIO_ENV = 'THEMIS_TRACE_SAMPLE_RATIO'
# The one the harness is given as it stands.
_MODEL_IDS_ENV = 'THEMIS_ANTHROPIC_AGENT_MODEL_IDS'
_MODEL_IDS = '["model-under-test", "second-model-under-test"]'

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
# How long the worker may serve one execution of a test before the test fails in place of hanging.
_SERVED_WITHIN_S = 60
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
# A `shell` command that the stand-in sandbox does not run: its launch stays open until it is killed.
_HANGS = 'hang-until-killed'
# What the stand-in for the harness exits with once the worker has asked it to stop.
_STOPPED_ON_SIGTERM = 143

type _Program = Callable[[_FakeHarness], int]
type _ScenarioSetup = Callable[[contextlib.ExitStack, pytest.MonkeyPatch, pathlib.Path], _Wired]
type _Status = int | channel_supervisor.StatusUnknown


def _strip_grpc_fork_noise(stderr: str) -> str:
    """Drop macOS `pthread_atfork` lines gRPC writes onto the child stderr pipe before `execve`."""
    lines = [line for line in stderr.splitlines(keepends=True) if 'ev_poll_posix.cc:' not in line]
    return ''.join(lines)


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
        lease_calls: The calls the worker had made to the scripted lease port.
        closed: Everything of the execution that was closed so far (`_Wired.closed`).
        control_directory: Whether the directory of the file channel's control socket was there.
        restored: Whether the workspace held its clone.
        git_launched: The git subcommand of each launch of the worker's own git so far, `clone` and `push` among
            them.
    """

    refs: dict[str, str]
    lease_calls: list[lease_fakes.Call]
    closed: list[str]
    control_directory: bool
    restored: bool
    git_launched: list[str]


@dataclasses.dataclass
class _Wired:
    """Observable state across one run of the worker.

    Attributes:
        workspace: The host directory the stand-in sandboxes run their programs in.
        backend: Where the Sheaf service keeps the repository.
        store: The repository's store, read past the service.
        auth: The auth service, whose answer a test may change before or during the run.
        storage: The stand-in for storage, which a test may change before the run.
        port: The scripted lease port, unless the run is over a session store of its own.
        side: What a test hands the worker as `harness_side`.
        journal: What the stand-ins did, in order: the name of each call of the scripted lease port,
            `harness launch`, `harness terminate`, `harness closed`, `tool launch closed` for a hung launch that
            was killed and released, `git <subcommand>` for each launch of the worker's own git,
            `file channel stop`, `file channel reap`, and `closed <name>` for each entry of `closed`.
        launcher: What stands in for the harness's launcher.
        exported: The export requests that the telemetry relay handed the sink.
        settings: The settings the worker built the harness's side from.
        harness_identities: The host user the worker built the harness's side for.
        registry_asked: The families each request to the registry named.
        sandboxes: Every sandbox the worker built, in order: the boot gate's first.
        hung: The launches of `_HANGS` that were started.
        hung_started: Set once a launch of `_HANGS` was started.
        processes: What stands in for each file channel's process that the worker started.
        process_starts: How often the worker started a file channel's process, whether or not the start returned.
        closed: What the worker closed, in order: a channel by its target, `'hatch'`, `'git hatches'`, a sandbox
            by its name, `'storage client'`, `'harness side'`.
        opened: The target of each channel the worker opened, one entry per channel.
        audiences: The URL the ID token of each channel was minted for, by the channel's target.
        channel_options: The options each channel was opened with, by its target; `None` for none.
        forwarders: The target of the channel under each forwarder of the service hatch.
        storage_connections: How many connections each storage client of the worker's own was built for.
        guest_owners: Whom the worker told each restore the guest's files belong to.
        at_restored: What the execution looked like when each restore ended.
        loop: The event loop the worker serves on, once the harness's side is built.
        guest_port: The port of this machine's loopback that stands for the file channel's in the guest
            (`file_channel.GUEST_PORT` for the length of the run).
    """

    workspace: pathlib.Path
    backend: sheaf.LocalBackend
    store: sheaf.Store
    auth: _Auth
    storage: fake_storage.FakeStorage
    port: lease_fakes.FakeLeasePort
    journal: list[str]
    side: Callable[
        [worker._Settings, tuple[int, int] | None], contextlib.AbstractContextManager[worker.HarnessSide]
    ] = dataclasses.field(init=False)
    launcher: _Launcher = dataclasses.field(init=False)
    exported: list[telemetry_relay.Export] = dataclasses.field(default_factory=list)
    settings: list[worker._Settings] = dataclasses.field(default_factory=list)
    harness_identities: list[tuple[int, int] | None] = dataclasses.field(default_factory=list)
    registry_asked: list[Sequence[str]] = dataclasses.field(default_factory=list)
    sandboxes: list[_HostSandbox] = dataclasses.field(default_factory=list)
    hung: list[_HungLaunch] = dataclasses.field(default_factory=list)
    hung_started: threading.Event = dataclasses.field(default_factory=threading.Event)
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
    at_restored: list[_Moment] = dataclasses.field(default_factory=list)
    mirrors: list[bare.BareRepo] = dataclasses.field(default_factory=list)
    token_modes: list[int] = dataclasses.field(default_factory=list)
    loop: asyncio.AbstractEventLoop | None = None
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

    def note_closed(self, name: str) -> None:
        """Record that the worker closed `name`."""
        self.closed.append(name)
        self.journal.append(f'closed {name}')

    def moment(self) -> _Moment:
        """What a test can see of the execution now."""
        control = [pathlib.Path(sandbox.forwards[0].handler).parent for sandbox in self.sandboxes if sandbox.forwards]
        control += [process.control.parent for process in self.processes]
        return _Moment(
            refs=dict(self.store.read().refs),
            lease_calls=list(self.port.calls),
            closed=list(self.closed),
            control_directory=bool(control) and control[0].is_dir(),
            restored=(self.workspace / '.git').exists(),
            git_launched=[argv[1] for git in self.sandboxes if git.name == 'git_sandbox' for argv in git.launches],
        )

    def git_since_the_restore(self, moment: _Moment | None = None) -> list[str]:
        """The git subcommand of each launch of the worker's own git since the restore ended.

        Up to `moment`, or all of them. The restore pushes too, where it makes the repository's first commit, so
        a `push` among these is one of the run's end.
        """
        (restored,) = self.at_restored
        launched = self.moment().git_launched if moment is None else moment.git_launched
        return launched[len(restored.git_launched) :]

    def since_the_launch(self, among: Collection[str]) -> list[str]:
        """The entries of the journal after the harness's launch that are in `among`, in order."""
        launched = self.journal.index('harness launch')
        return [entry for entry in self.journal[launched + 1 :] if entry in among]

    def on_loop(self, action: Callable[[], Awaitable[None]]) -> None:
        """Have the worker's event loop run `action`, from another thread, and return once it has."""
        assert self.loop is not None
        asyncio.run_coroutine_threadsafe(_awaited(action), self.loop).result(_WAIT_S)


async def _awaited(action: Callable[[], Awaitable[None]]) -> None:
    await action()


class _EndedLaunch:
    """A launch whose program has run to its end: a `guest_launch.Process` that gives what the program printed."""

    def __init__(self, result: postern.ProcResult) -> None:
        self._result = result

    def output(self) -> Iterator[tuple[str, bytes]]:
        if self._result.stdout:
            yield 'stdout', self._result.stdout.encode()
        if self._result.stderr:
            yield 'stderr', self._result.stderr.encode()

    def kill(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return self._result.returncode

    def close(self) -> None:
        pass


class _HungLaunch:
    """A launch that prints nothing and stays open until it is killed: a `guest_launch.Process`.

    Attributes:
        killed: Set by the kill.
        closed: Whether the worker released the launch.
    """

    def __init__(self, wired: _Wired) -> None:
        self._wired = wired
        self.killed = threading.Event()
        self.closed = False

    def output(self) -> Iterator[tuple[str, bytes]]:
        if not self.killed.wait(_WAIT_S):
            raise AssertionError(f'a launch of {_HANGS!r} was not killed within {_WAIT_S} s')
        yield from ()

    def kill(self) -> None:
        self.killed.set()

    def wait(self, timeout: float | None = None) -> int:
        if not self.killed.wait(_WAIT_S if timeout is None else timeout):
            raise AssertionError(f'a launch of {_HANGS!r} was not killed within {_WAIT_S} s')
        return -signal.SIGKILL

    def close(self) -> None:
        self.closed = True
        self._wired.journal.append('tool launch closed')


class _FakeHarness:
    """The harness as a test's program sees itself: what it was told, and stubs over the hatch it was launched with.

    Attributes:
        told: What the worker added to the harness's environment.
        host: The worker's own service on the hatch.
        store: The session store's rpcs, as the hatch forwards them.
        terminated: Set once the worker has asked the harness to stop.
        wired: The run, for a program that acts on the worker from outside the hatch.
    """

    def __init__(self, told: Mapping[str, str], channel: grpc.Channel, running: _Running, wired: _Wired) -> None:
        self.told = dict(told)
        self.host = harness_host_pb2_grpc.HarnessHostStub(channel)
        self.store = session_store_pb2_grpc.SessionStoreStub(channel)
        self.terminated = running.terminate_asked
        self.wired = wired
        self._running = running

    def prints_on_stderr(self, line: str) -> None:
        """Print `line` on stderr, as the harness's log does."""
        self._running.print('stderr', line.encode() + b'\n')

    def until_asked_to_stop(self) -> int:
        """Wait for the worker's request to stop, and give the status a harness exits with on SIGTERM."""
        if not self.terminated.wait(_WAIT_S):
            raise AssertionError(f'the worker did not ask the harness to stop within {_WAIT_S} s')
        return _STOPPED_ON_SIGTERM


class _Running(harness_launch.Running):
    """The launch of a test's harness.

    Attributes:
        terminated: The grace of each request to stop.
        terminate_asked: Set by the first request to stop.
        closed: Whether the worker ended the launch.
    """

    def __init__(self, wired: _Wired, listener: socket.socket) -> None:
        self.listener = listener
        self._wired = wired
        self._loop = asyncio.get_running_loop()
        self._exited: asyncio.Future[int] = self._loop.create_future()
        self._output: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue()
        self.terminated: list[float] = []
        self.terminate_asked = threading.Event()
        self.closed = False

    def print(self, stream: str, data: bytes) -> None:
        """Have the harness print `data` on `stream`. Called on the thread of the harness's program."""
        self._loop.call_soon_threadsafe(self._output.put_nowait, (stream, data))

    def exit(self, status: int) -> None:
        """Have the harness exit with `status`. Called on the thread of the harness's program."""

        def settle() -> None:
            if not self._exited.done():
                self._exited.set_result(status)
            self._output.put_nowait(None)

        with contextlib.suppress(RuntimeError):  # the worker's loop has closed, so nothing waits for the exit
            self._loop.call_soon_threadsafe(settle)

    @override
    async def output(self) -> AsyncIterator[tuple[str, bytes]]:
        while (piece := await self._output.get()) is not None:
            yield piece

    @override
    async def wait(self) -> int:
        return await asyncio.shield(self._exited)

    @override
    def terminate(self, *, grace: float) -> None:
        self._wired.journal.append('harness terminate')
        self.terminated.append(grace)
        self.terminate_asked.set()

    @override
    async def aclose(self) -> None:
        self.closed = True
        self._wired.journal.append('harness closed')
        self.terminate_asked.set()
        if not self._exited.done():
            self._exited.set_result(-signal.SIGKILL)


class _Launcher(harness_launch.Launcher):
    """Stands in for postern's launch of the harness: starts the hatch, and runs the test's program on a thread.

    Attributes:
        told: What each launch was told.
        hatches: The hatch of each launch.
        runnings: Each launch that started.
        errors: What a program raised.
    """

    def __init__(
        self,
        wired: _Wired,
        program: _Program,
        *,
        launch_error: Exception | None,
        listener: socket.socket | None,
    ) -> None:
        self._wired = wired
        self._program = program
        self._launch_error = launch_error
        self._listener = listener
        self._threads: list[threading.Thread] = []
        self.told: list[dict[str, str]] = []
        self.hatches: list[postern_grpc.GrpcHatch] = []
        self.runnings: list[_Running] = []
        self.errors: list[BaseException] = []

    @property
    def running(self) -> _Running:
        """The one launch that started."""
        (running,) = self.runnings
        return running

    @override
    async def launch(self, hatch: postern_grpc.GrpcHatch, told: Mapping[str, str]) -> harness_launch.Running:
        wired = self._wired
        wired.journal.append('harness launch')
        self.told.append(dict(told))
        self.hatches.append(hatch)
        if self._launch_error is not None:
            raise self._launch_error
        hatch.start()
        listener = socket.create_server(('127.0.0.1', 0)) if self._listener is None else self._listener
        running = _Running(wired, listener)
        self.runnings.append(running)
        thread = threading.Thread(target=self._run, args=(hatch, told, running, wired), daemon=True)
        self._threads.append(thread)
        thread.start()
        return running

    def _run(self, hatch: postern_grpc.GrpcHatch, told: Mapping[str, str], running: _Running, wired: _Wired) -> None:
        status = 70
        try:
            with grpc.insecure_channel(f'unix:{hatch.socket_path}') as channel:
                status = self._program(_FakeHarness(told, channel, running, wired))
        except BaseException as error:  # noqa: BLE001 - kept for the test, which fails on it
            self.errors.append(error)
        finally:
            running.exit(status)

    def join(self) -> None:
        """Wait for every program to end.

        Raises:
            BaseException: What the first program that failed raised.
            AssertionError: A program was still running after `_WAIT_S`.
        """
        for running in self.runnings:
            running.terminate_asked.set()
        for thread in self._threads:
            thread.join(_WAIT_S)
            if thread.is_alive():
                raise AssertionError(f"the harness's program was still running after {_WAIT_S} s")
        if self.errors:
            raise self.errors[0]


class _Sink(telemetry_relay.Sink):
    """A telemetry endpoint that keeps what it is sent."""

    def __init__(self, exported: list[telemetry_relay.Export]) -> None:
        self._exported = exported

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        self._exported.append(request)


def _idles_at_once(harness: _FakeHarness) -> int:
    """A harness that has nothing to run: it reports so, and exits when it is told that the lease is released."""
    answer = harness.host.Idle(harness_host_pb2.IdleRequest()).answer
    assert answer == harness_host_pb2.IdleResponse.ANSWER_STOP
    return 0


def _served_to_its_end() -> lease_fakes.FakeLeasePort:
    """A lease port for a run that ends in good order at its first `Idle`: one grant, one renewal, one release."""
    return lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT], release=[True])


def _tool_request(tool: str, arguments: Mapping[str, object]) -> harness_host_pb2.RunToolRequest:
    return harness_host_pb2.RunToolRequest(tool=tool, call_id='call-1', arguments=json.dumps(arguments))


def _run_tool(harness: _FakeHarness, tool: str, arguments: Mapping[str, object]) -> harness_host_pb2.ToolResult:
    """The result of one call of `tool` through the hatch, which is the last message of its reply."""
    *_, last = harness.host.RunTool(_tool_request(tool, arguments))
    assert last.HasField('result')
    return last.result


def _text(result: harness_host_pb2.ToolResult) -> str:
    """The texts of `result`, joined."""
    return ''.join(content.text for content in result.content)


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
        wired: _Wired,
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
        self._wired = wired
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
            reads = self._serving.enter_context(dataset_fakes.reading(self._wired.storage))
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
        self.stops.append(self._wired.moment())
        self._wired.journal.append('file channel stop')

    def reap(self, within: float = channel_supervisor.STOP_WITHIN_S) -> _Status:
        del within
        self.reaps.append(self._wired.moment())
        self._wired.journal.append('file channel reap')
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
        wired: _Wired,
        profile: postern.SandboxProfile,
        script: _Script,
        *,
        hatch: Sequence[object] | object | None = None,
        forwards: Sequence[forward.PortForward] = (),
    ) -> None:
        self._wired = wired
        self._script = script
        self.profile = profile
        self.workspace = wired.workspace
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
            self.name = 'file_sandbox' if wired.sandboxes else 'gate'
        self.launches: list[list[str]] = []
        self.at_launch: list[_Moment] = []
        self.file_tools_run: list[str] = []
        self.python_runs: list[str] = []
        self.tokens: list[bytes] = []
        self.self_tests = 0
        self.closed = False
        wired.sandboxes.append(self)

    def verify(self, *, timeout: float = 30) -> None:
        assert timeout == worker._SELF_TEST_TIMEOUT_S
        self.self_tests += 1
        if self.forwards:
            if self._script.during_forwarded_self_test is not None:
                self._script.during_forwarded_self_test(self._wired)
            if self._script.forwarded_verify_error is not None:
                raise self._script.forwarded_verify_error
            self._wired.process.launch([], b'', lambda _argv, _port: postern.ProcResult(0, '', ''))
            return
        if self._script.verify_error is not None:
            raise self._script.verify_error
        self._wired.verified = True
        for host, guest in self.profile.required_ro_binds:
            if guest == file_tools.GUEST_REQUESTS:
                host_path = pathlib.Path(host)
                self._wired.request_dirs.append(host_path)
                self._wired.request_dirs_present_at_verify.append(host_path.is_dir())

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
        assert self._wired.verified
        assert not self.closed
        self.at_launch.append(self._wired.moment())
        self.launches.append(argv)
        self.tokens.append(launch_token)
        if self.name == 'git_sandbox':
            self._wired.journal.append(f'git {argv[1]}')
        if not self.forwards or not self._script.hands_over:
            return self._program(argv, timeout)
        process = self._wired.process
        return process.launch(argv, launch_token, lambda launched, _port: self._program(launched, timeout))

    def start(self, argv: list[str], *, launch_token: bytes = b'') -> _EndedLaunch | _HungLaunch:
        """Start a launch as `postern.Sandbox.start` does.

        The launch's program has run to its end when this returns. A `shell` call of `_HANGS` is the exception:
        nothing is run for it, and its launch stays open until it is killed.
        """
        if tuple(argv[:3]) == worker._GUEST_SHELL and argv[-1] == _HANGS:
            assert not self.closed
            self.launches.append(argv)
            self.tokens.append(launch_token)
            hung = _HungLaunch(self._wired)
            self._wired.hung.append(hung)
            self._wired.hung_started.set()
            return hung
        return _EndedLaunch(self.run(argv, launch_token=launch_token))

    def _program(self, argv: list[str], timeout: float) -> postern.ProcResult:
        if self._script.on_launch is not None:
            self._script.on_launch(self._wired, self, argv)
        if tuple(argv[:-1]) == worker._GUEST_FILE_TOOL:
            assert self.hatches == []
            guest_request = pathlib.PurePosixPath(argv[-1])
            binds = {guest: host for host, guest in self.profile.required_ro_binds}
            host_request = pathlib.Path(binds[str(guest_request.parent)]) / guest_request.name
            self.file_tools_run.append(str(json.loads(host_request.read_text('utf-8'))['tool']))
            # A read-only root is a path of the guest, so the tool is given the directory that the profile binds there.
            *options, _request = argv[3:]
            reply = file_tool.run(host_request, str(self.workspace), [binds[root] for root in options[1::2]])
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
            result = subprocess.run(  # noqa: S603 - the worker's own argv, in the test's workspace
                argv, env=_git_env(extra_env | env), capture_output=True, text=True, timeout=timeout, check=False
            )
            return postern.ProcResult(result.returncode, result.stdout, _strip_grpc_fork_noise(result.stderr))

    def run_python(self, code: str, *, timeout: float = 60) -> postern.ProcResult:
        assert self._wired.verified
        assert not self.closed
        self.python_runs.append(code)
        chdir_shim = f'import os\nos.chdir({os.fspath(self.workspace)!r})\n{code}'
        return self._spawned([sys.executable, '-c', chdir_shim], timeout, {})

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.closed = True
        self._wired.note_closed(self.name)


@dataclasses.dataclass(frozen=True)
class _Script:
    """What a test has the stand-ins do in one run; `_wired_serve` documents each part."""

    build_error: Exception | None
    verify_error: Exception | None
    forwarded_verify_error: Exception | None
    during_forwarded_self_test: Callable[[_Wired], None] | None
    on_launch: Callable[[_Wired, _HostSandbox, list[str]], None] | None
    hands_over: bool


@dataclasses.dataclass(frozen=True)
class _ProcessScript:
    """What a test has the file channel's process do in one run; `_wired_serve` documents each part."""

    during_start: Callable[[_Wired], None] | None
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
    port: lease_fakes.FakeLeasePort | None = None,
    program: _Program = _idles_at_once,
    launch_error: Exception | None = None,
    listener: socket.socket | None = None,
    session_store: str = dataset_fakes.UNREACHABLE,
    lease_port: Callable[[grpc.Channel], lease.LeasePort] | None = None,
    on_mirror: Callable[[bare.BareRepo], None] | None = None,
    on_restored: Callable[[_Wired], None] | None = None,
    on_launch: Callable[[_Wired, _HostSandbox, list[str]], None] | None = None,
    during_channel_start: Callable[[_Wired], None] | None = None,
    during_forwarded_self_test: Callable[[_Wired], None] | None = None,
    postern_itself: bool = False,
) -> Iterator[_Wired]:
    """Wire the worker to loopback services and the stand-ins for one run, and give what a test can see of it.

    The block runs the worker with `harness_side=wired.side`. When the block ends, the program of each harness
    that was launched has ended, and what a program raised is raised here.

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
        port: The lease port the worker is handed. Unstated, one that grants the lease, renews it once and
            releases it once, which is what a run that ends at its first `Idle` asks of it.
        program: What the harness does once it is launched. Its return value is the harness's exit status.
            Unstated, it reports that nothing is left to run and exits with 0.
        launch_error: What the launch of the harness raises.
        listener: The listening socket of the model exit's port that the launch hands the worker, in place of a
            loopback one.
        session_store: The target of the channel that the harness's storage calls are forwarded over. Unstated,
            a port nothing listens on.
        lease_port: Builds the lease port over the channel to `session_store`, in place of `port`.
        on_mirror: Runs when the hatches are built over the mirror.
        on_restored: Runs at the end of the workspace's restore, on the event loop's thread and with no turn of
            the loop before the restore returns.
        on_launch: Runs at the start of every launch of every sandbox, on the launch's thread.
        during_channel_start: Runs inside the start of the file channel's process, on the start's thread, before
            the start returns or raises.
        during_forwarded_self_test: Runs inside the self-test of the sandbox with the file channel's port, on the
            thread the worker runs that self-test on.
        postern_itself: Whether the worker builds its sandboxes with `postern.Sandbox` itself, for a test of what
            postern refuses before any launch.
    """
    workspace = tmp_path / 'workspace'
    workspace.mkdir(parents=True, exist_ok=True)
    backend = sheaf.LocalBackend(tmp_path / 'sheaf-store')
    answer = session if session is not None else registry_harness.empty_scope_session()
    resolved = answer if isinstance(answer, auth_pb2.SessionContext) else registry_harness.empty_scope_session()
    journal: list[str] = []
    wired = _Wired(
        workspace=workspace,
        backend=backend,
        store=remote_conftest.direct(backend, resolved.analysis_id),
        auth=_Auth(answer),
        storage=_storage(*records),
        port=_served_to_its_end() if port is None else port,
        journal=journal,
    )
    wired.launcher = _Launcher(wired, program, launch_error=launch_error, listener=listener)
    wired.side = functools.partial(_harness_side, wired, session_store, lease_port)
    script = _Script(
        build_error, verify_error, forwarded_verify_error, during_forwarded_self_test, on_launch, hands_over
    )
    process = _ProcessScript(during_channel_start, channel_start_error, exits_as_it_starts, stop_status)
    with contextlib.ExitStack() as stack, monkeypatch.context() as patch:
        endpoint = stack.enter_context(fake_storage.serving(wired.storage))
        noting = _NotingRegistry(registry or _registry(*records), wired.registry_asked)
        loopback = {
            _AUTH_TARGET: stack.enter_context(dataset_fakes.auth_server(wired.auth)),
            _SAMPLE_METADATA_TARGET: stack.enter_context(dataset_fakes.sample_metadata_server(noting, resolved)),
        }
        target = sheaf_target if sheaf_target is not None else stack.enter_context(_serving_sheaf(backend, resolved))
        patch.setenv('THEMIS_SHEAF_URL', target)
        # The proof's program asks the port by its number, so each run has one of this machine's loopback, held
        # for the run: every launch listens on it in turn, and no other process is given it in between.
        wired.guest_port = stack.enter_context(loopback_ports.held_port())
        patch.setattr(file_channel, 'GUEST_PORT', wired.guest_port)
        if not postern_itself:
            _wire_sandboxes(patch, wired, script)
        _wire_channels(patch, wired, loopback, hatch_error)
        _wire_dataset(patch, wired, endpoint, process)
        _wire_repository(patch, wired, on_mirror, on_restored)
        try:
            yield wired
        finally:
            wired.launcher.join()


@contextlib.contextmanager
def _harness_side(
    wired: _Wired,
    session_store: str,
    lease_port: Callable[[grpc.Channel], lease.LeasePort] | None,
    settings: worker._Settings,
    harness_identity: tuple[int, int] | None,
) -> Iterator[worker.HarnessSide]:
    """The harness's side of one execution, made of the run's stand-ins and closed when the block is left."""
    wired.settings.append(settings)
    wired.harness_identities.append(harness_identity)
    wired.loop = asyncio.get_running_loop()
    meters = sdk_metrics.MeterProvider(shutdown_on_exit=False)
    channel = grpc.insecure_channel(session_store)
    try:
        yield worker.HarnessSide(
            lease_port=_Journaled(wired.port if lease_port is None else lease_port(channel), wired.journal),
            session_store=channel,
            launcher=wired.launcher,
            token_source=model_exit_serving.TokenSource(model_exit_serving.Clock()),
            tokens=request_tokens.RequestTokens(meters.get_meter('test')),
            failures=survived_failures.SurvivedFailures(meters.get_meter('test')),
            telemetry=_Sink(wired.exported),
            trace_resource=_TRACE_RESOURCE,
            metric_resource=_METRIC_RESOURCE,
        )
    finally:
        channel.close()
        wired.note_closed('harness side')


def _resource(**attributes: str) -> resource_pb2.Resource:
    return resource_pb2.Resource(
        attributes=[
            common_pb2.KeyValue(key=key, value=common_pb2.AnyValue(string_value=value))
            for key, value in attributes.items()
        ]
    )


# The resources the harness's side puts in the place of an export's own.
_TRACE_RESOURCE = _resource(origin='traces-of-the-test')
_METRIC_RESOURCE = _resource(origin='metrics-of-the-test')


def _wire_sandboxes(patch: pytest.MonkeyPatch, wired: _Wired, script: _Script) -> None:
    """Have the worker build `_HostSandbox` in the place of `postern.Sandbox`."""

    def sandbox_factory(
        profile: postern.SandboxProfile, *, hatch: object = None, forwards: Sequence[forward.PortForward] = ()
    ) -> _HostSandbox:
        if script.build_error is not None:
            raise script.build_error
        return _HostSandbox(wired, profile, script, hatch=hatch, forwards=forwards)

    patch.setattr(worker.postern, 'Sandbox', sandbox_factory)


def _wire_channels(
    patch: pytest.MonkeyPatch, wired: _Wired, loopback: Mapping[str, str], hatch_error: Exception | None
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
        wired.opened.append(target)
        wired.audiences[target] = urls[credentials]
        wired.channel_options[target] = options
        targets[channel] = target
        real_close = channel.close

        def close() -> None:
            wired.note_closed(target)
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
        wired.forwarders.update(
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
        wired.grpc_hatches.append(hatch)
        real_start, real_close = hatch.start, hatch.close
        # postern's start looks whether the hatch is started and then starts it, with nothing held in between. A
        # launch starts the hatch on its own thread, and the close below starts it on the event loop's while a
        # launch of a serving that was cancelled may still run: the two starts take their turns here.
        starting = threading.Lock()

        def start() -> None:
            with starting:
                real_start()

        def close() -> None:
            wired.note_closed('hatch')
            # A gRPC server holds the descriptors of its completion queue until it is collected, and one that was
            # never started is not stopped by the hatch's close: while it is there, every fork in this process
            # leaves two more open. The hatch can outlive the run here, since an injected error keeps its traceback
            # and the frames of whatever built the hatch with it. So the hatch is started where no launch started
            # it, closed, and made to let go of its server.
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


def _wire_dataset(patch: pytest.MonkeyPatch, wired: _Wired, endpoint: str, process: _ProcessScript) -> None:
    """Have the worker read storage's stand-in at `endpoint`, and start `_ChannelProcess` as `process` says."""

    def as_instance_account(*, connections: int) -> object_storage.CloudStorage:
        wired.storage_connections.append(connections)
        reads = object_storage.CloudStorage(object_storage.connection_pool(connections=connections), endpoint=endpoint)
        real_close = reads.close

        def close() -> None:
            wired.note_closed('storage client')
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
        wired.process_starts += 1
        if process.during_start is not None:
            process.during_start(wired)
        if process.start_error is not None:
            raise process.start_error
        serving = _ChannelProcess(wired, files, control, environment, died, stop_status=process.stop_status)
        wired.processes.append(serving)
        if process.exits_as_it_starts is not None:
            serving.exit_unasked(process.exits_as_it_starts)
        return serving

    patch.setattr(worker.object_storage, 'as_instance_account', as_instance_account)
    patch.setattr(worker.channel_supervisor.FileChannelProcess, 'started', staticmethod(started))


def _wire_repository(
    patch: pytest.MonkeyPatch,
    wired: _Wired,
    on_mirror: Callable[[bare.BareRepo], None] | None,
    on_restored: Callable[[_Wired], None] | None,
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
            assert wired.verified
            wired.mirrors.append(mirror)
            wired.socket_dirs.append(socket_dir)
            token_path = pathlib.Path(mirror.store.descriptor()['token_file'])
            wired.token_modes.append(stat.S_IMODE(token_path.stat().st_mode))
            if on_mirror is not None:
                on_mirror(mirror)
            super().__init__(mirror, protection=protection, socket_dir=socket_dir)
            wired.stream_hatches.extend(self.hatches)

        @override
        def sync(self) -> sheaf.Snapshot:
            snapshot = super().sync()
            # git 2.54 starts a detached repack in the mirror after a push, whatever `gc.auto` says. One that is
            # still writing when the worker removes the mirror leaves the mirror's directory behind.
            bare.git('config', 'maintenance.auto', 'false', cwd=self.mirror.path)
            return snapshot

        @override
        def close(self) -> None:
            wired.note_closed('git hatches')
            super().close()

    class _ObservedWorkspaceSync(sync.WorkspaceSync):
        def __init__(
            self, *, workspace: pathlib.Path, repository: guest_git.GuestGit, guest_owner: tuple[int, int] | None
        ) -> None:
            wired.guest_owners.append(guest_owner)
            super().__init__(workspace=workspace, repository=repository, guest_owner=guest_owner)

        @override
        async def restore(self) -> None:
            await super().restore()
            wired.at_restored.append(wired.moment())
            if on_restored is not None:
                on_restored(wired)

    patch.setattr(worker.git_hatches, 'GitHatches', _ObservedGitHatches)
    patch.setattr(worker.sync_mod, 'WorkspaceSync', _ObservedWorkspaceSync)


class _Journaled(lease.LeasePort):
    """A lease port that notes the name of each call in the run's journal and leaves the answer to another."""

    def __init__(self, port: lease.LeasePort, journal: list[str]) -> None:
        self._port = port
        self._journal = journal

    @override
    def take(self, *, holder: str, storage_format: int) -> lease.Grant | lease.Refusal:
        self._journal.append('take')
        return self._port.take(holder=holder, storage_format=storage_format)

    @override
    def renew(self, epoch: int, *, timeout: float) -> datetime.datetime:
        self._journal.append('renew')
        return self._port.renew(epoch, timeout=timeout)

    @override
    def release(self, epoch: int, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        self._journal.append('release')
        return self._port.release(epoch, timer=timer, workspace_not_saved=workspace_not_saved)

    @override
    def record_start_failure(self, *, holder: str, reason: str, final: bool) -> None:
        self._journal.append('record_start_failure')
        self._port.record_start_failure(holder=holder, reason=reason, final=final)


def _assert_cleaned_up(wired: _Wired) -> None:
    """Assert every resource the worker opens for a session's sandboxes is closed and unlinked on exit."""
    _assert_cleaned_up_around_the_mirror(wired)
    assert len(wired.mirrors) == 1
    assert not wired.mirrors[0].path.parent.exists()


def _assert_cleaned_up_around_the_mirror(wired: _Wired) -> None:
    """Assert the same of every such resource but the directory of the mirror."""
    assert len(wired.sandboxes) == 4
    assert sorted(wired.closed) == sorted(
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
            'harness side',
        ]
    )
    # The file channel's process was reaped once, before anything a launch used was closed.
    assert [reaped.closed for reaped in wired.process.reaps] == [[]]
    assert not wired.process.control.parent.exists()
    assert not pathlib.Path(wired.grpc_hatches[0].socket_path).exists()
    assert len(wired.stream_hatches) == 2
    for stream_hatch in wired.stream_hatches:
        with pytest.raises(RuntimeError), stream_hatch.accepting():
            pass
    assert len(wired.socket_dirs) == 1
    assert not wired.socket_dirs[0].exists()
    assert len(wired.request_dirs) == 1
    assert not wired.request_dirs[0].exists()
    # The harness's hatch and its directory are gone, and so is the listener of the model exit.
    for hatch in wired.launcher.hatches:
        assert not pathlib.Path(hatch.socket_path).parent.exists()
    for running in wired.launcher.runnings:
        assert running.closed
        assert running.listener.fileno() == -1


def _assert_start_cleaned_up(wired: _Wired) -> None:
    """Assert what a start that ended before the session's sandboxes leaves: none built, and what it opened closed."""
    assert [sandbox.name for sandbox in wired.sandboxes] == ['gate']
    assert sorted(wired.closed) == sorted([_AUTH_TARGET, _SAMPLE_METADATA_TARGET, 'storage client', 'harness side'])
    assert wired.grpc_hatches == []
    assert wired.mirrors == []
    assert len(wired.request_dirs) == 1
    assert not wired.request_dirs[0].exists()
    assert wired.launcher.told == []


@pytest.fixture
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    image = tmp_path / 'image'
    (image / 'harness-root').mkdir(parents=True)
    (image / 'skills').mkdir()
    manifest = {'storage_format': _STORAGE_FORMAT, 'command': [_HARNESS_COMMAND], 'pi_version': '0.0.0-test'}
    (image / 'harness.json').write_text(json.dumps(manifest), 'utf-8')
    monkeypatch.setenv('THEMIS_SESSION_TOKEN', _SESSION_TOKEN)
    monkeypatch.setenv('THEMIS_SESSION_ID', _SESSION_ID)
    monkeypatch.setenv('CLOUD_RUN_EXECUTION', _EXECUTION)
    monkeypatch.setenv('THEMIS_HELLO_URL', _HELLO_URL)
    monkeypatch.setenv('THEMIS_EVIDENCE_URL', _EVIDENCE_URL)
    monkeypatch.setenv('THEMIS_SHEAF_URL', '127.0.0.1:1')
    monkeypatch.setenv('THEMIS_AUTH_URL', _AUTH_URL)
    monkeypatch.setenv('THEMIS_SAMPLE_METADATA_URL', _SAMPLE_METADATA_URL)
    monkeypatch.setenv('THEMIS_SESSION_STORE_URL', _SESSION_STORE_URL)
    monkeypatch.setenv('THEMIS_DATASET_STORAGE_TEMPLATE', dataset_fakes.TEMPLATE.template)
    monkeypatch.setenv('THEMIS_RESOURCES_BUCKET', _RESOURCES_BUCKET)
    monkeypatch.setenv('THEMIS_SANDBOX_LOCATION', _LOCATION)
    monkeypatch.setenv('THEMIS_HARNESS_ROOTFS', str(image / 'harness-root'))
    monkeypatch.setenv('THEMIS_HARNESS_MANIFEST', str(image / 'harness.json'))
    monkeypatch.setenv('THEMIS_SKILLS_DIR', str(image / 'skills'))
    monkeypatch.setenv('ANTHROPIC_FEDERATION_RULE_ID', 'fdrl_test')
    monkeypatch.setenv('ANTHROPIC_ORGANIZATION_ID', 'org-test')
    monkeypatch.setenv('ANTHROPIC_SERVICE_ACCOUNT_ID', 'svac_test')
    monkeypatch.setenv('ANTHROPIC_WORKSPACE_ID', 'wrkspc_test')
    # `main` installs the trace pipeline from it before it serves, and the file channel's process is given it.
    monkeypatch.setenv(_SAMPLE_RATIO_ENV, '0')
    monkeypatch.setenv(_MODEL_IDS_ENV, _MODEL_IDS)
    for unset in (
        worker._HOST_UID_ENV,
        worker._HOST_GID_ENV,
        worker.HARNESS_HOST_UID_ENV,
        worker.HARNESS_HOST_GID_ENV,
    ):
        monkeypatch.delenv(unset, raising=False)


def _under_host_identities(monkeypatch: pytest.MonkeyPatch) -> tuple[tuple[int, int], tuple[int, int]]:
    """Have the worker run bubblewrap as mapped users, and give the guests' pair and the harness's.

    The guests' pair is this process's own: the restore hands the guest's scratch directory to the mapped uid,
    which only root can do for another's. The harness's is another uid, which no stand-in acts as.
    """
    guests = (os.getuid(), os.getgid())
    harness = (os.getuid() + 1, os.getgid())
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(worker._HOST_UID_ENV, str(guests[0]))
    monkeypatch.setenv(worker._HOST_GID_ENV, str(guests[1]))
    monkeypatch.setenv(worker.HARNESS_HOST_UID_ENV, str(harness[0]))
    monkeypatch.setenv(worker.HARNESS_HOST_GID_ENV, str(harness[1]))
    return guests, harness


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


async def _ended_within_the_bound(serving: Awaitable[None]) -> None:
    """Await `serving`, the worker's serving of one execution, and fail the test where it outlasts the bound.

    The bound cancels the serving, and the failure replaces whatever the cancelled serving raises.
    """
    bound = asyncio.timeout(_SERVED_WITHIN_S)
    try:
        async with bound:
            await serving
    finally:
        if bound.expired():
            raise AssertionError(f'the worker was still serving after {_SERVED_WITHIN_S} s')


def _run(serving: Awaitable[None]) -> None:
    """Run `serving` on an event loop of its own, as `main` runs the worker, within the bound."""
    asyncio.run(_ended_within_the_bound(serving))


def _serve(wired: _Wired) -> None:
    """Run the worker as `main` does, with the run's stand-ins as the harness's side."""
    _run(worker._serve_until_terminated(harness_side=wired.side))


# The steps of a served session of the empty scope, as the session's trace names them, in the design's order: the
# boot gate, the start, the file channel's process and its proof, the restore, and the exchange that ends the run.
_SERVED_STEPS = [
    'sandbox.self_test',
    'sandbox.resolve_session',
    'sandbox.probe_resources_bucket',
    'sandbox.check_reference_files',
    'sandbox.start_file_channel',
    'sandbox.self_test_port_forward',
    'sandbox.prove_file_channel',
    'sandbox.restore',
    'sandbox.idle',
]


@pytest.mark.usefixtures('_env')
def test_serve_orders_the_start_the_restore_the_take_the_launch_and_the_run_then_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    committed_sha: list[str] = []
    detached_sha: list[str] = []
    gitignore_at_the_launch: list[bool] = []
    store_refs_before_idle: list[dict[str, str]] = []

    def program(harness: _FakeHarness) -> int:
        wired = harness.wired
        gitignore_at_the_launch.append((wired.workspace / '.gitignore').is_file())
        committed_sha.append(_commit_in_workspace(wired.workspace, 'report.md', 'agent finding\n'))
        detached_sha.append(_detach_and_commit(wired.workspace, 'detached.md', 'stranded on head\n'))
        store_refs_before_idle.append(dict(wired.store.read().refs))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    # Each step once, in the order the worker ran them.
    _, children = _session_and_its_children(recorded_spans)
    assert [span.name for span in children if span.name in _SERVED_STEPS] == _SERVED_STEPS
    # The lease was not asked for before the restore had ended, and the harness was launched under it.
    assert [restored.lease_calls for restored in wired.at_restored] == [[]]
    ordered = ('git clone', 'take', 'harness launch', 'release', 'harness closed', 'file channel stop')
    assert [entry for entry in wired.journal if entry in ordered] == list(ordered)
    assert gitignore_at_the_launch == [True]
    # Unpushed commits landed in the store only at the run's end, with the detached HEAD stranded under the session.
    assert store_refs_before_idle[0]['refs/heads/main'] != committed_sha[0]
    refs_after = wired.store.read().refs
    assert refs_after['refs/heads/main'] == committed_sha[0]
    assert refs_after[f'{protect.STRANDED_NAMESPACE}/session-under-test/execution-under-test/HEAD'] == detached_sha[0]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_the_lease_is_asked_for_as_this_execution_and_for_the_storage_format_of_the_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert wired.port.calls[0] == lease_fakes.Take(holder='execution-under-test', storage_format=3)


@pytest.mark.usefixtures('_env')
def test_the_harness_is_told_the_model_exit_the_sample_ratio_the_model_ids_and_the_context_of_the_sessions_span(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    monkeypatch.setenv('THEMIS_TRACE_SAMPLE_RATIO', '0.25')
    monkeypatch.setenv('THEMIS_ANTHROPIC_AGENT_MODEL_IDS', '["model-a", "model-b"]')
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    (session,) = (span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session')
    assert session.context is not None
    trace_id, span_id = trace.format_trace_id(session.context.trace_id), trace.format_span_id(session.context.span_id)
    (told,) = wired.launcher.told
    assert set(told) == {
        'THEMIS_MODEL_EXIT_URL',
        'THEMIS_TRACE_SAMPLE_RATIO',
        'THEMIS_ANTHROPIC_AGENT_MODEL_IDS',
        'TRACEPARENT',
    }
    assert told['THEMIS_MODEL_EXIT_URL'] == 'http://127.0.0.1:7376'
    assert told['THEMIS_TRACE_SAMPLE_RATIO'] == '0.25'
    assert told['THEMIS_ANTHROPIC_AGENT_MODEL_IDS'] == '["model-a", "model-b"]'
    # The W3C form: a version, the trace, the span, and flags.
    assert told['TRACEPARENT'].split('-')[:3] == ['00', trace_id, span_id]


@pytest.mark.usefixtures('_env')
def test_the_harness_side_is_asked_for_with_the_settings_and_the_harness_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    _, harness_identity = _under_host_identities(monkeypatch)
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    (settings,) = wired.settings
    assert (settings.session_id, settings.execution) == ('session-under-test', 'execution-under-test')
    assert settings.harness.command == ('/usr/local/bin/harness-under-test',)
    assert wired.harness_identities == [harness_identity]


class _BuiltLauncher(harness_launch.Launcher):
    """Keeps what `worker._harness_side` builds the harness's launcher with, and launches nothing.

    Attributes:
        rootfs: The harness's root file system.
        command: The harness's command line.
        host_identity: The host user the harness runs as.
        control: Where the control socket of the model exit's port forward is bound.
    """

    def __init__(
        self,
        *,
        rootfs: pathlib.Path | None,
        command: Sequence[str],
        host_identity: tuple[int, int] | None,
        control: pathlib.Path,
    ) -> None:
        self.rootfs = rootfs
        self.command = command
        self.host_identity = host_identity
        self.control = control

    @override
    async def launch(self, hatch: postern_grpc.GrpcHatch, told: Mapping[str, str]) -> harness_launch.Running:
        raise AssertionError('the scenario launches no harness')


@dataclasses.dataclass
class _Platform:
    """What a test can see of the channels that `worker._harness_side` opens.

    Attributes:
        channels: The channel that was opened to each target.
        audiences: The URL that the ID token of each channel was minted for, by the channel's target. None for
            a channel whose credentials carry no ID token.
        options: The options each channel was opened with, by its target. None for none.
        closed: The target of each channel that was closed, in order.
    """

    channels: dict[str, grpc.Channel] = dataclasses.field(default_factory=dict)
    audiences: dict[str, str | None] = dataclasses.field(default_factory=dict)
    options: dict[str, object] = dataclasses.field(default_factory=dict)
    closed: list[str] = dataclasses.field(default_factory=list)


@contextlib.contextmanager
def _platform_harness_side(
    monkeypatch: pytest.MonkeyPatch, harness_identity: tuple[int, int] | None
) -> Iterator[tuple[worker.HarnessSide, _Platform]]:
    """Enter `worker._harness_side` itself, for the settings of the environment, with stand-in credentials.

    The Application Default Credentials are anonymous ones of the project `project-under-test`, and a channel's ID
    token credentials are plain ones. Each channel that the worker opens leads to a port nothing listens on, and
    the launcher that it builds is a `_BuiltLauncher`.
    """
    platform = _Platform()
    urls: dict[grpc.ChannelCredentials, str] = {}

    def channel_credentials(url: str) -> grpc.ChannelCredentials:
        credentials = grpc.ssl_channel_credentials()
        urls[credentials] = url
        return credentials

    def secure_channel(
        target: str, credentials: grpc.ChannelCredentials, options: Sequence[tuple[str, object]] | None = None
    ) -> grpc.Channel:
        channel = grpc.insecure_channel(dataset_fakes.UNREACHABLE, options=options)
        platform.channels[target] = channel
        platform.audiences[target] = urls.get(credentials)
        platform.options[target] = options
        real_close = channel.close

        def close() -> None:
            platform.closed.append(target)
            real_close()

        channel.close = close
        return channel

    with monkeypatch.context() as patch:
        patch.setattr(
            worker.telemetry_api,
            'application_default_credentials',
            lambda: (google_credentials.AnonymousCredentials(), 'project-under-test'),
        )
        patch.setattr(worker.id_token, 'channel_credentials', channel_credentials)
        patch.setattr(worker.grpc, 'secure_channel', secure_channel)
        patch.setattr(worker.harness_launch, 'PosternLauncher', _BuiltLauncher)
        with worker._harness_side(worker.settings_from_env(), harness_identity) as side:
            yield side, platform


def _strings(resource: resource_pb2.Resource) -> dict[str, str]:
    """The attributes of `resource`, each of which is a string."""
    return {attribute.key: attribute.value.string_value for attribute in resource.attributes}


@pytest.mark.usefixtures('_env')
def test_the_platforms_launcher_runs_the_manifests_command_in_the_harnesss_root_as_the_harness_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _platform_harness_side(monkeypatch, (4242, 4343)) as (side, _):
        launcher = side.launcher
        assert isinstance(launcher, _BuiltLauncher)
        control_directory_mode = stat.S_IMODE(launcher.control.parent.stat().st_mode)

    assert launcher.rootfs == tmp_path / 'image' / 'harness-root'
    assert launcher.command == ('/usr/local/bin/harness-under-test',)
    assert launcher.host_identity == (4242, 4343)
    # The control socket has a directory of its own, which only the worker's user can enter.
    assert launcher.control.name == 'model-exit-control.sock'
    assert control_directory_mode == 0o700


@pytest.mark.usefixtures('_env')
def test_the_platforms_resource_for_traces_has_the_project_of_the_credentials_under_the_harnesss_service_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side(monkeypatch, None) as (side, _):
        trace_resource = _strings(side.trace_resource)

    assert trace_resource == {'gcp.project_id': 'project-under-test', 'service.name': 'themis-harness'}


@pytest.mark.usefixtures('_env')
def test_the_platforms_resource_for_metrics_also_has_the_region_and_the_execution_as_the_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side(monkeypatch, None) as (side, _):
        metric_resource = _strings(side.metric_resource)

    assert metric_resource == {
        'gcp.project_id': 'project-under-test',
        'service.name': 'themis-harness',
        'cloud.region': 'test-region1',
        'service.instance.id': 'execution-under-test',
    }


class _MetricsCollector(metrics_service_pb2_grpc.MetricsServiceServicer):
    """A Telemetry API that keeps the metric exports it is sent."""

    def __init__(self) -> None:
        self.received: queue.Queue[metrics_service_pb2.ExportMetricsServiceRequest] = queue.Queue()

    @override
    def Export(
        self, request: metrics_service_pb2.ExportMetricsServiceRequest, context: grpc.ServicerContext
    ) -> metrics_service_pb2.ExportMetricsServiceResponse:
        self.received.put(request)
        return metrics_service_pb2.ExportMetricsServiceResponse()

    def next_with_metrics(self) -> metrics_service_pb2.ExportMetricsServiceRequest:
        """The next export that carries a metric. An export from before anything was counted carries none."""
        while True:
            request = self.received.get(timeout=_WAIT_S)
            if request.resource_metrics:
                return request


@contextlib.contextmanager
def _platform_harness_side_exporting(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[worker.HarnessSide, _MetricsCollector]]:
    """Enter `worker._harness_side` itself with a Telemetry API on the loopback that keeps the metric exports.

    The Application Default Credentials are a fixed token of the project `project-under-test`. The channel to the
    session store is never used, and the launcher is a `_BuiltLauncher`.
    """
    collector = _MetricsCollector()
    with (
        otlp_loopback.serving_tls(
            monkeypatch,
            lambda server: metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(collector, server),
        ),
        monkeypatch.context() as patch,
    ):
        patch.setattr(
            worker.telemetry_api,
            'application_default_credentials',
            lambda: (otlp_loopback.FixedTokenCredentials('token-under-test'), 'project-under-test'),
        )
        patch.setattr(worker.id_token, 'channel_credentials', lambda _: grpc.ssl_channel_credentials())
        patch.setattr(worker.harness_launch, 'PosternLauncher', _BuiltLauncher)
        with worker._harness_side(worker.settings_from_env(), None) as side:
            yield side, collector


def _token_series(request: metrics_service_pb2.ExportMetricsServiceRequest) -> dict[frozenset[tuple[str, str]], int]:
    """The points of the one metric of an export, each by its labels. The metric is the request-token counter."""
    (resource_metrics,) = request.resource_metrics
    (scope_metrics,) = resource_metrics.scope_metrics
    (metric,) = scope_metrics.metrics
    assert metric.name == 'themis_anthropic_request_tokens'
    return {
        frozenset((attribute.key, attribute.value.string_value) for attribute in point.attributes): point.as_int
        for point in metric.sum.data_points
    }


def _token_labels(token_type: str) -> frozenset[tuple[str, str]]:
    return frozenset(
        {
            'model': 'model-under-test',
            'type': token_type,
            'stop_reason': 'end_turn',
            'prompt_length': 'upTo100k',
        }.items()
    )


@pytest.mark.usefixtures('_env')
def test_leaving_the_platforms_harness_side_exports_the_tokens_that_were_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side_exporting(monkeypatch) as (side, collector):
        side.tokens.add(
            model_exit_usage.Usage(
                input_tokens=1200,
                output_tokens=340,
                cache_read_input_tokens=5600,
                cache_creation_input_tokens=78,
                cache_creation=model_exit_usage.CacheCreation(ephemeral_1h_input_tokens=60),
            ),
            model='model-under-test',
            stop_reason='end_turn',
        )

    # The interval is a minute, so this export is the one that leaving the block makes.
    assert _token_series(collector.next_with_metrics()) == {
        _token_labels('input'): 1200,
        _token_labels('output'): 340,
        _token_labels('cacheRead'): 5600,
        _token_labels('cacheCreation'): 18,
        _token_labels('cacheCreation1h'): 60,
    }


@pytest.mark.usefixtures('_env')
def test_the_token_counters_series_belong_to_the_job_in_its_region_and_to_this_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side_exporting(monkeypatch) as (side, collector):
        side.tokens.add(model_exit_usage.Usage(input_tokens=1200), model='model-under-test', stop_reason='end_turn')

    (resource_metrics,) = collector.next_with_metrics().resource_metrics
    # The API files a series under `job` from the service name and under `instance` from the instance id, so two
    # executions that run at once write distinct series.
    assert _strings(resource_metrics.resource) == {
        'gcp.project_id': 'project-under-test',
        'service.name': 'themis-sandbox',
        'cloud.region': 'test-region1',
        'service.instance.id': 'execution-under-test',
    }
    (metric,) = resource_metrics.scope_metrics[0].metrics
    assert metric.sum.aggregation_temporality == metrics_pb2.AGGREGATION_TEMPORALITY_CUMULATIVE
    assert metric.sum.is_monotonic


@pytest.mark.usefixtures('_env')
def test_the_platforms_harness_side_exports_the_counted_tokens_at_its_interval_while_it_is_entered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, '_METRIC_EXPORT_INTERVAL', datetime.timedelta(milliseconds=50))
    with _platform_harness_side_exporting(monkeypatch) as (side, collector):
        side.tokens.add(model_exit_usage.Usage(output_tokens=340), model='model-under-test', stop_reason='end_turn')
        exported_while_entered = _token_series(collector.next_with_metrics())

    assert exported_while_entered[_token_labels('output')] == 340


@pytest.mark.usefixtures('_env')
def test_the_platforms_channel_to_the_session_store_takes_the_replies_that_the_harness_is_to_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side(monkeypatch, None) as (side, platform):
        forwarded_over = side.session_store

    assert forwarded_over is platform.channels['session-store.themis.example:443']
    assert platform.audiences['session-store.themis.example:443'] == 'https://session-store.themis.example'
    # A reply of 16 MiB is taken, and a request is no larger than the 4 MiB that the hatch takes from the harness.
    assert platform.options['session-store.themis.example:443'] == (
        ('grpc.max_receive_message_length', 16 * 1024 * 1024),
        ('grpc.max_send_message_length', 4 * 1024 * 1024),
    )


@pytest.mark.usefixtures('_env')
def test_leaving_the_platforms_harness_side_closes_the_channels_to_the_session_store_and_to_the_telemetry_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side(monkeypatch, None) as (_, platform):
        closed_while_entered = list(platform.closed)

    assert closed_while_entered == []
    assert sorted(platform.closed) == ['session-store.themis.example:443', 'telemetry.googleapis.com:443']


@pytest.mark.usefixtures('_env')
def test_leaving_the_platforms_harness_side_removes_the_directory_of_the_control_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _platform_harness_side(monkeypatch, None) as (side, _):
        launcher = side.launcher
        assert isinstance(launcher, _BuiltLauncher)
        control_directory = launcher.control.parent
        there_while_entered = control_directory.is_dir()

    assert there_while_entered
    assert not control_directory.exists()


@pytest.mark.usefixtures('_env')
def test_the_mirror_runs_over_the_sheaf_service_with_a_token_file_of_the_workers_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The worker's one credential for the repository is the session token, presented to the Sheaf service; the
    # hook finds it by the path in the store's descriptor, never in an environment or the sync state itself.
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)
        (mirror,) = wired.mirrors
        assert isinstance(mirror.store, remote_mod.RemoteStore)
        descriptor = mirror.store.descriptor()
        assert descriptor['target'] == os.environ['THEMIS_SHEAF_URL']
        token_file = pathlib.Path(descriptor['token_file'])
        # Under the mirror root, which is never bound into the guest; in particular nowhere under /workspace.
        assert token_file.parent == mirror.path.parent
        assert not token_file.is_relative_to(wired.workspace)
        assert wired.token_modes == [0o600]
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
    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT], release=[True])
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, port=port, on_mirror=hold_an_entry_of_the_mirror_directory) as wired,
    ):
        _serve(wired)

    (mirror,) = wired.mirrors
    reported = [record for record in caplog.records if record.name == worker.__name__]
    assert [record.levelno for record in reported] == [logging.ERROR]
    assert str(mirror.path.parent) in reported[0].getMessage()
    # The run was served to its end, pushed and released, and everything around the mirror was cleaned up all the
    # same.
    assert 'push' in wired.git_since_the_restore()
    assert port.calls[-1] == lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None)
    _assert_cleaned_up_around_the_mirror(wired)
    # Of the directory, everything that could be removed was: the token file and the mirror are gone.
    assert [left.name for left in mirror.path.parent.iterdir()] == [_HELD]


@pytest.mark.skipif(os.geteuid() == 0, reason='root removes a file from a directory it cannot write')
@pytest.mark.usefixtures('_env')
def test_what_ended_the_session_is_what_the_worker_ends_on_when_the_mirror_directory_cannot_be_removed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    hold_an_entry_of_the_mirror_directory: Callable[[bare.BareRepo], None],
) -> None:
    def program(_harness: _FakeHarness) -> int:
        return 3

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(
            monkeypatch, tmp_path, port=port, program=program, on_mirror=hold_an_entry_of_the_mirror_directory
        ) as wired,
        pytest.raises(execution.HarnessExitedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == 3
    # The removal did fail in this run.
    (mirror,) = wired.mirrors
    assert [left.name for left in mirror.path.parent.iterdir()] == [_HELD]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'refusal',
    [lease.Refusal.HELD_ELSEWHERE, lease.Refusal.NO_WORK, lease.Refusal.STORAGE_FORMAT],
    ids=['held elsewhere', 'no work', 'a newer storage format'],
)
def test_a_lease_that_is_not_granted_ends_the_execution_cleanly_without_a_harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, refusal: lease.Refusal
) -> None:
    port = lease_fakes.FakeLeasePort(take=[refusal])
    with _wired_serve(monkeypatch, tmp_path, port=port) as wired:
        _serve(wired)

    # The take is the one call: no start failure was recorded, and nothing was renewed or released.
    assert port.calls == [lease_fakes.Take(holder='execution-under-test', storage_format=3)]
    assert wired.launcher.told == []
    assert wired.git_since_the_restore() == []
    # The file channel's process that was started for the execution is reaped all the same.
    assert wired.process.stops == []
    _assert_cleaned_up(wired)


def _name_a_pack_that_is_gone(wired: _Wired, directory: pathlib.Path) -> None:
    """Have the ref document of the run in `directory` name a pack its store no longer holds: a restore's verdict."""
    wired.store.publish(
        wired.store.read(),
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
) -> _Wired:
    wired = stack.enter_context(
        _wired_serve(monkeypatch, tmp_path, port=lease_fakes.FakeLeasePort(record_start_failure=[None]))
    )
    _name_a_pack_that_is_gone(wired, tmp_path)
    return wired


def _verdict_token_refused(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Wired:
    # The auth service resolves the session at the start, and the Sheaf service's gate then resolves no token.
    refusing_backend = sheaf.LocalBackend(tmp_path / 'refusing-store')
    target = stack.enter_context(_serving_sheaf(refusing_backend, None))
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target, port=port))


def _verdict_caller_unauthenticated(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Wired:
    unauth_backend = sheaf.LocalBackend(tmp_path / 'unauth-store')
    target = stack.enter_context(_serving_sheaf(unauth_backend, registry_harness.empty_scope_session(), admitted=False))
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target, port=port))


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'reason'),
    [
        (
            _verdict_corrupt_repository,
            'the start of the execution failed while restoring the workspace (CorruptRepository)',
        ),
        (_verdict_token_refused, 'the start of the execution failed while restoring the workspace (ServiceFault)'),
        (
            _verdict_caller_unauthenticated,
            'the start of the execution failed while restoring the workspace (ServiceFault)',
        ),
    ],
    ids=[
        'repository store',
        'token refused by the sheaf service',
        'caller unauthenticated at the sheaf service',
    ],
)
def test_a_repository_verdict_at_the_restore_is_recorded_and_ends_the_execution_cleanly_without_the_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    reason: str,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # A verdict at the restore is one a fresh execution would meet again: the worker records it and exits clean.
    with contextlib.ExitStack() as stack:
        wired = prepare(stack, monkeypatch, tmp_path)
        _serve(wired)

    assert wired.port.calls == [lease_fakes.StartFailure(holder='execution-under-test', reason=reason, final=True)]
    assert wired.launcher.told == []
    # Nothing was pushed, and the file channel's process that was started for the execution is reaped all the same.
    assert wired.process.stops == []
    _assert_cleaned_up(wired)
    # The harness never ran, so the session's trace says it failed rather than ending clean.
    [session] = [span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session']
    assert session.status.status_code is trace.StatusCode.ERROR
    assert session.attributes is not None
    assert session.attributes['error.type'] == worker._RESTORE_REFUSED


def _fault_guest_git(stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> _Wired:
    (tmp_path / 'workspace').mkdir(exist_ok=True)
    (tmp_path / 'workspace' / 'dirty.txt').write_text('blocks git clone\n', 'utf-8')
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, port=port))


def _fault_sheaf_unreachable(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Wired:
    class _AlwaysDown(remote_conftest.Flaky):
        unavailable_reads = 999

    down_backend = sheaf.LocalBackend(tmp_path / 'down-store')
    target = stack.enter_context(
        _serving_sheaf(down_backend, registry_harness.empty_scope_session(), servicer_class=_AlwaysDown)
    )
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, sheaf_target=target, port=port))


def _fault_token_unreadable(
    stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> _Wired:
    def break_token(mirror: bare.BareRepo) -> None:
        pathlib.Path(mirror.store.descriptor()['token_file']).unlink()

    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    return stack.enter_context(_wired_serve(monkeypatch, tmp_path, on_mirror=break_token, port=port))


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'expected_exc', 'reason'),
    [
        (
            _fault_guest_git,
            guest_git.GitError,
            'the start of the execution failed while restoring the workspace (GitError)',
        ),
        (
            _fault_sheaf_unreachable,
            sheaf.ServiceFault,
            'the start of the execution failed while restoring the workspace (ServiceFault)',
        ),
        (
            _fault_token_unreadable,
            sheaf.CredentialsUnusable,
            'the start of the execution failed while restoring the workspace (CredentialsUnusable)',
        ),
    ],
    ids=['guest git', 'sheaf service unreachable', 'token file unreadable'],
)
def test_a_fault_at_the_restore_is_recorded_by_its_type_and_raised_without_the_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    expected_exc: type[Exception],
    reason: str,
) -> None:
    # Not a verdict: a fresh execution may clear it or outlive an outage, so the error propagates.
    with contextlib.ExitStack() as stack:
        wired = prepare(stack, monkeypatch, tmp_path)
        with pytest.raises(expected_exc):
            _serve(wired)

    assert wired.port.calls == [lease_fakes.StartFailure(holder='execution-under-test', reason=reason, final=False)]
    assert wired.launcher.told == []
    _assert_cleaned_up(wired)
    assert not pathlib.Path(wired.mirrors[0].store.descriptor()['token_file']).exists()


@pytest.mark.usefixtures('_env')
def test_a_verdict_at_the_start_is_recorded_with_its_own_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.scopeless_session(), port=port) as wired:
        _serve(wired)

    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                "the start of the execution failed while deciding which files the session's guest reads: the "
                'resolved session states no data scope, as an auth service that predates data scopes answers; '
                'the worker serves files by the scope and does not start without one'
            ),
            final=True,
        )
    ]


@pytest.mark.usefixtures('_env')
def test_a_start_under_the_placeholders_of_an_unregistered_sandbox_job_is_recorded_and_ends_before_the_first_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv('ANTHROPIC_FEDERATION_RULE_ID', 'placeholder')
    monkeypatch.setenv('ANTHROPIC_SERVICE_ACCOUNT_ID', 'placeholder')
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    with _wired_serve(monkeypatch, tmp_path, port=port) as wired:
        _serve(wired)

    # No take of the lease follows the record, and no file channel's process was started.
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                "the start of the execution failed while reading the deployment's settings: model access is not "
                'configured for this deployment, because the sandbox job is not registered with Anthropic '
                '(ANTHROPIC_FEDERATION_RULE_ID, ANTHROPIC_SERVICE_ACCOUNT_ID still a placeholder)'
            ),
            final=True,
        )
    ]
    assert wired.process_starts == 0


@pytest.mark.usefixtures('_env')
def test_a_fault_at_the_start_is_recorded_as_its_step_and_its_type_with_none_of_its_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    port = lease_fakes.FakeLeasePort(record_start_failure=[None])
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), port=port) as wired:
        wired.storage.failing.append(501)
        with pytest.raises(object_storage.StorageFaultError):
            _serve(wired)

    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                "the start of the execution failed while deciding which files the session's guest reads "
                '(StorageFaultError)'
            ),
            final=False,
        )
    ]


@pytest.mark.usefixtures('_env')
def test_a_harness_that_fails_to_launch_under_the_lease_is_recorded_as_a_failed_start_and_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    launch_error = RuntimeError('bwrap: cannot bind /opt/harness-root/usr')
    port = lease_fakes.FakeLeasePort(take=[_GRANT], record_start_failure=[None])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, launch_error=launch_error) as wired,
        pytest.raises(RuntimeError) as raised,
    ):
        _serve(wired)

    assert raised.value is launch_error
    # No tool ran, so nothing is pushed, and the lease is left to run out.
    assert port.calls == [
        lease_fakes.Take(holder='execution-under-test', storage_format=3),
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while launching the harness (RuntimeError)',
            final=False,
        ),
    ]
    assert wired.git_since_the_restore() == []
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_take_that_the_session_store_never_answers_is_recorded_as_a_failed_start_and_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    unanswered = lease.StoreUnreachableError('the session store did not answer TakeLease (UNAVAILABLE)')
    port = lease_fakes.FakeLeasePort(take=[unanswered, unanswered, unanswered], record_start_failure=[None])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port) as wired,
        pytest.raises(lease.StoreUnreachableError) as raised,
    ):
        _serve(wired)

    assert raised.value is unanswered
    take = lease_fakes.Take(holder='execution-under-test', storage_format=3)
    assert port.calls == [
        take,
        take,
        take,
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while taking the writer lease (StoreUnreachableError)',
            final=False,
        ),
    ]
    assert wired.launcher.told == []
    assert wired.git_since_the_restore() == []
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_sigterm_while_the_take_is_under_way_waits_for_its_answer_and_ends_the_execution_without_a_harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    port = lease_fakes.FakeLeasePort(take=[_GRANT])
    taking = port.hold('take')
    closed_before_the_answer: list[list[str]] = []

    with (
        _wired_serve(monkeypatch, tmp_path, port=port) as wired,
        concurrent.futures.ThreadPoolExecutor(max_workers=1) as beside_the_worker,
    ):

        def sigterm_and_then_the_grant() -> None:
            assert taking.reached.wait(_WAIT_S)
            wired.on_loop(_sigterm_was_handled)
            closed_before_the_answer.append(list(wired.closed))
            taking.let_go()

        acting = beside_the_worker.submit(sigterm_and_then_the_grant)
        with pytest.raises(execution.TerminatedError):
            _serve(wired)
        acting.result(_WAIT_S)

    # The worker went on waiting for the session store's answer, and ended once it had it.
    assert closed_before_the_answer == [[]]
    # No step of the start failed, so nothing is recorded, and the granted lease is left to run out.
    assert port.calls == [lease_fakes.Take(holder='execution-under-test', storage_format=3)]
    assert wired.launcher.told == []
    assert wired.git_since_the_restore() == []
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_session_store_that_is_out_of_reach_for_the_record_is_logged_and_the_starts_failure_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    unisolated = postern.IsolationError('sandbox failed to launch: no user namespace')
    unreached = lease.StoreUnreachableError('the session store did not answer RecordStartFailure (UNAVAILABLE)')
    port = lease_fakes.FakeLeasePort(record_start_failure=[unreached])
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, verify_error=unisolated, port=port) as wired,
        pytest.raises(SystemExit, match='isolation self-test failed, refusing to serve'),
    ):
        _serve(wired)

    logged = [record.getMessage() for record in caplog.records if record.name == worker.__name__]
    assert logged == [
        'the failed start was not recorded: the session store did not answer RecordStartFailure (UNAVAILABLE)'
    ]


@pytest.mark.usefixtures('_env')
def test_a_record_that_the_session_store_refuses_leaves_the_starts_failure_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Another execution serves the Analysis by then, so the record has nobody to tell.
    unisolated = postern.IsolationError('sandbox failed to launch: no user namespace')
    refused = lease.LeaseLostError('the session store refused the record of a failed start')
    port = lease_fakes.FakeLeasePort(record_start_failure=[refused])
    with (
        _wired_serve(monkeypatch, tmp_path, verify_error=unisolated, port=port) as wired,
        pytest.raises(SystemExit, match='isolation self-test failed, refusing to serve'),
    ):
        _serve(wired)

    assert port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while checking the isolation of the sandbox (IsolationError)',
            final=False,
        )
    ]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('missing', [*_REQUIRED_ENV, _SAMPLE_RATIO_ENV, _MODEL_IDS_ENV])
def test_serve_fails_loud_on_a_missing_env_var(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    # A required value absent at boot must raise before any sandbox launch.
    monkeypatch.delenv(missing)
    with pytest.raises(SystemExit, match=missing):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('session_id', ['sesn/01', 'sesn 01', 'sesn.01', '../sesn'])
def test_a_session_id_that_cannot_be_a_component_of_a_ref_name_fails_at_boot(
    monkeypatch: pytest.MonkeyPatch, session_id: str
) -> None:
    # The id names the stranded refs of the execution.
    monkeypatch.setenv('THEMIS_SESSION_ID', session_id)
    with pytest.raises(SystemExit, match='THEMIS_SESSION_ID is no component of a ref name'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_a_missing_harness_manifest_fails_at_boot(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setenv('THEMIS_HARNESS_MANIFEST', str(tmp_path / 'no-such-manifest.json'))
    with pytest.raises(SystemExit, match=r'THEMIS_HARNESS_MANIFEST: .*cannot be read'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('content', 'rule'),
    [
        ('{"storage_format": 3', 'is no JSON'),
        ('{"storage_format": 3, "command": ["/usr/local/bin/harness-under-test"]}', 'exactly the members'),
        (
            '{"storage_format": 0, "command": ["/usr/local/bin/harness-under-test"], "pi_version": "0.0.0-test"}',
            'storage_format is a whole number',
        ),
        (
            '{"storage_format": 3, "command": ["harness-under-test"], "pi_version": "0.0.0-test"}',
            'an absolute path',
        ),
    ],
    ids=['no JSON', 'a member missing', 'a storage format of zero', 'a relative command'],
)
def test_a_malformed_harness_manifest_fails_at_boot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, content: str, rule: str
) -> None:
    manifest = tmp_path / 'malformed.json'
    manifest.write_text(content, 'utf-8')
    monkeypatch.setenv('THEMIS_HARNESS_MANIFEST', str(manifest))
    with pytest.raises(SystemExit, match=f'THEMIS_HARNESS_MANIFEST: .*{rule}'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('variable', ['THEMIS_HARNESS_ROOTFS', 'THEMIS_SKILLS_DIR'])
def test_a_harness_root_or_a_skills_directory_that_is_not_there_fails_at_boot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, variable: str
) -> None:
    monkeypatch.setenv(variable, str(tmp_path / 'not-there'))
    with pytest.raises(SystemExit, match=f'{variable} names .*not-there, which is no directory'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_the_settings_take_nothing_from_the_environment_anthropic_gave_a_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('ANTHROPIC_WORK_ID', 'work_decoy')
    monkeypatch.setenv('ANTHROPIC_ENVIRONMENT_ID', 'env_decoy')
    monkeypatch.setenv('ANTHROPIC_SESSION_ID', 'sesn_decoy')
    monkeypatch.setenv('ANTHROPIC_ENVIRONMENT_KEY', 'key_decoy')

    settings = worker.settings_from_env()

    assert settings.session_id == 'session-under-test'
    assert 'decoy' not in repr(dataclasses.asdict(settings))


@pytest.mark.usefixtures('_env')
def test_the_settings_keep_the_session_token_out_of_their_repr() -> None:
    shown = repr(worker.settings_from_env())
    assert _SESSION_TOKEN not in shown
    assert 'session-under-test' in shown


@pytest.mark.usefixtures('_env')
def test_the_settings_keep_the_model_ids_out_of_their_repr() -> None:
    shown = repr(worker.settings_from_env())
    assert 'model-under-test' not in shown
    assert 'session-under-test' in shown


def _takes_one_record() -> lease_fakes.FakeLeasePort:
    """A lease port for a start that fails before the take: it takes the record of the failure, and nothing else."""
    return lease_fakes.FakeLeasePort(record_start_failure=[None])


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
        _wired_serve(
            monkeypatch, tmp_path, build_error=build_error, verify_error=verify_error, port=_takes_one_record()
        ) as wired,
        pytest.raises(SystemExit) as raised,
    ):
        _serve(wired)

    error = verify_error if build_error is None else build_error
    message = str(raised.value)
    assert message.startswith(f'{outcome}, refusing to serve: ')
    assert message.endswith(str(error))
    assert raised.value.__cause__ is error
    # Nothing past the gate ran: the session was not resolved, and the worker closed what it opens before the gate.
    assert wired.auth.calls == 0
    assert sorted(wired.closed) == sorted([_AUTH_TARGET, _SAMPLE_METADATA_TARGET, 'storage client', 'harness side'])
    assert wired.processes == []
    assert wired.grpc_hatches == []
    assert wired.mirrors == []
    assert wired.launcher.told == []
    # The refusal is the failed start's record: the step, and the type of what stopped the self-test.
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                'the start of the execution failed while checking the isolation of the sandbox '
                f'({type(error).__name__})'
            ),
            final=False,
        )
    ]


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
        _wired_serve(
            monkeypatch, tmp_path, build_error=build_error, verify_error=verify_error, port=_takes_one_record()
        ) as wired,
        pytest.raises(SystemExit) as raised,
    ):
        _serve(wired)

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
        _wired_serve(monkeypatch, tmp_path, verify_error=error, port=_takes_one_record()) as wired,
        pytest.raises(ValueError, match='unreaped') as raised,
    ):
        _serve(wired)

    assert raised.value is error


@pytest.mark.usefixtures('_env')
def test_postern_rejects_a_root_host_uid_and_the_gate_reports_the_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # postern itself rather than a stand-in: it checks the uid when the sandbox is built, before any launch.
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(worker._HOST_UID_ENV, '0')
    monkeypatch.setenv(worker._HOST_GID_ENV, '61000')
    monkeypatch.setenv(worker.HARNESS_HOST_UID_ENV, '61001')
    monkeypatch.setenv(worker.HARNESS_HOST_GID_ENV, '61001')
    with (
        _wired_serve(monkeypatch, tmp_path, postern_itself=True, port=_takes_one_record()) as wired,
        pytest.raises(SystemExit, match=r'invalid sandbox profile, refusing to serve: .*host_uid'),
    ):
        _serve(wired)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'present',
    [worker._HOST_UID_ENV, worker._HOST_GID_ENV, worker.HARNESS_HOST_UID_ENV, worker.HARNESS_HOST_GID_ENV],
)
def test_serve_requires_the_uid_and_the_gid_of_a_host_identity_together(
    monkeypatch: pytest.MonkeyPatch, present: str
) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(present, '61000')
    with pytest.raises(SystemExit, match='set together'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('uid_variable', 'gid_variable'),
    [(worker._HOST_UID_ENV, worker._HOST_GID_ENV), (worker.HARNESS_HOST_UID_ENV, worker.HARNESS_HOST_GID_ENV)],
    ids=["the guests' alone", "the harness's alone"],
)
def test_serve_requires_the_guests_identity_and_the_harnesss_together(
    monkeypatch: pytest.MonkeyPatch, uid_variable: str, gid_variable: str
) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(uid_variable, '61000')
    monkeypatch.setenv(gid_variable, '61000')
    with pytest.raises(
        SystemExit, match='THEMIS_SANDBOX_HOST_UID and THEMIS_HARNESS_HOST_UID are set together or not at all'
    ):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_serve_refuses_a_harness_under_the_uid_of_the_agents_guests(monkeypatch: pytest.MonkeyPatch) -> None:
    # The kernel counts the limit on processes per user, so a harness under the guests' user would share its
    # limit with a fork bomb.
    monkeypatch.setattr(os, 'geteuid', lambda: 0)
    monkeypatch.setenv(worker._HOST_UID_ENV, '61000')
    monkeypatch.setenv(worker._HOST_GID_ENV, '61000')
    monkeypatch.setenv(worker.HARNESS_HOST_UID_ENV, '61000')
    monkeypatch.setenv(worker.HARNESS_HOST_GID_ENV, '61001')
    with pytest.raises(SystemExit, match="THEMIS_HARNESS_HOST_UID is the agent guests' uid"):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('uid_variable', 'gid_variable', 'uid', 'gid'),
    [
        (worker._HOST_UID_ENV, worker._HOST_GID_ENV, 'nobody', '61000'),
        (worker._HOST_UID_ENV, worker._HOST_GID_ENV, '61000', 'nobody'),
        (worker.HARNESS_HOST_UID_ENV, worker.HARNESS_HOST_GID_ENV, 'nobody', '61000'),
    ],
)
def test_serve_requires_integer_host_uid_and_gid(
    monkeypatch: pytest.MonkeyPatch, uid_variable: str, gid_variable: str, uid: str, gid: str
) -> None:
    monkeypatch.setenv(uid_variable, uid)
    monkeypatch.setenv(gid_variable, gid)
    with pytest.raises(SystemExit, match='integers'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_a_host_identity_needs_a_root_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.setenv(worker._HOST_UID_ENV, '61000')
    monkeypatch.setenv(worker._HOST_GID_ENV, '61000')
    monkeypatch.setenv(worker.HARNESS_HOST_UID_ENV, '61001')
    monkeypatch.setenv(worker.HARNESS_HOST_GID_ENV, '61001')
    with pytest.raises(SystemExit, match='not root'):
        _run(worker._serve_until_terminated())


@pytest.mark.usefixtures('_env')
def test_serve_leaves_host_identity_unset_in_the_profile_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4
    assert {(sandbox.profile.host_uid, sandbox.profile.host_gid) for sandbox in wired.sandboxes} == {(None, None)}
    assert wired.harness_identities == [None]


@pytest.mark.usefixtures('_env')
def test_serve_carries_the_guests_host_identity_into_every_profile_of_the_agents_sandboxes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    guests, _ = _under_host_identities(monkeypatch)
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4
    assert {(sandbox.profile.host_uid, sandbox.profile.host_gid) for sandbox in wired.sandboxes} == {guests}


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('mapped', [False, True], ids=['no mapping', 'a mapped uid'])
def test_the_restore_is_told_the_uid_the_guest_writes_as(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, mapped: bool
) -> None:
    guests = _under_host_identities(monkeypatch)[0] if mapped else None
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    # The directory the restore makes for the guest has to end up owned by the uid bwrap runs as.
    assert wired.guest_owners == [guests]


@pytest.mark.usefixtures('_env')
def test_serve_requires_the_file_tools_request_directory_in_the_sandbox_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A required bind, not a -try one: a launch without the directory fails instead of the tool failing in the guest.
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4
    bound = [
        [host for host, guest in sandbox.profile.required_ro_binds if guest == file_tools.GUEST_REQUESTS]
        for sandbox in wired.sandboxes
    ]
    (host_requests,) = bound[0]
    assert bound == [[host_requests]] * 4
    assert all(file_tools.GUEST_REQUESTS not in dict(sandbox.profile.ro_binds).values() for sandbox in wired.sandboxes)
    assert wired.request_dirs_present_at_verify == [True]
    assert not pathlib.Path(host_requests).exists()


@pytest.mark.usefixtures('_env')
def test_serve_requires_the_guest_roots_alternatives_directory_in_the_sandbox_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A required bind, not a -try one: a guest root without the directory fails the launch instead of leaving every
    # command linked through it, `awk` and `which` among them, missing from the guest.
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4
    alternatives = ('/opt/guest-root/etc/alternatives', '/etc/alternatives')
    assert all(alternatives in sandbox.profile.required_ro_binds for sandbox in wired.sandboxes)
    assert all('/etc/alternatives' not in dict(sandbox.profile.ro_binds).values() for sandbox in wired.sandboxes)


@pytest.mark.usefixtures('_env')
def test_the_skills_are_a_required_bind_of_the_sandboxes_that_serve_the_agent_and_of_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # Git reads no skill and the boot gate launches no tool, so the worker's own git and the gate have none.
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    skills = (str(tmp_path / 'image' / 'skills'), '/skills')
    assert {sandbox.name: skills in sandbox.profile.required_ro_binds for sandbox in wired.sandboxes} == {
        'gate': False,
        'sandbox': True,
        'file_sandbox': True,
        'git_sandbox': False,
    }
    assert all('/skills' not in dict(sandbox.profile.ro_binds).values() for sandbox in wired.sandboxes)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(('mapped', 'mode'), [(False, 0o700), (True, 0o711)], ids=['no mapping', 'mapped uids'])
def test_the_harnesss_hatch_lies_in_a_directory_of_its_own_that_no_sandbox_of_the_agents_has(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, mapped: bool, mode: int
) -> None:
    if mapped:
        _under_host_identities(monkeypatch)
    modes: list[int] = []

    def program(harness: _FakeHarness) -> int:
        (door,) = harness.wired.launcher.hatches
        modes.append(stat.S_IMODE(pathlib.Path(door.socket_path).parent.stat().st_mode))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    (door,) = wired.launcher.hatches
    (agents_directory,) = wired.socket_dirs
    directory = pathlib.Path(door.socket_path).parent
    assert directory != agents_directory
    assert directory.name.startswith('themis-hatch-')
    # Traversable by the harness's user where the harness runs as one, and never anybody's to list.
    assert modes == [mode]
    assert all(door not in sandbox.hatches for sandbox in wired.sandboxes)
    profiles = [sandbox.profile for sandbox in wired.sandboxes]
    bound = [source for profile in profiles for source, _ in profile.required_ro_binds + profile.ro_binds]
    assert not any(pathlib.Path(source).is_relative_to(directory) for source in bound)
    assert not directory.exists()


@pytest.mark.usefixtures('_env')
def test_each_file_tool_call_of_the_harness_runs_in_the_hatchless_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    texts: dict[str, str] = {}

    def program(harness: _FakeHarness) -> int:
        texts['write'] = _text(_run_tool(harness, 'write', {'file_path': 'notes.txt', 'content': 'alpha\nbeta\n'}))
        edit = {'file_path': 'notes.txt', 'old_string': 'beta', 'new_string': 'delta'}
        texts['edit'] = _text(_run_tool(harness, 'edit', edit))
        texts['read'] = _text(_run_tool(harness, 'read', {'file_path': 'notes.txt'}))
        texts['glob'] = _text(_run_tool(harness, 'glob', {'pattern': '*.txt'}))
        texts['grep'] = _text(_run_tool(harness, 'grep', {'pattern': 'delta'}))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    assert (wired.workspace / 'notes.txt').read_text('utf-8') == 'alpha\ndelta\n'
    assert 'delta' in texts['read']
    assert 'notes.txt' in texts['glob']
    assert 'notes.txt' in texts['grep']
    file_sandbox = wired.named['file_sandbox']
    assert file_sandbox.file_tools_run == ['write', 'edit', 'read', 'glob', 'grep']
    assert {tuple(launched[:-1]) for launched in file_sandbox.launches} == {worker._GUEST_FILE_TOOL}
    assert (file_sandbox.hatches, file_sandbox.forwards) == ([], [])
    # Only the proof of the file channel launched in the sandbox with the port, and only `GuestGit._first_commit`'s
    # `.gitignore` write ran Python in a hatched one; no file tool touched either.
    assert len(wired.named['sandbox'].launches) == 1
    assert wired.named['sandbox'].python_runs == []
    assert len(wired.named['git_sandbox'].python_runs) == 1
    assert '.gitignore' in wired.named['git_sandbox'].python_runs[0]


@pytest.mark.usefixtures('_env')
def test_a_read_call_of_the_harness_returns_a_skill_of_the_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # `_HostSandbox` gives the tool the image's directory for the root that the worker's command names, so the
    # skill's path here is the host's.
    skill = tmp_path / 'image' / 'skills' / 'one' / 'SKILL.md'
    skill.parent.mkdir()
    skill.write_text('how to do one\n', 'utf-8')
    results: list[harness_host_pb2.ToolResult] = []

    def program(harness: _FakeHarness) -> int:
        results.append(_run_tool(harness, 'read', {'file_path': str(skill)}))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    assert [(_text(result), result.is_error) for result in results] == [('how to do one\n', False)]
    assert wired.named['file_sandbox'].file_tools_run == ['read']


@pytest.mark.usefixtures('_env')
def test_a_shell_call_of_the_harness_runs_in_the_hatched_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    results: list[harness_host_pb2.ToolResult] = []
    command = 'printf "shell ok\\n" && printf "written\\n" > from_shell.txt'

    def program(harness: _FakeHarness) -> int:
        results.append(_run_tool(harness, 'shell', {'command': command, 'intent': 'greet'}))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    assert [(_text(result), result.is_error) for result in results] == [('shell ok', False)]
    assert (wired.workspace / 'from_shell.txt').read_text('utf-8') == 'written\n'
    # In the sandbox with the service hatch, the git hatches and the file channel's port, after the proof's launch.
    sandbox = wired.named['sandbox']
    assert [launched[-1] for launched in sandbox.launches[1:]] == [command]
    assert tuple(sandbox.launches[1][:3]) == worker._GUEST_SHELL
    assert len(sandbox.hatches) == 3
    assert wired.named['file_sandbox'].launches == []


@pytest.mark.usefixtures('_env')
def test_each_tool_call_is_a_span_under_the_sessions_when_the_harness_sends_no_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    def program(harness: _FakeHarness) -> int:
        _run_tool(harness, 'write', {'file_path': 'notes.txt', 'content': 'line\n'})
        _run_tool(harness, 'shell', {'command': 'echo hi', 'intent': 'greet'})
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    spans = recorded_spans.get_finished_spans()
    [session_span] = [span for span in spans if span.name == 'sandbox session']
    assert session_span.context is not None
    tool_spans = [span for span in spans if span.name.startswith('execute_tool ')]
    assert [span.name for span in tool_spans] == ['execute_tool write', 'execute_tool shell']
    assert all(span.parent is not None and span.parent.span_id == session_span.context.span_id for span in tool_spans)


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


def _git_launched(wired: _Wired) -> list[str]:
    """The git subcommand of each launch of the worker's own git."""
    return [argv[1] for argv in wired.named['git_sandbox'].launches]


def _calls_shell_and_a_file_tool(harness: _FakeHarness) -> int:
    _run_tool(harness, 'shell', {'command': 'true', 'intent': 'nothing'})
    _run_tool(harness, 'write', {'file_path': 'notes.txt', 'content': 'alpha\n'})
    return _idles_at_once(harness)


@pytest.mark.usefixtures('_env')
def test_the_boot_gates_self_test_has_no_port_forward_and_the_forwarded_sandbox_is_tested_once_the_process_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The gate's launch opens no port and hands no listener over, so it runs before there is a process to take one.
    # The self-test of the sandbox with the forward hands one over, so it follows the process's start, and it is
    # the first launch through the forward: the proof comes after it.
    serving_at_the_self_test: list[tuple[int, int]] = []

    def note(wired: _Wired) -> None:
        serving_at_the_self_test.append((len(wired.processes), len(wired.named['sandbox'].launches)))

    with _wired_serve(monkeypatch, tmp_path, during_forwarded_self_test=note) as wired:
        _serve(wired)

    gate, sandbox = wired.named['gate'], wired.named['sandbox']
    assert (gate.forwards, gate.self_tests) == ([], 1)
    assert [forwarded.guest_port for forwarded in sandbox.forwards] == [wired.guest_port]
    assert sandbox.self_tests == 1
    assert serving_at_the_self_test == [(1, 0)]
    assert wired.named['file_sandbox'].self_tests == wired.named['git_sandbox'].self_tests == 0


@pytest.mark.usefixtures('_env')
def test_a_family_scope_asks_checks_and_proves_between_the_self_test_and_the_restore(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    assert wired.registry_asked == [[_FAMILY]]
    # The file channel's process was started with the whole of the session's file map, and the channel was proven
    # by a read through it, before the workspace was restored and the lease asked for.
    assert set(wired.process.files) == {
        _READS_GUEST_PATH,
        _READS_INDEX_GUEST_PATH,
        *dataset_fakes.REFERENCE_GUEST_PATHS,
    }
    proof = wired.named['sandbox'].at_launch[0]
    assert (proof.restored, proof.lease_calls) == (False, [])
    own_read, read_through_the_channel = wired.storage.media_requests()
    assert own_read.path == read_through_the_channel.path
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_the_file_map_names_each_file_by_its_guest_path_at_the_generation_storage_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        reads = wired.storage.put(_PROJECT_BUCKET, _READS_OBJECT, b'reads of s-712')
        _serve(wired)

    files = wired.process.files
    assert files[_READS_GUEST_PATH] == object_storage.PinnedObject(_PROJECT_BUCKET, _READS_OBJECT, reads, 14)
    reference = files[_REFERENCE.guest_fasta]
    assert (reference.bucket, reference.name) == (_RESOURCES_BUCKET, _REFERENCE.fasta_object)


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize('mapped', [False, True], ids=['no mapping', 'a mapped uid'])
def test_the_file_channels_port_is_forwarded_into_the_sandbox_the_agents_commands_run_in_and_into_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, mapped: bool
) -> None:
    if mapped:
        _under_host_identities(monkeypatch)
    control_modes: list[int] = []

    def program(harness: _FakeHarness) -> int:
        (forwarded,) = harness.wired.named['sandbox'].forwards
        control_modes.append(stat.S_IMODE(pathlib.Path(forwarded.handler).parent.stat().st_mode))
        return _idles_at_once(harness)

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), program=program
    ) as wired:
        _serve(wired)

    (forwarded,) = wired.named['sandbox'].forwards
    assert forwarded.guest_port == wired.guest_port
    # Each launch's listener is handed over at the control socket that the file channel's process was started with.
    assert wired.process.control == pathlib.Path(forwarded.handler)
    # A file tool reaches nothing beyond /workspace, and git reads none of the session's files.
    assert wired.named['file_sandbox'].hatches == []
    assert wired.named['file_sandbox'].forwards == []
    assert wired.named['git_sandbox'].forwards == []
    # The control socket lies in a directory of its own, which only the worker's uid can enter whatever uid
    # bubblewrap runs as. It is there until the process is reaped, and gone with the execution. No launch binds it.
    control_dir = pathlib.Path(forwarded.handler).parent
    assert control_dir.name.startswith('themis-forward-')
    assert control_modes == [0o700]
    assert [reaped.control_directory for reaped in wired.process.reaps] == [True]
    assert not control_dir.exists()
    profiles = [sandbox.profile for sandbox in wired.sandboxes]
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
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    git = wired.named['git_sandbox']
    assert 'clone' in _git_launched(wired)
    assert 'push' in wired.git_since_the_restore()
    assert git.forwards == []
    # The hatches of the agent's sandbox, and none of them is the channel's.
    assert len(git.hatches) == 3
    assert git.hatches == wired.named['sandbox'].hatches
    # The start resolved the session, and no launch of git asked the auth service again.
    assert wired.auth.calls == 1


def _the_auth_service_refuses_the_session(wired: _Wired) -> None:
    wired.auth.answer = grpc.StatusCode.PERMISSION_DENIED


def _the_auth_service_cannot_answer(wired: _Wired) -> None:
    wired.auth.answer = grpc.StatusCode.UNAVAILABLE


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    'break_it',
    [_the_auth_service_refuses_the_session, _the_auth_service_cannot_answer],
    ids=['the auth service refuses the session', 'the auth service cannot answer'],
)
def test_what_stops_the_agents_launches_does_not_stop_the_push_at_the_runs_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, break_it: Callable[[_Wired], None]
) -> None:
    results: list[harness_host_pb2.ToolResult] = []
    committed_sha: list[str] = []

    def program(harness: _FakeHarness) -> int:
        break_it(harness.wired)
        results.append(_run_tool(harness, 'shell', {'command': 'ls scratch', 'intent': 'list'}))
        results.append(_run_tool(harness, 'write', {'file_path': 'notes.txt', 'content': 'alpha\n'}))
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'report.md', 'agent finding\n'))
        return _idles_at_once(harness)

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), program=program
    ) as wired:
        _serve(wired)

    # The model reads of each call that its launch was not made.
    assert [result.is_error for result in results] == [True, True]
    # The work the agent committed is still pushed, from the guest that has no port of the file channel.
    assert wired.store.read().refs['refs/heads/main'] == committed_sha[0]
    assert wired.named['git_sandbox'].forwards == []
    # Neither sandbox that serves the agent launched anything for it: the one launch with the port was the proof's.
    assert len(wired.named['sandbox'].launches) == 1
    assert wired.named['file_sandbox'].launches == []


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_no_profile_binds_anything_of_a_dataset_whatever_the_sessions_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=session) as wired:
        _serve(wired)

    (requests,) = wired.request_dirs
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
    # A sandbox that serves the agent has the image's skills as well.
    with_skills = [*unbound.required_ro_binds, (str(tmp_path / 'image' / 'skills'), '/skills')]
    # The file tools' differs in one variable more: ripgrep reads the `grep` tool's config there.
    grep_tool = {'RIPGREP_CONFIG_PATH': '/usr/local/share/themis/ripgreprc-grep-tool'}
    assert {sandbox.name: sandbox.profile for sandbox in wired.sandboxes} == {
        'gate': unbound,
        'sandbox': dataclasses.replace(unbound, required_ro_binds=with_skills),
        'file_sandbox': dataclasses.replace(unbound, required_ro_binds=with_skills, env=unbound.env | grep_tool),
        'git_sandbox': unbound,
    }


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_no_interpreter_in_any_guest_reads_a_per_user_site_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # The guest has no HOME, so that directory would lie in /workspace, where the agent writes: a `.pth` file
    # there would run at the start of every later launch, before the program the worker launched.
    with _wired_serve(monkeypatch, tmp_path, session=session) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4  # the self-test and three sandboxes
    assert all(sandbox.profile.env.get('PYTHONNOUSERSITE') == '1' for sandbox in wired.sandboxes)


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_ripgrep_reads_the_grep_tools_config_in_the_file_tools_guest_and_the_general_one_in_every_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # The `grep` tool's config names the file before a match and cuts a long line, also where `rg` reads a pipe:
    # in the guest that runs the agent's commands it would change what the agent's own `rg` prints.
    with _wired_serve(monkeypatch, tmp_path, session=session) as wired:
        _serve(wired)

    assert {sandbox.name: sandbox.profile.env['RIPGREP_CONFIG_PATH'] for sandbox in wired.sandboxes} == {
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
    with _wired_serve(monkeypatch, tmp_path, session=session) as wired:
        _serve(wired)

    assert len(wired.sandboxes) == 4
    assert not any({'REF_CACHE', 'REF_PATH', 'HOME'} & set(sandbox.profile.env) for sandbox in wired.sandboxes)


@pytest.mark.usefixtures('_env')
def test_with_a_familys_files_in_the_map_every_launch_that_serves_the_agent_goes_through_the_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(
        monkeypatch,
        tmp_path,
        session=registry_harness.family_session(_FAMILY),
        program=_calls_shell_and_a_file_tool,
    ) as wired:
        _serve(wired)

    # The start's call, and one before the launch of each of the two tool calls.
    assert wired.auth.calls == 3
    assert len(wired.named['sandbox'].launches) == 2
    assert len(wired.named['file_sandbox'].launches) == 1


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
        monkeypatch, tmp_path, session=session, records=records, program=_calls_shell_and_a_file_tool
    ) as wired:
        _serve(wired)

    assert wired.auth.calls == 1
    assert len(wired.named['sandbox'].launches) == 2
    assert len(wired.named['file_sandbox'].launches) == 1


@pytest.mark.usefixtures('_env')
@_NO_DATASET_FILE
def test_with_no_dataset_file_the_file_channel_serves_the_reference_data_alone_and_is_proven_before_the_take(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    session: auth_pb2.SessionContext,
    records: Sequence[object],
) -> None:
    # Reference data is no family's, so a session reads it whatever its scope lists.
    with _wired_serve(monkeypatch, tmp_path, session=session, records=records) as wired:
        _serve(wired)

    # The map the file channel's process serves, whose names are what it lists to a guest that asks for them.
    assert set(wired.process.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    proof = wired.named['sandbox'].at_launch[0]
    assert (proof.restored, proof.lease_calls) == (False, [])
    assert len(wired.storage.media_requests()) == 2


@pytest.mark.usefixtures('_env')
def test_a_session_of_the_empty_scope_asks_neither_the_registry_nor_a_projects_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

    assert wired.registry_asked == []
    # The requests to storage are those of the reference data: one for the bucket, one that lists the snapshots of
    # PanelApp Australia, one for each file, and the two reads of the proof.
    assert all(f'/b/{_RESOURCES_BUCKET}/' in asked.path for asked in wired.storage.asked)
    reads = wired.storage.media_requests()
    assert len(reads) == 2
    assert len(wired.storage.asked) - len(reads) == dataset_fakes.REFERENCE_REQUESTS


def _starting(
    session: dataset_fakes.Answer | None = None,
    change: Callable[[_Wired], None] | None = None,
    *,
    records: Sequence[object] = (_READS,),
    channel_start_error: Exception | None = None,
) -> _ScenarioSetup:
    """A start whose auth service answers `session`, over storage that `change` has changed, and which fails."""

    def prepare(stack: contextlib.ExitStack, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> _Wired:
        wired = stack.enter_context(
            _wired_serve(
                monkeypatch,
                tmp_path,
                session=session,
                records=records,
                channel_start_error=channel_start_error,
                port=_takes_one_record(),
            )
        )
        if change is not None:
            change(wired)
        return wired

    return prepare


def _the_projects_storage_refuses(wired: _Wired) -> None:
    wired.storage.refuse(_PROJECT_BUCKET)


def _the_resources_bucket_refuses(wired: _Wired) -> None:
    wired.storage.refuse(_RESOURCES_BUCKET)


def _storage_fails(wired: _Wired) -> None:
    wired.storage.failing.append(501)


def _the_reads_have_no_index(wired: _Wired) -> None:
    wired.storage.remove(_PROJECT_BUCKET, _READS_INDEX_OBJECT)


def _the_genome_has_no_fasta(wired: _Wired) -> None:
    wired.storage.remove(_RESOURCES_BUCKET, _REFERENCE.fasta_object)


def _the_genome_has_no_index(wired: _Wired) -> None:
    wired.storage.remove(_RESOURCES_BUCKET, _REFERENCE.index_object)


_A_FAMILY = registry_harness.family_session(_FAMILY)
_TWO_ACTIVE_CRAMS = (
    _READS,
    registry_harness.indexed('24', registry_harness.ALIGNED_READS, ['s-712'], 'cram/inst-0042-rerun.cram'),
)
# How the record of a failed start begins when the step that failed is the first one after the boot gate.
_WHILE_DECIDING = "the start of the execution failed while deciding which files the session's guest reads"


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'verdict', 'reason'),
    [
        (
            _starting(grpc.StatusCode.PERMISSION_DENIED),
            session_files.Verdict.SESSION_TOKEN,
            _WHILE_DECIDING + ': the auth service refuses the session token: the session is unknown, expired or '
            'revoked, or its Project is no longer in the ACL',
        ),
        (
            _starting(grpc.StatusCode.INTERNAL),
            session_files.Verdict.SESSION_RECORD,
            _WHILE_DECIDING + ": the auth service cannot read the session's stored record: its data scope or its "
            'ClinVar mask is malformed, and stays so until the record is corrected',
        ),
        (
            _starting(registry_harness.scopeless_session()),
            session_files.Verdict.NO_DATA_SCOPE,
            _WHILE_DECIDING + ': the resolved session states no data scope, as an auth service that predates data '
            'scopes answers; the worker serves files by the scope and does not start without one',
        ),
        (
            _starting(_A_FAMILY, _the_projects_storage_refuses),
            session_files.Verdict.PROJECT_STORAGE,
            _WHILE_DECIDING + ": the storage of the dataset of Project 'ds-a' refuses the sandbox account, or does "
            "not exist under the name the deployment's storage template gives it",
        ),
        (
            _starting(_A_FAMILY, records=_TWO_ACTIVE_CRAMS),
            session_files.Verdict.REGISTRY_RECORDS,
            _WHILE_DECIDING + ": the sample metadata service reports a fault in the registry's records: sample "
            "'s-712' of family 'f-7' has 2 active file sets of kind FILE_SET_KIND_ALIGNED_READS, records '21' and "
            "'24'; a sample has at most one",
        ),
        (
            _starting(_A_FAMILY, _the_reads_have_no_index),
            session_files.Verdict.FILE_CHECK,
            _WHILE_DECIDING + ": the file at /data/f-7/s-712/s-712.cram.crai of file set '21' fails the check that "
            'it exists in that storage as an object: the storage holds no such object',
        ),
    ],
    ids=['SESSION_TOKEN', 'SESSION_RECORD', 'NO_DATA_SCOPE', 'PROJECT_STORAGE', 'REGISTRY_RECORDS', 'FILE_CHECK'],
)
def test_a_verdict_at_the_start_is_recorded_and_ends_the_execution_cleanly_without_restoring_or_serving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    prepare: _ScenarioSetup,
    verdict: session_files.Verdict,
    reason: str,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with contextlib.ExitStack() as stack:
        wired = prepare(stack, monkeypatch, tmp_path)
        _serve(wired)

    # The record has the verdict's own message, which is written for a curator.
    assert wired.port.calls == [lease_fakes.StartFailure(holder='execution-under-test', reason=reason, final=True)]
    # No sandbox was built for the session, so no guest can have run, and no file channel's process was started.
    _assert_start_cleaned_up(wired)
    assert wired.process_starts == 0
    assert wired.at_restored == []
    # The verdict is in the session's trace by its name; its message, which names ids, stays out of it.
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
) -> _Wired:
    return stack.enter_context(
        _wired_serve(
            monkeypatch, tmp_path, session=_A_FAMILY, registry=_RecordTwiceRegistry(), port=_takes_one_record()
        )
    )


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('prepare', 'reason'),
    [
        # A call of a service that failed is recorded by its status.
        (_starting(grpc.StatusCode.UNAVAILABLE), _WHILE_DECIDING + ' (UNAVAILABLE from a service)'),
        (
            _starting(dataset_fakes.Unmarked(grpc.StatusCode.PERMISSION_DENIED)),
            _WHILE_DECIDING + ' (PERMISSION_DENIED from a service)',
        ),
        (_starting(_A_FAMILY, _storage_fails), _WHILE_DECIDING + ' (StorageFaultError)'),
        (_the_registry_adapter_is_broken, _WHILE_DECIDING + ' (INTERNAL from a service)'),
        # The reference data is the deployment's own to hold and to grant, so every way of failing to read it
        # is a fault, which a fresh execution may not meet again. Every session reads it, so the fault is the
        # same for one whose scope lists no family.
        (_starting(_A_FAMILY, _the_resources_bucket_refuses), _WHILE_DECIDING + ' (ReferenceFaultError)'),
        (_starting(_A_FAMILY, _the_genome_has_no_fasta), _WHILE_DECIDING + ' (ReferenceFaultError)'),
        (_starting(_A_FAMILY, _the_genome_has_no_index), _WHILE_DECIDING + ' (ReferenceFaultError)'),
        (_starting(None, _the_resources_bucket_refuses), _WHILE_DECIDING + ' (ReferenceFaultError)'),
        (_starting(None, _the_genome_has_no_fasta), _WHILE_DECIDING + ' (ReferenceFaultError)'),
        (_starting(None, _the_genome_has_no_index), _WHILE_DECIDING + ' (ReferenceFaultError)'),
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
def test_a_fault_at_the_start_is_recorded_and_raised_and_builds_no_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, prepare: _ScenarioSetup, reason: str
) -> None:
    faults = (grpc.RpcError, object_storage.StorageFaultError, reference_data.ReferenceFaultError)
    with contextlib.ExitStack() as stack:
        wired = prepare(stack, monkeypatch, tmp_path)
        with pytest.raises(faults):
            _serve(wired)

    # The record has the step and the type of the fault, and none of the fault's text.
    assert wired.port.calls == [lease_fakes.StartFailure(holder='execution-under-test', reason=reason, final=False)]
    _assert_start_cleaned_up(wired)
    assert wired.process_starts == 0


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_a_file_channel_that_cannot_be_proven_is_a_fault_before_the_restore_and_the_take(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    # Every file passed its check, and a guest still cannot read one: found here, before the lease, and not by the
    # first tool call of a run. The proof's launch has no listener on its port.
    with (
        _wired_serve(monkeypatch, tmp_path, session=session, hands_over=False, port=_takes_one_record()) as wired,
        pytest.raises(channel_proof.ChannelProofError, match='nothing listens'),
    ):
        _serve(wired)

    assert wired.at_restored == []
    assert not (wired.workspace / '.git').exists()
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while proving the file channel (ChannelProofError)',
            final=False,
        )
    ]
    # The channel's process and everything built beside it is taken down again.
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_each_client_is_built_on_the_channel_to_its_own_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    # The start's two calls arrived at the services they are for.
    assert wired.auth.calls == 1
    assert wired.registry_asked == [[_FAMILY]]
    assert wired.forwarders == {
        'hello': _HELLO_TARGET,
        'evidence': _EVIDENCE_TARGET,
        'sample metadata': _SAMPLE_METADATA_TARGET,
    }
    # One channel per service: the start's call for the file locations and the hatch's forwarder share theirs.
    assert sorted(wired.opened) == sorted([_HELLO_TARGET, _EVIDENCE_TARGET, _AUTH_TARGET, _SAMPLE_METADATA_TARGET])
    # Each channel presents a token minted for the service it dials: the platform refuses any other audience.
    assert wired.audiences == {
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
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    bounded = connection_wait.reconnecting_within(session_files.RECONNECT_WAIT_S)
    assert wired.channel_options[_AUTH_TARGET] == bounded
    assert wired.channel_options[_SAMPLE_METADATA_TARGET] == bounded


@pytest.mark.usefixtures('_env')
def test_the_start_and_each_launch_give_the_auth_service_the_deadline_that_fits_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def program(harness: _FakeHarness) -> int:
        _run_tool(harness, 'shell', {'command': 'true', 'intent': 'nothing'})
        return _idles_at_once(harness)

    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), program=program
    ) as wired:
        _serve(wired)

    # The start can wait for an auth service that has to start first; a launch has what a tool call leaves it.
    of_the_start, of_the_launch = wired.auth.deadlines
    assert of_the_start == pytest.approx(session_files.RESOLVE_TIMEOUT_S, abs=5)
    assert of_the_launch == pytest.approx(launch_gate.RESOLVE_TIMEOUT_S, abs=5)
    assert launch_gate.RESOLVE_TIMEOUT_S + 10 < session_files.RESOLVE_TIMEOUT_S


@pytest.mark.usefixtures('_env')
@_EITHER_SCOPE
def test_each_tool_launches_in_its_own_sandbox_with_the_hatches_that_sandbox_is_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, session: auth_pb2.SessionContext
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=session, program=_calls_shell_and_a_file_tool) as wired:
        _serve(wired)

    assert [sandbox.name for sandbox in wired.sandboxes] == ['gate', 'sandbox', 'file_sandbox', 'git_sandbox']
    sandbox, file_sandbox, git_sandbox = wired.sandboxes[1:]
    # After the proof's launch, the `shell` call's; the file tool's; and the worker's own git's.
    assert [(tuple(launched[:3]), launched[-1]) for launched in sandbox.launches[1:]] == [(worker._GUEST_SHELL, 'true')]
    assert [tuple(launched[:-1]) for launched in file_sandbox.launches] == [worker._GUEST_FILE_TOOL]
    assert {launched[0] for launched in git_sandbox.launches} == {'git'}
    assert 'clone' in _git_launched(wired)
    assert 'push' in wired.git_since_the_restore()
    # A file tool reaches nothing beyond /workspace; the agent's commands and the worker's git reach the service
    # hatch and both git hatches, and the agent's commands the file channel's port, whatever the session's scope.
    assert file_sandbox.hatches == []
    assert len(git_sandbox.hatches) == 3
    assert sandbox.hatches == git_sandbox.hatches
    assert [forwarded.guest_port for forwarded in sandbox.forwards] == [wired.guest_port]
    assert file_sandbox.forwards == git_sandbox.forwards == []
    # The service hatch is the one built over the sample metadata forwarder with the others.
    (service_hatch,) = wired.grpc_hatches
    assert service_hatch in sandbox.hatches


@pytest.mark.usefixtures('_env')
def test_a_start_that_outruns_its_deadline_is_a_fault(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    # The bound on the start's checks, after which a second execution would be started beside this one.
    monkeypatch.setattr(session_files, 'START_TIMEOUT_S', 0.2)
    with _wired_serve(
        monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY), port=_takes_one_record()
    ) as wired:
        wired.auth.stall_s = 1.0
        with pytest.raises(TimeoutError):
            _serve(wired)

    assert wired.at_restored == []
    _assert_start_cleaned_up(wired)


_TAKE = lease_fakes.Take(holder='execution-under-test', storage_format=3)
_STOP = harness_host_pb2.IdleResponse.ANSWER_STOP
_CONTINUE = harness_host_pb2.IdleResponse.ANSWER_CONTINUE
# What of the journal a test of the end's order reads.
_END = frozenset(
    {
        'tool launch closed',
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git fetch',
        'git push',
        'release',
        'file channel reap',
    }
)


def _status_of(call: Iterator[harness_host_pb2.RunToolResponse]) -> grpc.StatusCode:
    """Read a call's reply to its end, and give the status it ended with."""
    try:
        for _ in call:
            pass
    except grpc.RpcError as error:
        return session_store_harness.code_of(error)
    return grpc.StatusCode.OK


def _hung_call(harness: _FakeHarness) -> Iterator[harness_host_pb2.RunToolResponse]:
    """Send a `shell` call whose launch stays open, and return its reply once the launch has started."""
    call = harness.host.RunTool(_tool_request('shell', {'command': _HANGS, 'intent': 'hang'}))
    assert harness.wired.hung_started.wait(_WAIT_S)
    return call


class _BreaksOnAConnection(socket.socket):
    """A loopback listener that fails for good at the first connection it would accept."""

    def __init__(self) -> None:
        with socket.create_server(('127.0.0.1', 0)) as listener:
            super().__init__(fileno=listener.detach())

    @override
    def accept(self) -> tuple[socket.socket, tuple[str, int]]:
        connection, _ = super().accept()
        connection.close()
        raise OSError(errno.EBADF, 'Bad file descriptor')


@pytest.mark.usefixtures('_env')
def test_a_run_that_ends_in_good_order_is_pushed_and_released_before_the_harness_and_the_file_channel_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    committed_sha: list[str] = []
    answers: list[harness_host_pb2.IdleResponse.Answer] = []

    def program(harness: _FakeHarness) -> int:
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'report.md', 'agent finding\n'))
        answers.append(harness.host.Idle(harness_host_pb2.IdleRequest()).answer)
        return 0

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT], release=[True])
    with _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired:
        _serve(wired)

    assert answers == [_STOP]
    assert wired.store.read().refs['refs/heads/main'] == committed_sha[0]
    assert port.calls == [
        _TAKE,
        lease_fakes.Renew(epoch=7, timeout=10.0),
        lease_fakes.Release(epoch=7, timer=None, workspace_not_saved=None),
    ]
    # One push, made under a lease that a renewal had just confirmed. The harness exits by itself once it is told
    # that the lease is released, and the file channel's process is asked to stop after it.
    assert wired.since_the_launch(_END) == [
        'renew',
        'git push',
        'git fetch',
        'release',
        'harness closed',
        'file channel stop',
        'file channel reap',
    ]
    assert wired.launcher.running.terminated == []
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_the_earliest_timer_that_the_harness_reports_reaches_the_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    due = datetime.datetime(2031, 5, 17, 11, 45, tzinfo=datetime.UTC)

    def program(harness: _FakeHarness) -> int:
        request = harness_host_pb2.IdleRequest()
        request.earliest_timer_at.FromDatetime(due)
        harness.host.Idle(request)
        return 0

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    assert wired.port.calls[-1] == lease_fakes.Release(
        epoch=7, timer=datetime.datetime(2031, 5, 17, 11, 45, tzinfo=datetime.UTC), workspace_not_saved=None
    )


@pytest.mark.usefixtures('_env')
def test_a_lease_that_the_session_store_keeps_sends_the_harness_back_to_work_under_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    answers: list[harness_host_pb2.IdleResponse.Answer] = []
    results: list[harness_host_pb2.ToolResult] = []

    def program(harness: _FakeHarness) -> int:
        answers.append(harness.host.Idle(harness_host_pb2.IdleRequest()).answer)
        results.append(_run_tool(harness, 'shell', {'command': 'printf "back at work\\n"', 'intent': 'continue'}))
        answers.append(harness.host.Idle(harness_host_pb2.IdleRequest()).answer)
        return 0

    port = lease_fakes.FakeLeasePort(
        take=[_GRANT], renew=[lease_fakes.EXPIRES_AT, lease_fakes.EXPIRES_AT], release=[False, True]
    )
    with _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired:
        _serve(wired)

    assert answers == [_CONTINUE, _STOP]
    assert [(_text(result), result.is_error) for result in results] == [('back at work', False)]
    # The harness and the file channel's process stayed up through the first exchange, and each report was
    # answered with a push before its release.
    assert wired.since_the_launch(_END) == [
        'renew',
        'git push',
        'git fetch',
        'release',
        'renew',
        'git push',
        'git fetch',
        'release',
        'harness closed',
        'file channel stop',
        'file channel reap',
    ]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_push_that_fails_at_the_runs_end_is_recorded_with_the_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    answers: list[harness_host_pb2.IdleResponse.Answer] = []

    def the_fetch_of_the_push_fails(_wired: _Wired, sandbox: _HostSandbox, argv: list[str]) -> None:
        if sandbox.name == 'git_sandbox' and argv[1] == 'fetch':
            raise OSError(errno.ENOSPC, 'No space left on device', '/workspace/.git/objects')

    def program(harness: _FakeHarness) -> int:
        answers.append(harness.host.Idle(harness_host_pb2.IdleRequest()).answer)
        return 0

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT], release=[True])
    with _wired_serve(
        monkeypatch, tmp_path, port=port, program=program, on_launch=the_fetch_of_the_push_fails
    ) as wired:
        _serve(wired)

    # The run is over all the same. The reason has the error's type, and nothing of its text.
    assert answers == [_STOP]
    assert port.calls[-1] == lease_fakes.Release(
        epoch=7,
        timer=None,
        workspace_not_saved=(
            'the last push of the workspace failed (OSError), so the changes that the run committed and left '
            'unpushed are not saved'
        ),
    )
    _assert_cleaned_up(wired)


@contextlib.contextmanager
def _serving_session_store(
    session: auth_pb2.SessionContext,
) -> Iterator[tuple[str, session_store_pb2_grpc.SessionStoreStub, session_store_harness.Clock]]:
    """The session store over its fixture storage on loopback, with a kickoff for the session of the worker's token.

    The gate takes a caller that presents the web tier's bearer for the web tier, and every other caller for the
    sandbox job's account, since the worker's loopback channel presents no ID token.

    Yields:
        The server's target, a stub for the test's own calls, and the service's clock, which the test moves.
    """

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        if session_token != _SESSION_TOKEN:
            raise session_mod.UnresolvedSessionError
        return session

    async def verify_caller(context: grpc.aio.ServicerContext) -> str:
        presented = dict(context.invocation_metadata() or ()).get('authorization')
        return auth_fixture.WEB_EMAIL if presented == 'Bearer web' else auth_fixture.SANDBOX_JOB_EMAIL

    authorizer = dataclasses.replace(
        auth_fixture.authorizer(), session_resolver=session_resolver, verify_caller=verify_caller
    )
    clock = session_store_harness.Clock()
    servicer = session_store_servicer.Servicer(
        session_store_fixture.FixtureStorage({session.analysis_id: 'session-under-test'}),
        session_store_harness.RecordedWakeUps(),
        clock=clock,
        settings=session_store_harness.SETTINGS,
    )
    with (
        in_process_grpc.serving_in_thread(
            lambda server: session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server),
            server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
        ) as target,
        grpc.insecure_channel(target) as channel,
    ):
        stub = session_store_pb2_grpc.SessionStoreStub(channel)
        stub.AppendInbound(
            session_store_pb2.AppendInboundRequest(request_id='kickoff-1', message=session_store_harness.kickoff()),
            metadata=(*auth_fixture.WEB, *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_SELF, _SESSION_TOKEN)),
        )
        yield target, stub, clock


@pytest.mark.usefixtures('_env')
def test_the_harnesss_storage_calls_reach_the_session_store_under_the_epoch_of_the_executions_lease(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The session store admits a commit and an acknowledgement under the epoch of the session's lease alone, and
    # neither request of the harness has a field for it.
    unread: list[str] = []
    answers: list[harness_host_pb2.IdleResponse.Answer] = []

    def program(harness: _FakeHarness) -> int:
        inbound = harness.store.ReadInbound(session_store_pb2.ReadInboundRequest())
        unread.extend(message.request_id for message in inbound.messages)
        harness.store.Commit(
            session_store_pb2.CommitRequest(
                expected_next_seq=1,
                next_seq=2,
                next_id=2,
                changes=[session_store_harness.entry(1, record='{"written by": "the harness"}')],
                commit_token='commit-of-the-harness',
            )
        )
        harness.store.AckInbound(
            session_store_pb2.AckInboundRequest(
                request_id='kickoff-1', delivered=session_store_pb2.AckInboundRequest.Delivered()
            )
        )
        answers.append(harness.host.Idle(harness_host_pb2.IdleRequest()).answer)
        return 0

    def over_the_channel(channel: grpc.Channel) -> lease.LeasePort:
        return lease.SessionStoreLease(channel, session_token=_SESSION_TOKEN)

    as_the_worker = auth_fixture.claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, _SESSION_TOKEN)
    with (
        _serving_session_store(registry_harness.empty_scope_session()) as (target, stub, clock),
        _wired_serve(
            monkeypatch, tmp_path, session_store=target, lease_port=over_the_channel, program=program
        ) as wired,
    ):
        # The lease of an earlier execution ran out, so this execution's lease is the session's second and its
        # epoch is one that no session starts with.
        earlier = stub.TakeLease(
            session_store_pb2.TakeLeaseRequest(holder='an-earlier-execution', storage_format=_STORAGE_FORMAT),
            metadata=as_the_worker,
        )
        clock.advance(session_store_harness.SETTINGS.lease_duration)
        _serve(wired)
        stored = stub.ScanEntries(
            session_store_pb2.ScanEntriesRequest(order=session_store_pb2.SCAN_ORDER_ASCENDING, limit=10),
            metadata=as_the_worker,
        )

    assert earlier.granted.epoch == 1
    assert unread == ['kickoff-1']
    assert [entry.record for entry in stored.entries] == ['{"written by": "the harness"}']
    # The acknowledgement landed too: the session store keeps the lease of a session with an unread message.
    assert answers == [_STOP]


@pytest.mark.usefixtures('_env')
def test_the_harnesss_telemetry_reaches_the_sink_under_the_resource_of_the_harness_side(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    sent = trace_service_pb2.ExportTraceServiceRequest(
        resource_spans=[
            trace_pb2.ResourceSpans(
                resource=_resource(origin='the-harness-itself'),
                scope_spans=[trace_pb2.ScopeSpans(spans=[trace_pb2.Span(name='agent turn')])],
            )
        ]
    )

    def program(harness: _FakeHarness) -> int:
        harness.host.ExportTelemetry(harness_host_pb2.ExportTelemetryRequest(traces=sent.SerializeToString()))
        return _idles_at_once(harness)

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired:
        _serve(wired)

    # The relay exports what it holds before the worker ends.
    (exported,) = wired.exported
    assert isinstance(exported, trace_service_pb2.ExportTraceServiceRequest)
    (resource_spans,) = exported.resource_spans
    assert resource_spans.resource == _resource(origin='traces-of-the-test')
    assert [span.name for scope in resource_spans.scope_spans for span in scope.spans] == ['agent turn']


def _sigterm_arrives(harness: _FakeHarness) -> None:
    harness.wired.on_loop(_sigterm_was_handled)


def _the_file_channels_process_dies(harness: _FakeHarness) -> None:
    harness.wired.process.exit_unasked(file_channel_process.SERVING_FAILED)


def _the_model_exits_listener_breaks(harness: _FakeHarness) -> None:
    port = harness.wired.launcher.running.listener.getsockname()[1]
    socket.create_connection(('127.0.0.1', port), timeout=_WAIT_S).close()


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('cause', 'error'),
    [
        (_sigterm_arrives, execution.TerminatedError),
        (_the_file_channels_process_dies, channel_supervisor.FileChannelDiedError),
        (_the_model_exits_listener_breaks, worker.ModelExitStoppedError),
    ],
    ids=['SIGTERM', "the file channel's process dies", "the model exit's listener breaks"],
)
def test_a_cause_of_an_early_end_cuts_the_open_call_stops_the_harness_and_pushes_without_a_release(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    cause: Callable[[_FakeHarness], None],
    error: type[Exception],
) -> None:
    committed_sha: list[str] = []
    cut_off: list[grpc.StatusCode] = []

    def program(harness: _FakeHarness) -> int:
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'partial.md', 'saved at the end\n'))
        call = _hung_call(harness)
        cause(harness)
        cut_off.append(_status_of(call))
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    # The listener fails once something connects to it, which the model exit's cause alone does.
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program, listener=_BreaksOnAConnection()) as wired,
        pytest.raises(error),
    ):
        _serve(wired)

    # The open call's launch was killed and had exited, and the harness was told that its call was cut off.
    (hung,) = wired.hung
    assert (hung.killed.is_set(), hung.closed) == (True, True)
    assert cut_off == [grpc.StatusCode.UNAVAILABLE]
    # The harness had three seconds to close before its kill.
    assert wired.launcher.running.terminated == [3.0]
    assert wired.since_the_launch(_END) == [
        'tool launch closed',
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git push',
        'git fetch',
        'file channel reap',
    ]
    # The last push was made under a lease that a renewal had confirmed within three seconds, and the lease is
    # left to run out.
    assert wired.store.read().refs['refs/heads/main'] == committed_sha[0]
    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=3.0)]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_harness_that_exits_unasked_ends_the_execution_and_its_open_calls_launch_is_killed_before_the_push(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    committed_sha: list[str] = []
    left_open: list[Iterator[harness_host_pb2.RunToolResponse]] = []

    def program(harness: _FakeHarness) -> int:
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'partial.md', 'saved at the end\n'))
        left_open.append(_hung_call(harness))
        return 3

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.HarnessExitedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == 3
    (hung,) = wired.hung
    assert (hung.killed.is_set(), hung.closed) == (True, True)
    assert wired.since_the_launch(_END) == [
        'tool launch closed',
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git push',
        'git fetch',
        'file channel reap',
    ]
    assert wired.store.read().refs['refs/heads/main'] == committed_sha[0]
    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=3.0)]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_the_reason_of_a_harness_that_could_not_start_is_recorded_as_the_reason_of_a_failed_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def program(harness: _FakeHarness) -> int:
        harness.prints_on_stderr('harness: cannot start: entry 2 of the list of models is in no catalogue')
        return 2

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT], record_start_failure=[None])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.HarnessExitedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == 2
    # The record is made under the lease, which is left to run out: no release follows it.
    assert port.calls == [
        _TAKE,
        lease_fakes.Renew(epoch=7, timeout=3.0),
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                'the start of the execution failed while launching the harness: entry 2 of the list of models is '
                'in no catalogue'
            ),
            final=True,
        ),
    ]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('status', 'last_line'),
    [
        (2, 'harness: started (image commit-1, pi 1.8.0)'),
        (3, 'harness: cannot start: entry 2 of the list of models is in no catalogue'),
    ],
    ids=['the status without the line', 'the line under another status'],
)
def test_a_harness_that_exits_unasked_without_both_the_status_and_the_line_of_a_failed_start_records_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, status: int, last_line: str
) -> None:
    def program(harness: _FakeHarness) -> int:
        harness.prints_on_stderr(last_line)
        return status

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.HarnessExitedError),
    ):
        _serve(wired)

    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=3.0)]


@pytest.mark.usefixtures('_env')
def test_a_harness_that_calls_its_hatch_no_more_is_stopped_and_the_execution_ends_without_a_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A harness is silent for the bound as soon as it is launched, and this one never calls.
    monkeypatch.setattr(harness_hatch, 'SILENT_AFTER_S', 0.0)

    def program(harness: _FakeHarness) -> int:
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.HarnessSilentError),
    ):
        _serve(wired)

    assert wired.since_the_launch(_END) == [
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git push',
        'git fetch',
        'file channel reap',
    ]
    # The renewal is the one before the last push. No release follows, so the lease runs out and the sweep starts
    # a fresh execution.
    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=3.0)]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_harness_whose_run_advances_no_more_is_stopped_and_the_execution_ends_without_a_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # A run has not advanced for the bound as soon as its harness is launched, and this one commits nothing.
    monkeypatch.setattr(harness_hatch, 'STALLED_AFTER_S', 0.0)

    def program(harness: _FakeHarness) -> int:
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.RunStalledError),
    ):
        _serve(wired)

    assert wired.since_the_launch(_END) == [
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git push',
        'git fetch',
        'file channel reap',
    ]
    # The renewal is the one before the last push. No release follows, so the lease runs out and the sweep starts
    # a fresh execution.
    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=3.0)]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_renewal_that_the_session_store_refuses_ends_the_execution_and_strands_what_is_unpushed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The first renewal is due at once, and the port holds it until the harness has a call open.
    monkeypatch.setattr(lease, 'RENEW_INTERVAL_S', 0)
    refused = lease.LeaseLostError('the session store refused to renew the lease of epoch 7')
    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[refused])
    renewal = port.hold('renew')
    committed_sha: list[str] = []
    main_before: list[str] = []
    cut_off: list[grpc.StatusCode] = []

    def program(harness: _FakeHarness) -> int:
        main_before.append(harness.wired.store.read().refs['refs/heads/main'])
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'partial.md', 'kept aside\n'))
        call = _hung_call(harness)
        renewal.let_go()
        cut_off.append(_status_of(call))
        return harness.until_asked_to_stop()

    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(lease.LeaseLostError) as raised,
    ):
        _serve(wired)

    assert raised.value is refused
    assert cut_off == [grpc.StatusCode.UNAVAILABLE]
    # The refused renewal is the last call: the worker asks for no second one before its push, and for no release.
    assert port.calls == [_TAKE, lease_fakes.Renew(epoch=7, timeout=10.0)]
    # Another worker may have restored the workspace by now, so the branch itself is not pushed.
    refs = wired.store.read().refs
    assert refs['refs/heads/main'] == main_before[0]
    assert refs['refs/stranded/session-under-test/execution-under-test/main'] == committed_sha[0]
    pushed = [argv[2:] for argv in wired.named['git_sandbox'].launches if argv[1] == 'push']
    assert pushed[-1] == ['origin', 'refs/heads/main:refs/stranded/session-under-test/execution-under-test/main']
    assert wired.since_the_launch(_END - {'renew'}) == [
        'tool launch closed',
        'harness terminate',
        'harness closed',
        'file channel stop',
        'git fetch',
        'git push',
        'file channel reap',
    ]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_session_store_that_gives_no_answer_to_the_release_ends_the_execution_on_that(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    unanswered = lease.StoreUnreachableError('the session store did not answer ReleaseLease (UNAVAILABLE)')
    unconfirmed = lease.StoreUnreachableError('the session store did not answer RenewLease (UNAVAILABLE)')
    refused_with: list[grpc.StatusCode] = []

    def program(harness: _FakeHarness) -> int:
        with pytest.raises(grpc.RpcError) as refused:
            harness.host.Idle(harness_host_pb2.IdleRequest())
        refused_with.append(session_store_harness.code_of(refused.value))
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(
        take=[_GRANT],
        renew=[lease_fakes.EXPIRES_AT, unconfirmed],
        release=[unanswered, unanswered, unanswered],
    )
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(
            execution.ReleaseUnansweredError, match=r'^the session store did not answer ReleaseLease \(UNAVAILABLE\)$'
        ),
    ):
        _serve(wired)

    assert refused_with == [grpc.StatusCode.UNAVAILABLE]
    # Whether the lease is released is not known, so the worker pushes no branch again: it looks for what is
    # unpublished, which the push before the release has left nothing of.
    assert wired.since_the_launch(_END) == [
        'renew',
        'git push',
        'git fetch',
        'release',
        'release',
        'release',
        'harness terminate',
        'harness closed',
        'file channel stop',
        'renew',
        'git fetch',
        'file channel reap',
    ]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_sigterm_during_the_push_of_the_runs_end_lets_the_push_land_and_no_release_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    committed_sha: list[str] = []
    refused_with: list[grpc.StatusCode] = []

    def sigterm_during_the_push(wired: _Wired, sandbox: _HostSandbox, argv: list[str]) -> None:
        # The restore pushes the repository's first commit: the push of the run's end is the one after it.
        if sandbox.name == 'git_sandbox' and argv[1] == 'push' and wired.at_restored and not refused_with:
            wired.on_loop(_sigterm_was_handled)

    def program(harness: _FakeHarness) -> int:
        committed_sha.append(_commit_in_workspace(harness.wired.workspace, 'report.md', 'agent finding\n'))
        with pytest.raises(grpc.RpcError) as refused:
            harness.host.Idle(harness_host_pb2.IdleRequest())
        refused_with.append(session_store_harness.code_of(refused.value))
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT, lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program, on_launch=sigterm_during_the_push) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

    assert wired.store.read().refs['refs/heads/main'] == committed_sha[0]
    # The harness is told that the execution is ending, and the lease is left to run out.
    assert refused_with == [grpc.StatusCode.UNAVAILABLE]
    assert [type(call) for call in port.calls] == [lease_fakes.Take, lease_fakes.Renew, lease_fakes.Renew]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_second_cause_is_logged_and_the_execution_ends_on_the_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    def program(harness: _FakeHarness) -> int:
        harness.wired.on_loop(_sigterm_was_handled)
        # Told on the supervisor's thread before the harness exits, so the loop acts on it while it stops the
        # harness, which is before it asks the process to stop.
        harness.wired.process.exit_unasked(file_channel_process.SERVING_FAILED)
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        caplog.at_level(logging.ERROR),
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

    # The second cause reaches `execution.Ending`, which logs it once, and the worker adds no line of its own.
    ours = (worker.__name__, execution.__name__)
    logged = [(record.name, record.getMessage()) for record in caplog.records if record.name in ours]
    assert logged == [
        (
            'themis.services.sandbox_worker.execution',
            "the file channel's process exited with status 4 while nothing had asked it to stop; the execution "
            'was ending already',
        )
    ]
    # One end, with one push.
    assert wired.since_the_launch({'harness terminate', 'file channel stop', 'git push'}) == [
        'harness terminate',
        'file channel stop',
        'git push',
    ]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_an_execution_that_is_asked_to_end_before_its_start_runs_no_step_and_records_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    async def serve_after_sigterm(wired: _Wired) -> None:
        ending = execution.Ending()
        ending.ask(signal.SIGTERM)
        await worker._serve(ending, harness_side=wired.side)

    with _wired_serve(monkeypatch, tmp_path) as wired, pytest.raises(execution.TerminatedError):
        _run(serve_after_sigterm(wired))

    assert wired.sandboxes == []
    assert wired.auth.calls == 0
    assert wired.port.calls == []


@pytest.mark.usefixtures('_env')
def test_the_end_of_an_execution_that_ends_early_is_in_the_sessions_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    def program(harness: _FakeHarness) -> int:
        harness.wired.on_loop(_sigterm_was_handled)
        return harness.until_asked_to_stop()

    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[lease_fakes.EXPIRES_AT])
    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

    # The last push is a step of the session, and the session's span says what ended it.
    session, children = _session_and_its_children(recorded_spans)
    assert [span.name for span in children][-2:] == ['sandbox.restore', 'sandbox.teardown']
    assert session.attributes is not None
    assert session.attributes['error.type'] == 'themis.services.sandbox_worker.execution.TerminatedError'


@pytest.mark.usefixtures('_env')
def test_the_file_channels_process_is_started_with_none_of_the_workers_credentials_or_addresses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    # The environment the supervisor builds from nothing, and not the worker's own: none of the names the worker
    # requires for itself is in it, so neither the session token nor an address of a service is.
    environment = wired.process.environment
    assert not set(_REQUIRED_ENV) & set(environment)
    assert _SESSION_TOKEN not in ' '.join(environment.values())
    # The fraction of traces recorded is the worker's, so the two agree about a trace.
    assert environment['THEMIS_TRACE_SAMPLE_RATIO'] == '0'


@pytest.mark.usefixtures('_env')
def test_the_workers_own_storage_client_is_built_for_the_starts_checks_and_no_more(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The checks make that many requests at once and the proof's own read is one. The connections that the guest's
    # reads take are those of the file channel's process.
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    assert wired.storage_connections == [file_checks.REQUESTS_AT_ONCE]
    # The storage client outlasts every sandbox, and is closed once.
    assert wired.closed.count('storage client') == 1
    closed_at = wired.closed.index
    assert max(closed_at(name) for name in ('sandbox', 'file_sandbox', 'git_sandbox')) < closed_at('storage client')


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
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

    # The one channel is that of what stands in for the file channel's process, which served the proof's launch.
    assert built == [wired.process.channel]


@pytest.mark.usefixtures('_env')
@pytest.mark.parametrize(
    ('start_error', 'reason'),
    [
        (
            channel_supervisor.FileChannelStartError(
                "the file channel's process did not say that it serves in time, and was killed", -signal.SIGKILL
            ),
            "the start of the execution failed while starting the file channel's process (FileChannelStartError)",
        ),
        (
            channel_supervisor.FileChannelStartError(
                "the file channel's process ended its readiness descriptor without saying that it serves, and "
                'exited with status 3',
                file_channel_process.COULD_NOT_START,
            ),
            "the start of the execution failed while starting the file channel's process (FileChannelStartError)",
        ),
        (
            file_channel_process.MalformedFileMapError(
                'the file map is a line of 9000000 bytes, and one may have 8388608'
            ),
            "the start of the execution failed while starting the file channel's process (MalformedFileMapError)",
        ),
    ],
    ids=['the process was not ready in time', 'the process could not start', 'the file map is too long for its line'],
)
def test_a_file_channel_process_that_does_not_start_is_a_recorded_fault_that_builds_no_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, start_error: Exception, reason: str
) -> None:
    with (
        _wired_serve(
            monkeypatch,
            tmp_path,
            session=registry_harness.family_session(_FAMILY),
            channel_start_error=start_error,
            port=_takes_one_record(),
        ) as wired,
        pytest.raises(type(start_error)) as raised,
    ):
        _serve(wired)

    # The error leaves the worker as it is, so the execution's log has its message.
    assert raised.value is start_error
    assert wired.process_starts == 1
    assert wired.port.calls == [lease_fakes.StartFailure(holder='execution-under-test', reason=reason, final=False)]
    _assert_start_cleaned_up(wired)


def _sigterm_during_the_start(times: int = 1) -> Callable[[_Wired], None]:
    """Have SIGTERM arrive while the file channel's process starts, `times` over, and nowhere else.

    The start's thread has the event loop send each signal and waits until the loop has run the worker's handler
    for it, so every request for the serving's end is made before the start returns or raises.
    """

    def sigterm_and_wait(wired: _Wired) -> None:
        for _ in range(times):
            wired.on_loop(_sigterm_was_handled)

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
        _wired_serve(monkeypatch, tmp_path, during_channel_start=_sigterm_during_the_start(times)) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

    assert len(wired.process.reaps) == 1
    # No step of the start failed, so no failure of it is recorded.
    assert wired.port.calls == []
    _assert_start_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_a_start_that_fails_while_a_cancellation_waits_for_it_is_logged_and_the_cancellation_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    start_error = channel_supervisor.FileChannelStartError(
        "the file channel's process did not say that it serves in time, and was killed", -signal.SIGKILL
    )
    with (
        caplog.at_level(logging.ERROR, logger=execution.__name__),
        _wired_serve(
            monkeypatch,
            tmp_path,
            channel_start_error=start_error,
            during_channel_start=_sigterm_during_the_start(),
        ) as wired,
        pytest.raises(execution.TerminatedError) as raised,
    ):
        _serve(wired)

    assert raised.value.__cause__ is start_error
    assert [record.exc_info[1] for record in caplog.records if record.exc_info] == [start_error]
    assert wired.processes == []
    assert wired.port.calls == []


@pytest.mark.usefixtures('_env')
def test_a_process_that_does_not_stop_cleanly_after_a_cancelled_start_is_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(
            monkeypatch, tmp_path, stop_status=-signal.SIGKILL, during_channel_start=_sigterm_during_the_start()
        ) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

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
def test_a_forwarded_sandbox_that_does_not_pass_its_self_test_is_refused_before_the_proof_and_the_take(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, error: Exception, message: str
) -> None:
    with (
        _wired_serve(monkeypatch, tmp_path, forwarded_verify_error=error, port=_takes_one_record()) as wired,
        pytest.raises(SystemExit) as raised,
    ):
        _serve(wired)

    assert str(raised.value) == message
    assert raised.value.__cause__ is error
    # Nothing was proven or restored, and the process that was started for the execution is reaped all the same.
    assert wired.named['sandbox'].launches == []
    assert wired.at_restored == []
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason=(
                "the start of the execution failed while testing the sandbox that has the file channel's port "
                f'({type(error).__name__})'
            ),
            final=False,
        )
    ]
    _assert_cleaned_up(wired)


def _is_the_proof(sandbox: _HostSandbox) -> bool:
    """Whether the launch that `sandbox` has just begun is the proof of the file channel."""
    return sandbox.name == 'sandbox' and len(sandbox.launches) == 1


@pytest.mark.usefixtures('_env')
def test_a_file_channel_process_that_dies_during_the_proof_ends_the_start_before_the_take(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def dies_during_the_proof(wired: _Wired, sandbox: _HostSandbox, _argv: list[str]) -> None:
        if _is_the_proof(sandbox):
            wired.process.exit_unasked(-signal.SIGKILL)

    with (
        _wired_serve(monkeypatch, tmp_path, on_launch=dies_during_the_proof, port=_takes_one_record()) as wired,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == -signal.SIGKILL
    assert wired.at_restored == []
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while proving the file channel (FileChannelDiedError)',
            final=False,
        )
    ]
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_an_exit_of_the_process_that_is_told_once_the_worker_reaps_it_after_a_run_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The process exits as the run ends, and the supervisor tells of it only during the reap. The worker was
    # stopping the process itself by then, so the execution ends as any other whose run ended in good order.
    def program(harness: _FakeHarness) -> int:
        harness.wired.process.exit_unasked(0, told_at_the_reap=True)
        return _idles_at_once(harness)

    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, program=program) as wired,
    ):
        _serve(wired)

    _assert_cleaned_up(wired)
    (reported,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert reported == (
        "the file channel's process exited with status 0 while nothing had asked it to stop; the execution was "
        'ending already'
    )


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
        _wired_serve(monkeypatch, tmp_path, stop_status=status) as wired,
        pytest.raises(worker.FileChannelStopError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == status
    # The run was served to its end, pushed, released and cleaned up before the worker failed.
    assert [type(call) for call in wired.port.calls] == [lease_fakes.Take, lease_fakes.Renew, lease_fakes.Release]
    assert 'push' in wired.git_since_the_restore()
    _assert_cleaned_up(wired)
    (logged,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert logged == str(raised.value)


def _sigterm_ends_the_run(harness: _FakeHarness) -> int:
    harness.wired.on_loop(_sigterm_was_handled)
    return harness.until_asked_to_stop()


@pytest.mark.usefixtures('_env')
def test_what_ended_the_execution_first_is_what_the_worker_ends_on_when_the_process_also_stops_uncleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger=worker.__name__),
        _wired_serve(monkeypatch, tmp_path, stop_status=-signal.SIGKILL, program=_sigterm_ends_the_run) as wired,
        pytest.raises(execution.TerminatedError),
    ):
        _serve(wired)

    _assert_cleaned_up(wired)
    # The process's own end is in the log and changes nothing else.
    (logged,) = (record.getMessage() for record in caplog.records if record.name == worker.__name__)
    assert logged == "the file channel's process did not stop cleanly: it was ended by signal 9"


def _the_process_fails_serving(harness: _FakeHarness) -> int:
    harness.wired.process.exit_unasked(file_channel_process.SERVING_FAILED)
    return harness.until_asked_to_stop()


@pytest.mark.usefixtures('_env')
def test_a_process_that_died_under_a_run_is_in_the_log_once_as_the_exit_that_it_was(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with (
        caplog.at_level(logging.ERROR),
        _wired_serve(monkeypatch, tmp_path, program=_the_process_fails_serving) as wired,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == file_channel_process.SERVING_FAILED
    # The reap gives that exit's status, which is no stop that failed.
    ours = (worker.__name__, execution.__name__)
    logged = [record.getMessage() for record in caplog.records if record.name in ours]
    assert logged == [
        "the file channel's process exited with status 4 while nothing had asked it to stop; ending the execution"
    ]
    # The session's trace says what ended it.
    (session,) = (span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox session')
    assert session.attributes is not None
    assert session.attributes['error.type'] == f'{channel_supervisor.__name__}.FileChannelDiedError'
    _assert_cleaned_up(wired)


@pytest.mark.usefixtures('_env')
def test_an_exit_that_is_told_while_the_worker_reaps_the_process_after_a_refused_restore_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The process had exited, with status 0, when the restore ended on a verdict, and the supervisor tells of it
    # only during the reap, which no stop preceded. The worker was ending the process itself by then, so the
    # execution ends as any other whose restore was refused.
    def exits_and_is_told_at_the_reap(wired: _Wired, sandbox: _HostSandbox, _argv: list[str]) -> None:
        if _is_the_proof(sandbox):
            wired.process.exit_unasked(0, told_at_the_reap=True)

    refusing_backend = sheaf.LocalBackend(tmp_path / 'refusing-store')
    with (
        _serving_sheaf(refusing_backend, None) as target,
        _wired_serve(
            monkeypatch,
            tmp_path,
            sheaf_target=target,
            on_launch=exits_and_is_told_at_the_reap,
            port=_takes_one_record(),
        ) as wired,
    ):
        _serve(wired)

    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while restoring the workspace (ServiceFault)',
            final=True,
        )
    ]


@pytest.mark.usefixtures('_env')
def test_an_exit_told_before_the_take_ends_the_start_before_the_event_loop_has_acted_on_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The supervisor's thread has told of the exit, and the event loop has had no turn to act on the report when
    # the restore returns. The worker looks at the report itself before it asks for the lease.
    with (
        _wired_serve(
            monkeypatch,
            tmp_path,
            on_restored=lambda wired: wired.process.exit_unasked(file_channel_process.SERVING_FAILED),
            port=_takes_one_record(),
        ) as wired,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == file_channel_process.SERVING_FAILED
    assert len(wired.at_restored) == 1
    # The lease was not asked for yet, so the step in the record is still the restore.
    assert wired.port.calls == [
        lease_fakes.StartFailure(
            holder='execution-under-test',
            reason='the start of the execution failed while restoring the workspace (FileChannelDiedError)',
            final=False,
        )
    ]
    assert wired.launcher.told == []


@pytest.mark.usefixtures('_env')
def test_a_fault_between_the_start_of_the_process_and_the_sessions_sandboxes_reaps_the_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    hatch_error = RuntimeError('the hatch could not bind its socket')
    with (
        _wired_serve(monkeypatch, tmp_path, hatch_error=hatch_error, port=_takes_one_record()) as wired,
        pytest.raises(RuntimeError) as raised,
    ):
        _serve(wired)

    assert raised.value is hatch_error
    assert len(wired.process.reaps) == 1
    assert [sandbox.name for sandbox in wired.sandboxes] == ['gate']


@pytest.mark.usefixtures('_env')
def test_a_process_that_exits_before_its_start_returns_ends_the_execution_as_its_death(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The supervisor can tell of an exit before the start has returned the process to the worker.
    with (
        caplog.at_level(logging.ERROR),
        _wired_serve(
            monkeypatch, tmp_path, exits_as_it_starts=file_channel_process.SERVING_FAILED, port=_takes_one_record()
        ) as wired,
        pytest.raises(channel_supervisor.FileChannelDiedError) as raised,
    ):
        _serve(wired)

    assert raised.value.status == file_channel_process.SERVING_FAILED
    assert len(wired.process.reaps) == 1
    _assert_start_cleaned_up(wired)
    ours = (worker.__name__, execution.__name__)
    logged = [record.getMessage() for record in caplog.records if record.name in ours]
    assert logged == [
        "the file channel's process exited with status 4 while nothing had asked it to stop; ending the execution"
    ]


@pytest.mark.usefixtures('_env')
def test_the_event_loop_runs_while_the_sandbox_with_the_port_is_self_tested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The report of an exit of the file channel's process reaches the worker through the event loop.
    turned: list[bool] = []

    def a_turn_of_the_loop(wired: _Wired) -> None:
        assert wired.loop is not None
        turn = threading.Event()
        wired.loop.call_soon_threadsafe(turn.set)
        turned.append(turn.wait(_WAIT_S))

    with _wired_serve(monkeypatch, tmp_path, during_forwarded_self_test=a_turn_of_the_loop) as wired:
        _serve(wired)

    assert turned == [True]


@pytest.mark.usefixtures('_env')
def test_a_failed_self_test_of_the_sandbox_with_the_port_is_a_span_with_the_type_of_what_postern_raised(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    error = ConnectionError('port forward 7375: cannot hand the listener over: [Errno 111] Connection refused')
    with (
        _wired_serve(monkeypatch, tmp_path, forwarded_verify_error=error, port=_takes_one_record()) as wired,
        pytest.raises(SystemExit),
    ):
        _serve(wired)

    (self_test,) = (
        span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox.self_test_port_forward'
    )
    assert self_test.status.status_code is trace.StatusCode.ERROR
    assert self_test.attributes is not None
    # What the launch raised, and not the exit that the worker makes of it.
    assert self_test.attributes['error.type'] == 'builtins.ConnectionError'


def _main(monkeypatch: pytest.MonkeyPatch, wired: _Wired) -> None:
    """Run `worker.main`, with the run's stand-ins as the harness's side of the execution it serves."""
    serve_until_terminated = worker._serve_until_terminated

    async def with_the_stand_ins() -> None:
        await _ended_within_the_bound(serve_until_terminated(harness_side=wired.side))

    monkeypatch.setattr(worker, '_serve_until_terminated', with_the_stand_ins)
    worker.main()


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
    def program(harness: _FakeHarness) -> int:
        harness.wired.process.exit_unasked(status)
        return harness.until_asked_to_stop()

    with _wired_serve(monkeypatch, tmp_path, program=program) as wired, pytest.raises(SystemExit) as exited:
        _main(monkeypatch, wired)

    # An exit with a message prints it and has the status 1.
    assert exited.value.code == message


@pytest.mark.usefixtures('_env')
def test_the_worker_exits_on_sigterm_with_a_message_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with (
        _wired_serve(monkeypatch, tmp_path, program=_sigterm_ends_the_run) as wired,
        pytest.raises(SystemExit) as exited,
    ):
        _main(monkeypatch, wired)

    assert exited.value.code == 'terminated by SIGTERM; teardown attempted'


@pytest.mark.usefixtures('_env')
def test_the_worker_exits_on_a_harness_that_exited_unasked_with_a_message_that_names_its_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with (
        _wired_serve(monkeypatch, tmp_path, program=lambda _harness: 3) as wired,
        pytest.raises(SystemExit) as exited,
    ):
        _main(monkeypatch, wired)

    assert exited.value.code == 'the harness exited with status 3 while nothing had asked it to stop'


@pytest.mark.usefixtures('_env')
def test_the_worker_exits_on_a_lost_lease_with_the_refusal_as_its_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    # The first renewal is due at once, and the port holds it until the harness runs.
    monkeypatch.setattr(lease, 'RENEW_INTERVAL_S', 0)
    refused = lease.LeaseLostError('the session store refused to renew the lease of epoch 7')
    port = lease_fakes.FakeLeasePort(take=[_GRANT], renew=[refused])
    renewal = port.hold('renew')

    def program(harness: _FakeHarness) -> int:
        renewal.let_go()
        return harness.until_asked_to_stop()

    with (
        _wired_serve(monkeypatch, tmp_path, port=port, program=program) as wired,
        pytest.raises(SystemExit) as exited,
    ):
        _main(monkeypatch, wired)

    assert exited.value.code == 'the session store refused to renew the lease of epoch 7'


@pytest.mark.usefixtures('_env')
def test_the_worker_exits_on_a_model_exit_that_stopped_with_a_message_that_has_the_errors_type_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def program(harness: _FakeHarness) -> int:
        _the_model_exits_listener_breaks(harness)
        return harness.until_asked_to_stop()

    with (
        _wired_serve(monkeypatch, tmp_path, program=program, listener=_BreaksOnAConnection()) as wired,
        pytest.raises(SystemExit) as exited,
    ):
        _main(monkeypatch, wired)

    assert exited.value.code == 'the model exit stopped serving (OSError)'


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
    with _wired_serve(monkeypatch, tmp_path, stop_status=status) as wired, pytest.raises(SystemExit) as exited:
        _main(monkeypatch, wired)

    assert exited.value.code == message


@pytest.mark.usefixtures('_env')
def test_the_worker_returns_from_a_run_that_ended_in_good_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _main(monkeypatch, wired)

    assert [type(call) for call in wired.port.calls] == [lease_fakes.Take, lease_fakes.Renew, lease_fakes.Release]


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
        _run(worker._serve_until_terminated())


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
        _run(worker._serve_until_terminated())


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
    with _wired_serve(monkeypatch, tmp_path, session=registry_harness.family_session(_FAMILY)) as wired:
        _serve(wired)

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
    assert session.attributes == {'gen_ai.conversation.id': 'session-under-test'}
    assert 'session-under-test' not in _shown(children)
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
        'execution-under-test',
    )
    shown = _shown(recorded_spans.get_finished_spans())
    assert not [never for never in never_shown if never in shown]


@pytest.mark.usefixtures('_env')
def test_a_start_of_the_empty_scope_has_a_span_for_the_reference_data_and_none_for_a_step_it_did_not_take(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with _wired_serve(monkeypatch, tmp_path) as wired:
        _serve(wired)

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
    # A verdict ends the execution cleanly, and a fault propagates: the trace has the step either way.
    faults = (
        object_storage.StorageFaultError,
        reference_data.ReferenceFaultError,
        channel_supervisor.FileChannelStartError,
    )
    with contextlib.ExitStack() as stack, contextlib.suppress(*faults):
        wired = prepare(stack, monkeypatch, tmp_path)
        _serve(wired)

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
        _wired_serve(monkeypatch, tmp_path, verify_error=unisolated, port=_takes_one_record()) as wired,
        pytest.raises(SystemExit, match='isolation self-test failed'),
    ):
        _serve(wired)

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
