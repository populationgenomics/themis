"""The model exit: the harness's one path to Anthropic, served by the worker in its own process.

See agent-harness.md §"The model exit". The harness's sandbox has no network. It has one local port, whose
listening socket the worker holds, and `ModelExit` serves that socket: HTTP/1.1, `POST /v1/messages` and nothing
else. A request that passes the check of `model_exit_request` is sent to the Messages API with the worker's access
token, and the reply is passed back as it arrives. The usage that the reply reports is added to the request-token
counter on the way (`model_exit_usage`).

Nothing of the request that arrived goes out as it arrived. The host is a constant. The path is one of two
allowed targets. Of the headers, the API version and the beta features are taken over, each as a value from an
allowed list, and every other header the exit writes itself, so a credential that arrived with the request goes
nowhere. To the beta features it adds the one that goes with its token (`_TOKEN_BETA`), which no request may ask
for. The body is the tree that was checked, written out again. How the request was framed is the HTTP
parser's business alone, because the exit frames the outgoing request itself.

The exit defends against one thing: a request that has Anthropic contact a host or store data on the harness's
behalf, or that leaves under a credential other than the worker's. It does not defend its own memory or time
against the harness. The worker serves one run, so a harness that exhausts or stalls the exit ends its own run.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import http
import json
import logging
import socket
from collections.abc import Callable
from typing import Protocol, Self

import h11
import httpx2
from anthropic.lib import credentials as anthropic_credentials

from themis.services.sandbox_worker import model_exit_request, model_exit_usage, survived_failures
from themis.telemetry import operational_names, request_tokens

_logger = logging.getLogger(__name__)

# Where every admitted request goes. A request's target is appended, and it is one of `model_exit_request.TARGETS`.
_UPSTREAM = 'https://api.anthropic.com'
_USER_AGENT = 'themis-sandbox-worker (model exit)'
# The beta feature that the Anthropic SDK sends with every request under a token from the federation exchange
# (`anthropic.lib.credentials.AccessTokenAuth`). It is absent from `model_exit_request.BETAS`.
_TOKEN_BETA = 'oauth-2025-04-20'  # noqa: S105 - the name of a beta feature

# The response headers passed back to the harness, each with the reason for it. The status and the body are always
# passed back.
RELAYED_HEADERS: tuple[model_exit_request.Allowed, ...] = (
    model_exit_request.Allowed('content-type', 'pi-ai reads a reply as a stream of events or as JSON by it'),
    model_exit_request.Allowed('request-id', "Anthropic's id of the request, which an error in the transcript names"),
    model_exit_request.Allowed('retry-after', "how long Anthropic asks to wait, which pi-ai's retry honours"),
    model_exit_request.Allowed('retry-after-ms', 'the same wait in milliseconds'),
    model_exit_request.Allowed('x-should-retry', "Anthropic's word on whether a retry can succeed"),
)

_Failure = operational_names.SurvivedFailure
_RECEIVE_BYTES = 1 << 16
# How long a refused client's remaining bytes are taken, so that it reads the refusal and not a reset.
_DRAIN_SECONDS = 5.0


@dataclasses.dataclass(frozen=True)
class Limits:
    """The three bounds of a model exit.

    Attributes:
        body_bytes: The longest request body that is read. A conversation of a million tokens with a few images
            of some MiB each is a fraction of it, and Anthropic's own bound is 128 MB. A longer body is a fault
            of the harness, which is told so before the body is read.
        request_seconds: How long a client has to send its request. A request arrives over a loopback
            connection within a fraction of a second, so a client that takes this long is stuck, and its
            connection is closed.
        upstream_seconds: How long Anthropic may take to accept a connection, and how long it may send nothing
            before or within a reply. A reply that is not streamed sends nothing until the model has finished,
            which is why the bound is the ten minutes the Anthropic SDK allows.
    """

    body_bytes: int = 32 << 20
    request_seconds: float = 120.0
    upstream_seconds: float = 600.0


DEFAULT_LIMITS = Limits()


class TokenCounter(Protocol):
    """Where the tokens of each attempt are counted: `request_tokens.RequestTokens` in the worker."""

    def add(self, usage: request_tokens.TokenUsage, *, model: str, stop_reason: str) -> None: ...


class OpenRequests(Protocol):
    """Where the exit notes each request for as long as it is open: `harness_hatch.HarnessCalls` in the worker."""

    def working(self) -> contextlib.AbstractContextManager[None]: ...


class _UpstreamError(Exception):
    """The exit could not put a request to Anthropic. The message is for the client."""


class ModelExit:
    """Serves one listening socket as the model exit, from `start` until `aclose`.

    The listener, the connections accepted from it and the HTTP client to Anthropic belong to this object, and
    `aclose` closes them all. Everything runs on the event loop that `start` is called on, except the token
    source and the check of a body, which are called on threads. `wait` tells the owner that the exit has
    stopped serving.
    """

    def __init__(
        self,
        listener: socket.socket,
        *,
        token_source: anthropic_credentials.AccessTokenProvider,
        tokens: TokenCounter,
        requests: OpenRequests,
        failures: survived_failures.SurvivedFailures,
        clock: Callable[[], float],
        transport: httpx2.AsyncBaseTransport | None = None,
        limits: Limits = DEFAULT_LIMITS,
    ) -> None:
        """Prepare to serve `listener`. Nothing is accepted before `start`.

        Args:
            listener: A listening TCP socket, as a `postern.forward.Handoff` holds one for a launch's port.
            token_source: Exchanges the worker's identity for a short-lived access token, as
                `anthropic_wif.credentials` does. It is called on a thread when no token is held, when the held
                one is close to its expiry, and when Anthropic answered 401 to the held one. It may block.
            tokens: Counts the tokens of every attempt that a reply reports.
            requests: Notes each admitted request as open from its check until its reply has ended or its client
                has left, by which the worker tells a run that still advances.
            failures: Counts each request that ends on a failure, by its cause. The harness is told of each as
                well, and tries again or fails its run.
            clock: The seconds since the epoch, by which a token's expiry is judged.
            transport: Carries the requests to Anthropic. The default connects to it; a test gives a stand-in.
            limits: The bounds on a request's length and on the two waits.
        """
        self._listener = listener
        self._token_cache = anthropic_credentials.TokenCache(token_source, time_source=clock)
        self._tokens = tokens
        self._requests = requests
        self._failures = failures
        self._transport = transport
        self._limits = limits
        self._client: httpx2.AsyncClient | None = None
        self._accepting: asyncio.Task[None] | None = None
        self._stopped: asyncio.Future[None] | None = None
        self._connections: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def start(self) -> None:
        """Begin to accept connections on the listener, on the running event loop.

        Raises:
            RuntimeError: The exit was started before.
        """
        if self._client is not None:
            raise RuntimeError('the model exit was started before')
        self._listener.setblocking(False)
        self._client = httpx2.AsyncClient(
            transport=self._transport,
            # The environment's proxy settings would decide where a request goes.
            trust_env=False,
            follow_redirects=False,
            timeout=self._limits.upstream_seconds,
        )
        self._stopped = asyncio.get_running_loop().create_future()
        self._accepting = asyncio.create_task(self._accept())
        self._accepting.add_done_callback(self._accepting_ended)

    async def wait(self) -> None:
        """Wait until the exit has stopped serving.

        This returns once `aclose` was called. Requests in progress go on after the accepting has failed, and
        `aclose` is still the owner's to call.

        Raises:
            RuntimeError: The exit was not started.
            OSError: The listener failed, and the exit accepts no further connection. An error of another kind
                that ended the accepting is raised in the same way.
        """
        if self._stopped is None:
            raise RuntimeError('the model exit was not started')
        await asyncio.shield(self._stopped)

    async def aclose(self) -> None:
        """Stop accepting, end every request in progress, and close the listener. Idempotent.

        A request in progress is cancelled: its connection to Anthropic is closed, and the tokens that its reply
        had reported by then are counted.
        """
        tasks = [*([self._accepting] if self._accepting is not None else []), *self._connections]
        self._accepting = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()
        self._listener.close()
        if self._stopped is not None and not self._stopped.done():
            self._stopped.set_result(None)

    async def _accept(self) -> None:
        """Accept connections and serve each on a task of its own.

        Raises:
            OSError: The listener failed.
        """
        loop = asyncio.get_running_loop()
        while True:
            try:
                connection, _ = await loop.sock_accept(self._listener)
            except ConnectionAbortedError:
                # The client was gone again before its connection was accepted.
                continue
            task = asyncio.create_task(self._serve(connection))
            self._connections.add(task)
            # A callback and not the task's own code: a task that is cancelled before its first step runs none.
            task.add_done_callback(functools.partial(self._served, connection))

    def _accepting_ended(self, accepting: asyncio.Task[None]) -> None:
        """Tell `wait` of an accepting that failed. After its own cancellation of the task, `aclose` tells it."""
        if accepting.cancelled() or self._stopped is None or self._stopped.done():
            return
        failed = accepting.exception()
        if failed is None:
            return
        _logger.error('the model exit accepts no further connection', exc_info=failed)
        self._stopped.set_exception(failed)
        # Retrieved here, since it is logged here: an owner that never calls `wait` leaves no second report.
        self._stopped.exception()

    def _served(self, connection: socket.socket, serving: asyncio.Task[None]) -> None:
        connection.close()
        self._connections.discard(serving)

    async def _serve(self, connection: socket.socket) -> None:
        """Serve the one request of `connection`."""
        try:
            connection.setblocking(False)
            await self._serve_request(connection)
        except OSError as broken:
            _logger.info('a connection to the model exit broke: %s', type(broken).__name__)
        except Exception:
            # A fault of the exit's own code, an answer it could not frame among them, ends this connection alone.
            _logger.exception('the model exit failed on a connection, and closed it')

    async def _serve_request(self, connection: socket.socket) -> None:
        parser = h11.Connection(h11.SERVER)
        try:
            async with asyncio.timeout(self._limits.request_seconds):
                received = await self._request(connection, parser)
            if received is None:
                return
            head, body = received
            # On a thread, because a long body takes the parser a while and the loop has replies to relay.
            checked = await asyncio.to_thread(model_exit_request.check_body, body)
        except TimeoutError:
            _logger.warning('a client of the model exit did not send its request in time')
            return
        except model_exit_request.RefusedError as refused:
            # The detail can quote the request, so the log has the rule and the place alone.
            _logger.warning(
                'the model exit refused a request under its rule %r, at %s', refused.rule.value, refused.where
            )
            self._failures.count(_Failure.MODEL_REQUEST_NOT_ADMITTED)
            await self._answer(connection, parser, refused.status, refused.error_type, refused.message)
            await self._drain(connection)
            return
        except h11.RemoteProtocolError as malformed:
            _logger.warning('the model exit was sent what is no HTTP/1.1 request')
            await self._answer(
                connection,
                parser,
                http.HTTPStatus(malformed.error_status_hint),
                'invalid_request_error',
                'the model exit could not read this request as HTTP/1.1',
            )
            await self._drain(connection)
            return
        with self._requests.working():
            await self._forward(connection, parser, head, checked)

    async def _request(
        self, connection: socket.socket, parser: h11.Connection
    ) -> tuple[model_exit_request.Head, bytes] | None:
        """Read the connection's request: its checked head and its body, or `None` where the client sent none.

        Raises:
            model_exit_request.RefusedError: The head is not one the exit serves, or the body is longer than the
                bound.
            h11.RemoteProtocolError: What arrived is not an HTTP/1.1 request.
            OSError: The connection broke.
        """
        loop = asyncio.get_running_loop()
        head: model_exit_request.Head | None = None
        body = bytearray()
        while True:
            event = parser.next_event()
            if event is h11.NEED_DATA:
                parser.receive_data(await loop.sock_recv(connection, _RECEIVE_BYTES))
            elif isinstance(event, h11.Request):
                head = model_exit_request.check_head(event.method, event.target, event.headers)
                # Refused from the length the head gives where it gives one, before the body is read.
                stated = next((int(value) for name, value in event.headers if name == b'content-length'), 0)
                if stated > self._limits.body_bytes:
                    raise self._too_long()
            elif isinstance(event, h11.Data):
                body += event.data
                if len(body) > self._limits.body_bytes:
                    raise self._too_long()
            elif isinstance(event, h11.EndOfMessage) and head is not None:
                return head, bytes(body)
            else:
                return None

    def _too_long(self) -> model_exit_request.RefusedError:
        return model_exit_request.RefusedError(
            model_exit_request.Rule.BODY_SIZE, 'the body', f'it is longer than {self._limits.body_bytes} bytes'
        )

    async def _answer(
        self, connection: socket.socket, parser: h11.Connection, status: http.HTTPStatus, error_type: str, message: str
    ) -> None:
        """Answer with an error of the exit's own, in the shape of an Anthropic error.

        Raises:
            OSError: The answer could not be sent.
            h11.LocalProtocolError: The connection is in no state to carry an answer.
        """
        body = json.dumps({'type': 'error', 'error': {'type': error_type, 'message': message}}).encode()
        fields = [('content-type', 'application/json'), ('content-length', str(len(body))), ('connection', 'close')]
        answer = _sent(parser, h11.Response(status_code=status, headers=fields))
        # h11 carries no body in answer to HEAD, for which the head is the whole answer.
        with contextlib.suppress(h11.LocalProtocolError):
            answer += _sent(parser, h11.Data(data=body)) + _sent(parser, h11.EndOfMessage())
        await asyncio.get_running_loop().sock_sendall(connection, answer)

    async def _drain(self, connection: socket.socket) -> None:
        """Take what a refused client still sends, for a few seconds, so that it reads the refusal and not a reset."""
        loop = asyncio.get_running_loop()
        with contextlib.suppress(OSError):
            connection.shutdown(socket.SHUT_WR)
            async with asyncio.timeout(_DRAIN_SECONDS):
                while await loop.sock_recv(connection, _RECEIVE_BYTES):
                    pass

    async def _forward(
        self, connection: socket.socket, parser: h11.Connection, head: model_exit_request.Head, body: bytes
    ) -> None:
        """Put the request to Anthropic and relay the reply, for as long as the client stays.

        Raises:
            OSError: The client's connection broke.
            h11.LocalProtocolError: The reply could not be framed for the client.
        """
        relay = asyncio.create_task(self._relay(connection, parser, head, body))
        gone = asyncio.create_task(_gone(connection))
        try:
            await asyncio.wait({relay, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            left = not relay.done()
            relay.cancel()
            gone.cancel()
            await asyncio.gather(relay, gone, return_exceptions=True)
        if left:
            _logger.info('a client of the model exit left before its reply had ended')
        elif not relay.cancelled():
            relay.result()

    async def _relay(
        self, connection: socket.socket, parser: h11.Connection, head: model_exit_request.Head, body: bytes
    ) -> None:
        loop = asyncio.get_running_loop()
        try:
            response = await self._reply(head, body)
        except _UpstreamError as failed:
            await self._answer(connection, parser, http.HTTPStatus.BAD_GATEWAY, 'api_error', str(failed))
            return
        reader: model_exit_usage.Reader | None = None
        try:
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                _logger.error('Anthropic answered a model request in an encoding the model exit did not ask for')
                await self._answer(
                    connection,
                    parser,
                    http.HTTPStatus.BAD_GATEWAY,
                    'api_error',
                    'the model exit got a reply from Anthropic in an encoding it did not ask for',
                )
                return
            if response.status_code >= http.HTTPStatus.BAD_REQUEST:
                _logger.warning(
                    'Anthropic answered a model request with status %d (request id %s)',
                    response.status_code,
                    response.headers.get('request-id'),
                )
                self._failures.count(_refusal(response.status_code))
            fields = [(name, value) for name in _RELAYED if (value := response.headers.get(name)) is not None]
            fields.append(('connection', 'close'))
            await loop.sock_sendall(
                connection, _sent(parser, h11.Response(status_code=response.status_code, headers=fields))
            )
            reader = _reader(response)
            if reader is None and response.status_code == http.HTTPStatus.OK:
                _logger.warning(
                    'a reply to a model request is neither a stream nor JSON, and no tokens are counted for it'
                )
            async for piece in response.aiter_raw():
                if reader is not None:
                    reader = _fed(reader, piece)
                await loop.sock_sendall(connection, _sent(parser, h11.Data(data=piece)))
            await loop.sock_sendall(connection, _sent(parser, h11.EndOfMessage()))
        except httpx2.HTTPError as broken:
            # The client's connection is closed short of the reply's end, which the client reads as a failed request.
            _logger.warning("Anthropic's reply to a model request broke off: %s", type(broken).__name__)
            self._failures.count(_Failure.MODEL_REPLY_BROKEN)
        finally:
            if reader is not None:
                self._count(reader)
            await response.aclose()

    async def _reply(self, head: model_exit_request.Head, body: bytes) -> httpx2.Response:
        """Put the request to Anthropic, and give the reply once its status and headers have arrived.

        A 401 is answered by one further attempt with a new token, as the Anthropic SDK does it: a token can be
        revoked before its expiry.

        Raises:
            _UpstreamError: No token could be had, or Anthropic could not be reached.
        """
        response = await self._send(head, body)
        if response.status_code != http.HTTPStatus.UNAUTHORIZED:
            return response
        await response.aclose()
        self._token_cache.invalidate()
        _logger.warning('Anthropic answered 401 to the access token, and the request is sent again with a new one')
        return await self._send(head, body)

    async def _send(self, head: model_exit_request.Head, body: bytes) -> httpx2.Response:
        if self._client is None:
            raise RuntimeError('the model exit was not started')
        try:
            # On a thread: the cache calls the token source when its token is close to its expiry.
            token = await asyncio.to_thread(self._token_cache.get_token)
        except Exception as failed:
            _logger.exception('the model exit could not get an access token')
            self._failures.count(_Failure.MODEL_TOKEN_NOT_OBTAINED)
            raise _UpstreamError('the model exit could not get an access token for Anthropic') from failed
        request = self._client.build_request(
            'POST',
            _UPSTREAM + head.target,
            headers={
                'authorization': f'Bearer {token}',
                'anthropic-version': head.version,
                'anthropic-beta': ','.join((*head.betas, _TOKEN_BETA)),
                'content-type': 'application/json',
                'accept-encoding': 'identity',
                'user-agent': _USER_AGENT,
            },
            content=body,
        )
        try:
            return await self._client.send(request, stream=True)
        except httpx2.HTTPError as failed:
            _logger.warning('the model exit could not reach Anthropic: %s', type(failed).__name__)
            self._failures.count(_Failure.MODEL_UNREACHABLE)
            raise _UpstreamError(f'the model exit could not reach Anthropic ({type(failed).__name__})') from failed

    def _count(self, reader: model_exit_usage.Reader) -> None:
        """Add what `reader` read of a reply to the counter. A fault here is logged and goes no further."""
        try:
            attempts = reader.attempts()
            for attempt in attempts:
                self._tokens.add(attempt.usage, model=attempt.model, stop_reason=attempt.stop_reason)
                if attempt.usage.cache_creation is None and attempt.usage.cache_creation_input_tokens:
                    _logger.warning(
                        'a reply to a model request did not say how long its cache writes are kept, '
                        'and they are counted as kept five minutes'
                    )
        except Exception:
            _logger.exception("the model exit could not count a reply's tokens")
            return
        if not attempts:
            _logger.warning('a reply to a model request reported no usage, and no tokens are counted for it')


_RELAYED = tuple(header.value for header in RELAYED_HEADERS)


def _refusal(status: int) -> operational_names.SurvivedFailure:
    """The kind of failure that a reply of `status`, which is 400 or more, is counted as.

    A 401 reaches here only as the answer to a token that the exit renewed for this request (`ModelExit._reply`).
    """
    if status in (http.HTTPStatus.UNAUTHORIZED, http.HTTPStatus.FORBIDDEN):
        return _Failure.MODEL_ACCESS_REFUSED
    if status == http.HTTPStatus.TOO_MANY_REQUESTS:
        return _Failure.MODEL_RATE_LIMITED
    if status < http.HTTPStatus.INTERNAL_SERVER_ERROR:
        return _Failure.MODEL_REQUEST_REFUSED
    return _Failure.MODEL_FAULT


async def _gone(connection: socket.socket) -> None:
    """Return once the client has closed its side of `connection`. What it sends after its request is passed over."""
    loop = asyncio.get_running_loop()
    with contextlib.suppress(OSError):
        while await loop.sock_recv(connection, _RECEIVE_BYTES):
            pass


def _reader(response: httpx2.Response) -> model_exit_usage.Reader | None:
    """What reads the usage of `response`, or `None` for a reply that reports none, as an error does."""
    if response.status_code != http.HTTPStatus.OK:
        return None
    content_type = response.headers.get('content-type', '').partition(';')[0].strip().lower()
    if content_type == 'text/event-stream':
        return model_exit_usage.StreamReader()
    if content_type == 'application/json':
        return model_exit_usage.MessageReader()
    return None


def _fed(reader: model_exit_usage.Reader, piece: bytes) -> model_exit_usage.Reader | None:
    """Give `piece` to `reader`, and give the reader back, or `None` after a fault of it, which is logged."""
    try:
        reader.feed(piece)
    except Exception:
        _logger.exception("the model exit could not read a reply's usage, and counts no tokens for it")
        return None
    return reader


def _sent(parser: h11.Connection, event: h11.Response | h11.Data | h11.EndOfMessage) -> bytes:
    """The bytes that put `event` on the connection.

    Raises:
        h11.LocalProtocolError: The connection is in no state to carry `event`.
    """
    data = parser.send(event)
    if data is None:
        raise h11.LocalProtocolError('the connection is closed')
    return data
