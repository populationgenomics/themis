"""A tool call's span divides into the gate's check, where the execution has a gate, and the launch of its guest.

Both tools are built as the worker builds them and launch through what `worker._guest` returns, the one place a
launch that serves the agent goes through, over a sandbox that launches nothing.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Iterator
from typing import cast

import grpc
import postern
import pytest
from anthropic.lib import tools
from anthropic.lib.tools import agent_toolset
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import (
    file_tools,
    launch_failure,
    launch_gate,
    launch_tracing,
    session_scope,
    tool_tracing,
    worker,
)
from themis.services.sandbox_worker import tool as tool_mod
from themis.services.sandbox_worker.guest import file_tool
from themis.services.sandbox_worker.tests import dataset_fakes, fakes

_SECRET = 'variant c.1A>G in the workspace'
_HOST_PATH = '/srv/host/hatch/files.sock'
_FILE_TOOL_ARGV = ('python3', '-I', '/entry/file_tool.py')
_TOOL_KEYS = {
    'gen_ai.operation.name',
    'gen_ai.tool.name',
    'process.exit.code',
    'themis.guest.startup.duration',
    'themis.guest.run.duration',
    'themis.tool.result.is_error',
    'error.type',
}
_LAUNCH_KEYS = {'process.exit.code', 'themis.sandbox.launch.output.size', 'error.type'}
_FILE_TOOL_REPLY = postern.ProcResult(0, json.dumps({'content': 'ok', 'timings': fakes.TIMINGS}), '')


class _Sandbox:
    """Stands in for `postern.Sandbox`: every launch ends as ``outcome``, or raises it.

    Attributes:
        outcome: What every launch ends with.
        launches: How many launches were made.
    """

    def __init__(self, outcome: postern.ProcResult | Exception) -> None:
        self.outcome = outcome
        self.launches = 0

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del argv, timeout, max_output
        self.launches += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def auth() -> dataset_fakes.AuthService:
    return dataset_fakes.AuthService(harness.family_session('f-7'))


@pytest.fixture
def gate(auth: dataset_fakes.AuthService) -> Iterator[launch_gate.LaunchGate]:
    """The gate of an execution whose guest can read files, over an auth service that resolves the session."""
    with dataset_fakes.serving_auth(auth) as channel:
        yield launch_gate.LaunchGate(session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN))


def _guest(
    sandbox: _Sandbox, gate: launch_gate.LaunchGate | None
) -> launch_tracing.TracedSandbox | launch_gate.GatedGuest:
    return worker._guest(sandbox, gate)


def _tool(name: str, guest: file_tools.Launcher, requests: pathlib.Path) -> tool_tracing.TracedTool:
    """The ``shell`` tool or one of the file tools, launching through ``guest``, as the session is handed it."""
    if name == 'shell':
        return tool_tracing.TracedTool(tool_mod.make_shell(guest, fakes.SHELL_ARGV, timeout=30))
    ctx = agent_toolset.AgentToolContext(workdir=str(requests))
    (sdk_tool,) = (t for t in agent_toolset.beta_agent_toolset_20260401(ctx) if t.name == name)
    runner = file_tools.GuestRunner(guest, requests, _FILE_TOOL_ARGV, 30)
    return tool_tracing.TracedTool(file_tools.GuestFileTool(sdk_tool, runner))


def _call(traced: tool_tracing.TracedTool) -> tools.BetaFunctionToolResultType:
    if traced.name == 'shell':
        return asyncio.run(traced.call({'command': f'echo {_SECRET}', 'intent': 'say it'}))
    return asyncio.run(traced.call({'file_path': 'notes.md', 'content': _SECRET}))


def _by_name(recorded: in_memory_span_exporter.InMemorySpanExporter) -> dict[str, sdk_trace.ReadableSpan]:
    spans = recorded.get_finished_spans()
    by_name = {span.name: span for span in spans}
    assert len(by_name) == len(spans)
    return by_name


def _shown(spans: dict[str, sdk_trace.ReadableSpan]) -> str:
    """Everything a reader of the trace is shown of ``spans``."""
    return repr(
        [(span.name, dict(span.attributes or {}), span.status.description, span.events) for span in spans.values()]
    )


def _is_child(span: sdk_trace.ReadableSpan, parent: sdk_trace.ReadableSpan) -> bool:
    return span.parent is not None and parent.context is not None and span.parent.span_id == parent.context.span_id


@pytest.mark.parametrize('gated', [False, True], ids=['no gate', 'behind the gate'])
@pytest.mark.parametrize(
    ('name', 'reply'), [('shell', fakes.shell_reply('ok')), ('write', _FILE_TOOL_REPLY)], ids=['shell', 'a file tool']
)
def test_a_tool_calls_span_divides_into_the_gates_check_and_the_launch(
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    gate: launch_gate.LaunchGate,
    auth: dataset_fakes.AuthService,
    name: str,
    reply: postern.ProcResult,
    gated: bool,
) -> None:
    sandbox = _Sandbox(reply)
    traced = _tool(name, _guest(sandbox, gate if gated else None), tmp_path)

    assert _call(traced) == 'ok'

    spans = _by_name(recorded_spans)
    call = spans.pop(f'execute_tool {name}')
    launch = spans.pop('sandbox.launch')
    assert set(spans) == ({'sandbox.launch_gate'} if gated else set())
    assert auth.calls == (1 if gated else 0)
    assert sandbox.launches == 1
    # The launch ran on a thread, and is still the call's child.
    assert _is_child(launch, call)
    assert launch.status.status_code is trace.StatusCode.UNSET
    assert launch.attributes == {
        'process.exit.code': 0,
        'themis.sandbox.launch.output.size': len(reply.stdout.encode()),
    }
    for check in spans.values():
        assert _is_child(check, call)
        assert check.status.status_code is trace.StatusCode.UNSET
        assert not check.attributes
        assert check.end_time is not None
        assert launch.start_time is not None
        assert check.end_time <= launch.start_time
    # What the guest program measured is on the call's span, and was no part of the result above.
    assert call.attributes is not None
    assert set(call.attributes) <= _TOOL_KEYS
    assert call.attributes['themis.guest.startup.duration'] == fakes.TIMINGS['startup_s']
    assert call.attributes['themis.guest.run.duration'] == fakes.TIMINGS['run_s']
    assert _SECRET not in _shown({'call': call, 'launch': launch, **spans})


@pytest.mark.parametrize(
    ('result', 'failure'),
    [
        (postern.ProcResult(124, '', '\n[postern] timed out', timed_out=True), launch_tracing.TIMED_OUT),
        (postern.ProcResult(0, 'x' * 9, '[postern] output truncated', truncated=True), launch_tracing.OUTPUT_TRUNCATED),
        (postern.ProcResult(1, '', f"bwrap: Can't find source path {_HOST_PATH}"), launch_tracing.NONZERO_EXIT),
        (postern.ProcResult(137, '', f'{file_tool.STARTED}Killed\n'), launch_tracing.NONZERO_EXIT),
    ],
    ids=['timed out', 'overflowed', 'never started', 'died'],
)
@pytest.mark.parametrize('name', ['shell', 'write'])
def test_a_launch_that_did_not_end_with_its_programs_reply_marks_its_span_and_says_how_it_ended(
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    name: str,
    result: postern.ProcResult,
    failure: str,
) -> None:
    traced = _tool(name, _guest(_Sandbox(result), None), tmp_path)

    with pytest.raises(RuntimeError):
        _call(traced)

    spans = _by_name(recorded_spans)
    launch = spans['sandbox.launch']
    assert launch.status.status_code is trace.StatusCode.ERROR
    assert launch.attributes == {
        'process.exit.code': result.returncode,
        'themis.sandbox.launch.output.size': len(result.stdout.encode()) + len(result.stderr.encode()),
        'error.type': failure,
    }
    assert spans[f'execute_tool {name}'].status.status_code is trace.StatusCode.ERROR
    # bubblewrap names the host path it could not bind, and the span has the size of that message alone.
    assert _HOST_PATH not in _shown(spans)


def test_a_launch_that_raises_marks_its_span_under_the_error_type(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    traced = _tool('shell', _guest(_Sandbox(RuntimeError(f'spawn failed: {_SECRET}')), None), tmp_path)

    with pytest.raises(launch_failure.LaunchFaultError):
        _call(traced)

    spans = _by_name(recorded_spans)
    # The launch's span keeps the type of what the launch raised, which the agent is not told.
    assert spans['sandbox.launch'].status.status_code is trace.StatusCode.ERROR
    assert spans['sandbox.launch'].attributes == {'error.type': 'builtins.RuntimeError'}
    assert _SECRET not in _shown(spans)


@pytest.mark.parametrize('name', ['shell', 'write'])
def test_a_gate_that_does_not_pass_marks_its_span_and_no_launch_follows(
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    gate: launch_gate.LaunchGate,
    auth: dataset_fakes.AuthService,
    name: str,
) -> None:
    auth.answer = grpc.StatusCode.PERMISSION_DENIED
    sandbox = _Sandbox(fakes.shell_reply('never'))
    traced = _tool(name, _guest(sandbox, gate), tmp_path)

    with pytest.raises(launch_gate.SessionNoLongerResolvesError):
        _call(traced)

    spans = _by_name(recorded_spans)
    assert set(spans) == {f'execute_tool {name}', 'sandbox.launch_gate'}
    assert sandbox.launches == 0
    check = spans['sandbox.launch_gate']
    assert check.status.status_code is trace.StatusCode.ERROR
    assert check.attributes == {'error.type': f'{launch_gate.__name__}.SessionNoLongerResolvesError'}
    assert not check.events
    assert dataset_fakes.SESSION_TOKEN not in _shown(spans)


def test_a_launch_without_the_file_channel_carries_no_count_of_requests(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    traced = _tool('write', _guest(_Sandbox(_FILE_TOOL_REPLY), None), tmp_path)
    assert _call(traced) == 'ok'
    launch = _by_name(recorded_spans)['sandbox.launch']
    assert not [key for key in launch.attributes or {} if key.startswith('themis.sandbox.file_requests.')]


def test_the_size_of_what_a_launch_printed_is_in_bytes(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    printed = postern.ProcResult(0, 'aé漢😀', 'ü')
    traced = launch_tracing.TracedSandbox(cast('postern.Sandbox', _Sandbox(printed)))

    assert traced.run(['true']) is printed

    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox.launch'
    assert span.attributes is not None
    assert set(span.attributes) <= _LAUNCH_KEYS
    assert span.attributes['themis.sandbox.launch.output.size'] == len('aé漢😀'.encode()) + len('ü'.encode())


class _InProcess:
    """A launcher that runs the file tools' entry point here, against ``workspace``."""

    def __init__(self, workspace: pathlib.Path, requests: pathlib.Path) -> None:
        self._workspace = workspace
        self._requests = requests

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del timeout, max_output
        request = self._requests / pathlib.PurePosixPath(argv[-1]).name
        return postern.ProcResult(0, json.dumps(file_tool.run(request, str(self._workspace))), '')


def test_what_the_file_tools_entry_point_measured_reaches_the_calls_span_and_not_the_model(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    workspace, requests = tmp_path / 'workspace', tmp_path / 'requests'
    workspace.mkdir()
    requests.mkdir()
    traced = _tool('write', _InProcess(workspace, requests), requests)

    result = _call(traced)

    assert (workspace / 'notes.md').read_text('utf-8') == _SECRET
    # What the SDK's own tool returns, with nothing of the timings in it.
    assert isinstance(result, str)
    assert 'startup_s' not in result
    (span,) = recorded_spans.get_finished_spans()
    assert span.attributes is not None
    for duration in ('themis.guest.startup.duration', 'themis.guest.run.duration'):
        seconds = span.attributes[duration]
        assert isinstance(seconds, float)
        assert seconds >= 0
