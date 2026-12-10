"""The token a launch carries to the server of its forwarded port: which trace the launch belongs to.

postern hands each launch's listener to the handler of a port forward together with a token that the launch was
given (`postern.forward.Handoff.token`), and neither reads it nor checks it. `of_span_in_progress` is the token
for a launch that starts where it is called, and `decoded` reads a token back on the handler's side, so that what
a handler records of a launch can be a child of the span the launch started under. Both sides use this module,
and a token has one of three forms:

- ``themis-launch-1 `` and the W3C ``traceparent`` of the span in progress, as OpenTelemetry's propagator writes
  it: 55 bytes of ASCII. The trace state is not carried.
- ``themis-launch-1 untraced``, where there is no trace to belong to.
- No bytes at all, which is what postern hands over for a launch that was given no token, as its own verification
  of a sandbox with forwards is.

What decides between the first two is whether the span in progress has a valid span context
(`trace.SpanContext.is_valid`). Where no span is in progress there is none. A process without a tracer provider
gives each span the context of the span it starts under, so there the token is untraced unless a span of another
process's trace was attached to the context.

A span in progress whose trace is not recorded still has a trace id, and its token carries its ``traceparent``
like any other. The trace pipeline decides from the trace id alone and never from the sampled flag
(`themis.telemetry.tracing`), so a reader of the token at the same sample ratio comes to the same decision for the
launch as the writer came to for its trace.

The token names a launch and proves nothing: anything that can reach the handler's control socket can send any
token. A token outside the three forms is a defect of the code that wrote it.
"""

from __future__ import annotations

import dataclasses
import enum

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace.propagation import tracecontext

_PREFIX = b'themis-launch-1 '
_UNTRACED = _PREFIX + b'untraced'
# The name the propagator writes a span's context under and reads it from.
_TRACEPARENT = 'traceparent'
_PROPAGATOR = tracecontext.TraceContextTextMapPropagator()


class Form(enum.Enum):
    """Which of its three forms a launch token has."""

    TRACED = enum.auto()
    UNTRACED = enum.auto()
    EMPTY = enum.auto()


class MalformedTokenError(ValueError):
    """A launch token has none of the three forms.

    The message states the token's length and none of its bytes.

    Attributes:
        length: How many bytes the token has.
    """

    def __init__(self, length: int) -> None:
        super().__init__(f'a launch token of {length} bytes has none of the forms of a launch token')
        self.length = length


@dataclasses.dataclass(frozen=True)
class LaunchToken:
    """A launch token as read.

    Attributes:
        form: Which of the three forms the token has.
        parent: The context of the span that was in progress where the launch started, marked as one of another
            process (`trace.SpanContext.is_remote`), for a token of the traced form; `None` for the other two.
    """

    form: Form
    parent: trace.SpanContext | None

    def __post_init__(self) -> None:
        if (self.form is Form.TRACED) != (self.parent is not None):
            raise ValueError('a launch token has a parent exactly where it has the traced form')


def of_span_in_progress() -> bytes:
    """The token for a launch that starts here: traced where the span in progress has a valid context, else untraced."""
    traceparent = _traceparent(otel_context.get_current())
    return _UNTRACED if traceparent is None else _PREFIX + traceparent.encode('ascii')


def decoded(token: bytes) -> LaunchToken:
    """Read a launch token.

    Raises:
        MalformedTokenError: `token` has none of the three forms: it lacks the prefix, or what follows the prefix
            is not ``untraced`` and not a ``traceparent`` as `of_span_in_progress` writes one. Every token longer
            than a launch's may be (`postern.forward.MAX_TOKEN`) is among them.
    """
    if not token:
        return LaunchToken(Form.EMPTY, None)
    if token == _UNTRACED:
        return LaunchToken(Form.UNTRACED, None)
    if not token.startswith(_PREFIX) or not token.isascii():
        raise MalformedTokenError(len(token))
    stated = token.removeprefix(_PREFIX).decode('ascii')
    read = _PROPAGATOR.extract({_TRACEPARENT: stated}, otel_context.Context())
    # The propagator also reads a `traceparent` with white space around it and one of a later version, which may
    # be longer. Neither is the form it writes, so a token is read only where writing it again gives its bytes.
    # What the propagator does not read leaves `read` without a span, which has no `traceparent` to write.
    if _traceparent(read) != stated:
        raise MalformedTokenError(len(token))
    return LaunchToken(Form.TRACED, trace.get_current_span(read).get_span_context())


def _traceparent(context: otel_context.Context) -> str | None:
    """The `traceparent` of the span that `context` holds, or `None` where it holds none with a valid context."""
    if not trace.get_current_span(context).get_span_context().is_valid:
        return None
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier, context)
    return carrier[_TRACEPARENT]
