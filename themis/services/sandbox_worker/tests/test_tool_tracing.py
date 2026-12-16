"""A session's tool calls and steps are spans in its trace, carrying names and numbers and never the call's data."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Generator

import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from opentelemetry.trace.propagation import tracecontext

from themis.services.sandbox_worker import tool_tracing

_SECRET = 'variant c.1A>G in the workspace'
# The span of another process, as the harness sends its span for a call with the call.
_HARNESS_TRACE_ID = 0x0AF7651916CD43DD8448EB211C80319C
_HARNESS_SPAN_ID = 0x00F067AA0BA902B7
_HARNESS_TRACEPARENT = '00-0af7651916cd43dd8448eb211c80319c-00f067aa0ba902b7-01'


def _sent_by_the_harness() -> otel_context.Context:
    """The context that holds the harness's span for a call."""
    return tracecontext.TraceContextTextMapPropagator().extract({'traceparent': _HARNESS_TRACEPARENT})


def _shown(recorded: in_memory_span_exporter.InMemorySpanExporter) -> str:
    """Everything a reader of the trace is shown of the spans that ended."""
    return repr(
        [
            (span.name, dict(span.attributes or {}), span.status.description, span.events)
            for span in recorded.get_finished_spans()
        ]
    )


def test_a_tool_call_is_a_span_named_for_the_tool_under_the_span_the_harness_sent(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.session('sesn_1'), tool_tracing.tool_call('shell', _sent_by_the_harness()) as span:
        inside = trace.get_current_span()

    call, session = recorded_spans.get_finished_spans()
    assert inside is span
    assert call.name == 'execute_tool shell'
    assert call.attributes == {'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'shell'}
    assert call.status.status_code is trace.StatusCode.UNSET
    assert call.context is not None
    assert call.parent is not None
    # The harness's span, and not the session's, which is the span in progress where the call starts.
    assert (call.context.trace_id, call.parent.span_id) == (_HARNESS_TRACE_ID, _HARNESS_SPAN_ID)
    assert session.name == 'sandbox session'


def test_a_tool_call_whose_parent_is_the_sessions_context_is_a_child_of_the_session_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.session('sesn_1'):
        of_the_session = otel_context.get_current()
    with tool_tracing.tool_call('read', of_the_session):
        pass

    session, call = recorded_spans.get_finished_spans()
    assert session.context is not None
    assert call.parent is not None
    assert call.parent.span_id == session.context.span_id


def test_a_session_is_a_span_that_carries_the_sessions_id(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.session('sesn_1'):
        pass

    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox session'
    assert span.attributes == {'gen_ai.conversation.id': 'sesn_1'}
    assert span.parent is None
    assert span.status.status_code is trace.StatusCode.UNSET


def test_a_result_the_model_is_given_as_an_error_is_marked_and_is_not_a_failed_call(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The tool worked: a file that is not there is an answer, and a trace that marked it failed would hide faults."""
    with tool_tracing.tool_call('read', _sent_by_the_harness()) as span:
        tool_tracing.mark_result_is_error(span)

    (call,) = recorded_spans.get_finished_spans()
    assert call.status.status_code is trace.StatusCode.UNSET
    assert call.attributes == {
        'gen_ai.operation.name': 'execute_tool',
        'gen_ai.tool.name': 'read',
        'themis.tool.result.is_error': True,
    }


def test_a_failed_call_names_the_error_type_and_nothing_it_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with pytest.raises(RuntimeError), tool_tracing.tool_call('read', _sent_by_the_harness()):
        raise RuntimeError(f'notes.md: {_SECRET}')

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'gen_ai.operation.name': 'execute_tool',
        'gen_ai.tool.name': 'read',
        'error.type': 'builtins.RuntimeError',
    }
    assert not span.events
    assert _SECRET not in _shown(recorded_spans)
    assert 'notes.md' not in _shown(recorded_spans)


def _replying() -> Generator[str]:
    """A reply that is given in pieces inside the call's span, as the worker gives the reply to a ``shell`` call."""
    with tool_tracing.tool_call('shell', _sent_by_the_harness()):
        yield 'output'
        yield 'result'


def test_a_call_whose_reply_is_closed_before_its_end_is_a_failed_call(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The harness went away while the call ran, and the worker closes the reply it was giving."""
    reply = _replying()
    first = next(reply)

    reply.close()

    assert first == 'output'
    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes['error.type'] == 'builtins.GeneratorExit'


def test_the_exit_status_of_a_command_goes_on_the_span_of_the_call_in_progress(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """`grep` finding nothing exits 1, which is the command's answer and no failure of the call."""
    with tool_tracing.tool_call('shell', _sent_by_the_harness()):
        tool_tracing.record_exit_status(1)

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes == {
        'gen_ai.operation.name': 'execute_tool',
        'gen_ai.tool.name': 'shell',
        'process.exit.code': 1,
    }


@pytest.mark.parametrize(
    ('timings', 'startup', 'run'),
    [({'startup_s': 0.25, 'run_s': 1.5}, 0.25, 1.5), ({'startup_s': 0, 'run_s': 2}, 0.0, 2.0)],
    ids=['fractions', 'whole numbers'],
)
def test_the_two_durations_a_guest_program_measured_go_on_the_span_of_the_call_in_progress(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    timings: dict[str, object],
    startup: float,
    run: float,
) -> None:
    with tool_tracing.tool_call('shell', _sent_by_the_harness()):
        tool_tracing.record_guest_timings('shell', timings)

    (span,) = recorded_spans.get_finished_spans()
    assert span.attributes == {
        'gen_ai.operation.name': 'execute_tool',
        'gen_ai.tool.name': 'shell',
        'themis.guest.startup.duration': startup,
        'themis.guest.run.duration': run,
    }


@pytest.mark.parametrize(
    'timings',
    [
        None,
        [0.1, 0.2],
        {'startup_s': 0.1},
        {'startup_s': 0.1, 'run_s': 0.2, 'more': 1},
        {'startup_s': '0.1', 'run_s': 0.2},
        {'startup_s': True, 'run_s': 0.2},
        {'startup_s': -1, 'run_s': 0.2},
        {'startup_s': 0.1, 'run_s': -0.2},
        {'startup_s': float('nan'), 'run_s': 0.2},
        {'startup_s': float('inf'), 'run_s': 0.2},
        {'startup_s': 10**400, 'run_s': 0.2},
    ],
    ids=[
        'none',
        'a list',
        'one',
        'three',
        'a string',
        'a boolean',
        'a negative start',
        'a negative run',
        'not a number',
        'infinite',
        'too large',
    ],
)
def test_timings_that_are_missing_or_are_not_two_durations_leave_the_span_without_them_and_are_logged(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture, timings: object
) -> None:
    """The timings describe the call. A guest that got them wrong still ran the command."""
    with (
        caplog.at_level(logging.WARNING, logger=tool_tracing.__name__),
        tool_tracing.tool_call('shell', _sent_by_the_harness()),
    ):
        tool_tracing.record_guest_timings('shell', timings)

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes == {'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'shell'}
    (logged,) = (record.getMessage() for record in caplog.records if record.name == tool_tracing.__name__)
    assert logged.startswith('shell: the guest replied')


def test_a_session_that_fails_names_the_error_type_and_nothing_it_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """A failed push at the end, say, carries the guest's stderr."""
    with pytest.raises(RuntimeError), tool_tracing.session('sesn_1'):
        raise RuntimeError(f'push failed: {_SECRET}')

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'gen_ai.conversation.id': 'sesn_1', 'error.type': 'builtins.RuntimeError'}
    assert not span.events
    assert _SECRET not in _shown(recorded_spans)


def test_a_step_is_a_child_of_the_span_in_progress_with_the_attributes_and_the_kind_it_is_given(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with (
        tool_tracing.session('sesn_1'),
        tool_tracing.step('sandbox.sync_mirror', {'themis.sandbox.refs.count': 3}, kind=trace.SpanKind.CLIENT) as span,
    ):
        inside = trace.get_current_span()

    step, session = recorded_spans.get_finished_spans()
    assert inside is span
    assert step.name == 'sandbox.sync_mirror'
    assert step.attributes == {'themis.sandbox.refs.count': 3}
    assert step.kind is trace.SpanKind.CLIENT
    assert session.context is not None
    assert step.parent is not None
    assert step.parent.span_id == session.context.span_id


def test_a_step_on_a_thread_without_a_span_in_progress_goes_under_the_parent_it_is_given(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """A thread of the harness's hatch has no span in progress, and is given the session's context."""
    with tool_tracing.session('sesn_1'):
        of_the_session = otel_context.get_current()

        def on_a_thread() -> None:
            with tool_tracing.step('sandbox.guest_queue', parent=of_the_session):
                pass

        thread = threading.Thread(target=on_a_thread)
        thread.start()
        thread.join()

    step, session = recorded_spans.get_finished_spans()
    assert step.name == 'sandbox.guest_queue'
    assert session.context is not None
    assert step.parent is not None
    assert step.parent.span_id == session.context.span_id


def test_a_step_that_is_given_a_parent_is_no_child_of_the_span_in_progress(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.session('sesn_1'), tool_tracing.step('sandbox.guest_queue', parent=_sent_by_the_harness()):
        pass

    step, _ = recorded_spans.get_finished_spans()
    assert step.parent is not None
    assert step.parent.span_id == _HARNESS_SPAN_ID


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
    assert 'bucket' not in _shown(recorded_spans)


def test_a_step_that_is_cancelled_on_the_event_loop_is_a_failed_step(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """OpenTelemetry's own recording of an exception misses a cancellation."""

    async def cancelled_inside_a_step() -> None:
        entered = asyncio.Event()

        async def work() -> None:
            with tool_tracing.step('sandbox.restore'):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(work())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled_inside_a_step())

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'error.type': 'asyncio.exceptions.CancelledError'}
