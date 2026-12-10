"""Each check a file passes before it is served, with an input that breaks it."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator

import pytest

from themis.rpc import sample_metadata_pb2
from themis.services.sandbox_worker import file_checks, object_storage
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage

_STORAGE = dataset_fakes.STORAGE
_CRAM = '/data/f-7/s-712/s-712.cram'
_CRAI = '/data/f-7/s-712/s-712.cram.crai'
_WAIT_S = 10  # a request that was not let go fails a test this way, never by hanging the suite


@pytest.fixture
def storage() -> fake_storage.FakeStorage:
    """Storage that holds the Project's storage, empty until a test puts an object."""
    held = fake_storage.FakeStorage()
    held.create_bucket(_STORAGE.name)
    return held


@pytest.fixture
def reads(storage: fake_storage.FakeStorage) -> Iterator[object_storage.CloudStorage]:
    with dataset_fakes.reading(storage) as client:
        yield client


def _file_set(file_set_id: str, *files: tuple[str, str]) -> sample_metadata_pb2.FileSetLocations:
    """A file set whose files are `(object name, guest path)` pairs in the session's Project's storage."""
    return sample_metadata_pb2.FileSetLocations(
        file_set_id=file_set_id,
        files=[
            sample_metadata_pb2.FileLocation(storage_uri=f'{_STORAGE.uri}/{name}', guest_path=guest_path)
            for name, guest_path in files
        ],
    )


def _elsewhere(file_set_id: str, storage_uri: str, guest_path: str) -> sample_metadata_pb2.FileSetLocations:
    file = sample_metadata_pb2.FileLocation(storage_uri=storage_uri, guest_path=guest_path)
    return sample_metadata_pb2.FileSetLocations(file_set_id=file_set_id, files=[file])


def _files(
    reads: object_storage.CloudStorage, *file_sets: sample_metadata_pb2.FileSetLocations
) -> dict[str, object_storage.PinnedObject]:
    return file_checks.checked_files(file_sets, storage=_STORAGE, reads=reads, deadline=time.monotonic() + 60)


def _failure(
    reads: object_storage.CloudStorage, *file_sets: sample_metadata_pb2.FileSetLocations
) -> file_checks.FileCheckError:
    with pytest.raises(file_checks.FileCheckError) as raised:
        _files(reads, *file_sets)
    # A failure is shown to a curator as it is, so it never holds where the file lies.
    assert _STORAGE.uri not in str(raised.value)
    assert _STORAGE.name not in str(raised.value)
    return raised.value


