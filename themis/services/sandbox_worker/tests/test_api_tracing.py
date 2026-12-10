"""Each request the worker's Anthropic client makes is a span carrying its method, route and status, and no data.

The client is the SDK's own, built as the worker builds it, over a transport that answers in this process: the
requests are the ones the SDK's resources make, retries and streamed responses included.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine

import anthropic
import httpx2
import pytest
from anthropic.lib import environments
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.clients.work_queue import client as work_queue_mod
from themis.services.sandbox_worker import api_tracing, tool_tracing

_SESSION = 'sesn_test0001'
_ENVIRONMENT = 'env_test0001'
_WORK = 'work_test0001'
_SKILL = 'skill_test0001'
_VERSION = '1700000000000001'
_CREDENTIAL = 'the-environment-key'
_BODY = 'variant c.1A>G in a tool result'
# What no span may show: every id a path holds, the credential, a body, and a header's value.
_NEVER_SHOWN = (_SESSION, _ENVIRONMENT, _WORK, _SKILL, _VERSION, _CREDENTIAL, _BODY, environments.MANAGED_AGENTS_BETA)

_Handler = Callable[[httpx2.Request], httpx2.Response]
_Call = Callable[[anthropic.AsyncAnthropic], Coroutine[object, object, None]]


async def _body() -> AsyncIterator[bytes]:
    yield json.dumps({'data': [], 'note': _BODY}).encode()


def _ok(_request: httpx2.Request) -> httpx2.Response:
    # A body that arrives, as one off the network does: a response built from bytes would already be read.
    return httpx2.Response(200, headers={'content-type': 'application/json'}, content=_body())


def _client(handler: _Handler, *, max_retries: int = 0) -> anthropic.AsyncAnthropic:
    """A client with what the worker gives its own (`worker._serve`), answered by ``handler``."""
    return anthropic.AsyncAnthropic(
        auth_token=_CREDENTIAL,
        default_headers={'anthropic-beta': environments.MANAGED_AGENTS_BETA},
        middleware=[api_tracing.traced_request],
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        max_retries=max_retries,
    )


async def _retrieve(client: anthropic.AsyncAnthropic) -> None:
    await client.beta.sessions.retrieve(_SESSION)


async def _post_result(client: anthropic.AsyncAnthropic) -> None:
    await client.beta.sessions.events.send(
        _SESSION,
        events=[
            {
                'type': 'user.custom_tool_result',
                'custom_tool_use_id': 'sevt_test0001',
                'content': [{'type': 'text', 'text': _BODY}],
            }
        ],
    )


async def _list_events(client: anthropic.AsyncAnthropic) -> None:
    assert [event async for event in client.beta.sessions.events.list(_SESSION)] == []


async def _heartbeat(client: anthropic.AsyncAnthropic) -> None:
    await client.beta.environments.work.heartbeat(_WORK, environment_id=_ENVIRONMENT)


async def _ack(client: anthropic.AsyncAnthropic) -> None:
    await work_queue_mod.AnthropicWorkQueue(client, environment_id=_ENVIRONMENT).ack(_WORK)


async def _stop(client: anthropic.AsyncAnthropic) -> None:
    await work_queue_mod.AnthropicWorkQueue(client, environment_id=_ENVIRONMENT).stop(_WORK)


async def _skill_versions(client: anthropic.AsyncAnthropic) -> None:
    assert [version async for version in client.beta.skills.versions.list(_SKILL)] == []


async def _skill_version(client: anthropic.AsyncAnthropic) -> None:
    await client.beta.skills.versions.retrieve(_VERSION, skill_id=_SKILL)


async def _skill_download(client: anthropic.AsyncAnthropic) -> None:
    async with client.beta.skills.versions.with_streaming_response.download(_VERSION, skill_id=_SKILL) as response:
        assert _BODY.encode() in await response.read()


def _shown(span: sdk_trace.ReadableSpan) -> str:
    """Everything a reader of the trace is shown of ``span``."""
    return repr((span.name, dict(span.attributes or {}), span.status.description, span.events, span.links))


@pytest.mark.parametrize(
    ('call', 'name', 'streamed'),
    [
        (_retrieve, 'GET /v1/sessions/{id}', False),
        (_post_result, 'POST /v1/sessions/{id}/events', False),
        (_list_events, 'GET /v1/sessions/{id}/events', False),
        (_heartbeat, 'POST /v1/environments/{id}/work/{id}/heartbeat', False),
        (_ack, 'POST /v1/environments/{id}/work/{id}/ack', False),
        (_stop, 'POST /v1/environments/{id}/work/{id}/stop', False),
        (_skill_versions, 'GET /v1/skills/{id}/versions', False),
        (_skill_version, 'GET /v1/skills/{id}/versions/{id}', False),
        (_skill_download, 'GET /v1/skills/{id}/versions/{id}/content', True),
    ],
    ids=lambda value: value.__name__.strip('_') if callable(value) else '',
)
def test_a_request_is_a_client_span_named_for_its_method_and_route_that_shows_no_data(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, call: _Call, name: str, streamed: bool
) -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return _ok(request)

    asyncio.run(call(_client(handler)))

    # The request held what the span must not: an id in its path and the credential in a header.
    (request,) = sent
    assert any(never in str(request.url) for never in _NEVER_SHOWN)
    assert _CREDENTIAL in request.headers['authorization']
    (span,) = recorded_spans.get_finished_spans()
    assert span.name == name
    assert span.kind is trace.SpanKind.CLIENT
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes is not None
    expected = {api_tracing.METHOD, api_tracing.ROUTE, api_tracing.STATUS_CODE}
    assert set(span.attributes) == expected | ({api_tracing.STREAMED} if streamed else set())
    assert f'{span.attributes[api_tracing.METHOD]} {span.attributes[api_tracing.ROUTE]}' == name
    assert span.attributes[api_tracing.STATUS_CODE] == 200
    assert not any(never in _shown(span) for never in _NEVER_SHOWN)


def test_a_request_is_a_child_of_the_span_in_progress(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def retrieve() -> None:
        with tool_tracing.session('sesn_1'):
            await _retrieve(_client(_ok))

    asyncio.run(retrieve())

    request, session = sorted(recorded_spans.get_finished_spans(), key=lambda span: span.name)
    assert session.name == 'sandbox session'
    assert request.parent is not None
    assert session.context is not None
    assert request.parent.span_id == session.context.span_id


def test_a_copy_of_the_client_under_another_credential_makes_its_requests_spans_too(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The SDK's session loop sends through copies of the worker's client, each under the work item's credential."""
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return _ok(request)

    client = _client(handler)

    async def through_copies() -> None:
        await _heartbeat(client.copy(auth_token='the-sessions-token'))
        await _post_result(client.with_options(default_headers={'x-stainless-helper': 'session-tool-runner'}))

    asyncio.run(through_copies())

    assert 'the-sessions-token' in sent[0].headers['authorization']
    names = sorted(span.name for span in recorded_spans.get_finished_spans())
    assert names == ['POST /v1/environments/{id}/work/{id}/heartbeat', 'POST /v1/sessions/{id}/events']
    assert 'the-sessions-token' not in repr([_shown(span) for span in recorded_spans.get_finished_spans()])


