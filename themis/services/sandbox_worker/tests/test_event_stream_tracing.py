"""Each connection of the session's event stream is a span that says how it ended and how long it had been silent.

The client is the SDK's own, built as the worker builds it, and the stream is read through the SDK's own resource.
Most tests answer it from a transport in this process, whose body moves the test's clock on between its chunks; the
ones about a real reset connect to a loopback server. A test of what the SDK is given reads the same stream with
the worker's middleware and without it.
"""

from __future__ import annotations

import asyncio
import datetime
import errno
import gzip
import itertools
import json
import logging
import ssl
import traceback
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import override

import anthropic
import anyio
import httpx2
import pytest
from anthropic.lib import environments
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import api_tracing, event_stream_tracing, tool_tracing
from themis.services.sandbox_worker.tests import loopback_event_stream

_SESSION = 'sesn_test0001'
_CREDENTIAL = 'the-environment-key'
_BODY = 'variant c.1A>G in a tool result'
# What no span may show: the id the path holds, the credential, and what a body or an exception's message says.
_NEVER_SHOWN = (_SESSION, _CREDENTIAL, _BODY)

_Handler = Callable[[httpx2.Request], httpx2.Response]
_Call = Callable[[anthropic.AsyncAnthropic], Coroutine[object, object, None]]


def _event(kind: str, event_id: str) -> bytes:
    return f'event: {kind}\ndata: {json.dumps({"type": kind, "id": event_id, "note": _BODY})}\n\n'.encode()


_CONNECTED = b':  connected\n\n'
_KEEPALIVE = b': keepalive\n\n'
_PING = b'event: ping\ndata: {"type": "ping"}\n\n'
_RUNNING = _event('session.status_running', 'sevt_running')
_IDLE = _event('session.status_idle', 'sevt_idle')


class _Clock:
    """The seconds that have passed, which only a test moves on.

    Attributes:
        now: The seconds.
        broken: Whether reading the clock raises.
    """

    def __init__(self) -> None:
        self.now = 500.0
        self.broken = False

    def __call__(self) -> float:
        if self.broken:
            raise RuntimeError('the clock cannot be read')
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _client(
    handler: _Handler,
    clock: Callable[[], float],
    *,
    max_retries: int = 0,
    traced: bool = True,
    further_in: Sequence[anthropic.MiddlewareInput] = (),
) -> anthropic.AsyncAnthropic:
    """A client with what the worker gives its own (`worker._serve`), answered by ``handler``.

    Args:
        handler: What answers each request in the place of a connection.
        clock: The clock of the connections' spans.
        max_retries: How often the SDK tries a failed request again.
        traced: Whether the client has the worker's middleware. Without it the client is the SDK's plain one.
        further_in: Middleware of the test's own, between the worker's and the HTTP client.
    """
    middleware = [event_stream_tracing.TracedEventStream(clock=clock), api_tracing.traced_request] if traced else []
    return anthropic.AsyncAnthropic(
        auth_token=_CREDENTIAL,
        default_headers={'anthropic-beta': environments.MANAGED_AGENTS_BETA},
        middleware=[*middleware, *further_in],
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        max_retries=max_retries,
    )


def _streaming(body: AsyncIterator[bytes]) -> _Handler:
    """Answers a request with an event stream whose body is ``body``."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=body)

    return handler


class _TransportStream(httpx2.AsyncByteStream):
    """A response's byte stream as a transport hands one to the HTTP client, which records how it was left.

    Attributes:
        left: What ended its use, in order: ``iteration ended`` when its iteration finished, raised or was closed,
            and ``closed`` when the stream was.
    """

    def __init__(self, body: AsyncIterator[bytes]) -> None:
        self._body = body
        self.left: list[str] = []

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._body:
                yield chunk
        finally:
            self.left.append('iteration ended')

    @override
    async def aclose(self) -> None:
        self.left.append('closed')


def _streaming_from(stream: httpx2.AsyncByteStream) -> _Handler:
    """Answers a request with an event stream whose body the HTTP client reads from ``stream``."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, stream=stream)

    return handler


def _reset() -> httpx2.ReadError:
    """What the HTTP client raises for a connection its peer reset, with the socket's error behind it."""
    try:
        try:
            raise ConnectionResetError(errno.ECONNRESET, f'reset while reading {_BODY}')
        except ConnectionResetError as cause:
            raise httpx2.ReadError(f'failed to read {_BODY}') from cause
    except httpx2.ReadError as error:
        return error


async def _read(client: anthropic.AsyncAnthropic) -> list[str]:
    """Attach to the session's event stream and read it to its end; the types of the events it delivered."""
    stream = await client.beta.sessions.events.stream(_SESSION)
    return [event.type async for event in stream]


async def _read_raw(client: anthropic.AsyncAnthropic, handed_on: list[bytes]) -> None:
    """Attach to the session's event stream and read its body below the SDK's decoder, chunk by chunk.

    Args:
        client: The client to read with.
        handed_on: Takes each chunk as the HTTP client hands it on, so that a read that raises leaves what came.
    """
    async with client.beta.sessions.events.with_streaming_response.stream(_SESSION) as response:
        async for chunk in response.http_response.aiter_raw():
            handed_on.append(chunk)


