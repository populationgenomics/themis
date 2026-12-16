"""The worker's reads of storage, against a stand-in for the JSON API on loopback (`fake_storage`)."""

from __future__ import annotations

import logging
import time
import urllib.parse
from collections.abc import Callable, Iterator

import pytest

from themis.services.sandbox_worker import object_storage, tool
from themis.services.sandbox_worker.tests import fake_storage

_BUCKET = 'example-ds-a'
# A name with the characters a URL path would read as structure.
_NAME = 'cram/a b/inst-0042?x#y.cram'
_DATA = bytes(range(256)) * 1024
_WAIT_S = 10  # a read that was not let go fails a test this way, never by hanging the suite


class _Clock:
    """Seconds that pass only as a test has them pass, and by each wait a request asks for."""

    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def read(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def storage() -> fake_storage.FakeStorage:
    return fake_storage.FakeStorage()


@pytest.fixture
def endpoint(storage: fake_storage.FakeStorage) -> Iterator[str]:
    with fake_storage.serving(storage) as served:
        yield served


@pytest.fixture
def reads(endpoint: str) -> object_storage.CloudStorage:
    return object_storage.CloudStorage(object_storage.connection_pool(connections=4), endpoint=endpoint)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """The time a test's requests are counted in. A request that sleeps in real time fails its test."""

    def slept(seconds: float) -> None:
        raise AssertionError(f'a request slept {seconds} s of real time')

    monkeypatch.setattr(time, 'sleep', slept)
    return _Clock()


@pytest.fixture
def timed(endpoint: str, clock: _Clock) -> object_storage.CloudStorage:
    """Reads whose budget and waits are counted on `clock`."""
    pool = object_storage.connection_pool(connections=4)
    return object_storage.CloudStorage(pool, endpoint=endpoint, clock=clock.read, sleep=clock.sleep)


def _read(reads: object_storage.CloudStorage, pinned: object_storage.PinnedObject, first: int, last: int) -> bytes:
    read = reads.open(pinned, first=first, last=last)
    try:
        return b''.join(read.chunks(64 * 1024))
    finally:
        read.close()


def test_an_object_is_pinned_at_the_generation_and_size_storage_holds(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    generation = storage.put(_BUCKET, _NAME, _DATA)
    assert reads.pin(_BUCKET, _NAME) == object_storage.PinnedObject(_BUCKET, _NAME, generation, len(_DATA))


def test_an_object_that_is_replaced_is_pinned_at_another_generation(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    before = reads.pin(_BUCKET, _NAME)
    storage.put(_BUCKET, _NAME, _DATA)
    assert reads.pin(_BUCKET, _NAME).generation != before.generation


@pytest.mark.parametrize(
    ('first', 'last'), [(0, 0), (0, len(_DATA) - 1), (1000, 99_999), (len(_DATA) - 1, len(_DATA) - 1)]
)
def test_a_read_gives_exactly_the_bytes_of_its_range(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, first: int, last: int
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    assert _read(reads, reads.pin(_BUCKET, _NAME), first, last) == _DATA[first : last + 1]


def test_a_read_of_a_replaced_object_finds_nothing_and_never_the_replacement(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    pinned = reads.pin(_BUCKET, _NAME)
    storage.put(_BUCKET, _NAME, b'x' * len(_DATA))
    with pytest.raises(object_storage.ObjectNotFoundError):
        reads.open(pinned, first=0, last=9)


def test_a_read_asks_for_the_object_as_stored(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # Storage decompresses a gzip-encoded object for a reader that does not accept gzip, and then ignores the range.
    storage.put(_BUCKET, _NAME, _DATA)
    _read(reads, reads.pin(_BUCKET, _NAME), 0, 9)
    (asked,) = storage.media_requests()
    assert asked.headers['accept-encoding'] == 'gzip'


def test_an_object_storage_does_not_hold_is_not_found(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.create_bucket(_BUCKET)
    with pytest.raises(object_storage.ObjectNotFoundError):
        reads.pin(_BUCKET, _NAME)


def test_a_bucket_that_refuses_the_account_is_told_from_a_missing_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    pinned = reads.pin(_BUCKET, _NAME)
    storage.refuse(_BUCKET)
    with pytest.raises(object_storage.StorageRefusedError):
        reads.pin(_BUCKET, _NAME)
    with pytest.raises(object_storage.StorageRefusedError):
        reads.open(pinned, first=0, last=9)
    with pytest.raises(object_storage.StorageRefusedError):
        reads.require_readable(_BUCKET)


def test_a_bucket_is_readable_when_it_exists_and_admits_the_account(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.create_bucket(_BUCKET)
    reads.require_readable(_BUCKET)
    with pytest.raises(object_storage.StorageRefusedError):
        reads.require_readable('no-such-bucket')


def _put_sets(storage: fake_storage.FakeStorage, count: int) -> list[str]:
    """Put `count` sets of a file and its marker under `sets/` and return the markers' names, in their order."""
    markers = [f'sets/{position:04}/done.json' for position in range(count)]
    for marker in markers:
        storage.put(_BUCKET, marker)
        storage.put(_BUCKET, marker.replace('done.json', 'rows.parquet'))
    return markers


def _listing_requests(storage: fake_storage.FakeStorage) -> list[fake_storage.Asked]:
    return [asked for asked in storage.asked if 'matchGlob' in asked.query]


def _listed(reads: object_storage.CloudStorage, bucket: str, *, limit: int) -> list[str]:
    """The markers of the sets of `bucket`, listed with a deadline that no test reaches."""
    return reads.names(
        bucket, prefix='sets/', glob='sets/*/done.json', limit=limit, deadline=time.monotonic() + _WAIT_S
    )


def test_a_listing_gives_the_names_under_the_prefix_that_the_pattern_matches_and_no_other(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    markers = _put_sets(storage, 3)
    # Each has a marker's name in it and is no marker of a set under the prefix.
    for other in ('sets/done.json', 'sets/0001/part/done.json', 'sets/0001/done.json.tmp', 'other/0001/done.json'):
        storage.put(_BUCKET, other)
    assert _listed(reads, _BUCKET, limit=10) == markers
    assert len(storage.asked) == 1


def test_a_listing_that_matches_nothing_is_empty(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, 'sets/0001/rows.parquet')
    assert _listed(reads, _BUCKET, limit=10) == []


@pytest.mark.parametrize('page_names', [1, 2, 5], ids=lambda names: f'pages of {names}')
def test_a_listing_is_read_through_every_page_storage_answers_it_in(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, page_names: int
) -> None:
    markers = _put_sets(storage, 5)
    storage.listing_page_names = page_names
    assert _listed(reads, _BUCKET, limit=5) == markers
    pages = _listing_requests(storage)
    assert len(pages) == -(-len(markers) // page_names)
    # Each page after the first is asked for by the token storage gave with the page before it.
    assert 'pageToken' not in pages[0].query
    assert len({page.query['pageToken'] for page in pages[1:]}) == len(pages) - 1


@pytest.mark.parametrize('page_names', [1000, 2], ids=['in one page', 'over several pages'])
def test_a_listing_longer_than_its_limit_is_refused_and_not_cut_short(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, page_names: int
) -> None:
    _put_sets(storage, 6)
    storage.listing_page_names = page_names
    with pytest.raises(object_storage.ListingTooLongError, match='more than the 5 objects'):
        _listed(reads, _BUCKET, limit=5)
    # No page is asked for more than one name past the limit, which is what shows the limit passed.
    assert all(int(page.query['maxResults']) <= 6 for page in _listing_requests(storage))


def test_a_listing_that_storage_never_ends_stops_after_a_fixed_number_of_pages(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    _put_sets(storage, 2)
    storage.listing_ends = False
    with pytest.raises(object_storage.ListingTooLongError, match='had not ended a listing'):
        _listed(reads, _BUCKET, limit=5)
    assert len(storage.asked) == object_storage._LISTING_PAGES


def test_a_listing_asks_for_no_page_once_its_deadline_has_passed(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    _put_sets(storage, 2)
    storage.listing_ends = False
    deadline = time.monotonic() + 0.2

    def answer_after_the_deadline() -> None:
        while time.monotonic() < deadline:
            time.sleep(0.01)

    # A page is answered only after the deadline, so the listing can ask for one page and for none after it.
    storage.on_request = answer_after_the_deadline
    with pytest.raises(TimeoutError, match='deadline'):
        reads.names(_BUCKET, prefix='sets/', glob='sets/*/done.json', limit=5, deadline=deadline)
    asked = len(storage.asked)
    assert asked <= 1
    with pytest.raises(TimeoutError, match='deadline'):
        reads.names(_BUCKET, prefix='sets/', glob='sets/*/done.json', limit=5, deadline=time.monotonic())
    assert len(storage.asked) == asked


def test_a_listing_counts_its_deadline_by_the_monotonic_clock_whatever_clock_counts_the_clients_budget(
    storage: fake_storage.FakeStorage, timed: object_storage.CloudStorage, clock: _Clock
) -> None:
    markers = _put_sets(storage, 2)
    passed = time.monotonic() - 1
    # By the client's clock that deadline is a minute away.
    clock.now = passed - 60
    with pytest.raises(TimeoutError, match='deadline'):
        timed.names(_BUCKET, prefix='sets/', glob='sets/*/done.json', limit=5, deadline=passed)
    assert not storage.asked
    ahead = time.monotonic() + _WAIT_S
    # By the client's clock that deadline passed a minute ago.
    clock.now = ahead + 60
    assert timed.names(_BUCKET, prefix='sets/', glob='sets/*/done.json', limit=5, deadline=ahead) == markers


def test_a_listing_of_a_bucket_that_refuses_the_account_or_does_not_exist_is_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    _put_sets(storage, 1)
    storage.refuse(_BUCKET)
    for bucket in (_BUCKET, 'no-such-bucket'):
        with pytest.raises(object_storage.StorageRefusedError):
            _listed(reads, bucket, limit=5)


def test_a_listing_page_that_is_no_list_of_names_is_a_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    _put_sets(storage, 1)
    storage.listing_states_names = False
    with pytest.raises(object_storage.StorageFaultError, match='no list of names'):
        _listed(reads, _BUCKET, limit=5)


def test_a_listing_page_larger_than_the_worker_reads_is_a_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    markers = _put_sets(storage, 4)
    monkeypatch.setattr(object_storage, '_LISTING_PAGE_BYTES', len(markers[0]) * 2)
    with pytest.raises(object_storage.StorageFaultError, match='larger than the worker reads'):
        _listed(reads, _BUCKET, limit=5)


def test_a_status_storage_asks_to_be_tried_again_after_is_tried_again(
    storage: fake_storage.FakeStorage, timed: object_storage.CloudStorage
) -> None:
    generation = storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.append(503)
    assert timed.pin(_BUCKET, _NAME).generation == generation


def test_a_retry_after_of_an_hour_does_not_hold_a_request(
    storage: fake_storage.FakeStorage, timed: object_storage.CloudStorage, clock: _Clock
) -> None:
    generation = storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.extend([429, 503])
    storage.retry_after = '3600'
    assert timed.pin(_BUCKET, _NAME).generation == generation
    assert clock.now < object_storage.REQUEST_BUDGET_S


# The last is an attempt that waits out its timeouts.
@pytest.mark.parametrize('attempt_s', [0.0, 10.0, 40.0])
def test_a_request_that_storage_keeps_failing_is_tried_again_and_ends_within_its_budget(
    storage: fake_storage.FakeStorage, timed: object_storage.CloudStorage, clock: _Clock, attempt_s: float
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.extend([503] * 100)
    storage.on_request = lambda: clock.advance(attempt_s)
    with pytest.raises(object_storage.StorageFaultError):
        timed.pin(_BUCKET, _NAME)
    assert len(storage.asked) > 1
    assert clock.now <= object_storage.REQUEST_BUDGET_S


def test_a_request_ends_within_the_default_time_limit_of_a_shell_call() -> None:
    assert object_storage.REQUEST_BUDGET_S < tool.DEFAULT_TIMEOUT_S


@pytest.fixture
def account() -> fake_storage.FakeCredentials:
    return fake_storage.FakeCredentials()


@pytest.fixture
def as_account(endpoint: str, clock: _Clock, account: fake_storage.FakeCredentials) -> object_storage.CloudStorage:
    """Reads that carry the token of `account`."""
    pool = object_storage.connection_pool(connections=4)
    return object_storage.CloudStorage(
        pool, endpoint=endpoint, credentials=account, clock=clock.read, sleep=clock.sleep
    )


def test_the_accounts_token_goes_to_storage_and_nowhere_a_response_points(
    storage: fake_storage.FakeStorage, as_account: object_storage.CloudStorage, endpoint: str
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.append(302)
    with pytest.raises(object_storage.StorageFaultError):
        as_account.pin(_BUCKET, _NAME)
    (asked,) = storage.asked
    assert asked.headers['authorization'] == 'Bearer token-1'
    assert asked.headers['host'] == urllib.parse.urlsplit(endpoint).netloc


def test_a_token_that_cannot_be_renewed_is_a_fault_that_repeats_nothing_the_issuer_said(
    storage: fake_storage.FakeStorage,
    as_account: object_storage.CloudStorage,
    account: fake_storage.FakeCredentials,
    clock: _Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    account.issuer_said = 'the issuer answered: an-invented-secret'
    pinned = object_storage.PinnedObject(_BUCKET, _NAME, generation=1, size=len(_DATA))
    requests: list[Callable[[], object]] = [
        lambda: as_account.require_readable(_BUCKET),
        lambda: as_account.pin(_BUCKET, _NAME),
        lambda: as_account.open(pinned, first=0, last=9),
    ]
    with caplog.at_level(logging.ERROR, logger=object_storage.__name__):
        for request in requests:
            with pytest.raises(object_storage.StorageFaultError) as fault:
                request()
            assert 'an-invented-secret' not in str(fault.value)
    assert len(caplog.records) == len(requests)
    assert all('an-invented-secret' not in record.getMessage() for record in caplog.records)
    # No request went out without a token, and google-auth's own attempts are not repeated.
    assert storage.asked == []
    assert clock.waits == []


def test_a_token_that_storage_does_not_take_is_renewed_and_the_request_made_again(
    storage: fake_storage.FakeStorage, as_account: object_storage.CloudStorage
) -> None:
    generation = storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.append(401)
    assert as_account.pin(_BUCKET, _NAME).generation == generation
    assert [asked.headers['authorization'] for asked in storage.asked] == ['Bearer token-1', 'Bearer token-2']


def test_a_token_that_storage_keeps_refusing_is_a_fault_and_says_nothing_of_what_the_account_may_read(
    storage: fake_storage.FakeStorage, as_account: object_storage.CloudStorage, account: fake_storage.FakeCredentials
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.extend([401] * 100)
    with pytest.raises(object_storage.StorageFaultError):
        as_account.pin(_BUCKET, _NAME)
    with pytest.raises(object_storage.StorageFaultError):
        as_account.require_readable(_BUCKET)
    assert account.renewals > 1


@pytest.mark.parametrize('status', [400, 401, 501])
def test_any_other_failure_is_a_fault_that_names_no_storage_location(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, status: int
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.append(status)
    with pytest.raises(object_storage.StorageFaultError) as fault:
        reads.pin(_BUCKET, _NAME)
    assert _BUCKET not in str(fault.value)
    assert 'inst-0042' not in str(fault.value)


def test_a_redirect_is_a_fault_and_is_not_followed(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # A followed redirect would carry the account's token to wherever the response points.
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.append(302)
    with pytest.raises(object_storage.StorageFaultError):
        reads.pin(_BUCKET, _NAME)
    assert len(storage.asked) == 1


def test_a_read_that_storage_ends_short_is_a_fault_and_not_a_short_answer(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    pinned = reads.pin(_BUCKET, _NAME)
    storage.truncate_at = 100_000
    with pytest.raises(object_storage.StorageFaultError):
        _read(reads, pinned, 0, len(_DATA) - 1)


def test_a_short_answer_leaves_its_connection_for_the_next_request(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    reads.require_readable(_BUCKET)
    pinned = reads.pin(_BUCKET, _NAME)
    with pytest.raises(object_storage.ObjectNotFoundError):
        reads.pin(_BUCKET, 'no-such-object')
    storage.failing.extend([501, 501])
    with pytest.raises(object_storage.StorageFaultError):
        reads.require_readable(_BUCKET)
    with pytest.raises(object_storage.StorageFaultError):
        reads.open(pinned, first=0, last=9)
    assert _read(reads, pinned, 0, 9) == _DATA[:10]
    assert storage.connections == 1


def test_an_answer_with_more_left_than_the_worker_reads_on_costs_its_connection(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(object_storage, '_ANSWER_REST_BYTES', 4)
    storage.create_bucket(_BUCKET)
    reads.require_readable(_BUCKET)
    reads.require_readable(_BUCKET)
    assert storage.connections == 2


def test_a_read_that_is_left_before_its_end_costs_its_connection_and_is_not_read_on(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_BUCKET, _NAME, _DATA)
    pinned = reads.pin(_BUCKET, _NAME)
    # Storage sends a first piece and then nothing, so a caller that read on would wait for the rest.
    storage.hold.set()
    read = reads.open(pinned, first=0, last=len(_DATA) - 1)
    assert next(read.chunks(1000)) == _DATA[:1000]
    read.close()
    deadline = time.monotonic() + _WAIT_S
    while storage.broken_off == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert storage.broken_off == 1
    storage.hold.clear()
    assert _read(reads, pinned, 0, 9) == _DATA[:10]
    assert storage.connections == 2


def test_closing_the_client_closes_a_connection_that_a_failed_requests_error_still_refers_to(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # The error's traceback holds the answer, and the answer its pool: a pool that closed its connections only
    # once nothing referred to it would keep this one open for as long as the error lives.
    storage.create_bucket(_BUCKET)
    with pytest.raises(object_storage.ObjectNotFoundError) as raised:
        reads.pin(_BUCKET, 'no-such-object')

    reads.close()

    assert storage.no_connection_within(_WAIT_S)
    assert raised.value.__traceback__ is not None


def test_a_request_makes_no_further_attempt_once_the_client_is_closed(
    storage: fake_storage.FakeStorage, endpoint: str
) -> None:
    # A request that a thread of the start's checks has under way when the worker ends would otherwise go on, and
    # open a connection of a client that was closed.
    storage.put(_BUCKET, _NAME, _DATA)
    storage.failing.extend([503, 503])
    waited: list[float] = []

    def closed_during_the_wait(seconds: float) -> None:
        waited.append(seconds)
        reads.close()

    pool = object_storage.connection_pool(connections=4)
    reads = object_storage.CloudStorage(pool, endpoint=endpoint, sleep=closed_during_the_wait)

    with pytest.raises(object_storage.StorageFaultError, match='closed'):
        reads.pin(_BUCKET, _NAME)

    assert len(waited) == 1
    assert len(storage.asked) == 1
    assert storage.no_connection_within(_WAIT_S)


def test_storage_out_of_reach_is_a_fault_once_it_was_tried_again(clock: _Clock) -> None:
    pool = object_storage.connection_pool(connections=1)
    unreachable = object_storage.CloudStorage(pool, endpoint='http://127.0.0.1:1', clock=clock.read, sleep=clock.sleep)
    with pytest.raises(object_storage.StorageFaultError):
        unreachable.pin(_BUCKET, _NAME)
    assert clock.waits
