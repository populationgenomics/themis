"""The built harness in the harness's own sandbox, on a bubblewrap host: one run from a kickoff to the lease's release.

See agent-harness.md §"The launch". `test_harness_sandbox.py` reads the sandbox's properties off a stand-in. This
file launches the harness that `apps/harness` builds: Pi Durable's loop on Bun, as one executable in the root file
system that the build assembles, under the worker's launcher, the profile it builds, and postern's seccomp filter.

Around the harness stand the worker's own parts. Its hatch (`harness_hatch.build_hatch`) answers ``HarnessHost``
and forwards the storage rpcs to the session store's servicer, which runs over its fixture storage. Its model exit
(`model_exit.ModelExit`) serves the launch's port, checks each request as it does in the job, and forwards it to a
stand-in for the Messages API that answers with scripted replies. One thing stands in for the agent's guest: the
launch of the ``shell`` call prints what the shell shim prints.

The run is the smallest that crosses every exit: the harness reads a kickoff, asks the model, runs the one tool
call that the first reply asks for, asks the model again, and reports with ``Idle`` that nothing is left to run,
whereupon the lease is released and the harness exits with status 0.

The harness is built before the tests run: ``bun run build --commit <commit>`` in ``apps/harness``, which the
``pytest-sandbox`` CI job does. `THEMIS_HARNESS_BUILD` names the build's output directory, and the default is
``apps/harness/dist``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import json
import os
import pathlib
import shutil
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import override

import grpc
import pytest
from opentelemetry import context as otel_context
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from opentelemetry.proto.resource.v1 import resource_pb2
from postern import grpc as postern_grpc

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth.tests import fixture_session
from themis.rpc import sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc
from themis.services.sandbox_worker import (
    harness_hatch,
    harness_launch,
    harness_manifest,
    lease,
    telemetry_relay,
    tool_calls,
    worker,
)
from themis.services.sandbox_worker.tests import model_exit_serving, pi_ai_requests, tool_call_fakes
from themis.services.session_store import fixture as session_store_fixture
from themis.services.session_store import servicer as session_store_servicer
from themis.services.session_store.tests import harness as session_store_harness
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('bubblewrap')]

# Names the output directory of the harness's build.
HARNESS_BUILD_ENV = 'THEMIS_HARNESS_BUILD'
_DEFAULT_BUILD = pathlib.Path(__file__).resolve().parents[4] / 'apps' / 'harness' / 'dist'
# A model of pi-ai's catalogue, the one the model exit's own tests ask for.
_MODEL = pi_ai_requests.plain_turn().body['model']
_KICKOFF = 'Count the ClinVar submissions for the variant.'
_COMMAND = 'python3 count_submissions.py'
_COMMAND_OUTPUT = '3 submissions, 2 with criteria'
_ANSWER = 'ClinVar holds three submissions for the variant.'
_HOLDER = 'execution-under-test'
# How long the test waits for what the harness or the worker owes it, before it fails.
_PATIENCE_S = 120.0
_WEB = (*auth_fixture.WEB, *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_SELF, fixture_session.GOOD_TOKEN))


def _built_harness() -> pathlib.Path:
    """The output directory of the harness's build: skipped where there is none, an error under CI.

    Raises:
        RuntimeError: The directory holds no manifest under CI, where the job builds the harness first.
    """
    build = pathlib.Path(os.environ.get(HARNESS_BUILD_ENV) or _DEFAULT_BUILD)
    if (build / 'manifest.json').is_file():
        return build
    if os.environ.get('CI'):
        raise RuntimeError(f'{build} holds no built harness: the test of the harness in its sandbox cannot run')
    pytest.skip(f'needs the built harness (`bun run build` in apps/harness), named in {HARNESS_BUILD_ENV}')


def _tool_use_reply() -> bytes:
    """A streamed reply of the Messages API that asks for one ``shell`` call."""
    arguments = json.dumps({'command': _COMMAND, 'intent': 'count the ClinVar submissions'})
    return (
        model_exit_serving.message_start(model=_MODEL, usage={'input_tokens': 900, 'output_tokens': 1})
        + model_exit_serving.frame(
            'content_block_start',
            {
                'type': 'content_block_start',
                'index': 0,
                'content_block': {'type': 'tool_use', 'id': 'toolu_01', 'name': 'shell', 'input': {}},
            },
        )
        + model_exit_serving.frame(
            'content_block_delta',
            {
                'type': 'content_block_delta',
                'index': 0,
                'delta': {'type': 'input_json_delta', 'partial_json': arguments},
            },
        )
        + model_exit_serving.frame('content_block_stop', {'type': 'content_block_stop', 'index': 0})
        + model_exit_serving.message_end(stop_reason='tool_use', usage={'output_tokens': 40})
    )


def _answer_reply() -> bytes:
    """A streamed reply of the Messages API that ends the run with text."""
    return (
        model_exit_serving.message_start(model=_MODEL, usage={'input_tokens': 960, 'output_tokens': 1})
        + model_exit_serving.text_block(_ANSWER)
        + model_exit_serving.message_end(stop_reason='end_turn', usage={'output_tokens': 12})
    )


class _Exported(telemetry_relay.Sink):
    """Keeps the trace exports that the relay sends on.

    Attributes:
        traced: Set once a trace export arrived.
        resources: The resource of each entry of each trace export.
    """

    def __init__(self) -> None:
        self.traced = threading.Event()
        self.resources: list[resource_pb2.Resource] = []

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        if isinstance(request, trace_service_pb2.ExportTraceServiceRequest):
            self.resources.extend(entry.resource for entry in request.resource_spans)
            self.traced.set()


@dataclasses.dataclass
class _Worker:
    """The worker's side of one execution.

    Attributes:
        hatch: The harness's hatch.
        store: The session store, for the test's own calls.
        shell: Where the launches of ``shell`` calls start.
        exported: What the telemetry relay sent on.
        relay: The telemetry relay.
        idled: The earliest timer of each ``Idle`` that arrived.
    """

    hatch: postern_grpc.GrpcHatch
    store: session_store_pb2_grpc.SessionStoreStub
    shell: tool_call_fakes.Starter
    exported: _Exported
    relay: telemetry_relay.Relay
    idled: list[datetime.datetime | None]


@contextlib.contextmanager
def _session_store() -> Iterator[tuple[grpc.Channel, session_store_pb2_grpc.SessionStoreStub]]:
    """The session store's servicer over its fixture storage, with one Analysis that has no session yet.

    Yields:
        A channel that the worker's calls are forwarded over, and a stub for the test's own calls. The gate takes
        a caller that presents the web tier's bearer for the web tier, and every other caller for the sandbox
        job's account, since a loopback channel presents no ID token.
    """

    async def verify_caller(context: grpc.aio.ServicerContext) -> str:
        presented = dict(context.invocation_metadata() or ()).get('authorization')
        return auth_fixture.WEB_EMAIL if presented == 'Bearer web' else auth_fixture.SANDBOX_JOB_EMAIL

    authorizer = dataclasses.replace(auth_fixture.authorizer(), verify_caller=verify_caller)
    servicer = session_store_servicer.Servicer(
        session_store_fixture.FixtureStorage({auth_fixture.SESSION.analysis_id: 'session-under-test'}),
        session_store_harness.RecordedWakeUps(),
        clock=session_store_harness.Clock(),
        settings=session_store_harness.SETTINGS,
    )
    with (
        in_process_grpc.serving_in_thread(
            lambda server: session_store_pb2_grpc.add_SessionStoreServicer_to_server(servicer, server),
            server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
        ) as target,
        grpc.insecure_channel(target, options=harness_hatch.SESSION_STORE_CHANNEL_OPTIONS) as channel,
    ):
        yield channel, session_store_pb2_grpc.SessionStoreStub(channel)


def _shim_runs_the_command(process: tool_call_fakes.Process) -> None:
    """What the launch of the ``shell`` call prints: a piece of the command's output, and then the shim's reply."""
    tool_call_fakes.shim_answers(process, _COMMAND_OUTPUT, pieces=[b'reading the submissions\n'])


@contextlib.contextmanager
def _worker(storage_format: int) -> Iterator[_Worker]:
    """The worker's parts for one execution that holds the lease on a session with one unread kickoff."""
    socket_dir = worker._socket_dir(None)
    requests = worker._control_dir()
    shell = tool_call_fakes.Starter(_shim_runs_the_command)
    tools = tool_calls.ToolCalls(tool_call_fakes.guests(requests, shell=shell, files=tool_call_fakes.Starter()))
    exported = _Exported()
    relay = telemetry_relay.Relay(exported)
    idled: list[datetime.datetime | None] = []
    with _session_store() as (channel, store):
        store.AppendInbound(
            session_store_pb2.AppendInboundRequest(
                request_id='kickoff-1',
                message=session_store_pb2.InboundMessage(
                    kickoff=session_store_pb2.InboundMessage.Kickoff(text=_KICKOFF, model_id=_MODEL)
                ),
            ),
            metadata=_WEB,
        )
        port = lease.SessionStoreLease(channel, session_token=fixture_session.GOOD_TOKEN)
        grant = port.take(holder=_HOLDER, storage_format=storage_format)
        assert isinstance(grant, lease.Grant), grant

        def idle(timer: datetime.datetime | None) -> bool:
            idled.append(timer)
            return port.release(grant.epoch, timer=timer, workspace_not_saved=None)

        host = harness_hatch.HarnessHost(
            tools=tools,
            idle=idle,
            telemetry=relay,
            trace_resource=telemetry_relay.resource({'service.name': telemetry_relay.HARNESS_SERVICE_NAME}),
            metric_resource=telemetry_relay.resource({'service.name': telemetry_relay.HARNESS_SERVICE_NAME}),
            session=otel_context.Context(),
            calls=harness_hatch.HarnessCalls(time.monotonic),
        )
        hatch = harness_hatch.build_hatch(
            session_store_channel=channel,
            session_token=fixture_session.GOOD_TOKEN,
            lease_epoch=grant.epoch,
            host=host,
            socket_path=socket_dir / 'hatch.sock',
        )
        relay.start()
        try:
            yield _Worker(hatch, store, shell, exported, relay, idled)
        finally:
            tools.shut()
            hatch.close()
            relay.close(_PATIENCE_S)
            shutil.rmtree(socket_dir, ignore_errors=True)
            shutil.rmtree(requests, ignore_errors=True)


