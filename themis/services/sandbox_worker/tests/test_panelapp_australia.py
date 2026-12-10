"""The snapshot of PanelApp Australia a session reads: the newest one, and what the bucket owes for it.

The choice is `panelapp_australia.newest`'s, over stamps a case states. What the resource asks of the bucket, and
what it does about a bucket that holds the snapshots wrongly, is tested against a stand-in for storage's API
(`fake_storage`), as the start checks the resource.
"""

from __future__ import annotations

import datetime
import time
from collections.abc import Iterator, Sequence

import pytest

from themis.family_data import guest_paths
from themis.reference_data import panelapp_australia_snapshot
from themis.services.sandbox_worker import object_storage, panelapp_australia, reference_data, session_files
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage

_SNAPSHOT = panelapp_australia.SNAPSHOT
_BUCKET = dataset_fakes.RESOURCES_BUCKET
# Three weekly snapshots, the last taken in the last second of its day.
_FIRST = '2026-11-02T014200Z'
_SECOND = '2026-11-09T014200Z'
_THIRD = '2026-11-16T235959Z'
_STAMPS = (_SECOND, _THIRD, _FIRST)


def test_the_newest_snapshot_is_the_one_stamped_last() -> None:
    assert panelapp_australia.newest(_STAMPS) == _THIRD
    assert panelapp_australia.newest([_FIRST]) == _FIRST
    # Two snapshots of one day: the later second is the newer one.
    assert panelapp_australia.newest(['2026-11-16T235958Z', _THIRD, '2026-11-16T000000Z']) == _THIRD


def test_the_newest_snapshot_is_the_one_taken_last_whatever_the_order_of_the_stamps() -> None:
    seconds = [datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC) + datetime.timedelta(hours=77 * n) for n in range(30)]
    stamps = [panelapp_australia_snapshot.stamp(second) for second in seconds]
    newest = panelapp_australia_snapshot.stamp(max(seconds))
    assert panelapp_australia.newest(stamps) == newest
    assert panelapp_australia.newest(stamps[::-1]) == newest
    assert panelapp_australia.newest(stamps[7:] + stamps[:7]) == newest


def test_a_text_that_is_no_stamp_is_refused_and_not_passed_over() -> None:
    with pytest.raises(ValueError, match='is not the stamp of a snapshot'):
        panelapp_australia.newest([_FIRST, 'latest'])


def test_no_stamp_at_all_has_no_newest() -> None:
    with pytest.raises(ValueError, match='none is the newest'):
        panelapp_australia.newest([])


def test_the_worker_serves_the_snapshot_as_reference_data_under_the_directory_the_guest_looks_in() -> None:
    assert _SNAPSHOT in session_files.REFERENCE_DATA
    # The guest's SQL helper finds the files under the directory the names' module states.
    assert f'{reference_data.GUEST_ROOT}/{_SNAPSHOT.id}' == panelapp_australia_snapshot.GUEST_DIRECTORY
    assert guest_paths.is_path_safe(_SNAPSHOT.id)


@pytest.fixture
def storage() -> fake_storage.FakeStorage:
    """Storage whose resources bucket holds the three snapshots, and nothing else."""
    held = fake_storage.FakeStorage()
    for stamp in _STAMPS:
        dataset_fakes.put_snapshot(held, stamp)
    return held


@pytest.fixture
def reads(storage: fake_storage.FakeStorage) -> Iterator[object_storage.CloudStorage]:
    with dataset_fakes.reading(storage) as client:
        yield client


def _named(reads: object_storage.CloudStorage) -> Sequence[reference_data.ReferenceFile]:
    """The files the resource names, before any is checked."""
    return _SNAPSHOT.files(bucket=_BUCKET, reads=reads, deadline=time.monotonic() + 60)


def _checked(reads: object_storage.CloudStorage) -> dict[str, object_storage.PinnedObject]:
    """The resource's files as the start checks them: the bucket first."""
    deadline = time.monotonic() + 60
    reference_data.require_readable(reads, _BUCKET, deadline=deadline)
    return reference_data.checked_files([_SNAPSHOT], bucket=_BUCKET, reads=reads, deadline=deadline)


def test_the_three_files_of_the_newest_snapshot_are_in_the_map_under_fixed_names_without_its_stamp(
    reads: object_storage.CloudStorage,
) -> None:
    files = _checked(reads)
    assert {guest_path: pinned.name for guest_path, pinned in files.items()} == dict(
        zip(dataset_fakes.SNAPSHOT_GUEST_PATHS, dataset_fakes.snapshot_objects(_THIRD), strict=True)
    )
    for guest_path in files:
        assert _THIRD not in guest_path
        # No family can take a path of the snapshot: it lies outside the layout of a family's files.
        with pytest.raises(guest_paths.GuestPathError):
            guest_paths.require_guest_path(guest_path)


