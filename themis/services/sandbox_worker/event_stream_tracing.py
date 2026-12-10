"""A span for each connection of the session's event stream, from its request to the end of its body.

The SDK's session loop attaches to the session's event stream and attaches again whenever a connection ends, so a
session has one connection after another. `TracedEventStream` is a middleware of the worker's client that gives each
of them a span, ``sandbox.event_stream``, in the session's trace. The span starts with the request and ends with the
body, however that ends: the server ends it, a read raises, a read is cancelled, or the SDK closes it. The request's
own span (`api_tracing`) is its child and covers the time it took to attach. A request that got no stream, because
it got an error status or no response, ends the span there, marked failed as the request's span is.

At its end the span says how the connection ended, and for a read that raised the types of the exception and of
what it came from, and the ``errno`` of the first of them that is an error of the operating system. It says how old
the stream was, how many chunks and bytes and events it delivered, and how long it had been since the last bytes
and since the last event. It also says how long the read in progress had waited. Bytes are stamped when a read
returns them, so the seconds since the last bytes hold any time in which the SDK was not reading, and the wait of
the last read is the part of them in which it was. The stamp of the last bytes is itself late when they had come
before their read began, so the span also says how long that read had waited: no wait means that the bytes were
already there, and when they came is then unknown.

The counting sits on the response's byte stream, where the HTTP client hands on the bytes of the body, below the
content decoding and below the SDK's event decoder. A keepalive comment, which that decoder drops, is bytes here and
no event, and neither is an event named ``ping``. So a connection that still carries keepalives and no events shows
a short time since its last bytes and a long one since its last event. The bytes of a body with a content encoding
are not the events' text, so such a body has its bytes counted and its events left off the span.

The SDK gets each chunk as it arrived and each exception as it was raised: nothing is held back, retried or timed
out here, and the client and its connections stay the SDK's own. A connection keeps counters, clock readings and the
first bytes of the line in progress, never a chunk. A fault in the counting is logged for its connection and
leaves the measurements off the span, and the stream goes on. A span that cannot be started is logged, and the
request then goes on without one, its response as the client returned it. The span carries no id, no header and
nothing of a body or of an exception's message.

A span ends when its stream is read to an end or closed. The SDK's session loop always closes the stream it
attached, and a stream that some other caller neither read nor closed would leave its span open and unexported.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import enum
import logging
import ssl
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from typing import override

import anthropic
import httpx2
from opentelemetry import trace

from themis.services.sandbox_worker import api_tracing, span_failure, tool_tracing

SPAN_NAME = 'sandbox.event_stream'

# How the connection ended, as the value of one `Ending`.
END = 'themis.sandbox.event_stream.end'
# Seconds from the response's headers to the end.
DURATION = 'themis.sandbox.event_stream.duration'
# What the body delivered: the chunks the HTTP client handed on, their bytes, and the events that are no ping. The
# attributes of the events are absent for a body with a content encoding.
CHUNKS_COUNT = 'themis.sandbox.event_stream.chunks.count'
SIZE = 'themis.sandbox.event_stream.size'
EVENTS_COUNT = 'themis.sandbox.event_stream.events.count'
# Seconds at the end since a read last returned bytes and since one last returned the end of an event, each counted
# from the response's headers when there was none.
SINCE_LAST_CHUNK_DURATION = 'themis.sandbox.event_stream.since_last_chunk.duration'
SINCE_LAST_EVENT_DURATION = 'themis.sandbox.event_stream.since_last_event.duration'
# Seconds the read in progress at the end had waited; absent when the stream ended between two reads.
LAST_READ_DURATION = 'themis.sandbox.event_stream.last_read.duration'
# Seconds the read that returned the last bytes had waited for them; absent when no bytes arrived.
LAST_CHUNK_READ_DURATION = 'themis.sandbox.event_stream.last_chunk_read.duration'
# For a read that raised: the exception's type and the types of what it came from, and the errno of the first of
# them that is an error of the operating system.
ERROR_CHAIN = 'themis.sandbox.event_stream.error.chain'
ERROR_ERRNO = 'themis.sandbox.event_stream.error.errno'

# The events stream of a session as `api_tracing.route` shows the path the SDK requests.
_ROUTE = '/v1/sessions/{id}/events/stream'
_IDENTITY = 'identity'
_CHAIN_SEPARATOR = ' < '
_CHAIN_LIMIT = 8
_CHAIN_CUT = '...'
_COMMENT = b':'
_EVENT_FIELD = b'event:'
_PING = (b'event: ping', b'event:ping')
# One byte more than a ping's line, so that a longer name that starts with it is told apart.
_HEAD_BYTES = len(_PING[0]) + 1

_logger = logging.getLogger(__name__)


class Ending(enum.Enum):
    """How a connection of the event stream ended, as its span says it under `END`.

    Attributes:
        SERVER_END: The server ended the body.
        ERROR: A read of the body raised.
        CANCELLED: A read of the body was cancelled.
        CLIENT_CLOSE: The stream was closed before any of the other ends.
        NOT_ATTACHED: The request got an error status or no response, so there was no stream.
        UNCOUNTED: The response had no body still to be read, or could not be set up for counting.
    """

    SERVER_END = 'server_end'
    ERROR = 'error'
    CANCELLED = 'cancelled'
    CLIENT_CLOSE = 'client_close'
    NOT_ATTACHED = 'not_attached'
    UNCOUNTED = 'uncounted'


def _is_event_stream(request: anthropic.APIRequest) -> bool:
    return request.stream and request.method.upper() == 'GET' and api_tracing.route(request.url) == _ROUTE


def _came_from(error: BaseException) -> BaseException | None:
    """What `error` was raised from: its cause, or else the exception that was being handled when it was raised."""
    if error.__cause__ is not None:
        return error.__cause__
    return None if error.__suppress_context__ else error.__context__


def _chain(error: BaseException) -> list[BaseException]:
    """`error` and, one after another, what each came from, up to `_CHAIN_LIMIT` exceptions."""
    chain = [error]
    while len(chain) < _CHAIN_LIMIT and (behind := _came_from(chain[-1])) is not None:
        chain.append(behind)
    return chain


def _chain_names(chain: list[BaseException]) -> str:
    names = [span_failure.type_name(link) for link in chain]
    if _came_from(chain[-1]) is not None:
        names.append(_CHAIN_CUT)
    return _CHAIN_SEPARATOR.join(names)


class _EventCounter:
    """Counts the events in the bytes of an event stream's body, and keeps none of the bytes.

    An event is what a blank line ends when a field line came before it. A comment line is no field, and an event
    whose name is ``ping`` is not counted. Lines end as the SDK's decoder ends them: at a line feed, at a carriage
    return, or at the two together.

    Attributes:
        count: The events counted so far.
    """

    def __init__(self) -> None:
        self.count = 0
        # The first bytes of the line in progress, enough to tell a comment or a ping's name; empty between lines.
        self._head = b''
        self._has_field = False
        self._is_ping = False
        # The last chunk ended in a CR, so a LF that starts the next one ends the same line.
        self._after_cr = False

    def feed(self, chunk: bytes) -> bool:
        """Take the body's next bytes.

        Returns:
            Whether a counted event ended in `chunk`.
        """
        ended = False
        if not chunk:
            return ended
        after_cr, self._after_cr = self._after_cr, chunk.endswith(b'\r')
        for index, piece in enumerate(chunk.splitlines(keepends=True)):
            if index == 0 and after_cr and piece == b'\n':
                continue
            terminated = piece.endswith((b'\n', b'\r'))
            # A terminator is the last one or two bytes of its piece, so the slice of a longer piece holds none.
            start = piece[: _HEAD_BYTES + 2]
            head = (self._head + (start.rstrip(b'\r\n') if terminated else start))[:_HEAD_BYTES]
            if not terminated:
                self._head = head
            elif head:
                self._head = b''
                self._take_line(head)
            elif self._end_block():
                ended = True
        return ended

    def _take_line(self, head: bytes) -> None:
        if head.startswith(_COMMENT):
            return
        self._has_field = True
        if head.startswith(_EVENT_FIELD):
            self._is_ping = head in _PING

    def _end_block(self) -> bool:
        counted = self._has_field and not self._is_ping
        self._has_field = self._is_ping = False
        if counted:
            self.count += 1
        return counted


class _Connection:
    """What one connection of the event stream delivered, put on its span when the connection ends.

    The span is ended once, by the first end the connection is told of. A fault in the counting never leaves this
    class: the first one is logged and the span then ends without the measurements.
    """

    def __init__(self, span: trace.Span, clock: Callable[[], float]) -> None:
        self._span = span
        self._clock = clock
        self._events: _EventCounter | None = None
        self._chunks = 0
        self._size = 0
        self._attached: float | None = None
        self._last_chunk = 0.0
        self._last_event = 0.0
        self._reading: float | None = None
        self._last_chunk_waited: float | None = None
        self._measured = True
        self._ended = False

    @contextlib.contextmanager
    def _unbroken(self) -> Iterator[None]:
        try:
            yield
        except Exception:
            if self._measured:
                self._measured = False
                _logger.exception("counting the event stream failed; this connection's span has no measurements")

    def attached(self, *, events_readable: bool) -> None:
        """The response's headers have arrived, and its body is still to be read.

        Args:
            events_readable: Whether the body's bytes are the events' own text, so that events can be counted.
        """
        with self._unbroken():
            self._events = _EventCounter() if events_readable else None
            self._attached = self._last_chunk = self._last_event = self._clock()

    def reading(self) -> None:
        """A read of the body starts, or goes on after one that returned no bytes."""
        with self._unbroken():
            if self._reading is None:
                self._reading = self._clock()

    def received(self, chunk: bytes) -> None:
        """A read returned `chunk`."""
        if not chunk:
            return
        with self._unbroken():
            now = self._clock()
            began, self._reading = self._reading, None
            if began is None:
                raise RuntimeError('a chunk was returned by a read that had no start')
            self._last_chunk_waited = now - began
            self._chunks += 1
            self._size += len(chunk)
            self._last_chunk = now
            if self._events is not None and self._events.feed(chunk):
                self._last_event = now

    def end(self, how: Ending, *, error: BaseException | None = None, error_type: str | None = None) -> None:
        """The connection ended; later calls change nothing.

        Args:
            how: How it ended.
            error: What the read that ended the stream raised.
            error_type: What marks the span failed where there is no stream, as `api_tracing` marks the request's.
        """
        if self._ended:
            return
        self._ended = True
        try:
            try:
                self._span.set_attribute(END, how.value)
                if error_type is not None:
                    span_failure.mark_failed(self._span, error_type)
                if error is not None:
                    self._record_error(error)
                if self._measured and self._attached is not None:
                    self._record_measurements(self._attached)
            finally:
                self._span.end()
        except Exception:
            _logger.exception('the end of a connection of the event stream could not be put on its span')

    def _record_error(self, error: BaseException) -> None:
        chain = _chain(error)
        span_failure.mark_failed(self._span, span_failure.type_name(error))
        self._span.set_attribute(ERROR_CHAIN, _chain_names(chain))
        for link in chain:
            # An `ssl.SSLError` is an `OSError` whose errno is a code of the TLS library's.
            if isinstance(link, OSError) and not isinstance(link, ssl.SSLError) and link.errno is not None:
                self._span.set_attribute(ERROR_ERRNO, link.errno)
                break

    def _record_measurements(self, attached: float) -> None:
        now = self._clock()
        self._span.set_attribute(DURATION, now - attached)
        self._span.set_attribute(CHUNKS_COUNT, self._chunks)
        self._span.set_attribute(SIZE, self._size)
        self._span.set_attribute(SINCE_LAST_CHUNK_DURATION, now - self._last_chunk)
        if self._reading is not None:
            self._span.set_attribute(LAST_READ_DURATION, now - self._reading)
        if self._last_chunk_waited is not None:
            self._span.set_attribute(LAST_CHUNK_READ_DURATION, self._last_chunk_waited)
        if self._events is not None:
            self._span.set_attribute(EVENTS_COUNT, self._events.count)
            self._span.set_attribute(SINCE_LAST_EVENT_DURATION, now - self._last_event)


class _CountedStream(httpx2.AsyncByteStream):
    """A response's byte stream that tells a `_Connection` of each chunk and of how the stream ended."""

    def __init__(self, stream: httpx2.AsyncByteStream, connection: _Connection) -> None:
        self._stream = stream
        self._connection = connection

    @property
    def elapsed(self) -> datetime.timedelta | None:
        """What the client's own stream took, which a response reads off whichever stream it holds."""
        return getattr(self._stream, 'elapsed', None)

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        chunks = self._stream.__aiter__()
        try:
            while True:
                self._connection.reading()
                try:
                    chunk = await anext(chunks)
                except StopAsyncIteration:
                    self._connection.end(Ending.SERVER_END)
                    return
                except asyncio.CancelledError:
                    self._connection.end(Ending.CANCELLED)
                    raise
                except BaseException as error:
                    self._connection.end(Ending.ERROR, error=error)
                    raise
                self._connection.received(chunk)
                yield chunk
        finally:
            if isinstance(chunks, AsyncGenerator):
                await chunks.aclose()

    @override
    async def aclose(self) -> None:
        # The response closes its stream after every end; only a close before one is the SDK leaving the stream.
        self._connection.end(Ending.CLIENT_CLOSE)
        await self._stream.aclose()