@dataclasses.dataclass(frozen=True)
class Ran:
    """What one run of the harness left.

    Attributes:
        status: The harness's exit status.
        printed: What the harness printed, on both streams.
        requests: The body of each request that the model exit forwarded, in order.
    """

    status: int
    printed: str
    requests: list[Mapping[str, object]]


async def run_to_the_release(launcher: harness_launch.Launcher, served: _Worker) -> Ran:
    """Launch the harness with `launcher`, serve its model exit, and wait until it has exited by itself.

    The stand-in for the Messages API answers the first request with a call of ``shell`` and the second with text.
    """
    upstream = model_exit_serving.Upstream(
        model_exit_serving.Reply(headers={'content-type': 'text/event-stream'}, body=_tool_use_reply()),
        model_exit_serving.Reply(headers={'content-type': 'text/event-stream'}, body=_answer_reply()),
    )
    told = harness_launch.environment(sample_ratio='1', model_ids=json.dumps([_MODEL]), span=otel_context.Context())
    printed = bytearray()
    running = await asyncio.wait_for(launcher.launch(served.hatch, told), _PATIENCE_S)
    try:
        async with model_exit_serving.serving(upstream, listener=running.listener), asyncio.timeout(_PATIENCE_S):
            async for _stream, chunk in running.output():
                printed += chunk
            status = await running.wait()
    finally:
        await asyncio.wait_for(running.aclose(), _PATIENCE_S)
    return Ran(
        status=status,
        printed=bytes(printed).decode('utf-8', 'replace'),
        requests=[json.loads(request.content) for request in upstream.requests],
    )


