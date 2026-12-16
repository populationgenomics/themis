"""The worker's reads of Cloud Storage, made as the worker's own account.

`CloudStorage` makes the four requests the worker has of storage, each a call of the JSON API: whether a bucket
can be read at all (`require_readable`), which objects of a bucket have a name of a given form (`names`), which
generation and size an object has (`pin`), and a read of a range of bytes of one generation of an object (`open`).
A read names the generation, so it gives the bytes that generation has or fails: an object that was replaced since
it was pinned is not read as its replacement.

The requests go through google-auth's transport for urllib3, which attaches the account's token and renews it. The
storage client library is not used: its download to a stream hands the body on in pieces of 8 KiB and keeps the
response to itself, and a caller here reads large pieces and has to end a read early when its own reader goes away.

A read asks for the object as it is stored. Storage would otherwise decompress an object stored with a gzip content
encoding as it serves it, and it ignores the range of such a request.

A request is bounded as a whole (`REQUEST_BUDGET_S`). It is tried again after a failure that may pass, by this module
and not by urllib3, whose retries wait for as long as a response's `Retry-After` says.
"""

from __future__ import annotations

import contextlib
import dataclasses
import http
import json
import logging
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping

import urllib3
from google.auth import compute_engine
from google.auth import credentials as google_credentials
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport import urllib3 as google_auth_urllib3

ENDPOINT = 'https://storage.googleapis.com'
_CONNECT_TIMEOUT_S = 10.0
# How long a response may stall between two reads.
_READ_TIMEOUT_S = 30.0
_TIMEOUT = urllib3.Timeout(connect=_CONNECT_TIMEOUT_S, read=_READ_TIMEOUT_S)
# An attempt that waits out both timeouts has its response's head, or has failed, after this long.
_ATTEMPT_S = _CONNECT_TIMEOUT_S + _READ_TIMEOUT_S
# The statuses storage asks a client to try again after, with a growing wait.
_RETRIED_STATUSES = (408, 429, 500, 502, 503, 504)
# The wait before each further attempt. A response's `Retry-After` is not read.
_RETRY_WAITS_S = (0.25, 0.5, 1.0)
# What one request may take until its response's head is there or it has failed, its further attempts and the waits
# before them included: a further attempt is made only while a whole one still fits. It is under the default time
# limit of a `shell` call (`tool.DEFAULT_TIMEOUT_S`), since a thread that waits for storage cannot be made to stop,
# whether the reader it serves has gone or the checks at the start have run out of time.
REQUEST_BUDGET_S = 90.0
# How much the worker reads of an answer it has no further use for, so that the connection can carry the next
# request. Storage's answers about an error, a bucket or an object's metadata are well under this.
_ANSWER_REST_BYTES = 16 * 1024
# The most names storage puts into one page of a listing, which is also what it puts there when asked for more.
_LISTING_PAGE_NAMES = 1000
# The most pages one listing asks for. Storage may end a page before it is full, so a listing of few names can
# take more than one page, and a listing that storage never ends stops here.
_LISTING_PAGES = 8
# The most bytes the worker reads of one page: an object's name is at most 1024 bytes, written as JSON.
_LISTING_PAGE_BYTES = 8 * 1024 * 1024

_logger = logging.getLogger(__name__)


class StorageRefusedError(Exception):
    """Storage refuses the worker's account, or holds no bucket under the name."""


class ObjectNotFoundError(Exception):
    """The bucket holds no object under the name, or no longer holds the generation that was asked for."""


class StorageFaultError(Exception):
    """A request to storage failed in a way a later one might not, or the worker could not get its token for one.

    The message holds no bucket and no object name.
    """


class ListingTooLongError(Exception):
    """A listing matches more objects than its caller takes, or storage did not end it within the pages one asks for.

    The message holds no bucket and no object name.
    """


@dataclasses.dataclass(frozen=True)
class PinnedObject:
    """One generation of one object, which is what a session reads of a file.

    Attributes:
        bucket: The bucket that holds the object.
        name: The object's name.
        generation: The generation that was live when the object was pinned.
        size: The bytes that generation has.
    """

    bucket: str
    name: str
    generation: int
    size: int


def connection_pool(*, connections: int) -> urllib3.PoolManager:
    """The connections a `CloudStorage` reads over: up to `connections` kept open.

    A response's certificate is checked against the system's trust store, which is urllib3's default. The pool
    retries nothing, and its timeouts are those of the requests that state none: google-auth's for a token.
    """
    return urllib3.PoolManager(maxsize=connections, retries=False, timeout=_TIMEOUT)