def test_a_response_with_an_error_status_marks_its_span_failed_under_the_status(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={'type': 'error', 'error': {'type': 'not_found_error', 'message': _BODY}})

    with pytest.raises(anthropic.NotFoundError):
        asyncio.run(_retrieve(_client(handler)))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert span.attributes[api_tracing.STATUS_CODE] == 404
    assert span.attributes['error.type'] == '404'
    assert not span.events
    assert not any(never in _shown(span) for never in _NEVER_SHOWN)


@pytest.mark.parametrize(
    ('failure', 'raised'),
    [
        (httpx2.ConnectError(f'no route to {_BODY}'), anthropic.APIConnectionError),
        (httpx2.ReadTimeout(f'no answer about {_BODY}'), anthropic.APITimeoutError),
    ],
    ids=['no connection', 'no answer in time'],
)
def test_a_request_that_got_no_response_marks_its_span_failed_under_the_error_type(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, failure: Exception, raised: type[Exception]
) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise failure

    with pytest.raises(raised):
        asyncio.run(_post_result(_client(handler)))

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes is not None
    assert set(span.attributes) == {api_tracing.METHOD, api_tracing.ROUTE, 'error.type'}
    assert span.attributes['error.type'] == f'{raised.__module__}.{raised.__qualname__}'
    assert not span.events
    assert not any(never in _shown(span) for never in _NEVER_SHOWN)