def _entry_kinds(store: session_store_pb2_grpc.SessionStoreStub) -> list[str]:
    """The kind of each entry of the root conversation, oldest first, as the web tier reads them."""
    reply = store.ReadTranscript(session_store_pb2.ReadTranscriptRequest(conversation_id=1), metadata=_WEB)
    return [json.loads(entry.record)['kind'] for entry in reply.entries]


def _tool_results(request: Mapping[str, object]) -> Sequence[Mapping[str, object]]:
    """The tool results that a Messages API request carries, in the order of the conversation."""
    messages = request['messages']
    assert isinstance(messages, list)
    return [
        block
        for message in messages
        if isinstance(message['content'], list)
        for block in message['content']
        if block['type'] == 'tool_result'
    ]


def test_the_built_harness_runs_a_kickoff_through_a_tool_call_and_exits_once_the_lease_is_released() -> None:
    build = _built_harness()
    manifest = harness_manifest.read(build / 'manifest.json')
    control = worker._control_dir()
    launcher = harness_launch.PosternLauncher(
        rootfs=build / 'root',
        command=manifest.command,
        host_identity=None,
        control=control / 'model-exit-control.sock',
    )

    try:
        with _worker(manifest.storage_format) as served:
            ran = asyncio.run(run_to_the_release(launcher, served))
            traced = served.exported.traced.wait(_PATIENCE_S)
            entry_kinds = _entry_kinds(served.store)
            unread = served.store.ReadInbound(
                session_store_pb2.ReadInboundRequest(),
                metadata=auth_fixture.claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, fixture_session.GOOD_TOKEN),
            )
    finally:
        shutil.rmtree(control, ignore_errors=True)

    assert ran.status == 0, ran.printed
    # The harness asked the model twice, and the second request carries what the command printed.
    assert len(ran.requests) == 2, ran.printed
    (result,) = _tool_results(ran.requests[1])
    assert _COMMAND_OUTPUT in json.dumps(result['content'])
    # The one tool call was launched as the worker launches a `shell` call.
    assert len(served.shell.argvs) == 1
    assert _COMMAND in served.shell.argvs[0]
    # The run is in the session's storage as Pi stores it, and the kickoff is acknowledged.
    assert entry_kinds == ['pi.user', 'pi.system', 'pi.assistant', 'pi.tool-result', 'pi.assistant']
    assert list(unread.messages) == []
    # Nothing was left to run and no task slept, so the harness reported once, without a timer.
    assert served.idled == [None]
    # Its spans left through the hatch, under the resource that the worker put in the place of the harness's own.
    assert traced
    assert served.exported.resources[0] == telemetry_relay.resource(
        {'service.name': telemetry_relay.HARNESS_SERVICE_NAME}
    )