def _connection(recorded: in_memory_span_exporter.InMemorySpanExporter) -> sdk_trace.ReadableSpan:
    (span,) = (span for span in recorded.get_finished_spans() if span.name == event_stream_tracing.SPAN_NAME)
    assert span.attributes is not None
    return span


def _shown(span: sdk_trace.ReadableSpan) -> str:
    """Everything a reader of the trace is shown of ``span``."""
    return repr((span.name, dict(span.attributes or {}), span.status.description, span.events, span.links))


def test_a_stream_reset_after_a_silence_says_how_long_no_bytes_had_arrived(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.advance(7.0)
        yield _IDLE
        clock.advance(34.5)
        raise _reset()

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming(body()), clock)))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.ERROR.value
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(34.5)
    assert span.attributes[event_stream_tracing.LAST_READ_DURATION] == pytest.approx(34.5)
    assert span.attributes[event_stream_tracing.DURATION] == pytest.approx(41.5)


def test_a_read_that_raised_marks_the_span_failed_under_the_types_and_the_errno_behind_it(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise _reset()

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming(body()), _Clock())))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes['error.type'] == 'httpx2.ReadError'
    assert span.attributes[event_stream_tracing.ERROR_CHAIN] == 'httpx2.ReadError < builtins.ConnectionResetError'
    assert span.attributes[event_stream_tracing.ERROR_ERRNO] == errno.ECONNRESET
    assert not span.events


def _raised_while_handling() -> Exception:
    try:
        try:
            raise TimeoutError(errno.ETIMEDOUT, 'timed out')
        except TimeoutError:
            raise httpx2.ReadTimeout('') from None
    except httpx2.ReadTimeout:
        try:
            raise httpx2.ReadError('')
        except httpx2.ReadError as error:
            return error


def _raised_from_nothing() -> Exception:
    try:
        try:
            raise TimeoutError(errno.ETIMEDOUT, 'timed out')
        except TimeoutError:
            raise httpx2.ReadTimeout('') from None
    except httpx2.ReadTimeout as error:
        return error


def _raised_from_many() -> Exception:
    error: Exception = OSError(errno.EPIPE, 'the first of ten')
    for _ in range(9):
        try:
            raise ValueError from error
        except ValueError as next_error:
            error = next_error
    return error


@pytest.mark.parametrize(
    ('failure', 'chain'),
    [
        (_raised_while_handling(), 'httpx2.ReadError < httpx2.ReadTimeout'),
        (_raised_from_nothing(), 'httpx2.ReadTimeout'),
        (_raised_from_many(), ' < '.join([*['builtins.ValueError'] * 8, '...'])),
    ],
    ids=['raised while another was handled', 'raised from nothing', 'more causes than the span names'],
)
def test_the_chain_follows_a_cause_or_else_an_unsuppressed_context_and_says_where_it_was_cut(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, failure: Exception, chain: str
) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise failure

    with pytest.raises(type(failure)):
        asyncio.run(_read(_client(_streaming(body()), _Clock())))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.ERROR_CHAIN] == chain
    # Each of these has an errno behind a suppressed context or past the cut, where the chain does not reach.
    assert event_stream_tracing.ERROR_ERRNO not in span.attributes


def _failed_read(*behind: OSError) -> httpx2.ReadError:
    """The HTTP client's error of a read, raised from the first of ``behind``, which was raised from the next."""
    error = httpx2.ReadError('')
    links: list[BaseException] = [error, *behind]
    for raised, cause in itertools.pairwise(links):
        raised.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ('failure', 'error_number'),
    [
        (_failed_read(ssl.SSLEOFError(ssl.SSL_ERROR_EOF, 'EOF occurred in violation of protocol')), None),
        (
            _failed_read(
                ssl.SSLError(ssl.SSL_ERROR_SSL, 'record layer failure'),
                ConnectionResetError(errno.ECONNRESET, 'reset by peer'),
            ),
            errno.ECONNRESET,
        ),
    ],
    ids=['a tls error alone', 'a tls error with a reset behind it'],
)
def test_the_errno_is_one_of_the_operating_system_and_never_the_code_a_tls_error_has_in_its_place(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, failure: httpx2.ReadError, error_number: int | None
) -> None:
    """An ``ssl.SSLError`` is an ``OSError`` whose ``errno`` is a code of the TLS library, which reads as an errno."""

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise failure

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming(body()), _Clock())))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert str(span.attributes[event_stream_tracing.ERROR_CHAIN]).startswith('httpx2.ReadError < ssl.SSL')
    assert span.attributes.get(event_stream_tracing.ERROR_ERRNO) == error_number


