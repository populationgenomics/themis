"""The token a launch carries to the file channel's server: what is written for a span, and what is read back.

The trace and span ids are the ones of the W3C Trace Context examples, so a token here is written out in full and
is no product of the code that it tests.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.sdk import resources
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward

from themis.services.sandbox_worker import launch_token
from themis.telemetry import tracing

_TRACE_ID = 0x4BF92F3577B34DA6A3CE929D0E0E4736
_SPAN_ID = 0x00F067AA0BA902B7
_TRACEPARENT = b'00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'
_PREFIX = b'themis-launch-1 '
# A trace id that the pipeline's sampler drops at a ratio of one half: its low 64 bits are not under half of 2^64.
_DROPPED_TRACE_ID = 0x4BF92F3577B34DA68000000000000000


@contextlib.contextmanager
def _in_progress(flags: int, *, trace_id: int = _TRACE_ID) -> Iterator[None]:
    """Have a span of the context `trace_id`, `_SPAN_ID` and `flags` in progress for the block."""
    context = trace.SpanContext(trace_id, _SPAN_ID, is_remote=False, trace_flags=trace.TraceFlags(flags))
    with trace.use_span(trace.NonRecordingSpan(context)):
        yield


@pytest.mark.parametrize(
    ('flags', 'token'),
    [
        (0x01, b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'),
        (0x00, b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00'),
    ],
    ids=['a span of a recorded trace', 'a span of a trace that is not recorded'],
)
def test_the_token_of_a_span_in_progress_is_the_prefix_and_the_spans_traceparent(flags: int, token: bytes) -> None:
    with _in_progress(flags):
        assert launch_token.of_span_in_progress() == token


@pytest.mark.parametrize('flags', [0x01, 0x00], ids=['recorded', 'not recorded'])
def test_a_token_of_the_traced_form_is_read_back_as_the_context_it_was_written_for(flags: int) -> None:
    with _in_progress(flags):
        token = launch_token.of_span_in_progress()

    read = launch_token.decoded(token)

    assert read.form is launch_token.Form.TRACED
    assert read.parent is not None
    assert (read.parent.trace_id, read.parent.span_id, int(read.parent.trace_flags)) == (_TRACE_ID, _SPAN_ID, flags)
    # The span is one of the process that wrote the token.
    assert read.parent.is_remote


def test_the_token_of_a_span_that_the_tracer_started_is_read_back_as_that_spans_context(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    del recorded_spans
    with trace.get_tracer(__name__).start_as_current_span('sandbox.launch') as span:
        token = launch_token.of_span_in_progress()
    written = span.get_span_context()

    read = launch_token.decoded(token).parent

    assert read is not None
    assert (read.trace_id, read.span_id, read.trace_flags) == (written.trace_id, written.span_id, written.trace_flags)


def test_a_span_whose_trace_the_pipelines_sampler_drops_still_gives_the_token_of_its_trace() -> None:
    provider = tracing.tracer_provider(resource=resources.Resource.get_empty(), sample_ratio=0.5)
    with _in_progress(0x01, trace_id=_DROPPED_TRACE_ID):
        dropped = provider.get_tracer(__name__).start_span('sandbox.launch')
    assert not dropped.is_recording()

    with trace.use_span(dropped):
        read = launch_token.decoded(launch_token.of_span_in_progress())

    # The reader's sampler decides from the trace id, as the writer's did, so the token has to carry it.
    assert read.form is launch_token.Form.TRACED
    assert read.parent is not None
    assert read.parent.trace_id == _DROPPED_TRACE_ID
    assert read.parent.span_id == dropped.get_span_context().span_id
    assert not read.parent.trace_flags.sampled


def test_a_launch_with_no_span_in_progress_gets_the_untraced_token() -> None:
    with trace.use_span(trace.INVALID_SPAN):
        assert launch_token.of_span_in_progress() == b'themis-launch-1 untraced'


def test_a_span_of_a_process_without_a_tracer_provider_gives_the_untraced_token() -> None:
    # What the API's tracer hands out while no provider is installed, as at a sample ratio of 0.
    with trace.NoOpTracer().start_as_current_span('sandbox.launch'):
        assert launch_token.of_span_in_progress() == b'themis-launch-1 untraced'


def test_a_span_of_a_process_without_a_tracer_provider_gives_the_token_of_the_trace_it_was_started_under() -> None:
    with _in_progress(0x01), trace.NoOpTracer().start_as_current_span('sandbox.launch'):
        assert launch_token.of_span_in_progress() == _PREFIX + _TRACEPARENT


def test_the_untraced_token_is_read_back_as_that_form_without_a_parent() -> None:
    assert launch_token.decoded(b'themis-launch-1 untraced') == launch_token.LaunchToken(
        launch_token.Form.UNTRACED, None
    )


def test_the_empty_token_is_read_as_its_own_form_without_a_parent() -> None:
    assert launch_token.decoded(b'') == launch_token.LaunchToken(launch_token.Form.EMPTY, None)


def test_a_token_is_read_as_the_context_it_states_whatever_span_is_in_progress_where_it_is_read() -> None:
    with _in_progress(0x01, trace_id=_DROPPED_TRACE_ID):
        read = launch_token.decoded(_PREFIX + _TRACEPARENT)
    assert read.parent is not None
    assert read.parent.trace_id == _TRACE_ID


def test_a_token_that_states_no_valid_context_is_malformed_also_where_a_span_is_in_progress() -> None:
    with _in_progress(0x01), pytest.raises(launch_token.MalformedTokenError):
        launch_token.decoded(_PREFIX + b'00-00000000000000000000000000000000-00f067aa0ba902b7-01')


def test_both_forms_that_are_written_fit_what_postern_takes_for_a_launch() -> None:
    with _in_progress(0x01):
        traced = launch_token.of_span_in_progress()
    with trace.use_span(trace.INVALID_SPAN):
        untraced = launch_token.of_span_in_progress()
    assert max(len(traced), len(untraced)) <= forward.MAX_TOKEN


_MALFORMED = {
    'no prefix': _TRACEPARENT,
    'the prefix alone': _PREFIX,
    'the prefix without its space': b'themis-launch-1' + _TRACEPARENT,
    'another version of the prefix': b'themis-launch-2 ' + _TRACEPARENT,
    'a prefix in capitals': b'THEMIS-LAUNCH-1 ' + _TRACEPARENT,
    'bytes before the prefix': b' ' + _PREFIX + _TRACEPARENT,
    'untraced with a byte after it': b'themis-launch-1 untraced ',
    'untraced in capitals': b'themis-launch-1 UNTRACED',
    'another word': b'themis-launch-1 traced',
    'a traceparent cut short': _PREFIX + _TRACEPARENT[:-1],
    'a trace id in capitals': _PREFIX + b'00-4BF92F3577B34DA6A3CE929D0E0E4736-00f067aa0ba902b7-01',
    'a trace id that is no hex': _PREFIX + b'00-4bf92f3577b34da6a3ce929d0e0e473g-00f067aa0ba902b7-01',
    'a trace id of zeros': _PREFIX + b'00-00000000000000000000000000000000-00f067aa0ba902b7-01',
    'a span id of zeros': _PREFIX + b'00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01',
    'the version that is not valid': _PREFIX + b'ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
    'a later version': _PREFIX + b'01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',
    'a later version with more fields': _PREFIX + b'01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01-more',
    'a field after the flags': _PREFIX + _TRACEPARENT + b'-more',
    'a byte after the traceparent': _PREFIX + _TRACEPARENT + b'x',
    'a space after the traceparent': _PREFIX + _TRACEPARENT + b' ',
    'a line end after the traceparent': _PREFIX + _TRACEPARENT + b'\n',
    'a space before the traceparent': _PREFIX + b' ' + _TRACEPARENT,
    'a tab before the traceparent': _PREFIX + b'\t' + _TRACEPARENT,
    'two traceparents': _PREFIX + _TRACEPARENT + b',' + _TRACEPARENT,
    'a byte that is no ASCII': _PREFIX + _TRACEPARENT[:-1] + b'\xb9',
    'a byte that is no ASCII inside a whole traceparent': _PREFIX + _TRACEPARENT[:-1] + b'\xff' + _TRACEPARENT[-1:],
    'bytes that are no text': _PREFIX + bytes(range(128, 183)),
    'a zero byte after the traceparent': _PREFIX + _TRACEPARENT + b'\x00',
    'one byte longer than a launch token may be': (_PREFIX + _TRACEPARENT).ljust(forward.MAX_TOKEN + 1, b'0'),
}


@pytest.mark.parametrize('token', _MALFORMED.values(), ids=_MALFORMED.keys())
def test_a_token_outside_the_three_forms_is_malformed(token: bytes) -> None:
    with pytest.raises(launch_token.MalformedTokenError):
        launch_token.decoded(token)


@pytest.mark.parametrize(
    'token',
    [b'themis-launch-1 hunter2-is-a-secret', b'hunter2-is-a-secret', _PREFIX + b'hunter2\xff\xfe'],
    ids=['after the prefix', 'without the prefix', 'with bytes that are no text'],
)
def test_what_a_malformed_token_raises_states_its_length_and_none_of_its_bytes(token: bytes) -> None:
    with pytest.raises(launch_token.MalformedTokenError) as raised:
        launch_token.decoded(token)
    error = raised.value
    assert error.length == len(token)
    assert str(len(token)) in str(error)
    told = f'{error} {error!r} {error.args!r}'
    assert 'hunter2' not in told
    # No error of the decoding is chained to it, which would hold the bytes it failed at.
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize(
    ('form', 'parent'),
    [
        (launch_token.Form.TRACED, None),
        (launch_token.Form.UNTRACED, trace.SpanContext(_TRACE_ID, _SPAN_ID, is_remote=True)),
        (launch_token.Form.EMPTY, trace.SpanContext(_TRACE_ID, _SPAN_ID, is_remote=True)),
    ],
    ids=['traced without a parent', 'untraced with a parent', 'empty with a parent'],
)
def test_a_read_token_has_a_parent_exactly_where_it_is_traced(
    form: launch_token.Form, parent: trace.SpanContext | None
) -> None:
    with pytest.raises(ValueError, match='parent'):
        launch_token.LaunchToken(form, parent)
