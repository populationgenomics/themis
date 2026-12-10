"""A session's tool calls are spans in its trace, carrying the tool's name and never the call's data."""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
from collections.abc import Callable
from typing import Any, cast

import anyio
import postern
import pytest
from anthropic import AsyncAnthropic
from anthropic.lib import environments, tools
from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import launch_failure, tool, tool_tracing
from themis.services.sandbox_worker.tests import fakes

_SECRET = 'variant c.1A>G in the workspace'


def _shell(tmp_path: pathlib.Path, result: postern.ProcResult) -> tools.BetaAsyncFunctionTool:
    sandbox = fakes.FakeSandbox(tmp_path, lambda _c: result)
    return tool.make_shell(sandbox, fakes.SHELL_ARGV, timeout=30)


@tools.beta_async_tool
async def _failing(path: str) -> str:
    """Fail the way a file tool does, quoting what it was given."""
    raise tools.ToolError(f'{path}: {_SECRET}')


def test_a_dispatched_call_is_a_child_of_the_session_span(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    """The real SDK runner dispatches the call, so the span reaches the session's trace through its task groups."""
    shell = tool_tracing.TracedTool(_shell(tmp_path, fakes.shell_reply('hi from guest')))
    events = fakes.FakeEvents(
        [
            fakes.tool_use_event('tu-1', 'shell', {'command': 'echo hi', 'intent': 'say hi'}),
            fakes.idle_end_turn_event(),
            fakes.terminated_event(),
        ]
    )
    runner = environments.SessionToolRunner(
        cast('AsyncAnthropic', fakes.FakeClient(events)), 'sesn_1', tools=[cast('Any', shell)], max_idle=None
    )

    async def drain() -> list[environments.DispatchedToolCall]:
        with tool_tracing.session('sesn_1'):
            return [call async for call in runner]

    (call,) = asyncio.run(drain())

    assert not call.is_error
    call_span, session_span = sorted(recorded_spans.get_finished_spans(), key=lambda span: span.name)
    assert session_span.name == 'sandbox session'
    assert session_span.attributes == {'gen_ai.conversation.id': 'sesn_1'}
    assert call_span.name == 'execute_tool shell'
    assert call_span.attributes == {
        'gen_ai.operation.name': 'execute_tool',
        'gen_ai.tool.name': 'shell',
        'process.exit.code': 0,
        'themis.guest.startup.duration': fakes.TIMINGS['startup_s'],
        'themis.guest.run.duration': fakes.TIMINGS['run_s'],
    }
    assert call_span.parent is not None
    assert session_span.context is not None
    assert call_span.parent.span_id == session_span.context.span_id
    assert call_span.status.status_code is trace.StatusCode.UNSET


@tools.beta_async_tool
async def _broken(path: str) -> str:
    """Fail as a tool that could not do its work does, quoting what it was given."""
    raise RuntimeError(f'{path}: {_SECRET}')


def test_a_result_the_model_is_given_as_an_error_is_not_a_failed_call_and_says_nothing_of_it(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The tool worked: a file that is not there is an answer, and a trace that marked it failed would hide faults."""
    traced = tool_tracing.TracedTool(_failing)

    with pytest.raises(tools.ToolError):
        asyncio.run(traced.call({'path': 'notes.md'}))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes is not None
    assert span.attributes['themis.tool.result.is_error'] is True
    assert 'error.type' not in span.attributes
    assert not span.events
    recorded = repr((span.attributes, span.status.description, span.events))
    assert _SECRET not in recorded
    assert 'notes.md' not in recorded


def test_a_failed_call_names_the_error_type_and_nothing_it_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    traced = tool_tracing.TracedTool(_broken)

    with pytest.raises(RuntimeError):
        asyncio.run(traced.call({'path': 'notes.md'}))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes['error.type'] == 'builtins.RuntimeError'
    assert 'themis.tool.result.is_error' not in span.attributes
    assert not span.events
    recorded = repr((span.attributes, span.status.description, span.events))
    assert _SECRET not in recorded
    assert 'notes.md' not in recorded


def test_a_command_that_exits_non_zero_is_its_exit_status_on_the_span_and_not_a_failed_call(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    """`grep` finding nothing exits 1, which is the command's answer."""
    traced = tool_tracing.TracedTool(_shell(tmp_path, fakes.shell_reply(f'{_SECRET}\n[exit] 1', status=1)))

    with pytest.raises(tools.ToolError):
        asyncio.run(traced.call({'command': 'grep zzz notes.md', 'intent': 'search'}))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes is not None
    assert span.attributes['process.exit.code'] == 1
    assert span.attributes['themis.tool.result.is_error'] is True
    assert 'error.type' not in span.attributes
    assert _SECRET not in repr((span.attributes, span.status.description, span.events))


def test_a_launch_without_a_reply_is_a_failed_call_with_no_exit_status(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    """The guest did not start or the shim did not finish, so there is no command's status to record."""
    traced = tool_tracing.TracedTool(_shell(tmp_path, postern.ProcResult(1, '', 'bwrap: no such file')))

    with pytest.raises(launch_failure.GuestNotStartedError):
        asyncio.run(traced.call({'command': 'ls', 'intent': 'list'}))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes['error.type'] == f'{launch_failure.__name__}.GuestNotStartedError'
    assert 'process.exit.code' not in span.attributes


def test_a_session_that_fails_names_the_error_type_and_nothing_it_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """A failed push at teardown, say, carries the guest's stderr."""
    with pytest.raises(RuntimeError), tool_tracing.session('sesn_1'):
        raise RuntimeError(f'push failed: {_SECRET}')

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes['error.type'] == 'builtins.RuntimeError'
    assert not span.events
    assert _SECRET not in repr((span.attributes, span.status.description, span.events))


@tools.beta_async_tool
async def _slow() -> str:
    """Outlast the SDK's per-call deadline."""
    await anyio.sleep(10)
    return 'never'


def test_a_call_cut_off_by_its_deadline_is_an_error(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The SDK bounds each call with `anyio.fail_after`, which reaches the tool as a cancellation."""
    traced = tool_tracing.TracedTool(_slow)

    async def call() -> None:
        with anyio.fail_after(0.01):
            await traced.call({})

    with pytest.raises(TimeoutError):
        asyncio.run(call())

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes['error.type'] == 'asyncio.exceptions.CancelledError'


@pytest.mark.parametrize(
    'reply',
    [
        {'exit': 0, 'output': 'done'},
        {'exit': 0, 'output': 'done', 'timings': None},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': 0.1}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': 0.1, 'run_s': 0.2, 'more': 1}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': '0.1', 'run_s': 0.2}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': True, 'run_s': 0.2}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': -1, 'run_s': 0.2}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': float('nan'), 'run_s': 0.2}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': float('inf'), 'run_s': 0.2}},
        {'exit': 0, 'output': 'done', 'timings': {'startup_s': 10**400, 'run_s': 0.2}},
    ],
    ids=['none', 'null', 'one', 'three', 'a string', 'a boolean', 'negative', 'not a number', 'infinite', 'too large'],
)
def test_timings_that_are_missing_or_are_not_two_durations_cost_the_call_nothing_and_are_logged(
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
    reply: dict[str, object],
) -> None:
    """The timings describe the call. A guest that got them wrong still ran the command."""
    traced = tool_tracing.TracedTool(_shell(tmp_path, postern.ProcResult(0, json.dumps(reply), '')))

    with caplog.at_level(logging.WARNING, logger=tool_tracing.__name__):
        assert asyncio.run(traced.call({'command': 'true', 'intent': 'run'})) == 'done'

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes is not None
    assert not {'themis.guest.startup.duration', 'themis.guest.run.duration'} & set(span.attributes)
    (logged,) = (record.getMessage() for record in caplog.records if record.name == tool_tracing.__name__)
    assert logged.startswith('shell: the guest replied')


def test_a_span_until_a_callback_ends_at_the_callback_and_is_no_parent_of_what_the_block_starts(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The SDK's start ends inside the SDK, and what the session does after it belongs to the session."""
    with tool_tracing.session('sesn_1'), tool_tracing.until_called('sandbox.sdk_start') as started:
        with tool_tracing.step('sandbox.before'):
            pass
        started()
        ended_at_the_callback = [span.name for span in recorded_spans.get_finished_spans()]
        started()
        with tool_tracing.step('sandbox.after'):
            pass

    assert ended_at_the_callback == ['sandbox.before', 'sandbox.sdk_start']
    spans = {span.name: span for span in recorded_spans.get_finished_spans()}
    assert len(spans) == len(recorded_spans.get_finished_spans()) == 4
    session_context = spans['sandbox session'].context
    assert session_context is not None
    for name in ('sandbox.sdk_start', 'sandbox.before', 'sandbox.after'):
        parent = spans[name].parent
        assert parent is not None
        assert parent.span_id == session_context.span_id
    assert spans['sandbox.sdk_start'].status.status_code is trace.StatusCode.UNSET


def test_a_span_until_a_callback_that_never_came_ends_with_its_block_and_says_how(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with pytest.raises(RuntimeError), tool_tracing.until_called('sandbox.sdk_start'):
        raise RuntimeError(f'retrieve failed: {_SECRET}')

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'error.type': 'builtins.RuntimeError'}
    assert _SECRET not in repr((span.attributes, span.status.description, span.events))


def test_a_span_until_a_callback_is_not_failed_by_what_goes_wrong_after_the_callback(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    def serve(started: Callable[[], None]) -> None:
        started()
        raise RuntimeError('the session loop failed later')

    with pytest.raises(RuntimeError), tool_tracing.until_called('sandbox.sdk_start') as started:
        serve(started)

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert not span.attributes


def test_a_step_that_fails_names_the_error_type_and_nothing_it_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with (
        pytest.raises(OSError, match='read'),
        tool_tracing.step('sandbox.check_dataset_files', {'themis.sandbox.x': 1}),
    ):
        raise OSError(f'read of gs://bucket failed: {_SECRET}')

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'themis.sandbox.x': 1, 'error.type': 'builtins.OSError'}
    assert not span.events
    assert 'bucket' not in repr((span.attributes, span.status.description, span.events))


def test_the_session_is_shown_the_wrapped_tool(tmp_path: pathlib.Path) -> None:
    shell = _shell(tmp_path, fakes.shell_reply(''))
    traced = tool_tracing.TracedTool(shell)
    assert traced.name == 'shell'
    assert traced.to_dict() == shell.to_dict()


@pytest.mark.parametrize('cleanup', ['aclose', 'close', '_context_manager'])
def test_a_tool_with_a_cleanup_is_refused(tmp_path: pathlib.Path, cleanup: str) -> None:
    shell = _shell(tmp_path, fakes.shell_reply(''))
    setattr(shell, cleanup, object())
    with pytest.raises(ValueError, match='cleanup'):
        tool_tracing.TracedTool(shell)