def test_a_stream_the_server_ends_is_a_span_without_an_error_that_counts_what_arrived(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _CONNECTED
        clock.advance(2.0)
        yield _RUNNING
        clock.advance(3.0)
        yield _IDLE
        clock.advance(1.5)

    delivered = asyncio.run(_read(_client(_streaming(body()), clock)))

    assert delivered == ['session.status_running', 'session.status_idle']
    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.SERVER_END.value
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == 3
    assert span.attributes[event_stream_tracing.SIZE] == len(_CONNECTED) + len(_RUNNING) + len(_IDLE)
    assert span.attributes[event_stream_tracing.EVENTS_COUNT] == 2
    assert span.attributes[event_stream_tracing.DURATION] == pytest.approx(6.5)
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(1.5)
    assert not {'error.type', event_stream_tracing.ERROR_CHAIN, event_stream_tracing.ERROR_ERRNO} & set(span.attributes)


def test_keepalives_without_events_show_a_short_time_since_the_last_bytes_and_a_long_one_since_the_last_event(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.advance(30.0)
        yield _KEEPALIVE
        clock.advance(30.0)
        yield _KEEPALIVE
        clock.advance(4.0)
        raise _reset()

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming(body()), clock)))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(4.0)
    assert span.attributes[event_stream_tracing.SINCE_LAST_EVENT_DURATION] == pytest.approx(64.0)
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == 3
    assert span.attributes[event_stream_tracing.EVENTS_COUNT] == 1