def test_every_file_that_passes_is_in_the_map_under_its_guest_path_at_the_generation_storage_holds(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    cram = storage.put(_STORAGE.name, 'cram/inst-0042.cram', b'reads')
    crai = storage.put(_STORAGE.name, 'cram/inst-0042.cram.crai', b'index')
    table = storage.put(_STORAGE.name, 'tables/genome/fam-19/variants.parquet', b'')
    files = _files(
        reads,
        _file_set('21', ('cram/inst-0042.cram', _CRAM), ('cram/inst-0042.cram.crai', _CRAI)),
        _file_set('57', ('tables/genome/fam-19/variants.parquet', '/data/f-7/annotation-tables-57/variants.parquet')),
    )
    pinned = object_storage.PinnedObject
    assert files == {
        _CRAM: pinned(_STORAGE.name, 'cram/inst-0042.cram', cram, 5),
        _CRAI: pinned(_STORAGE.name, 'cram/inst-0042.cram.crai', crai, 5),
        '/data/f-7/annotation-tables-57/variants.parquet': pinned(
            _STORAGE.name, 'tables/genome/fam-19/variants.parquet', table, 0
        ),
    }


def test_no_file_sets_make_an_empty_map_and_ask_storage_nothing(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    assert _files(reads) == {}
    assert storage.asked == []


@pytest.mark.parametrize(
    'storage_uri',
    [
        pytest.param('gs://example-ds-b/cram/inst-0042.cram', id="another dataset's storage"),
        pytest.param('gs://example-ds-a-archive/cram/inst-0042.cram', id='a storage the name is a prefix of'),
        pytest.param('s3://example-ds-a/cram/inst-0042.cram', id='another scheme'),
        pytest.param('gs://example-ds-a', id='the storage itself'),
        pytest.param('GS://example-ds-a/cram/inst-0042.cram', id='another spelling of the scheme'),
    ],
)
def test_a_file_outside_the_storage_of_the_sessions_project_is_refused_and_its_object_never_asked_about(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, storage_uri: str
) -> None:
    # The sandbox account may be able to read the other storage too, so the check has to come before any request.
    storage.put('example-ds-b', 'cram/inst-0042.cram')
    storage.put('example-ds-a-archive', 'cram/inst-0042.cram')
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    in_the_storage = _file_set('20', ('cram/inst-0042.cram', '/data/f-7/s-711/s-711.cram'))
    failure = _failure(reads, in_the_storage, _elsewhere('21', storage_uri, _CRAM))
    assert failure.check is file_checks.Check.PROJECT_STORAGE
    assert "file set '21'" in str(failure)
    assert 'example-ds-b' not in str(failure)
    assert storage.asked == []


@pytest.mark.parametrize(
    'name',
    [
        pytest.param('cram/../cram/inst-0042.cram', id='dot-dot'),
        pytest.param('../outside/inst-0042.cram', id='dot-dot first'),
        pytest.param('cram//inst-0042.cram', id='an empty segment'),
        pytest.param('/cram/inst-0042.cram', id='a leading slash'),
        pytest.param('cram/inst-0042.cram/', id='a trailing slash'),
        pytest.param('cram/./inst-0042.cram', id='dot'),
        pytest.param('cram/inst-0042.cram\x00.crai', id='a NUL'),
        pytest.param('', id='empty'),
    ],
)
def test_an_object_name_that_is_no_plain_path_is_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, name: str
) -> None:
    # Storage can hold an object under such a name, and a folder's placeholder has one that ends in a slash.
    storage.put(_STORAGE.name, name)
    failure = _failure(reads, _file_set('21', (name, _CRAM)))
    assert failure.check is file_checks.Check.PLAIN_OBJECT_NAME
    assert storage.asked == []


def test_a_missing_object_is_refused_and_named_by_its_guest_path(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')  # the index was never written
    failure = _failure(reads, _file_set('21', ('cram/inst-0042.cram', _CRAM), ('cram/inst-0042.cram.crai', _CRAI)))
    assert failure.check is file_checks.Check.STORED
    assert _CRAI in str(failure)
    assert "file set '21'" in str(failure)


def test_a_name_that_only_begins_the_names_of_objects_is_a_missing_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # What a file system would show as a directory is no object.
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    failure = _failure(reads, _file_set('21', ('cram', _CRAM)))
    assert failure.check is file_checks.Check.STORED


@pytest.mark.parametrize(
    'guest_path',
    [
        pytest.param('/workspace/s-712.cram', id='outside /data'),
        pytest.param('/data/f-7/../../etc/passwd.txt', id='dot-dot'),
        pytest.param('/data/f-7/s-712/extra/s-712.cram', id='too deep'),
        pytest.param('/data/f-7', id='a directory'),
        pytest.param('data/f-7/s-712.cram', id='relative'),
        pytest.param(f'/data/{"f" * 240}/s-712.cram', id='too long'),
        pytest.param('', id='empty'),
    ],
)
def test_a_guest_path_outside_the_contracts_grammar_is_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, guest_path: str
) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    failure = _failure(reads, _file_set('21', ('cram/inst-0042.cram', guest_path)))
    assert failure.check is file_checks.Check.GUEST_PATH
    assert "file set '21'" in str(failure)


@pytest.mark.parametrize('second_set', ['21', '22'], ids=['within one file set', 'across file sets'])
def test_a_guest_path_given_twice_is_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, second_set: str
) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    storage.put(_STORAGE.name, 'cram/inst-0043.cram')
    first, second = ('cram/inst-0042.cram', _CRAM), ('cram/inst-0043.cram', _CRAM)
    file_sets = (
        [_file_set('21', first, second)] if second_set == '21' else [_file_set('21', first), _file_set('22', second)]
    )
    failure = _failure(reads, *file_sets)
    assert failure.check is file_checks.Check.DISTINCT_GUEST_PATH
    assert f'file set {second_set!r}' in str(failure)


