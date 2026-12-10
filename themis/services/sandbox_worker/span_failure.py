"""How a span of the worker says that its work failed: an error status, and the type of the error.

`mark_failed` puts both on a span, under OpenTelemetry's ``error.type``, and `type_name` is the form the type of an
exception has there. A span states the type of an error and never its message, which can hold a session's working
data, a path or an address.

The module imports OpenTelemetry's API and nothing else, so a process that loads nothing of the Anthropic SDK, as
the file channel's handler is (`launch_serving`), marks its spans as the worker's tracing modules mark theirs.
"""

from __future__ import annotations

from opentelemetry import trace

_ERROR_TYPE = 'error.type'


def mark_failed(span: trace.Span, error_type: str) -> None:
    """Record that the work `span` covers failed, as `error_type`, without raising out of it."""
    span.set_attribute(_ERROR_TYPE, error_type)
    span.set_status(trace.StatusCode.ERROR)


def type_name(exc: BaseException) -> str:
    """The type of `exc` as a span names it: its module and its qualified name, and nothing of its message."""
    return f'{type(exc).__module__}.{type(exc).__qualname__}'