def test_the_time_in_which_the_sdk_was_not_reading_is_no_part_of_the_last_reads_wait(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """Bytes are stamped when a read returns them, so a reader that was busy looks like a silent connection."""
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.advance(2.0)
        raise _reset()

    async def read_after_a_pause() -> None:
        stream = await _client(_streaming(body()), clock).beta.sessions.events.stream(_SESSION)
        await anext(stream)
        clock.advance(40.0)
        await anext(stream)

    with pytest.raises(httpx2.ReadError):
        asyncio.run(read_after_a_pause())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(42.0)
    assert span.attributes[event_stream_tracing.LAST_READ_DURATION] == pytest.approx(2.0)


def test_bytes_that_had_come_before_their_read_began_show_no_wait_of_that_read(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    """A keepalive comes while the SDK is busy for 1.0 s, and the reset 0.3 s after the SDK read the keepalive.

    The two durations at the end are those of 0.3 s of silence. The wait of the keepalive's read tells the
    difference: the read returned at once, so the keepalive had come at a time before it that no stamp holds.
    """
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        yield _KEEPALIVE
        clock.advance(0.3)
        raise _reset()

    async def read_after_a_pause() -> None:
        stream = await _client(_streaming(body()), clock).beta.sessions.events.stream(_SESSION)
        await anext(stream)
        clock.advance(1.0)
        await anext(stream)

    with pytest.raises(httpx2.ReadError):
        asyncio.run(read_after_a_pause())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(0.3)
    assert span.attributes[event_stream_tracing.LAST_READ_DURATION] == pytest.approx(0.3)
    assert span.attributes[event_stream_tracing.LAST_CHUNK_READ_DURATION] == pytest.approx(0.0)


def test_the_wait_of_the_read_that_returned_the_last_bytes_runs_through_reads_that_returned_none(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.advance(4.0)
        yield b''
        clock.advance(6.0)
        yield _IDLE
        clock.advance(2.0)

    asyncio.run(_read(_client(_streaming(body()), clock)))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.LAST_CHUNK_READ_DURATION] == pytest.approx(10.0)
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(2.0)


@pytest.mark.parametrize(
    ('chunks', 'events'),
    [
        ([_CONNECTED, _KEEPALIVE], 0),
        ([b'event: ping\ndata: {"type": "ping"}\n\n', b'event:ping\n\n'], 0),
        ([b'event: pingpong\ndata: {}\n\n'], 1),
        ([_RUNNING + _KEEPALIVE + _IDLE], 2),
        ([_RUNNING[:3], _RUNNING[3:40], _RUNNING[40:-1], _RUNNING[-1:]], 1),
        ([b'event: session.status_running\r', b'\ndata: {"id": "sevt_running"}\r\n\r', b'\n'], 1),
        ([b'event: session.status_running\rdata: {"id": "sevt_running"}\r\r: keepalive\r\r'], 1),
        ([_RUNNING, _IDLE.rstrip(b'\n')], 1),
        ([b'event: pi', b'ng\ndata: {"type": "ping"}\n\n'], 0),
        ([b':', b' keepalive\n\n'], 0),
        ([b'data: {"type": "session.status_running"}', b'\n\n'], 1),
    ],
    ids=[
        'comments',
        'pings',
        'a name that starts as a ping does',
        'two events and a comment in one chunk',
        'an event over four chunks',
        'line ends split between chunks',
        'lines that end in a carriage return alone',
        'an event the stream ended in',
        "a ping's name over two chunks",
        "a comment's colon in a chunk of its own",
        'a line and its end in two chunks',
    ],
)
def test_an_event_is_counted_once_however_it_is_cut_into_chunks_and_a_comment_or_a_ping_is_none(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, chunks: Sequence[bytes], events: int
) -> None:
    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    asyncio.run(_read(_client(_streaming(body()), _Clock())))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.EVENTS_COUNT] == events
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == len(chunks)


def test_a_stream_the_sdk_closes_between_two_reads_says_so_and_has_no_wait_of_a_last_read(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        yield _IDLE

    async def leave_after_one_event() -> None:
        stream = await _client(_streaming(body()), clock).beta.sessions.events.stream(_SESSION)
        await anext(stream)
        clock.advance(5.0)
        await stream.close()

    asyncio.run(leave_after_one_event())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.CLIENT_CLOSE.value
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(5.0)
    assert event_stream_tracing.LAST_READ_DURATION not in span.attributes


def test_a_read_that_is_cancelled_ends_the_span_as_cancelled_and_without_an_error(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def cancel_while_reading() -> None:
        waiting, never = asyncio.Event(), asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            yield _RUNNING
            clock.advance(12.0)
            waiting.set()
            await never.wait()

        reading = asyncio.ensure_future(_read(_client(_streaming(body()), clock)))
        await waiting.wait()
        reading.cancel()
        await reading

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_while_reading())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.CANCELLED.value
    assert span.attributes[event_stream_tracing.LAST_READ_DURATION] == pytest.approx(12.0)
    assert 'error.type' not in span.attributes


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_the_sdk_is_raised_the_very_exception_the_read_raised(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    failure = _reset()
    cause = failure.__cause__

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise failure

    with pytest.raises(httpx2.ReadError) as raised:
        asyncio.run(_read(_client(_streaming(body()), _Clock(), traced=traced)))

    assert raised.value is failure
    assert raised.value.__cause__ is cause
    assert raised.value.__context__ is cause
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.usefixtures('recorded_spans')
def test_an_exception_of_a_read_reaches_the_sdk_with_every_frame_it_was_raised_through() -> None:
    def frames(*, traced: bool) -> list[tuple[str, str]]:
        async def body() -> AsyncIterator[bytes]:
            yield _RUNNING
            raise httpx2.ReadError('')

        with pytest.raises(httpx2.ReadError) as raised:
            asyncio.run(_read(_client(_streaming(body()), _Clock(), traced=traced)))
        return [(frame.filename, frame.name) for frame in traceback.extract_tb(raised.value.__traceback__)]

    without_the_span, with_the_span = frames(traced=False), frames(traced=True)

    # The counting stream adds its own frame, where it raises the exception again, and takes none away.
    own = (event_stream_tracing.__file__, '__aiter__')
    assert own in with_the_span
    assert [frame for frame in with_the_span if frame != own] == without_the_span


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_the_sdk_is_handed_each_chunk_of_the_body_as_the_http_client_read_it(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    """Read below the SDK's event decoder, which drops a comment and a ping itself."""

    async def body() -> AsyncIterator[bytes]:
        yield _CONNECTED
        yield _RUNNING
        yield _PING
        yield _KEEPALIVE
        yield _IDLE[:9]
        yield _IDLE[9:]

    handed_on: list[bytes] = []
    asyncio.run(_read_raw(_client(_streaming(body()), _Clock(), traced=traced), handed_on))

    assert handed_on == [_CONNECTED, _RUNNING, _PING, _KEEPALIVE, _IDLE[:9], _IDLE[9:]]
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_cancelled_read_leaves_the_stream_as_the_very_exception_that_cancelled_it(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    thrown_in: list[BaseException] = []
    came_out: list[BaseException] = []

    async def cancel_while_reading() -> None:
        waiting, never = asyncio.Event(), asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            yield _RUNNING
            waiting.set()
            try:
                await never.wait()
            except asyncio.CancelledError as error:
                thrown_in.append(error)
                raise

        async def read() -> None:
            try:
                await _read(_client(_streaming(body()), _Clock(), traced=traced))
            except asyncio.CancelledError as error:
                came_out.append(error)
                raise

        reading = asyncio.ensure_future(read())
        await waiting.wait()
        reading.cancel('the worker is shutting down')
        await reading

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_while_reading())

    (cancellation,) = thrown_in
    (reached_the_reader,) = came_out
    assert reached_the_reader is cancellation
    assert reached_the_reader.args == ('the worker is shutting down',)
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_read_that_an_anyio_scope_cancels_ends_at_that_scope_and_what_follows_the_scope_runs(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    """The SDK's session runner bounds its waits with anyio's scopes, which know their own cancellation by its text."""

    async def read_until_the_scope_is_cancelled() -> tuple[list[str], bool]:
        waiting, never = asyncio.Event(), asyncio.Event()
        delivered: list[str] = []

        async def body() -> AsyncIterator[bytes]:
            yield _RUNNING
            waiting.set()
            await never.wait()

        async def cancel(scope: anyio.CancelScope) -> None:
            await waiting.wait()
            scope.cancel()

        stream = await _client(_streaming(body()), _Clock(), traced=traced).beta.sessions.events.stream(_SESSION)
        scope = anyio.CancelScope()
        cancelling = asyncio.ensure_future(cancel(scope))
        with scope:
            async for event in stream:
                delivered.append(event.type)
        await cancelling
        return delivered, scope.cancelled_caught

    assert asyncio.run(read_until_the_scope_is_cancelled()) == (['session.status_running'], True)
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_reader_that_closes_its_iteration_early_has_left_the_transports_by_the_time_the_close_returns(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    """The HTTP client closes each iteration beneath the one that is closed, and so must a stream put in between.

    One that only dropped the iteration beneath it would leave it to the event loop, which closes it some turns
    later, or not at all once the loop has stopped.
    """

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        yield _IDLE

    transports = _TransportStream(body())

    async def leave_after_one_chunk() -> list[str]:
        client = _client(_streaming_from(transports), _Clock(), traced=traced)
        async with client.beta.sessions.events.with_streaming_response.stream(_SESSION) as response:
            reading = response.http_response.aiter_raw()
            await anext(reading)
            await reading.aclose()
            return list(transports.left)

    assert asyncio.run(leave_after_one_chunk()) == ['iteration ended', 'closed']
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_cancelled_read_ends_the_transports_iteration_and_its_stream_is_closed(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    async def cancel_while_reading() -> list[str]:
        waiting, never = asyncio.Event(), asyncio.Event()

        async def body() -> AsyncIterator[bytes]:
            yield _RUNNING
            waiting.set()
            await never.wait()

        transports = _TransportStream(body())
        reading = asyncio.ensure_future(_read(_client(_streaming_from(transports), _Clock(), traced=traced)))
        await waiting.wait()
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        return transports.left

    assert asyncio.run(cancel_while_reading()) == ['iteration ended', 'closed']
    assert bool(recorded_spans.get_finished_spans()) is traced


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_read_that_raised_ends_the_transports_iteration_and_its_stream_is_closed(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise _reset()

    transports = _TransportStream(body())

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming_from(transports), _Clock(), traced=traced)))

    assert transports.left == ['iteration ended', 'closed']
    assert bool(recorded_spans.get_finished_spans()) is traced


async def _retrieve(client: anthropic.AsyncAnthropic) -> None:
    await client.beta.sessions.retrieve(_SESSION)


async def _list_events(client: anthropic.AsyncAnthropic) -> None:
    assert [event async for event in client.beta.sessions.events.list(_SESSION)] == []


async def _post_result(client: anthropic.AsyncAnthropic) -> None:
    result = {'type': 'user.custom_tool_result', 'custom_tool_use_id': 'sevt_test0001'}
    await client.beta.sessions.events.send(_SESSION, events=[result])  # pyright: ignore[reportArgumentType]


async def _skill_download(client: anthropic.AsyncAnthropic) -> None:
    download = client.beta.skills.versions.with_streaming_response.download
    async with download('1700000000000001', skill_id='skill_test0001') as response:
        await response.read()


@pytest.mark.parametrize(
    ('call', 'name'),
    [
        (_retrieve, 'GET /v1/sessions/{id}'),
        (_list_events, 'GET /v1/sessions/{id}/events'),
        (_post_result, 'POST /v1/sessions/{id}/events'),
        (_skill_download, 'GET /v1/skills/{id}/versions/{id}/content'),
    ],
    ids=['the session', 'the list of its events', 'a post to its events', 'a download the sdk reads as it arrives'],
)
def test_a_request_that_is_not_the_event_stream_gets_its_own_span_and_none_of_a_connection(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, call: _Call, name: str
) -> None:
    async def answer() -> AsyncIterator[bytes]:
        yield b'{"data": []}'

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={'content-type': 'application/json'}, content=answer())

    asyncio.run(call(_client(handler, _Clock())))

    assert [span.name for span in recorded_spans.get_finished_spans()] == [name]


def test_a_connections_span_is_the_parent_of_its_request_and_not_of_what_starts_after_it_attached(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    async def attach_then_work() -> None:
        with tool_tracing.session('sesn_1'):
            stream = await _client(_streaming(body()), _Clock()).beta.sessions.events.stream(_SESSION)
            with tool_tracing.step('sandbox.after_attaching'):
                pass
            await stream.close()

    asyncio.run(attach_then_work())

    spans = {span.name: span for span in recorded_spans.get_finished_spans()}
    session, connection = spans['sandbox session'], spans[event_stream_tracing.SPAN_NAME]
    request, after = spans['GET /v1/sessions/{id}/events/stream'], spans['sandbox.after_attaching']
    assert session.context is not None
    assert connection.context is not None
    assert connection.parent is not None
    assert request.parent is not None
    assert after.parent is not None
    assert connection.parent.span_id == session.context.span_id
    assert request.parent.span_id == connection.context.span_id
    assert after.parent.span_id == session.context.span_id
    assert connection.kind is trace.SpanKind.INTERNAL
    assert api_tracing.METHOD not in (connection.attributes or {})


def _not_found(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(404, json={'type': 'error', 'error': {'type': 'not_found_error', 'message': _BODY}})


def _no_connection(_request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError(f'no route to {_BODY}')


@pytest.mark.parametrize(
    ('handler', 'raised', 'error_type'),
    [
        (_not_found, anthropic.NotFoundError, '404'),
        (_no_connection, anthropic.APIConnectionError, 'anthropic.APIConnectionError'),
    ],
    ids=['an error status', 'no response'],
)
def test_a_request_that_got_no_stream_ends_its_span_there_marked_as_its_requests_span_is(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    handler: _Handler,
    raised: type[Exception],
    error_type: str,
) -> None:
    with pytest.raises(raised):
        asyncio.run(_read(_client(handler, _Clock())))

    spans = {span.name: span for span in recorded_spans.get_finished_spans()}
    connection, request = spans[event_stream_tracing.SPAN_NAME], spans['GET /v1/sessions/{id}/events/stream']
    assert connection.attributes is not None
    assert request.attributes is not None
    assert connection.status.status_code is trace.StatusCode.ERROR
    assert connection.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.NOT_ATTACHED.value
    assert connection.attributes['error.type'] == request.attributes['error.type'] == error_type
    assert set(connection.attributes) == {event_stream_tracing.END, 'error.type'}


def test_each_attempt_to_attach_is_a_span_of_its_own(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    attempts: list[httpx2.Request] = []

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request)
        if len(attempts) == 1:
            return httpx2.Response(503, headers={'retry-after-ms': '1'}, json={'type': 'error'})
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=body())

    asyncio.run(_read(_client(handler, _Clock(), max_retries=1)))

    spans = [span for span in recorded_spans.get_finished_spans() if span.name == event_stream_tracing.SPAN_NAME]
    ends = sorted(str((span.attributes or {})[event_stream_tracing.END]) for span in spans)
    assert ends == [event_stream_tracing.Ending.NOT_ATTACHED.value, event_stream_tracing.Ending.SERVER_END.value]


def test_a_span_shows_no_id_and_nothing_of_a_body_or_of_an_exceptions_message(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    sent: list[httpx2.Request] = []

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        raise _reset()

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=body())

    with pytest.raises(httpx2.ReadError) as raised:
        asyncio.run(_read(_client(handler, _Clock())))

    # The request, the body and the error held what the span must not.
    (request,) = sent
    assert _SESSION in str(request.url)
    assert _CREDENTIAL in request.headers['authorization']
    assert _BODY in str(raised.value)
    assert _BODY in str(raised.value.__cause__)
    assert not any(never in _shown(_connection(recorded_spans)) for never in _NEVER_SHOWN)


def test_a_fault_in_the_counting_is_logged_once_and_leaves_the_stream_as_it_was(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture
) -> None:
    def no_clock() -> float:
        raise RuntimeError('the clock cannot be read')

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        yield _IDLE

    with caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__):
        delivered = asyncio.run(_read(_client(_streaming(body()), no_clock)))

    assert delivered == ['session.status_running', 'session.status_idle']
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.ERROR]
    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert dict(span.attributes) == {event_stream_tracing.END: event_stream_tracing.Ending.SERVER_END.value}


def test_a_clock_that_fails_when_a_read_has_raised_leaves_the_sdk_the_reads_own_exception(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    failure = _reset()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.broken = True
        raise failure

    with (
        caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__),
        pytest.raises(httpx2.ReadError) as raised,
    ):
        asyncio.run(_read(_client(_streaming(body()), clock)))

    assert raised.value is failure
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.ERROR]
    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.ERROR.value
    assert event_stream_tracing.DURATION not in span.attributes


def _failing_on_a_connections_span(method: Callable[..., None]) -> Callable[..., None]:
    """``method`` of OpenTelemetry's span, which raises on the span of a connection and works on any other."""

    def failing(span: sdk_trace.Span, *args: object, **kwargs: object) -> None:
        if span.name == event_stream_tracing.SPAN_NAME:
            raise RuntimeError('the span takes nothing')
        method(span, *args, **kwargs)

    return failing


@pytest.mark.usefixtures('recorded_spans')
@pytest.mark.parametrize('method', ['set_attribute', 'end'], ids=['no attribute can be set', 'it cannot be ended'])
def test_a_span_that_fails_at_the_end_of_its_stream_leaves_the_sdk_the_chunks_and_the_exception_of_the_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, method: str
) -> None:
    monkeypatch.setattr(sdk_trace.Span, method, _failing_on_a_connections_span(getattr(sdk_trace.Span, method)))
    failure = _reset()

    async def body() -> AsyncIterator[bytes]:
        yield _CONNECTED
        yield _RUNNING
        raise failure

    handed_on: list[bytes] = []
    with (
        caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__),
        pytest.raises(httpx2.ReadError) as raised,
    ):
        asyncio.run(_read_raw(_client(_streaming(body()), _Clock()), handed_on))

    assert handed_on == [_CONNECTED, _RUNNING]
    assert raised.value is failure
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.ERROR]