@pytest.mark.parametrize('snapshots', [1, 3, 40], ids=lambda count: f'{count} snapshots')
def test_the_resource_asks_storage_once_however_many_snapshots_the_bucket_holds(snapshots: int) -> None:
    held = fake_storage.FakeStorage()
    first = panelapp_australia_snapshot.parse_stamp(_FIRST)
    for week in range(snapshots):
        taken = first + datetime.timedelta(weeks=week)
        dataset_fakes.put_snapshot(held, panelapp_australia_snapshot.stamp(taken))
    with dataset_fakes.reading(held) as client:
        assert len(_named(client)) == len(dataset_fakes.SNAPSHOT_GUEST_PATHS)
    (listing,) = held.asked
    assert listing.query['prefix'] == panelapp_australia_snapshot.OBJECTS_PREFIX


def test_a_prefix_without_a_manifest_is_no_snapshot(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # A run of the job that failed after both tables, newer than every snapshot.
    unfinished = dataset_fakes.snapshot_objects('2026-11-23T014200Z')[:-1]
    for name in unfinished:
        storage.put(_BUCKET, name)
    assert [file.object_name for file in _named(reads)] == dataset_fakes.snapshot_objects(_THIRD)


@pytest.mark.parametrize('table', panelapp_australia_snapshot.TABLES)
def test_a_snapshot_whose_manifest_stands_without_a_tables_file_is_a_fault_that_names_the_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, table: str
) -> None:
    lacking = panelapp_australia_snapshot.object_name(_THIRD, panelapp_australia_snapshot.table_file_name(table))
    storage.remove(_BUCKET, lacking)
    # The older snapshots are whole, and the session is not handed one of them in place of the newest.
    with pytest.raises(reference_data.ReferenceFaultError, match='exists in that storage') as fault:
        _checked(reads)
    assert lacking in str(fault.value)
    assert repr(_SNAPSHOT.id) in str(fault.value)


@pytest.mark.parametrize('unfinished_run', [False, True], ids=['an empty bucket', 'a run that wrote no manifest'])
def test_a_bucket_without_a_snapshot_is_a_fault(unfinished_run: bool) -> None:
    held = fake_storage.FakeStorage()
    held.create_bucket(_BUCKET)
    if unfinished_run:
        for name in dataset_fakes.snapshot_objects(_FIRST)[:-1]:
            held.put(_BUCKET, name)
    with (
        dataset_fakes.reading(held) as client,
        pytest.raises(reference_data.ReferenceFaultError, match='holds no snapshot') as fault,
    ):
        _checked(client)
    assert repr(_SNAPSHOT.id) in str(fault.value)


@pytest.mark.parametrize(
    'manifest',
    [
        'panelapp-australia/latest/manifest.json',
        'panelapp-australia/2026-11-16/manifest.json',
        'panelapp-australia/2026-11-16T01:42:00Z/manifest.json',
    ],
)
def test_a_manifest_under_a_prefix_that_is_no_stamp_is_a_fault_that_names_the_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, manifest: str
) -> None:
    storage.put(_BUCKET, manifest)
    with pytest.raises(reference_data.ReferenceFaultError, match='is the manifest of no snapshot') as fault:
        _checked(reads)
    assert manifest in str(fault.value)


def test_more_snapshots_than_one_listing_takes_are_a_fault_and_none_is_passed_over(
    reads: object_storage.CloudStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panelapp_australia, 'SNAPSHOTS_LISTED', len(_STAMPS) - 1)
    with pytest.raises(reference_data.ReferenceFaultError, match='cannot be listed'):
        _checked(reads)


def test_a_resources_bucket_that_refuses_the_account_is_the_reference_datas_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.refuse(_BUCKET)
    with pytest.raises(object_storage.StorageRefusedError):
        _named(reads)
    # A bucket that starts to refuse after the start's request about it refuses the listing.
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        reference_data.checked_files([_SNAPSHOT], bucket=_BUCKET, reads=reads, deadline=time.monotonic() + 60)
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        _checked(reads)


def test_a_listing_that_runs_past_the_deadline_of_the_checks_is_a_fault(reads: object_storage.CloudStorage) -> None:
    with pytest.raises(TimeoutError, match='deadline'):
        _SNAPSHOT.files(bucket=_BUCKET, reads=reads, deadline=time.monotonic() - 1)