def test_a_file_set_id_that_is_not_path_safe_is_not_repeated(reads: object_storage.CloudStorage) -> None:
    failure = _failure(reads, _file_set('21/../x', ('cram/inst-0042.cram', _CRAM)))
    assert '21/../x' not in str(failure)
    assert 'no path-safe id' in str(failure)


def test_one_failing_file_leaves_no_map(storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    with pytest.raises(file_checks.FileCheckError):
        _files(
            reads,
            _file_set('21', ('cram/inst-0042.cram', _CRAM)),
            _file_set('22', ('gvcf/missing.g.vcf.gz', '/data/f-7/s-712/s-712.g.vcf.gz')),
        )


def test_of_several_failing_files_the_first_in_the_services_order_is_the_one_named(
    reads: object_storage.CloudStorage,
) -> None:
    # The requests run side by side, and a verdict that named whichever answered first would change between runs.
    missing = [(f'gvcf/missing-{n}.g.vcf.gz', f'/data/f-7/s-{n}/s-{n}.g.vcf.gz') for n in range(40)]
    failure = _failure(reads, _file_set('22', *missing))
    assert '/data/f-7/s-0/s-0.g.vcf.gz' in str(failure)


def test_storage_that_cannot_answer_for_a_file_is_a_fault_and_not_a_missing_file(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # Only storage's own answer that no object is there is the registry's fault.
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    storage.failing.append(501)
    with pytest.raises(object_storage.StorageFaultError):
        _files(reads, _file_set('21', ('cram/inst-0042.cram', _CRAM)))


def test_storage_that_refuses_the_account_is_told_from_a_missing_file(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    storage.refuse(_STORAGE.name)
    with pytest.raises(object_storage.StorageRefusedError):
        _files(reads, _file_set('21', ('cram/inst-0042.cram', _CRAM)))
    with pytest.raises(object_storage.StorageRefusedError):
        file_checks.require_readable(reads, _STORAGE.name, deadline=time.monotonic() + 60)


def test_checks_that_run_past_their_deadline_are_a_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.put(_STORAGE.name, 'cram/inst-0042.cram')
    with pytest.raises(TimeoutError, match='deadline'):
        file_checks.checked_files(
            [_file_set('21', ('cram/inst-0042.cram', _CRAM))],
            storage=_STORAGE,
            reads=reads,
            deadline=time.monotonic() - 1,
        )
    with pytest.raises(TimeoutError, match='deadline'):
        file_checks.require_readable(reads, _STORAGE.name, deadline=time.monotonic() - 1)


def test_a_listing_abandoned_at_its_deadline_asks_for_no_further_page(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage.put(_STORAGE.name, 'sets/0001/done.json')
    storage.listing_ends = False
    given_up = threading.Event()
    ended = threading.Event()
    names = object_storage.CloudStorage.names

    def answer_once_given_up() -> None:
        given_up.wait(_WAIT_S)

    storage.on_request = answer_once_given_up

    def watched(
        client: object_storage.CloudStorage, bucket: str, *, prefix: str, glob: str, limit: int, deadline: float
    ) -> list[str]:
        try:
            return names(client, bucket, prefix=prefix, glob=glob, limit=limit, deadline=deadline)
        finally:
            ended.set()

    monkeypatch.setattr(object_storage.CloudStorage, 'names', watched)
    try:
        with pytest.raises(TimeoutError, match='deadline'):
            file_checks.listed(
                reads,
                _STORAGE.name,
                prefix='sets/',
                glob='sets/*/done.json',
                limit=5,
                deadline=time.monotonic() + 0.2,
            )
    finally:
        given_up.set()
    assert ended.wait(_WAIT_S)
    assert len(storage.asked) <= 1