def _failing_to_start_a_connections_span(start_span: Callable[..., trace.Span]) -> Callable[..., trace.Span]:
    """``start_span`` of OpenTelemetry's tracer, which raises for the span of a connection and works for any other."""

    def failing(tracer: sdk_trace.Tracer, name: str, *args: object, **kwargs: object) -> trace.Span:
        if name == event_stream_tracing.SPAN_NAME:
            raise RuntimeError('no span can be started')
        return start_span(tracer, name, *args, **kwargs)

    return failing


def test_a_span_that_cannot_be_started_leaves_the_request_without_one_and_its_response_as_the_client_returned_it(
    monkeypatch: pytest.MonkeyPatch,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        sdk_trace.Tracer, 'start_span', _failing_to_start_a_connections_span(sdk_trace.Tracer.start_span)
    )
    failure = _reset()
    returned_by_the_client: list[object] = []
    read_by_the_caller: list[object] = []
    handed_on: list[bytes] = []

    async def body() -> AsyncIterator[bytes]:
        yield _CONNECTED
        yield _RUNNING
        raise failure

    async def notes_the_stream(
        request: anthropic.APIRequest, call_next: anthropic.AsyncCallNext
    ) -> anthropic.AsyncAPIResponse[object]:
        response = await call_next(request)
        returned_by_the_client.append(response.http_response.stream)
        return response

    async def read() -> None:
        client = _client(_streaming(body()), _Clock(), further_in=[notes_the_stream])
        async with client.beta.sessions.events.with_streaming_response.stream(_SESSION) as response:
            read_by_the_caller.append(response.http_response.stream)
            async for chunk in response.http_response.aiter_raw():
                handed_on.append(chunk)

    with (
        caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__),
        pytest.raises(httpx2.ReadError) as raised,
    ):
        asyncio.run(read())

    (returned,) = returned_by_the_client
    (read_from,) = read_by_the_caller
    assert read_from is returned
    assert handed_on == [_CONNECTED, _RUNNING]
    assert raised.value is failure
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.ERROR]
    assert [span.name for span in recorded_spans.get_finished_spans()] == ['GET /v1/sessions/{id}/events/stream']


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_response_that_cannot_be_set_up_for_counting_reaches_the_sdk_as_it_does_without_the_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture, traced: bool
) -> None:
    """A response that lacks what the HTTP client's own have: the SDK attaches to it, and its first read fails."""

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    async def drops_an_attribute(
        request: anthropic.APIRequest, call_next: anthropic.AsyncCallNext
    ) -> anthropic.AsyncAPIResponse[object]:
        response = await call_next(request)
        del response.http_response.is_stream_consumed
        return response

    async def attach_then_read() -> None:
        client = _client(_streaming(body()), _Clock(), traced=traced, further_in=[drops_an_attribute])
        stream = await client.beta.sessions.events.stream(_SESSION)
        with pytest.raises(AttributeError, match='is_stream_consumed'):
            await anext(stream)

    with caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__):
        asyncio.run(attach_then_read())

    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == ([logging.ERROR] if traced else [])
    connections = [span for span in recorded_spans.get_finished_spans() if span.name == event_stream_tracing.SPAN_NAME]
    ends = [(span.attributes or {})[event_stream_tracing.END] for span in connections]
    assert ends == ([event_stream_tracing.Ending.UNCOUNTED.value] if traced else [])


