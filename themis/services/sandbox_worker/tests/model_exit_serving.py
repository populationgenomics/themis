"""A model exit served on a loopback socket, with a stand-in for Anthropic that the test controls.

`serving` starts a `model_exit.ModelExit` on a listener of its own and gives its port. In place of the connection
to Anthropic the exit gets an `httpx2.MockTransport` over an `Upstream`, which records each request it is sent and
answers with the replies the test queued. An `Upstream` with no reply queued fails on contact, so a test of a
refusal shows that nothing was forwarded. `Stream` is a reply's body that arrives when the test sends it.

The frames of a streamed reply follow Anthropic's streaming reference: `message_start` with the model and the
prompt's usage, `message_delta` with cumulative usage and the stop reason, and `usage.iterations` on the last
`message_delta` of a reply that a fallback model answered.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import json
import socket
from collections.abc import AsyncIterator, Callable, Mapping
from typing import override

import httpx2
from anthropic.lib import credentials as anthropic_credentials
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics import export as metrics_export

from themis.services.sandbox_worker import model_exit, survived_failures
from themis.services.sandbox_worker.tests import survived_failure_counts
from themis.telemetry import names, request_tokens
from themis.testing import in_memory_metrics

# How long a test waits for bytes or for an event that the code under test owes it, before it fails.
PATIENCE_SECONDS = 10.0

# The expiry of the tokens that `TokenSource` gives, in seconds after it is asked.
TOKEN_LIFETIME_SECONDS = 3600


class Clock:
    """The seconds since the epoch as the test sets them."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class NoOpenRequests:
    """Notes no request as open, for a test that reads nothing from the side that counts them."""

    def working(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


class TokenSource:
    """Gives `token-1`, `token-2` and so on, one for each time it is asked, each an hour from its expiry."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.asked = 0

    def __call__(self, *, force_refresh: bool = False) -> anthropic_credentials.AccessToken:  # noqa: ARG002 - the provider's signature
        self.asked += 1
        return anthropic_credentials.AccessToken(
            token=f'token-{self.asked}', expires_at=int(self._clock.now) + TOKEN_LIFETIME_SECONDS
        )


class Stream(httpx2.AsyncByteStream):
    """A reply's body, which arrives piece by piece as the test sends it."""

    def __init__(self) -> None:
        self._pieces: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        self.closed = asyncio.Event()

    def send(self, piece: bytes) -> None:
        """Let `piece` arrive."""
        self._pieces.put_nowait(piece)

    def end(self) -> None:
        """End the body."""
        self._pieces.put_nowait(None)

    def fail(self, error: Exception) -> None:
        """Break the body off with `error`, as a connection that drops does."""
        self._pieces.put_nowait(error)

    @override
    async def __aiter__(self) -> AsyncIterator[bytes]:
        while (piece := await self._pieces.get()) is not None:
            if isinstance(piece, Exception):
                raise piece
            yield piece

    @override
    async def aclose(self) -> None:
        self.closed.set()


@dataclasses.dataclass(frozen=True)
class Reply:
    """One answer of the stand-in: a status, headers, and a body that is whole or a `Stream`."""

    status: int = 200
    headers: Mapping[str, str] = dataclasses.field(default_factory=dict)
    body: bytes | Stream = b''


class Upstream:
    """Stands in for Anthropic: records each request and answers with the next queued reply or raised error."""

    def __init__(self, *replies: Reply | Exception) -> None:
        self._replies = collections.deque(replies)
        self.requests: list[httpx2.Request] = []

    async def answer(self, request: httpx2.Request) -> httpx2.Response:
        await request.aread()
        self.requests.append(request)
        if not self._replies:
            raise AssertionError(f'the model exit sent a request that the test did not expect: {request.url}')
        reply = self._replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        # A stream in either case: a response built from `content` counts as read, and the exit could not stream it.
        body = reply.body if isinstance(reply.body, Stream) else httpx2.ByteStream(reply.body)
        return httpx2.Response(reply.status, headers=reply.headers, stream=body)


@dataclasses.dataclass(frozen=True)
class Served:
    """A model exit that is serving: its port, the exit, and what it counted."""

    port: int
    exit: model_exit.ModelExit
    _metrics: metrics_export.InMemoryMetricReader

    def client(self) -> httpx2.AsyncClient:
        """An HTTP client whose base URL is the exit, as pi-ai's is."""
        return httpx2.AsyncClient(base_url=f'http://127.0.0.1:{self.port}', trust_env=False, timeout=PATIENCE_SECONDS)

    def counted(self) -> dict[tuple[str, str], dict[str, int | float]]:
        """The request-token counter by attempt: for each model and stop reason, the tokens of each type."""
        by_attempt: dict[tuple[str, str], dict[str, int | float]] = {}
        for series, count in in_memory_metrics.collected(self._metrics).get(names.REQUEST_TOKENS, {}).items():
            labels = dict(series)
            attempt = (labels[names.MODEL_LABEL], labels[names.STOP_REASON_LABEL])
            by_attempt.setdefault(attempt, {})[labels[names.TYPE_LABEL]] = count
        return by_attempt

    def survived(self) -> dict[str, int | float]:
        """How many requests ended on a failure of each kind. A kind without one is absent."""
        return survived_failure_counts.by_kind(self._metrics)


class FailingListener(socket.socket):
    """A loopback listener whose first accepts fail with the given errors, one each."""

    def __init__(self, *failures: OSError) -> None:
        with socket.create_server(('127.0.0.1', 0)) as listener:
            super().__init__(fileno=listener.detach())
        self._failures = collections.deque(failures)

    @override
    def accept(self) -> tuple[socket.socket, tuple[str, int]]:
        if self._failures:
            raise self._failures.popleft()
        return super().accept()


@contextlib.asynccontextmanager
async def serving(
    upstream: Upstream,
    *,
    token_source: Callable[..., anthropic_credentials.AccessToken] | None = None,
    tokens: model_exit.TokenCounter | None = None,
    requests: model_exit.OpenRequests | None = None,
    clock: Clock | None = None,
    listener: socket.socket | None = None,
    limits: model_exit.Limits = model_exit.DEFAULT_LIMITS,
) -> AsyncIterator[Served]:
    """Serve a model exit on a loopback port for the block, with `upstream` in Anthropic's place.

    The exit counts on a counter whose series `Served.counted` reads, unless `tokens` is given, and counts its
    failures where `Served.survived` reads them.
    """
    clock = Clock() if clock is None else clock
    metrics = metrics_export.InMemoryMetricReader()
    provider = sdk_metrics.MeterProvider(metric_readers=[metrics], shutdown_on_exit=False)
    listener = socket.create_server(('127.0.0.1', 0)) if listener is None else listener
    port = listener.getsockname()[1]
    async with model_exit.ModelExit(
        listener,
        token_source=TokenSource(clock) if token_source is None else token_source,
        tokens=request_tokens.RequestTokens(provider.get_meter('test')) if tokens is None else tokens,
        requests=NoOpenRequests() if requests is None else requests,
        failures=survived_failures.SurvivedFailures(provider.get_meter('test')),
        clock=clock,
        transport=httpx2.MockTransport(upstream.answer),
        limits=limits,
    ) as exit_:
        yield Served(port, exit_, metrics)


async def exchange(port: int, sent: bytes) -> bytes:
    """Send `sent` to the exit on a connection of its own, and give all it answers until it closes its side."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    try:
        writer.write(sent)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), PATIENCE_SECONDS)
    finally:
        writer.close()


class Reading:
    """Reads a streamed answer in the amounts the test asks for."""

    def __init__(self, response: httpx2.Response) -> None:
        self._pieces = response.aiter_raw()
        self._held = b''

    async def take(self, length: int) -> bytes:
        """The next `length` bytes, waited for within `PATIENCE_SECONDS`."""
        async with asyncio.timeout(PATIENCE_SECONDS):
            while len(self._held) < length:
                self._held += await anext(self._pieces)
        taken, self._held = self._held[:length], self._held[length:]
        return taken

    async def rest(self) -> bytes:
        """What remains until the answer's end."""
        async with asyncio.timeout(PATIENCE_SECONDS):
            async for piece in self._pieces:
                self._held += piece
        taken, self._held = self._held, b''
        return taken


def frame(event: str, payload: Mapping[str, object]) -> bytes:
    """One server-sent event as Anthropic frames it."""
    return f'event: {event}\ndata: {json.dumps(payload)}\n\n'.encode()


def message_start(*, model: str, usage: Mapping[str, object]) -> bytes:
    """The first event of a streamed reply, which has the model's id and the prompt's usage."""
    return frame(
        'message_start',
        {
            'type': 'message_start',
            'message': {
                'id': 'msg_01',
                'type': 'message',
                'role': 'assistant',
                'model': model,
                'content': [],
                'stop_reason': None,
                'stop_sequence': None,
                'usage': dict(usage),
            },
        },
    )


def text_block(text: str) -> bytes:
    """The three events of one text block."""
    return (
        frame(
            'content_block_start',
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
        )
        + frame(
            'content_block_delta',
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}},
        )
        + frame('content_block_stop', {'type': 'content_block_stop', 'index': 0})
    )


def message_end(*, stop_reason: str, usage: Mapping[str, object]) -> bytes:
    """The last two events of a streamed reply: the cumulative usage with the stop reason, and the stop."""
    return frame(
        'message_delta',
        {'type': 'message_delta', 'delta': {'stop_reason': stop_reason, 'stop_sequence': None}, 'usage': dict(usage)},
    ) + frame('message_stop', {'type': 'message_stop'})
