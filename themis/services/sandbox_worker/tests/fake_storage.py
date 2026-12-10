"""A stand-in for Cloud Storage's JSON API on loopback, for the worker's reads of storage.

`FakeStorage` answers the four requests `object_storage.CloudStorage` makes: the list that shows a bucket is
readable, a listing of the names under a prefix that a pattern matches, an object's metadata, and a ranged read of
one generation of an object. Of storage's pattern language it reads `*`, for characters other than `/`, and `**`,
for any characters. A bucket keeps one generation of an object, as a bucket without versioning does, so a read that
names a replaced generation finds nothing. A test states what the buckets hold, replaces or removes an object, and
reads off what the worker asked: every request with its headers, and how many reads are in progress.

`FakeCredentials` is an account for the requests to carry a token of, which a test can keep from being renewed.

Every bucket, object, byte and token is invented.
"""

from __future__ import annotations

import contextlib
import dataclasses
import http
import http.server
import json
import re
import socket
import sys
import threading
import time
import types
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from typing import override

from google.auth import credentials as google_credentials
from google.auth import exceptions as google_auth_exceptions
from google.auth import transport as google_auth_transport

_LIST = re.compile(r'/storage/v1/b/(?P<bucket>[^/]+)/o')
_METADATA = re.compile(r'/storage/v1/b/(?P<bucket>[^/]+)/o/(?P<name>[^/]+)')
_MEDIA = re.compile(r'/download/storage/v1/b/(?P<bucket>[^/]+)/o/(?P<name>[^/]+)')
_RANGE = re.compile(r'bytes=(\d+)-(\d+)')
_PIECE_BYTES = 64 * 1024


@dataclasses.dataclass(frozen=True)
class Asked:
    """One request the fake received.

    Attributes:
        path: The request's path, percent-encoded as it was sent, without its query.
        query: The query's parameters.
        headers: The request's headers, by lower-case name.
    """

    path: str
    query: dict[str, str]
    headers: dict[str, str]


@dataclasses.dataclass
class _Object:
    generation: int
    data: bytes


class FakeCredentials(google_credentials.Credentials):
    """An account whose token google-auth renews when it has none, and when storage answers 401.

    Attributes:
        renewals: How many tokens were issued. The token says which it is: `token-1`, `token-2`.
        issuer_said: While set, a renewal fails with this as the issuer's text.
    """

    def __init__(self) -> None:
        super().__init__()
        self.renewals = 0
        self.issuer_said: str | None = None

    @override
    def refresh(self, request: google_auth_transport.Request) -> None:
        del request
        if self.issuer_said is not None:
            raise google_auth_exceptions.RefreshError(self.issuer_said)
        self.renewals += 1
        self.token = f'token-{self.renewals}'

    def expire(self) -> None:
        """Have the next request renew the token."""
        self.token = None