def test_a_body_that_was_read_before_it_could_be_counted_ends_the_span_and_is_logged(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture
) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    async def reads_the_body(
        request: anthropic.APIRequest, call_next: anthropic.AsyncCallNext
    ) -> anthropic.AsyncAPIResponse[object]:
        response = await call_next(request)
        await response.http_response.aread()
        return response

    client = anthropic.AsyncAnthropic(
        auth_token=_CREDENTIAL,
        middleware=[event_stream_tracing.TracedEventStream(clock=_Clock()), reads_the_body],
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(_streaming(body()))),
    )

    with caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__):
        delivered = asyncio.run(_read(client))

    assert delivered == ['session.status_running']
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.WARNING]
    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert dict(span.attributes) == {event_stream_tracing.END: event_stream_tracing.Ending.UNCOUNTED.value}


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_value_that_another_middleware_answers_with_reaches_the_caller_as_it_is(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    """The SDK lets a middleware answer with a value of its own, which is then no response with a body."""
    answer = {'answered': 'by a middleware'}

    async def answers_itself(_request: anthropic.APIRequest, _call_next: anthropic.AsyncCallNext) -> object:
        return answer

    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError(f'{request.method} {request.url.path} reached the transport')

    client = anthropic.AsyncAnthropic(
        auth_token=_CREDENTIAL,
        middleware=[
            *([event_stream_tracing.TracedEventStream(clock=_Clock())] if traced else []),
            answers_itself,  # pyright: ignore[reportArgumentType]
        ],
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(unreachable)),
    )

    async def attach() -> object:
        return await client.beta.sessions.events.stream(_SESSION)

    assert asyncio.run(attach()) is answer
    ends = [(span.attributes or {})[event_stream_tracing.END] for span in recorded_spans.get_finished_spans()]
    assert ends == ([event_stream_tracing.Ending.UNCOUNTED.value] if traced else [])