class CloudStorage:
    """Reads of Cloud Storage over one pool of connections. Its methods may be called from several threads at once."""

    def __init__(
        self,
        pool: urllib3.PoolManager,
        *,
        endpoint: str,
        credentials: google_credentials.Credentials | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Read over `pool`.

        Args:
            pool: The connections each request is made over.
            endpoint: The scheme and host of the JSON API.
            credentials: Whose token each request carries; `None` for storage that asks for none.
            clock: The seconds that have passed, by which a request's budget is counted. A listing's deadline
                is counted by `time.monotonic()` (`names`).
            sleep: Waits the given seconds before a further attempt.
        """
        self._pool = pool
        self._http = pool if credentials is None else google_auth_urllib3.AuthorizedHttp(credentials, http=pool)
        self._endpoint = endpoint
        self._clock = clock
        self._sleep = sleep
        self._closed = False

    def close(self) -> None:
        """Close the connections that are kept open, and make no further attempt of any request.

        A request that another thread has under way ends with the attempt it is in, as a fault, and that
        attempt's connection is closed and not kept. Each pool is closed here by name: urllib3's manager only
        forgets its pools when it is cleared, and a forgotten pool closes its connections once nothing refers to
        it, which a response that an error's traceback holds still does.
        """
        self._closed = True
        pools = [self._pool.pools[key] for key in self._pool.pools.keys()]  # noqa: SIM118 - no iteration over it
        self._pool.clear()
        for pool in pools:
            pool.close()

    def require_readable(self, bucket: str) -> None:
        """Pass when the account may list `bucket`, which shows that the bucket exists and admits the account.

        Raises:
            StorageRefusedError: Storage refuses the account, or holds no bucket under the name.
            StorageFaultError: The request failed otherwise.
        """
        url = f'{self._endpoint}/storage/v1/b/{_quoted(bucket)}/o'
        response = self._get(url, {'maxResults': '1', 'fields': 'kind'}, {})
        try:
            if response.status == http.HTTPStatus.NOT_FOUND:
                raise StorageRefusedError
            _require(response, http.HTTPStatus.OK)
        finally:
            _finish(response)

    def names(self, bucket: str, *, prefix: str, glob: str, limit: int, deadline: float) -> list[str]:
        """The names of the objects of `bucket` that start with `prefix` and that `glob` matches, in their order.

        Storage answers a listing in pages, and each page is one request. The pages are asked for one after the
        other until storage states no further one, so a listing costs as many requests as it has pages: one where
        at most 1000 names match and storage fills its page. No page is asked for once `deadline` has passed. A
        page that is under way then is not interrupted, and the listing ends when that request does.

        Args:
            bucket: The bucket to list.
            prefix: What every name starts with, which keeps storage from matching the rest of the bucket.
            glob: Storage's own pattern for a whole name, in which `*` stands for characters other than `/`.
            limit: The most names the listing may come to.
            deadline: The `time.monotonic()` reading from which the listing asks for no page. The caller's
                checks count their deadline by that clock (`file_checks`), so the listing does too, whatever
                clock the client was made with.

        Raises:
            ListingTooLongError: More than `limit` objects match, or storage had not ended the listing after
                `_LISTING_PAGES` pages.
            StorageRefusedError: Storage refuses the account, or holds no bucket under the name.
            StorageFaultError: A request failed otherwise, or a page is too large or is no list of names.
            TimeoutError: `deadline` passed before storage ended the listing.
        """
        url = f'{self._endpoint}/storage/v1/b/{_quoted(bucket)}/o'
        names: list[str] = []
        page_token: str | None = None
        for _ in range(_LISTING_PAGES):
            if time.monotonic() >= deadline:
                raise TimeoutError('a listing had not ended by its deadline')
            query = {
                'prefix': prefix,
                'matchGlob': glob,
                # One name past the limit shows that the limit is passed, and no page has to hold more.
                'maxResults': str(min(_LISTING_PAGE_NAMES, limit + 1 - len(names))),
                'fields': 'items/name,nextPageToken',
            }
            if page_token is not None:
                query['pageToken'] = page_token
            page_names, page_token = self._listing_page(url, query)
            names += page_names
            if len(names) > limit:
                raise ListingTooLongError(f'a listing matches more than the {limit} objects its caller takes')
            if page_token is None:
                return names
        raise ListingTooLongError(f'storage had not ended a listing after {_LISTING_PAGES} pages')

    def _listing_page(self, url: str, query: Mapping[str, str]) -> tuple[list[str], str | None]:
        """One page of a listing: its names, and the token of the page after it where storage states one.

        Raises:
            StorageRefusedError: Storage refuses the account, or holds no bucket under the name.
            StorageFaultError: The request failed otherwise, or its answer is too large or is no list of names.
        """
        response = self._get(url, query, {})
        try:
            if response.status == http.HTTPStatus.NOT_FOUND:
                raise StorageRefusedError
            _require(response, http.HTTPStatus.OK)
            try:
                body = response.read(_LISTING_PAGE_BYTES + 1)
                if len(body) > _LISTING_PAGE_BYTES:
                    raise StorageFaultError('storage answered a listing with a page larger than the worker reads')
                page = json.loads(body)
                # A page without a match has no `items`, and the last page has no `nextPageToken`.
                names = [item['name'] for item in page.get('items', [])]
                token = page.get('nextPageToken')
            except (urllib3.exceptions.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
                raise StorageFaultError("storage's answer to a listing is no list of names") from error
            if not all(isinstance(name, str) for name in names) or not isinstance(token, str | None):
                raise StorageFaultError("storage's answer to a listing is no list of names")
            return names, token
        finally:
            _finish(response)

    def pin(self, bucket: str, name: str) -> PinnedObject:
        """The live generation of the object `name` of `bucket`, and its size.

        Raises:
            ObjectNotFoundError: The bucket holds no such object.
            StorageRefusedError: Storage refuses the account.
            StorageFaultError: The request failed otherwise, or its answer states no generation or no size.
        """
        url = f'{self._endpoint}/storage/v1/b/{_quoted(bucket)}/o/{_quoted(name)}'
        response = self._get(url, {'fields': 'generation,size'}, {})
        try:
            if response.status == http.HTTPStatus.NOT_FOUND:
                raise ObjectNotFoundError
            _require(response, http.HTTPStatus.OK)
            try:
                stated = json.loads(response.read())
                return PinnedObject(bucket, name, generation=int(stated['generation']), size=int(stated['size']))
            except (urllib3.exceptions.HTTPError, ValueError, KeyError, TypeError) as error:
                raise StorageFaultError("storage's answer for an object states no generation or no size") from error
        finally:
            _finish(response)

    def open(self, pinned: PinnedObject, *, first: int, last: int) -> ObjectRead:
        """Start a read of the bytes `first` to `last`, both included, of `pinned`.

        Args:
            pinned: The generation to read.
            first: The offset of the first byte.
            last: The offset of the last byte, below the generation's size.

        Returns:
            The read, which the caller closes.

        Raises:
            ObjectNotFoundError: Storage no longer holds that generation of the object.
            StorageRefusedError: Storage refuses the account.
            StorageFaultError: The request failed otherwise, or storage answered with anything but that range.
        """
        url = f'{self._endpoint}/download/storage/v1/b/{_quoted(pinned.bucket)}/o/{_quoted(pinned.name)}'
        # Accept-Encoding: gzip has storage serve a gzip-encoded object as stored, where it would otherwise
        # decompress it and ignore the range.
        headers = {'Range': f'bytes={first}-{last}', 'Accept-Encoding': 'gzip'}
        response = self._get(url, {'alt': 'media', 'generation': str(pinned.generation)}, headers)
        try:
            if response.status == http.HTTPStatus.NOT_FOUND:
                raise ObjectNotFoundError
            _require(response, http.HTTPStatus.PARTIAL_CONTENT)
            if response.headers.get('Content-Length') != str(last - first + 1):
                raise StorageFaultError('storage answered a read with another length than its range has')
        except BaseException:
            _finish(response)
            raise
        return ObjectRead(response)

    def _get(self, url: str, query: Mapping[str, str], headers: Mapping[str, str]) -> urllib3.BaseHTTPResponse:
        """Storage's answer to one GET, which is asked again after a failure that may pass, within the budget.

        Returns:
            The first answer with a status storage does not ask to be tried again after, or the last answer.

        Raises:
            StorageFaultError: The last attempt got no answer, or google-auth could not get the account's token,
                which is not tried again here: google-auth has made its own attempts. Or the client was closed
                before an attempt, which is then not made.
        """
        deadline = self._clock() + REQUEST_BUDGET_S
        waits = iter(_RETRY_WAITS_S)
        while True:
            if self._closed:
                raise StorageFaultError('the storage client was closed before a request to storage had its answer')
            try:
                response = self._attempt(url, query, headers)
            except google_auth_exceptions.GoogleAuthError as error:
                # The type alone: the error's text can repeat what the token's issuer answered.
                failure = f'the worker could not get a token for storage ({type(error).__name__})'
                _logger.error(failure)
                raise StorageFaultError(failure) from error
            except urllib3.exceptions.HTTPError as error:
                wait = self._wait_before_another(waits, deadline)
                if wait is None:
                    raise StorageFaultError(f'a request to storage got no answer ({type(error).__name__})') from error
            else:
                wait = self._wait_before_another(waits, deadline) if response.status in _RETRIED_STATUSES else None
                if wait is None:
                    return response
                # The connection goes with the answer: a read of the answer's rest could stall outside the budget.
                _discard(response)
            self._sleep(wait)

    def _attempt(self, url: str, query: Mapping[str, str], headers: Mapping[str, str]) -> urllib3.BaseHTTPResponse:
        # redirect=False: the token goes to the endpoint and nowhere a response points.
        # retries=False: urllib3's own retries sleep for as long as a response's Retry-After says.
        return self._http.request(
            'GET',
            url,
            fields=dict(query),
            headers=dict(headers),
            preload_content=False,
            redirect=False,
            retries=False,
            timeout=_TIMEOUT,
        )

    def _wait_before_another(self, waits: Iterator[float], deadline: float) -> float | None:
        """The seconds to wait before a further attempt, or `None` where the request gets no further one.

        It gets none once it has had as many as there are waits, and none that could end after `deadline`.
        """
        wait = next(waits, None)
        if wait is None or self._clock() + wait + _ATTEMPT_S > deadline:
            return None
        return wait


class ObjectRead:
    """A read in progress: the bytes of one range, in the order stored."""

    def __init__(self, response: urllib3.BaseHTTPResponse) -> None:
        self._response = response

    def chunks(self, size: int) -> Iterator[bytes]:
        """The range's bytes in pieces of at most `size`, each read from storage as it is asked for.

        Raises:
            StorageFaultError: The response ended early, stalled or broke off.
        """
        try:
            while chunk := self._response.read(size, decode_content=False):
                yield chunk
        except (urllib3.exceptions.HTTPError, OSError) as error:
            raise StorageFaultError(f'a read from storage broke off ({type(error).__name__})') from error

    def abort(self) -> None:
        """End the read from another thread than the one that is reading, which then finds it broken off."""
        # A close would wait for the read in progress; shutting the socket down ends that read.
        with contextlib.suppress(ValueError, RuntimeError, OSError):
            self._response.shutdown()

    def close(self) -> None:
        """End the read.

        One that was read to its end leaves its connection open for the next. One that was not costs its
        connection, however little is left: what is left of a range can be large, and reading it would hold the
        caller for a reader that has gone.
        """
        _discard(self._response)


def as_instance_account(*, connections: int) -> CloudStorage:
    """Cloud Storage as the account of the instance the worker runs on, whose token the metadata server issues."""
    pool = connection_pool(connections=connections)
    return CloudStorage(pool, endpoint=ENDPOINT, credentials=compute_engine.Credentials())


def _quoted(part: str) -> str:
    return urllib.parse.quote(part, safe='')


def _discard(response: urllib3.BaseHTTPResponse) -> None:
    """Give a response's connection back if its body was read to the end, and drop the connection otherwise."""
    if response.closed:
        response.release_conn()
    else:
        response.close()


def _finish(response: urllib3.BaseHTTPResponse) -> None:
    """Give back the connection of a short answer: one that ends within `_ANSWER_REST_BYTES` of where it was left.

    The rest of such an answer is read, which is what frees its connection for the next request. A longer answer,
    and one whose rest does not arrive, costs its connection.
    """
    rest = response.length_remaining
    # `None` where the answer states no length: it is short if it ends within the bytes read here.
    if not response.closed and (rest is None or rest <= _ANSWER_REST_BYTES):
        with contextlib.suppress(urllib3.exceptions.HTTPError, OSError):
            response.read(_ANSWER_REST_BYTES, decode_content=False)
    _discard(response)


def _require(response: urllib3.BaseHTTPResponse, expected: http.HTTPStatus) -> None:
    """Pass when `response` has the status `expected`.

    Raises:
        StorageRefusedError: The status says that storage refuses the account.
        StorageFaultError: Any other status. One is 401, which says that storage does not take the token the
            request carried, after google-auth renewed it, and nothing about what the account may read.
    """
    if response.status == expected:
        return
    if response.status == http.HTTPStatus.FORBIDDEN:
        raise StorageRefusedError
    raise StorageFaultError(f'storage answered a request with status {response.status}')
