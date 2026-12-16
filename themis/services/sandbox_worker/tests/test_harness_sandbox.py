"""The harness's sandbox from the inside, on a bubblewrap host: what a harness reaches, and how its launch ends.

See agent-harness.md §"The launch". The launcher (`harness_launch.PosternLauncher`), the profile it builds and the
hatch (`harness_hatch.build_hatch`) are the worker's own. Two things stand in for the image's: the command, which
runs `harness_stand_in` on this test's interpreter where the manifest's command runs the harness, and the root
file system, which is the host's userland. The stand-in does what its command line names from inside the sandbox
and prints what it observed, so each test reads a property of the sandbox off a real launch: which rpcs of the
hatch answer, that the model exit answers on its port, that no other address does, that nothing of the agent's
world is there, which host user the launch runs as, and what ends it.

Behind the hatch stand a session store that answers every rpc with an empty message, and a launch for the
``shell`` tool that prints nothing and lasts until it is killed.

The test of the host user needs a root worker, because bubblewrap drops to another user from root alone. It is
marked `sandbox_root` as the tests of `test_uid_mapping.py` are, so the `pytest-sandbox` CI job runs it under
``sudo`` and leaves it out of the step that runs the rest of this file.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import datetime
import json
import pathlib
import shutil
import signal
import socket
import struct
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Coroutine, Iterator, Sequence
from typing import override

import grpc
import pytest
from opentelemetry import context as otel_context
from opentelemetry.proto.resource.v1 import resource_pb2
from postern import grpc as postern_grpc

from themis.clients.auth.tests import fixture_session
from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import (
    _generated,
    execution,
    file_channel,
    guest_launch,
    harness_hatch,
    harness_launch,
    lease,
    telemetry_relay,
    worker,
)
from themis.services.sandbox_worker.tests import (
    fakes,
    guest_calls,
    harness_stand_in,
    model_exit_serving,
    pi_ai_requests,
    survived_failure_counts,
)
from themis.telemetry import request_tokens

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('bubblewrap')]

_STAND_IN = pathlib.Path(harness_stand_in.__file__)
_RUN_TOOL = '/themis.harness.rpc.HarnessHost/RunTool'
_IDLE = '/themis.harness.rpc.HarnessHost/Idle'
_EXPORT_TELEMETRY = '/themis.harness.rpc.HarnessHost/ExportTelemetry'
_TAKE_LEASE = '/themis.rpc.session_store.SessionStore/TakeLease'
# A host user for the harness that owns nothing on any host this runs on, and is not the one that
# `test_uid_mapping.py` gives the agent's guests.
_HARNESS_UID = 61001
_HARNESS_GID = 61001
# The shim's command line for the ``shell`` tool, which `_HeldLaunch` is asked to launch and never runs.
_SHIM = ('python3', '-I', '/guest/shell.py')
# Where the sandbox of one test has a directory of the test's. A bind under ``/tmp`` or ``/workspace`` would lie
# under what postern mounts there after the profile's binds.
_GUEST_PEER = '/run/themis-test-peer'
# How long a test waits for what a launch owes it, before it fails.
_PATIENCE_S = 60.0
# How long the whole of a test's scenario may last. Longer than `_PATIENCE_S`, so that the wait which was not
# answered fails the test under its own name where it has one.
_SCENARIO_S = 4 * _PATIENCE_S


class _SessionStore(grpc.GenericRpcHandler):
    """Stands in for the session store: answers every rpc with an empty message.

    Attributes:
        asked: The full name of each rpc that arrived.
    """

    def __init__(self) -> None:
        self.asked: list[str] = []

    @override
    def service(self, handler_call_details: grpc.HandlerCallDetails) -> grpc.RpcMethodHandler:
        self.asked.append(handler_call_details.method)
        return grpc.unary_unary_rpc_method_handler(lambda _request, _context: b'')


class _HeldLaunch:
    """A sandbox whose launch prints nothing and lasts until it is killed.

    Attributes:
        started: Set once a launch was asked for.
        killed: Set once the launch was killed.
    """

    def __init__(self) -> None:
        self.started = threading.Event()
        self.killed = threading.Event()

    def start(self, argv: list[str]) -> guest_launch.Process:
        del argv
        self.started.set()
        return self

    def output(self) -> Iterator[tuple[str, bytes]]:
        if not self.killed.wait(_PATIENCE_S):
            raise AssertionError('the output of the launch was read and nothing killed the launch')
        yield from ()

    def kill(self) -> None:
        self.killed.set()

    def wait(self, timeout: float | None = None) -> int:
        if not self.killed.wait(_PATIENCE_S if timeout is None else timeout):
            raise AssertionError("the launch's exit was waited for and nothing killed the launch")
        return -signal.SIGKILL

    def close(self) -> None:
        self.killed.set()


class _NoSink(telemetry_relay.Sink):
    """Where the telemetry of a scenario that exports none would go."""

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        raise AssertionError('the scenario exports no telemetry')


class _NoLease(lease.LeasePort):
    """The lease rpcs of a scenario that makes none."""

    @override
    def take(self, *, holder: str, storage_format: int) -> lease.Grant | lease.Refusal:
        raise AssertionError('the scenario takes no lease')

    @override
    def renew(self, epoch: int, *, timeout: float) -> datetime.datetime:
        raise AssertionError('the scenario renews no lease')

    @override
    def release(self, epoch: int, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        raise AssertionError('the scenario releases no lease')

    @override
    def record_start_failure(self, *, holder: str, reason: str, final: bool) -> None:
        raise AssertionError('the scenario records no failed start')


class _NoTokens:
    """The token counter of a scenario that makes no model request."""

    def add(self, usage: request_tokens.TokenUsage, *, model: str, stop_reason: str) -> None:
        del usage, model, stop_reason
        raise AssertionError('the scenario makes no model request')


@dataclasses.dataclass(frozen=True)
class _Served:
    """The worker's side of a harness's launch.

    Attributes:
        hatch: The harness's hatch, as the worker builds it.
        store: What the hatch forwards the storage rpcs to.
        session_store: The channel to `store`.
        guest: Where a ``shell`` call that the harness sends is launched.
        idled: The earliest timer of each ``Idle`` that the worker's own service was asked, each answered with
            the lease kept.
    """

    hatch: postern_grpc.GrpcHatch
    store: _SessionStore
    session_store: grpc.Channel
    guest: _HeldLaunch
    idled: list[datetime.datetime | None]


@pytest.fixture
def served() -> Iterator[_Served]:
    """The harness's hatch on a socket that the harness's host user reaches, over stand-ins for what is behind it."""
    store, guest = _SessionStore(), _HeldLaunch()
    idled: list[datetime.datetime | None] = []

    def idle(timer: datetime.datetime | None) -> bool:
        idled.append(timer)
        return False

    # The first is the worker's own for the harness's hatch under a host user of the harness's. The second admits
    # the worker's user alone.
    socket_dir, private = worker._socket_dir((_HARNESS_UID, _HARNESS_GID)), worker._control_dir()
    upstream = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=4))
    upstream.add_generic_rpc_handlers((store,))
    upstream.add_insecure_port(f'unix:{private / "store.sock"}')
    upstream.start()
    channel = grpc.insecure_channel(f'unix:{private / "store.sock"}')
    tools = guest_calls.shell_calls(guest, _SHIM)
    host = harness_hatch.HarnessHost(
        tools=tools,
        idle=idle,
        telemetry=telemetry_relay.Relay(_NoSink()),
        trace_resource=resource_pb2.Resource(),
        metric_resource=resource_pb2.Resource(),
        session=otel_context.Context(),
        calls=harness_hatch.HarnessCalls(time.monotonic),
    )
    hatch = harness_hatch.build_hatch(
        session_store_channel=channel,
        session_token=fixture_session.GOOD_TOKEN,
        lease_epoch=3,
        host=host,
        socket_path=socket_dir / 'hatch.sock',
    )
    try:
        yield _Served(hatch, store, channel, guest, idled)
    finally:
        tools.shut()
        hatch.close()
        channel.close()
        upstream.stop(None)
        shutil.rmtree(socket_dir, ignore_errors=True)
        shutil.rmtree(private, ignore_errors=True)


@pytest.fixture
def harness_command() -> list[str]:
    """The command line that takes the place of the manifest's: the stand-in, on this test's interpreter.

    A test appends what the stand-in is to do. The harness's own command line takes no argument.
    """
    return [sys.executable, '-I', str(_STAND_IN)]


@pytest.fixture
def control() -> Iterator[pathlib.Path]:
    """Where the control socket of the model exit's port forward is bound, in a directory of the worker's alone."""
    directory = worker._control_dir()
    try:
        yield directory / 'model-exit-control.sock'
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _launcher(
    command: Sequence[str],
    control: pathlib.Path,
    *,
    host_identity: tuple[int, int] | None = None,
    binds: Sequence[tuple[str, str]] = (),
) -> harness_launch.PosternLauncher:
    """The worker's launcher of the harness, with the host's userland in the place of the harness's root file system.

    Args:
        command: The stand-in's command line.
        control: Where the control socket of the model exit's port forward is bound.
        host_identity: The host ``(uid, gid)`` the launch runs as, or None for the worker's own.
        binds: Further read-only binds, beside the stand-in's interpreter and its file.
    """
    return harness_launch.PosternLauncher(
        rootfs=None,
        command=command,
        host_identity=host_identity,
        control=control,
        required_ro_binds=[*fakes.interpreter_binds(), (str(_STAND_IN.parent), str(_STAND_IN.parent)), *binds],
    )


@contextlib.asynccontextmanager
async def _launched(
    launcher: harness_launch.Launcher, hatch: postern_grpc.GrpcHatch
) -> AsyncIterator[harness_launch.Running]:
    """One launch of `launcher` for the block, told what the worker tells a harness, and ended where the block ends."""
    told = harness_launch.environment(sample_ratio='1', model_ids='["model-a"]', span=otel_context.Context())
    running = await asyncio.wait_for(launcher.launch(hatch, told), _PATIENCE_S)
    try:
        yield running
    finally:
        await asyncio.wait_for(running.aclose(), _PATIENCE_S)


async def _printed(running: harness_launch.Running) -> str:
    """What the stand-in printed to stdout by the time it had exited with status 0."""
    printed = {'stdout': bytearray(), 'stderr': bytearray()}
    async with asyncio.timeout(_PATIENCE_S):
        async for stream, chunk in running.output():
            printed[stream] += chunk
        status = await running.wait()
    assert status == 0, bytes(printed['stderr']).decode('utf-8', 'replace')
    return bytes(printed['stdout']).decode('utf-8')


async def _ran(launcher: harness_launch.Launcher, hatch: postern_grpc.GrpcHatch) -> str:
    """What the stand-in printed in one launch of `launcher` that it ended itself."""
    async with _launched(launcher, hatch) as running:
        return await _printed(running)


def _within[Result](scenario: Coroutine[object, object, Result]) -> Result:
    """Run `scenario` on an event loop of its own, and return what it returns.

    Raises:
        TimeoutError: The scenario had not ended after `_SCENARIO_S`, and was cancelled.
    """
    return asyncio.run(asyncio.wait_for(scenario, _SCENARIO_S))


def test_every_rpc_on_the_hatchs_list_is_answered_from_inside_the_harnesss_sandbox(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    arguments = {'request': '', 'methods': sorted(harness_hatch.HARNESS_METHODS)}
    launcher = _launcher([*harness_command, 'call', json.dumps(arguments)], control)

    told = json.loads(_within(_ran(launcher, served.hatch)))

    codes = {method: call['code'] for method, call in told['calls'].items()}
    # The worker's own service answers an empty request with each rpc's own status: no tool of that name, the
    # lease kept, and no telemetry in the request.
    assert codes[_RUN_TOOL] == 'NOT_FOUND'
    assert codes[_IDLE] == 'OK'
    assert codes[_EXPORT_TELEMETRY] == 'INVALID_ARGUMENT'
    assert served.idled == [None]
    # Every other rpc on the list reached the session store, whose answer came back.
    assert set(served.store.asked) == harness_hatch.HARNESS_METHODS - {_RUN_TOOL, _IDLE, _EXPORT_TELEMETRY}
    assert {codes[method] for method in served.store.asked} == {'OK'}


@pytest.mark.parametrize(
    'method', [min(_generated.GUEST_METHODS), _TAKE_LEASE], ids=["an rpc of the agent's hatch", 'a lease rpc']
)
def test_an_rpc_outside_the_hatchs_list_is_refused_from_inside_the_harnesss_sandbox(
    served: _Served, harness_command: list[str], control: pathlib.Path, method: str
) -> None:
    arguments = {'request': '', 'methods': [method]}
    launcher = _launcher([*harness_command, 'call', json.dumps(arguments)], control)

    told = json.loads(_within(_ran(launcher, served.hatch)))

    assert told['calls'][method]['code'] == 'PERMISSION_DENIED'
    # postern's wording for a method that its allowlist refuses, before any servicer is asked.
    assert 'not on the hatch allowlist' in told['calls'][method]['details']
    assert served.store.asked == []


def test_a_model_request_from_inside_the_harnesss_sandbox_is_answered_through_the_model_exit(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    recorded = pi_ai_requests.plain_turn()
    reply = (
        model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})
        + model_exit_serving.text_block('Two files are new.')
        + model_exit_serving.message_end(stop_reason='end_turn', usage={'output_tokens': 15})
    )
    upstream = model_exit_serving.Upstream(
        model_exit_serving.Reply(headers={'content-type': 'text/event-stream'}, body=reply)
    )
    arguments = {'target': pi_ai_requests.TARGET, 'headers': recorded.headers, 'body': recorded.content.decode('utf-8')}
    launcher = _launcher([*harness_command, 'post', json.dumps(arguments)], control)

    async def scenario() -> str:
        async with (
            _launched(launcher, served.hatch) as running,
            model_exit_serving.serving(upstream, listener=running.listener),
        ):
            return await _printed(running)

    told = json.loads(_within(scenario()))

    assert told['status'] == 200, told['body']
    assert 'Two files are new.' in told['body']
    (forwarded,) = upstream.requests
    assert forwarded.content == recorded.content


def test_the_harnesss_sandbox_reaches_neither_the_metadata_server_nor_the_internet(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    model_exit = harness_launch.MODEL_EXIT_PORT
    arguments = {
        'connect': [['169.254.169.254', 80], ['1.1.1.1', 443], ['127.0.0.1', model_exit]],
        'resolve': ['metadata.google.internal', 'example.com'],
    }
    launcher = _launcher([*harness_command, 'look', json.dumps(arguments)], control)

    told = json.loads(_within(_ran(launcher, served.hatch)))

    # The model exit's port is the control: the stand-in reports a connection that the sandbox does have.
    assert told['connected'] == {
        '169.254.169.254:80': False,
        '1.1.1.1:443': False,
        f'127.0.0.1:{model_exit}': True,
    }, told['errors']
    assert told['resolved'] == {'metadata.google.internal': False, 'example.com': False}, told['errors']


def test_the_harnesss_sandbox_holds_nothing_of_the_agents_world(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    file_channel_port, model_exit = file_channel.GUEST_PORT, harness_launch.MODEL_EXIT_PORT
    arguments = {'connect': [['127.0.0.1', file_channel_port], ['127.0.0.1', model_exit]], 'resolve': []}
    launcher = _launcher([*harness_command, 'look', json.dumps(arguments)], control)

    told = json.loads(_within(_ran(launcher, served.hatch)))

    # No workspace of the Analysis: the working directory is an empty one.
    assert told['working_directory'] == '/workspace'
    assert told['files'] == []
    # One hatch, which the tests of its rpcs show to be the harness's, and neither of the two git hatches.
    assert told['hatch_variables'] == ['POSTERN_HATCH']
    assert told['sockets'] == ['hatch.sock']
    # The file channel's port is closed, and the model exit's is the control.
    assert told['connected'] == {
        f'127.0.0.1:{file_channel_port}': False,
        f'127.0.0.1:{model_exit}': True,
    }, told['errors']


def test_nothing_of_the_workers_environment_reaches_the_harness(
    served: _Served, harness_command: list[str], control: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('THEMIS_SESSION_TOKEN', 'the-session-token-of-the-test')
    monkeypatch.setenv('ANTHROPIC_FEDERATION_RULE_ID', 'fdrl_of_the_test')
    arguments = {'connect': [], 'resolve': []}
    launcher = _launcher([*harness_command, 'look', json.dumps(arguments)], control)

    told = json.loads(_within(_ran(launcher, served.hatch)))

    assert 'POSTERN_HATCH' in told['environment']
    assert 'THEMIS_SESSION_TOKEN' not in told['environment']
    assert 'ANTHROPIC_FEDERATION_RULE_ID' not in told['environment']


def _peer_identity(connection: socket.socket) -> tuple[int, int]:
    """The uid and gid of the process that made `connection`, as the kernel recorded them when it connected."""
    if sys.platform != 'linux':
        raise RuntimeError('only Linux states the peer of a Unix socket in this form')
    _, uid, gid = struct.unpack(
        '3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    )
    return uid, gid


@pytest.mark.sandbox_root
@pytest.mark.usefixtures('bubblewrap_root')
def test_the_harness_runs_as_the_host_user_that_its_launch_is_given(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    reachable = pathlib.Path(tempfile.mkdtemp(prefix='peer-'))
    reachable.chmod(0o711)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(reachable / 'peer.sock'))
            (reachable / 'peer.sock').chmod(0o666)
            listener.listen()
            listener.settimeout(_PATIENCE_S)
            launcher = _launcher(
                [*harness_command, 'connect', json.dumps({'path': f'{_GUEST_PEER}/peer.sock'})],
                control,
                host_identity=(_HARNESS_UID, _HARNESS_GID),
                binds=[(str(reachable), _GUEST_PEER)],
            )

            told = json.loads(_within(_ran(launcher, served.hatch)))
            connection, _ = listener.accept()
            with connection:
                # The kernel states a peer's uid in the user namespace of whoever asks, which is the host's here.
                # Inside the sandbox a process sees the same uid under every mapping.
                identity = _peer_identity(connection)
    finally:
        shutil.rmtree(reachable, ignore_errors=True)

    assert told == {'connected': True}
    assert identity == (_HARNESS_UID, _HARNESS_GID)


def _waiting_on_the_hatch(harness_command: list[str]) -> list[str]:
    """The command line of a stand-in that reads the reply of a ``shell`` call, which `_HeldLaunch` never ends."""
    request = harness_host_pb2.RunToolRequest(
        tool='shell', call_id='call-1', arguments=json.dumps({'command': 'true', 'intent': 'wait on the hatch'})
    )
    arguments = {'request': request.SerializeToString().hex(), 'methods': [_RUN_TOOL]}
    return [*harness_command, 'call', json.dumps(arguments)]


def test_closing_the_launch_ends_a_harness_that_waits_on_its_hatch(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    launcher = _launcher(_waiting_on_the_hatch(harness_command), control)
    told = harness_launch.environment(sample_ratio='1', model_ids='["model-a"]', span=otel_context.Context())

    async def scenario() -> tuple[bool, bool, int]:
        running = await asyncio.wait_for(launcher.launch(served.hatch, told), _PATIENCE_S)
        try:
            waiting = await asyncio.to_thread(served.guest.started.wait, _PATIENCE_S)
        finally:
            # In a `finally`, so that a scenario which is cancelled at its bound closes the launch too.
            await asyncio.wait_for(running.aclose(), _PATIENCE_S)
        gone = await asyncio.to_thread(served.guest.killed.wait, _PATIENCE_S)
        return waiting, gone, await asyncio.wait_for(running.wait(), _PATIENCE_S)

    waiting, gone, status = _within(scenario())

    assert waiting
    # The worker learns that the harness is gone from the call it held open, and kills that call's launch.
    assert gone
    assert status != 0


def test_terminating_the_launch_ends_a_harness_that_waits_on_its_hatch_by_sigterm(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    launcher = _launcher(_waiting_on_the_hatch(harness_command), control)

    async def scenario() -> tuple[bool, int]:
        async with _launched(launcher, served.hatch) as running:
            waiting = await asyncio.to_thread(served.guest.started.wait, _PATIENCE_S)
            # The grace is longer than the wait, so the status is not that of the kill at the grace's end.
            running.terminate(grace=_PATIENCE_S)
            return waiting, await asyncio.wait_for(running.wait(), _PATIENCE_S / 2)

    waiting, status = _within(scenario())

    assert waiting
    # postern's init exits with 128 plus the number of the signal that ended its program.
    assert status == 128 + signal.SIGTERM


def test_a_harness_that_exits_by_itself_ends_the_execution_with_its_status(
    served: _Served, harness_command: list[str], control: pathlib.Path
) -> None:
    side = worker.HarnessSide(
        lease_port=_NoLease(),
        session_store=served.session_store,
        launcher=_launcher([*harness_command, 'exit', json.dumps({'status': 7})], control),
        token_source=model_exit_serving.TokenSource(model_exit_serving.Clock()),
        tokens=_NoTokens(),
        failures=survived_failure_counts.Counted().failures,
        telemetry=_NoSink(),
        trace_resource=resource_pb2.Resource(),
        metric_resource=resource_pb2.Resource(),
    )

    async def scenario() -> BaseException | None:
        ending = execution.Ending()
        hosted = worker._HostedHarness(ending)
        told = harness_launch.environment(sample_ratio='1', model_ids='["model-a"]', span=otel_context.Context())
        try:
            # The serving waits for an event that nothing sets, until the cause that ends the execution cancels it.
            with contextlib.suppress(execution.HarnessExitedError), ending.cancellable():
                await hosted.launch(side, served.hatch, told, harness_hatch.HarnessCalls(time.monotonic))
                await asyncio.wait_for(asyncio.Event().wait(), _PATIENCE_S)
        finally:
            await hosted.stop(in_good_order=False)
        return ending.cause if isinstance(ending.cause, BaseException) else None

    cause = _within(scenario())

    assert isinstance(cause, execution.HarnessExitedError)
    assert cause.status == 7