def test_a_body_with_a_content_encoding_has_its_bytes_counted_and_its_events_left_off_the_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, caplog: pytest.LogCaptureFixture
) -> None:
    compressed = gzip.compress(_RUNNING + _IDLE)

    async def body() -> AsyncIterator[bytes]:
        yield compressed[:20]
        yield compressed[20:]

    def handler(_request: httpx2.Request) -> httpx2.Response:
        headers = {'content-type': 'text/event-stream', 'content-encoding': 'gzip'}
        return httpx2.Response(200, headers=headers, content=body())

    with caplog.at_level(logging.WARNING, logger=event_stream_tracing.__name__):
        delivered = asyncio.run(_read(_client(handler, _Clock())))

    assert delivered == ['session.status_running', 'session.status_idle']
    logged = [record for record in caplog.records if record.name == event_stream_tracing.__name__]
    assert [record.levelno for record in logged] == [logging.WARNING]
    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == 2
    assert span.attributes[event_stream_tracing.SIZE] == len(compressed)
    assert event_stream_tracing.SINCE_LAST_CHUNK_DURATION in span.attributes
    assert not {event_stream_tracing.EVENTS_COUNT, event_stream_tracing.SINCE_LAST_EVENT_DURATION} & set(
        span.attributes
    )


@pytest.mark.parametrize('traced', [False, True], ids=['without the span', 'with the span'])
def test_a_response_that_was_read_says_how_long_it_took_as_it_does_without_the_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, traced: bool
) -> None:
    """The HTTP client's response reads its time off the stream it holds."""

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    async def read() -> datetime.timedelta:
        stream = await _client(_streaming(body()), _Clock(), traced=traced).beta.sessions.events.stream(_SESSION)
        async for _event in stream:
            pass
        return stream.response.elapsed

    assert asyncio.run(read()) >= datetime.timedelta(0)
    assert bool(recorded_spans.get_finished_spans()) is traced