class FakeStorage:
    """What a set of buckets holds, and how the fake answers for it.

    Attributes:
        asked: Every request received, in order.
        connections: How many connections were made to the fake.
        reading: How many reads of an object's bytes are in progress.
        broken_off: How many reads ended because the reader closed its connection before the last byte.
        failing: Statuses to answer the next requests with, one each, before anything else is looked at.
        retry_after: The `Retry-After` each of those answers carries, if any.
        on_request: Called as each request arrives, before it is answered.
        hold: While set, a read sends `hold_after` bytes, to the end of the piece that reaches them, and no more
            until `release` is set or the reader goes away.
        hold_after: How many bytes a held read sends first; 0 sends one piece.
        release: Ends the wait of the reads `hold` holds.
        pace_s: Seconds a read waits after each piece of 64 KiB.
        truncate_at: A read ends its response after this many bytes of the body, short of the length it stated.
        listing_page_names: The most names a page of a listing holds, also where the request asks for more.
        listing_ends: Unset, every page of a listing states a page after it, as a listing that never ends does.
        listing_states_names: Unset, a listing states each object's id where its name belongs.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open = 0
        self._ended = threading.Condition(self._lock)
        self._objects: dict[tuple[str, str], _Object] = {}
        self._buckets: set[str] = set()
        self._refusing: set[str] = set()
        self._generations = 1_700_000_000_000_000
        self.asked: list[Asked] = []
        self.connections = 0
        self.reading = 0
        self.broken_off = 0
        self.failing: list[int] = []
        self.retry_after: str | None = None
        self.on_request: Callable[[], None] | None = None
        self.hold = threading.Event()
        self.hold_after = 0
        self.release = threading.Event()
        self.pace_s = 0.0
        self.truncate_at: int | None = None
        self.listing_page_names = 1000
        self.listing_ends = True
        self.listing_states_names = True

    def create_bucket(self, bucket: str) -> None:
        """Have a bucket of that name, empty until an object is put."""
        with self._lock:
            self._buckets.add(bucket)

    def put(self, bucket: str, name: str, data: bytes = b'') -> int:
        """Write `data` as the object `name` of `bucket`, in place of what was there, and return its generation."""
        with self._lock:
            self._buckets.add(bucket)
            self._generations += 1
            self._objects[bucket, name] = _Object(self._generations, data)
            return self._generations

    def remove(self, bucket: str, name: str) -> None:
        """Delete the object `name` of `bucket`."""
        with self._lock:
            del self._objects[bucket, name]

    def refuse(self, bucket: str) -> None:
        """Answer every request for `bucket` as storage answers an account without the right to read it."""
        with self._lock:
            self._refusing.add(bucket)

    def _connected(self) -> None:
        with self._lock:
            self.connections += 1
            self._open += 1

    def _disconnected(self) -> None:
        with self._ended:
            self._open -= 1
            self._ended.notify_all()

    def no_connection_within(self, seconds: float) -> bool:
        """Whether every connection made to the fake has ended, once `seconds` have been waited for it at most."""
        with self._ended:
            return self._ended.wait_for(lambda: self._open == 0, seconds)

    def media_requests(self) -> list[Asked]:
        """The requests for an object's bytes, in order."""
        return [asked for asked in self.asked if _MEDIA.fullmatch(asked.path)]

    def _answer(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        url = urllib.parse.urlsplit(handler.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        headers = {name.lower(): value for name, value in handler.headers.items()}
        if self.on_request is not None:
            self.on_request()
        with self._lock:
            self.asked.append(Asked(url.path, query, headers))
            failing = self.failing.pop(0) if self.failing else None
        if failing is not None:
            # A redirect points at a path of this server, so one that was followed shows in `asked`.
            fields = {'Location': '/storage/v1/b/elsewhere/o'} if failing // 100 == 3 else {}
            if self.retry_after is not None:
                fields['Retry-After'] = self.retry_after
            _send_json(handler, failing, {'error': {'code': failing}}, fields)
            return
        for route, respond in ((_MEDIA, self._media), (_METADATA, self._metadata), (_LIST, self._list)):
            matched = route.fullmatch(url.path)
            if matched is not None:
                parts = {key: urllib.parse.unquote(value) for key, value in matched.groupdict().items()}
                with self._lock:
                    refused = parts['bucket'] in self._refusing
                    missing = parts['bucket'] not in self._buckets
                if refused:
                    _send_json(handler, http.HTTPStatus.FORBIDDEN, {'error': {'code': 403}})
                elif missing:
                    _send_json(handler, http.HTTPStatus.NOT_FOUND, {'error': {'code': 404}})
                else:
                    respond(handler, query, headers, **parts)
                return
        _send_json(handler, http.HTTPStatus.BAD_REQUEST, {'error': {'code': 400}})

    def _list(
        self, handler: http.server.BaseHTTPRequestHandler, query: dict[str, str], headers: dict[str, str], bucket: str
    ) -> None:
        del headers
        matches = _glob(query['matchGlob']) if 'matchGlob' in query else None
        with self._lock:
            names = sorted(
                name
                for of_bucket, name in self._objects
                if of_bucket == bucket
                and name.startswith(query.get('prefix', ''))
                and (matches is None or matches.fullmatch(name))
            )
        # A page's token is the last name of the page before it.
        after = query.get('pageToken')
        left = names if after is None else [name for name in names if name > after]
        page = left[: min(int(query.get('maxResults', '1000')), self.listing_page_names)]
        body: dict[str, object] = {'kind': 'storage#objects'}
        if page:
            body['items'] = [{'name' if self.listing_states_names else 'id': name} for name in page]
        if not self.listing_ends or len(page) < len(left):
            body['nextPageToken'] = page[-1] if page else (after or '')
        _send_json(handler, http.HTTPStatus.OK, body)

    def _metadata(
        self,
        handler: http.server.BaseHTTPRequestHandler,
        query: dict[str, str],
        headers: dict[str, str],
        bucket: str,
        name: str,
    ) -> None:
        del query, headers
        with self._lock:
            held = self._objects.get((bucket, name))
        if held is None:
            _send_json(handler, http.HTTPStatus.NOT_FOUND, {'error': {'code': 404}})
            return
        # The API states both as strings, since neither fits a JSON number.
        _send_json(handler, http.HTTPStatus.OK, {'generation': str(held.generation), 'size': str(len(held.data))})

    def _media(
        self,
        handler: http.server.BaseHTTPRequestHandler,
        query: dict[str, str],
        headers: dict[str, str],
        bucket: str,
        name: str,
    ) -> None:
        with self._lock:
            held = self._objects.get((bucket, name))
        if held is None or query.get('alt') != 'media' or query.get('generation') != str(held.generation):
            _send_json(handler, http.HTTPStatus.NOT_FOUND, {'error': {'code': 404}})
            return
        stated = _RANGE.fullmatch(headers.get('range', ''))
        if stated is None:
            _send_json(handler, http.HTTPStatus.BAD_REQUEST, {'error': {'code': 400}})
            return
        first, last = int(stated[1]), int(stated[2])
        if first >= len(held.data) or last < first:
            _send_json(handler, http.HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, {'error': {'code': 416}})
            return
        body = held.data[first : last + 1]
        handler.send_response(http.HTTPStatus.PARTIAL_CONTENT)
        handler.send_header('Content-Length', str(len(body)))
        handler.send_header('Content-Range', f'bytes {first}-{first + len(body) - 1}/{len(held.data)}')
        handler.send_header('X-Goog-Generation', str(held.generation))
        handler.end_headers()
        self._send_body(handler, body)

    def _send_body(self, handler: http.server.BaseHTTPRequestHandler, body: bytes) -> None:
        with self._lock:
            self.reading += 1
        sent = 0
        try:
            while sent < len(body):
                if self.truncate_at is not None and sent >= self.truncate_at:
                    handler.close_connection = True
                    return
                end = sent + _PIECE_BYTES
                if self.truncate_at is not None:
                    end = min(end, self.truncate_at)
                handler.wfile.write(body[sent:end])
                handler.wfile.flush()
                sent = end
                if self.pace_s:
                    time.sleep(self.pace_s)
                while sent >= self.hold_after and self.hold.is_set() and not self.release.wait(0.01):
                    if _peer_closed(handler):
                        raise BrokenPipeError
        except OSError:
            with self._lock:
                self.broken_off += 1
            handler.close_connection = True
        finally:
            with self._lock:
                self.reading -= 1


def _glob(pattern: str) -> re.Pattern[str]:
    """`pattern` as a regular expression over a whole object name: `**` any characters, `*` any but `/`."""
    parts = re.split(r'(\*\*|\*)', pattern)
    return re.compile(''.join({'**': '.*', '*': '[^/]*'}.get(part, re.escape(part)) for part in parts))


def _peer_closed(handler: http.server.BaseHTTPRequestHandler) -> bool:
    handler.connection.setblocking(False)
    try:
        return handler.connection.recv(1) == b''
    except BlockingIOError:
        return False
    except OSError:
        return True
    finally:
        handler.connection.setblocking(True)


def _send_json(
    handler: http.server.BaseHTTPRequestHandler,
    status: int,
    body: dict[str, object],
    headers: Mapping[str, str] = types.MappingProxyType({}),
) -> None:
    encoded = json.dumps(body).encode()
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(encoded)))
    for name, value in headers.items():
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(encoded)


@contextlib.contextmanager
def serving(storage: FakeStorage) -> Iterator[str]:
    """Serve `storage` on loopback for the block, and give the endpoint its API is at."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        @override
        def setup(self) -> None:
            super().setup()
            storage._connected()

        @override
        def finish(self) -> None:
            try:
                super().finish()
            finally:
                storage._disconnected()

        def do_GET(self) -> None:
            storage._answer(self)

        @override
        def log_message(self, format: str, *args: object) -> None:
            del format, args

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True

        @override
        def handle_error(self, request: socket.socket | tuple[bytes, socket.socket], client_address: object) -> None:
            # A reader that drops a connection it was keeping open is the worker ending a read early.
            if not isinstance(sys.exception(), ConnectionError):
                super().handle_error(request, client_address)

    server = Server(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
