"""A span for each request the worker's Anthropic client makes, read in the session's trace.

`traced_request` is a middleware of the SDK's client, which runs it once for every attempt at a request, inside the
SDK's retry loop. The client the worker builds carries it, and so does every copy the SDK's session loop makes of
that client, so the spans cover what the worker sends itself, the work item's acknowledgement and its stop on a
verdict, and what the SDK sends for the session: the session's retrieval, each skill's version and download, the
attachment to the event stream and the list of earlier events that follows it, each posted tool result, each
heartbeat of the lease, and the work item's stop when the session ends.

A span carries the request's method, its route, the response's status and, for a retry, how many attempts came
before it. It never carries a header, a body or a credential, and the route holds no id: every part of the path
that is not one of the API's own words is replaced (`route`).

A span ends when the SDK has the response. For most requests that is the whole response. For one the SDK reads as
it arrives, the event stream or a skill's archive, it is the response's status and headers: the span of the event
stream's request is the time it took to attach, and is marked as streamed. The span that lasts as long as the
stream's connection is its parent (`event_stream_tracing`).

A response with an error status marks its span failed under the status, and a request that got no response under
the type of the SDK's error, or of the cancellation when the SDK gave the request up. The SDK waits between a
failed attempt and the next one, and that wait is the gap between their two spans.
"""

from __future__ import annotations

import anthropic
from opentelemetry import trace

from themis.services.sandbox_worker import span_failure, tool_tracing

# OpenTelemetry's HTTP conventions; `url.template` is their name for a client's low-cardinality route.
METHOD = 'http.request.method'
ROUTE = 'url.template'
STATUS_CODE = 'http.response.status_code'
RESEND_COUNT = 'http.request.resend_count'
# Set on the span of a response whose body the SDK had not read when the span ended.
STREAMED = 'themis.http.response.streamed'

_ID = '{id}'
# The words the API's own paths are made of, for the requests a worker's client and the work queue's make.
_ROUTE_WORDS = frozenset(
    {
        'v1',
        'sessions',
        'events',
        'stream',
        'environments',
        'work',
        'poll',
        'ack',
        'heartbeat',
        'stop',
        'skills',
        'versions',
        'content',
    }
)
_FIRST_ERROR_STATUS = 400


def route(url: str) -> str:
    """The path of `url` with every part that is not one of the API's own words replaced by a placeholder.

    A word the list does not know is replaced too, so a path this module has not seen loses detail and never
    shows an id. The query is dropped.

    Args:
        url: A request's URL as the SDK holds it: a path, with or without a query, or an absolute URL.
    """
    path = url.partition('?')[0].partition('#')[0]
    if '://' in path:
        path = path.partition('://')[2].partition('/')[2]
    parts = [part if part in _ROUTE_WORDS else _ID for part in path.split('/') if part]
    return '/' + '/'.join(parts)


async def traced_request(
    request: anthropic.APIRequest, call_next: anthropic.AsyncCallNext
) -> anthropic.AsyncAPIResponse[object]:
    """Make one attempt at `request` inside a span named for its method and route."""
    method = request.method.upper()
    template = route(request.url)
    attributes: dict[str, str | int] = {METHOD: method, ROUTE: template}
    if request.retries_taken:
        attributes[RESEND_COUNT] = request.retries_taken
    with tool_tracing.step(f'{method} {template}', attributes, kind=trace.SpanKind.CLIENT) as span:
        response = await call_next(request)
        span.set_attribute(STATUS_CODE, response.status_code)
        if not response.is_closed:
            span.set_attribute(STREAMED, True)
        if response.status_code >= _FIRST_ERROR_STATUS:
            span_failure.mark_failed(span, str(response.status_code))
        return response