def test_a_read_that_returned_no_bytes_is_neither_a_chunk_nor_the_end_of_a_silence(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING
        clock.advance(20.0)
        yield b''
        clock.advance(15.0)
        raise _reset()

    with pytest.raises(httpx2.ReadError):
        asyncio.run(_read(_client(_streaming(body()), clock)))

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == 1
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(35.0)
    assert span.attributes[event_stream_tracing.LAST_READ_DURATION] == pytest.approx(35.0)


def test_a_stream_the_sdk_closes_before_it_read_any_of_it_ends_its_span_as_closed_with_nothing_counted(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    clock = _Clock()

    async def body() -> AsyncIterator[bytes]:
        yield _RUNNING

    async def attach_and_leave() -> None:
        stream = await _client(_streaming(body()), clock).beta.sessions.events.stream(_SESSION)
        clock.advance(3.0)
        await stream.close()

    asyncio.run(attach_and_leave())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.CLIENT_CLOSE.value
    assert span.attributes[event_stream_tracing.CHUNKS_COUNT] == 0
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(3.0)
    assert event_stream_tracing.LAST_READ_DURATION not in span.attributes
    assert event_stream_tracing.LAST_CHUNK_READ_DURATION not in span.attributes


def test_a_connection_its_peer_resets_shows_the_sockets_error_and_its_errno_behind_the_clients(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK's own client over a real connection: the chain and the errno are the ones a worker's reset has."""
    for proxy in ('HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(proxy, raising=False)
    clock = _Clock()

    async def read_until_reset() -> None:
        first_read = asyncio.Event()

        async def body(writer: asyncio.StreamWriter) -> None:
            writer.write(loopback_event_stream.chunk(_RUNNING))
            await writer.drain()
            await first_read.wait()
            loopback_event_stream.reset(writer)

        async with (
            loopback_event_stream.serving(body) as base_url,
            anthropic.AsyncAnthropic(
                auth_token=_CREDENTIAL,
                base_url=base_url,
                middleware=[event_stream_tracing.TracedEventStream(clock=clock), api_tracing.traced_request],
                max_retries=0,
                timeout=loopback_event_stream.CLIENT_TIMEOUT_S,
            ) as client,
        ):
            stream = await client.beta.sessions.events.stream(_SESSION)
            await anext(stream)
            clock.advance(34.0)
            first_read.set()
            await anext(stream)

    with pytest.raises(httpx2.ReadError):
        asyncio.run(read_until_reset())

    span = _connection(recorded_spans)
    assert span.attributes is not None
    assert span.attributes[event_stream_tracing.END] == event_stream_tracing.Ending.ERROR.value
    assert span.attributes['error.type'] == 'httpx2.ReadError'
    chain = str(span.attributes[event_stream_tracing.ERROR_CHAIN]).split(' < ')
    assert chain[0] == 'httpx2.ReadError'
    assert chain[-1] == 'builtins.ConnectionResetError'
    assert span.attributes[event_stream_tracing.ERROR_ERRNO] == errno.ECONNRESET
    assert span.attributes[event_stream_tracing.SINCE_LAST_CHUNK_DURATION] == pytest.approx(34.0)