def test_the_built_harness_that_is_offered_a_model_of_no_catalogue_exits_on_the_reason_that_the_worker_reads() -> None:
    build = _built_harness()
    manifest = harness_manifest.read(build / 'manifest.json')
    control = worker._control_dir()
    launcher = harness_launch.PosternLauncher(
        rootfs=build / 'root',
        command=manifest.command,
        host_identity=None,
        control=control / 'model-exit-control.sock',
    )

    async def launched(served: _Worker) -> tuple[int, str | None]:
        told = harness_launch.environment(
            sample_ratio='1', model_ids=json.dumps(['model-of-no-catalogue']), span=otel_context.Context()
        )
        running = await asyncio.wait_for(launcher.launch(served.hatch, told), _PATIENCE_S)
        try:
            async with asyncio.timeout(_PATIENCE_S):
                # The worker's own reading of the harness's output, which gives the reason of its last line.
                reason = await harness_launch.log_output(running)
                status = await running.wait()
        finally:
            running.listener.close()
            await asyncio.wait_for(running.aclose(), _PATIENCE_S)
        return status, reason

    try:
        with _worker(manifest.storage_format) as served:
            status, reason = asyncio.run(launched(served))
    finally:
        shutil.rmtree(control, ignore_errors=True)

    assert status == 2
    assert reason == 'entry 1 of THEMIS_ANTHROPIC_AGENT_MODEL_IDS is not in the catalogue of the pinned pi-ai'
