"""Spans over a session, the steps of its start and each tool call it makes, read in Cloud Trace.

One trace per execution: `session` opens its root span, and everything the worker does for the session is a span
under it. `step` covers one piece of the worker's own work, a step of the start or a launch, and every tool call
the harness forwards is a span named for the tool (`tool_call`), so a call's wall time is read off the session's
timeline and divided by the spans under it. A tool call's span is a child of the span whose context the harness
sent with the call, which is the harness's own span for it, so the launch reads under the model's request for it
(agent-harness.md §Telemetry). A span carries names and numbers: the tool's name, a count, an exit status, a size
in bytes and, for work that failed or was cancelled, the exception's type. It never carries a call's input, its
result or an exception's message, which hold the agent's working data, nor a storage location, a file name or an
id, the session's own on its root span aside. The trace ends at the worker: the services the hatch and the mirror
reach start traces of their own.

A tool whose result is an error has worked: the model reads the result. A file that is not there is one, and so
is a command that exited non-zero. The span of such a call keeps its status unset and is marked as carrying a
result of that kind (`mark_result_is_error`), and the status is an error only when the call itself failed. A
``shell`` call's span also carries the command's exit status, whichever way the command went.

A tool's span carries two durations its guest program measured itself and returned beside its result: from the
program's first statement to the start of the tool function or the command, and that function's or command's own
time. What a launch took beyond the two is bubblewrap's setup, the interpreter's start and the exit.

Attribute names are OpenTelemetry's semantic conventions where one names the thing: GenAI's for the session and the
tool, the process's for an exit status. The others are the worker's own, under ``themis.``.

Spans reach Cloud Trace only once the process installs a tracer provider (`themis.telemetry.tracing`); until then
each is a no-op.
"""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Iterator, Mapping

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.util import types as attribute_types

from themis.services.sandbox_worker import span_failure

# How many of a thing a step handled, where the number explains the step's time.
FILE_SETS_COUNT = 'themis.sandbox.file_sets.count'
FILES_COUNT = 'themis.sandbox.files.count'
REFS_COUNT = 'themis.sandbox.refs.count'
# What one launch printed, stdout and stderr together, in bytes of UTF-8.
LAUNCH_OUTPUT_SIZE = 'themis.sandbox.launch.output.size'
EXIT_CODE = 'process.exit.code'
# Seconds, as the guest program of a tool call measured them.
GUEST_STARTUP_DURATION = 'themis.guest.startup.duration'
GUEST_RUN_DURATION = 'themis.guest.run.duration'

_TRACER = trace.get_tracer(__name__)

_OPERATION_NAME = 'gen_ai.operation.name'
_TOOL_NAME = 'gen_ai.tool.name'
_CONVERSATION_ID = 'gen_ai.conversation.id'
# No convention names a tool result that the model is given as an error, so this name is the worker's own.
_RESULT_IS_ERROR = 'themis.tool.result.is_error'
_EXECUTE_TOOL = 'execute_tool'
# The members of the timings a guest program returns beside its result (`guest/file_tool.py`, `guest/shell.py`).
_STARTUP_S = 'startup_s'
_RUN_S = 'run_s'

_logger = logging.getLogger(__name__)


def record_exit_status(status: int) -> None:
    """Record ``status``, the exit status of the command a tool call ran, on the span of the call in progress."""
    trace.get_current_span().set_attribute(EXIT_CODE, status)


def _seconds(value: object) -> float | None:
    """``value`` as a duration in seconds, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:  # an integer JSON can carry and no float can
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def record_guest_timings(tool_name: str, timings: object) -> None:
    """Record the timings a guest program returned beside its result, on the span of the call in progress.

    The timings describe the call and are no part of its result, so a reply without them, or with timings that are
    not two durations, leaves the call as it is: the span carries neither duration and the worker's log says why.

    Args:
        tool_name: The tool the agent called, for the log.
        timings: The reply's ``timings`` member as parsed from JSON, or None when the reply has none.
    """
    if not isinstance(timings, dict) or set(timings) != {_STARTUP_S, _RUN_S}:
        _logger.warning('%s: the guest replied without the timings of its start and its run', tool_name)
        return
    startup, run = _seconds(timings[_STARTUP_S]), _seconds(timings[_RUN_S])
    if startup is None or run is None:
        _logger.warning('%s: the guest replied with timings that are not durations', tool_name)
        return
    span = trace.get_current_span()
    span.set_attribute(GUEST_STARTUP_DURATION, startup)
    span.set_attribute(GUEST_RUN_DURATION, run)


@contextlib.contextmanager
def _span(
    name: str,
    attributes: Mapping[str, attribute_types.AttributeValue],
    *,
    kind: trace.SpanKind = trace.SpanKind.INTERNAL,
    parent: otel_context.Context | None = None,
) -> Iterator[trace.Span]:
    """A span over the block, which an exception out of the block marks failed.

    The span is a child of the span that ``parent`` holds, or of the one in progress where there is no ``parent``.
    """
    # OpenTelemetry's default recording puts an exception's message on the span, and it can quote the workspace; it
    # also misses a cancellation and the close of a generator.
    with _TRACER.start_as_current_span(
        name, context=parent, kind=kind, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except BaseException as exc:
            span_failure.mark_failed(span, span_failure.type_name(exc))
            raise


@contextlib.contextmanager
def session(session_id: str) -> Iterator[trace.Span]:
    """The span everything the worker does for `session_id` is under; an exception out of it marks it failed."""
    with _span('sandbox session', {_CONVERSATION_ID: session_id}) as span:
        yield span


@contextlib.contextmanager
def step(
    name: str,
    attributes: Mapping[str, attribute_types.AttributeValue] | None = None,
    *,
    kind: trace.SpanKind = trace.SpanKind.INTERNAL,
    parent: otel_context.Context | None = None,
) -> Iterator[trace.Span]:
    """A span over one piece of the worker's own work, which an exception out of the block marks failed.

    The span is a child of the one in progress where the block starts, on a thread as on the event loop, and is the
    one in progress inside the block.

    Args:
        name: The span's name, one of a small fixed set such as ``<component>.<operation>``: never an id and
            never the session's data.
        attributes: What is known of the step before it starts. The block sets the rest on the span it is given.
        kind: The span's kind: ``CLIENT`` for a request to another service.
        parent: The context that holds the span the step belongs under, for a step on a thread that has no span
            in progress, as a thread of the harness's hatch has none.
    """
    with _span(name, {} if attributes is None else attributes, kind=kind, parent=parent) as span:
        yield span


@contextlib.contextmanager
def tool_call(name: str, parent: otel_context.Context) -> Iterator[trace.Span]:
    """The span of one call of the tool `name`, which is the span in progress inside the block.

    Args:
        name: The tool's name, one of the worker's six.
        parent: The context that holds the span the call belongs under: the harness's span for the call where
            the harness sent one, and the session's span otherwise.
    """
    attributes = {_OPERATION_NAME: _EXECUTE_TOOL, _TOOL_NAME: name}
    with _span(f'{_EXECUTE_TOOL} {name}', attributes, parent=parent) as span:
        yield span


def mark_result_is_error(span: trace.Span) -> None:
    """Record on a tool call's `span` that the model is given the call's result as an error."""
    span.set_attribute(_RESULT_IS_ERROR, True)