class TracedEventStream(anthropic.Middleware):
    """Makes each connection of a session's event stream a span, and leaves every other request as it is.

    It goes before `api_tracing.traced_request` in the client's middleware, so that the request's span is the child
    of the connection's.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Measure by `clock`.

        Args:
            clock: The seconds that have passed, by which a connection's age and its silences are measured.
        """
        self._clock = clock

    @override
    async def handle_async(
        self, request: anthropic.APIRequest, call_next: anthropic.AsyncCallNext
    ) -> anthropic.AsyncAPIResponse[object]:
        if not _is_event_stream(request):
            return await call_next(request)
        with contextlib.ExitStack() as in_progress:
            connection = self._started(in_progress)
            if connection is None:
                return await call_next(request)
            try:
                response = await call_next(request)
            except BaseException as error:
                connection.end(Ending.NOT_ATTACHED, error_type=span_failure.type_name(error))
                raise
        try:
            _count(response, connection)
        except Exception:
            _logger.exception("the event stream's response could not be set up for counting")
            connection.end(Ending.UNCOUNTED)
        return response

    def _started(self, in_progress: contextlib.ExitStack) -> _Connection | None:
        """A connection whose span has started and is the one in progress until `in_progress` closes.

        Returns:
            None when the span could not be started, which is logged. No span is then in progress.
        """
        try:
            return _Connection(in_progress.enter_context(tool_tracing.left_open(SPAN_NAME)), self._clock)
        except Exception:
            _logger.exception('the span of a connection of the event stream could not be started, so it has none')
            in_progress.close()
            return None


def _count(response: object, connection: _Connection) -> None:
    """Put a counting stream in the place of the body's own, or end the connection's span where there is no body."""
    # A middleware further in may answer with a value of its own, which the SDK hands on as it is.
    http_response = response.http_response if isinstance(response, anthropic.AsyncAPIResponse) else None
    if http_response is not None and not http_response.is_success:
        # The SDK hands no stream on for such a status: it reads the body itself and raises or retries.
        connection.end(Ending.NOT_ATTACHED, error_type=str(http_response.status_code))
        return
    body = None if http_response is None else http_response.stream
    if (
        http_response is None
        or http_response.is_closed
        or http_response.is_stream_consumed
        or not isinstance(body, httpx2.AsyncByteStream)
    ):
        _logger.warning("the event stream's request was answered without a body still to be read, so none is counted")
        connection.end(Ending.UNCOUNTED)
        return
    encoding = http_response.headers.get('content-encoding', _IDENTITY).strip().lower()
    if encoding != _IDENTITY:
        _logger.warning("the event stream's body is encoded, so its bytes are counted and its events are not")
    connection.attached(events_readable=encoding == _IDENTITY)
    http_response.stream = _CountedStream(body, connection)