def test_a_retried_request_is_a_span_for_each_attempt_and_the_later_one_says_which_it_is(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """A slow call that was one 503 and a retry reads as two spans with the SDK's wait between them."""
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        if len(sent) == 1:
            return httpx2.Response(503, headers={'retry-after-ms': '1'}, json={'type': 'error'})
        return _ok(request)

    asyncio.run(_post_result(_client(handler, max_retries=2)))

    first, second = sorted(recorded_spans.get_finished_spans(), key=lambda span: span.start_time or 0)
    assert first.name == second.name == 'POST /v1/sessions/{id}/events'
    assert first.attributes is not None
    assert second.attributes is not None
    assert first.status.status_code is trace.StatusCode.ERROR
    assert first.attributes[api_tracing.STATUS_CODE] == 503
    assert first.attributes['error.type'] == '503'
    assert api_tracing.RESEND_COUNT not in first.attributes
    assert second.status.status_code is trace.StatusCode.UNSET
    assert second.attributes[api_tracing.STATUS_CODE] == 200
    # The count the span carries is the one the SDK tells the API in the retry's own header.
    assert second.attributes[api_tracing.RESEND_COUNT] == 1
    assert [request.headers['x-stainless-retry-count'] for request in sent] == ['0', '1']
    assert first.end_time is not None
    assert second.start_time is not None
    assert first.end_time <= second.start_time


def test_the_event_streams_span_ends_once_the_stream_is_attached_and_not_when_it_closes(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """The stream stays open for the length of a session, and its span must not."""

    async def attach() -> list[sdk_trace.ReadableSpan]:
        never = asyncio.Event()

        async def events() -> AsyncIterator[bytes]:
            yield b'event: message\ndata: {"type": "session.status_running"}\n\n'
            await never.wait()

        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=events())

        stream = await _client(handler).beta.sessions.events.stream(_SESSION)
        try:
            return list(recorded_spans.get_finished_spans())
        finally:
            await stream.close()

    (span,) = asyncio.run(attach())

    assert span.name == 'GET /v1/sessions/{id}/events/stream'
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes is not None
    assert span.attributes[api_tracing.STATUS_CODE] == 200
    assert span.attributes[api_tracing.STREAMED] is True
    assert not any(never in _shown(span) for never in _NEVER_SHOWN)


@pytest.mark.parametrize(
    ('url', 'route'),
    [
        (f'/v1/sessions/{_SESSION}/events?beta=true', '/v1/sessions/{id}/events'),
        (f'/v1/environments/{_ENVIRONMENT}/work/poll?beta=true', '/v1/environments/{id}/work/poll'),
        (f'https://api.example/v1/sessions/{_SESSION}?beta=true&after={_WORK}', '/v1/sessions/{id}'),
        (f'/v1/sessions/{_SESSION}#{_WORK}', '/v1/sessions/{id}'),
        # A resource this module does not know: the route says less, and still shows no id.
        (f'/v1/vaults/{_SESSION}/credentials/{_WORK}', '/v1/{id}/{id}/{id}/{id}'),
        ('', '/'),
    ],
    ids=['a path', 'a word after an id', 'an absolute url', 'a fragment', 'an unknown resource', 'empty'],
)
def test_a_route_keeps_the_apis_own_words_and_replaces_every_other_part(url: str, route: str) -> None:
    assert api_tracing.route(url) == route
