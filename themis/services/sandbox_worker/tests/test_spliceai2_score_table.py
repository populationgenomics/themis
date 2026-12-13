"""The SpliceAI2 score table a session reads: the files of the pinned build, and what the bucket owes for them.

What the resource names, and what it does about a bucket that lacks a file, is tested against a stand-in for
storage's API (`fake_storage`), as the start checks the resource. Each object holds its own name, and no score.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from themis.family_data import guest_paths
from themis.reference_data import spliceai2_scores
from themis.services.sandbox_worker import object_storage, reference_data, session_files, spliceai2_score_table
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage

_TABLE = spliceai2_score_table.PINNED
_BUCKET = dataset_fakes.RESOURCES_BUCKET
_BUILD_ID = '00112233445566ff'
_PREFIX = f'reference-spliceai2-scores/illumina/2.0_GRCh38/{_BUILD_ID}'


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> fake_storage.FakeStorage:
    """Storage whose resources bucket holds one copy of the table, with the build id that the code pins."""
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', _BUILD_ID)
    held = fake_storage.FakeStorage()
    dataset_fakes.put_score_table(held, _BUILD_ID)
    return held


@pytest.fixture
def reads(storage: fake_storage.FakeStorage) -> Iterator[object_storage.CloudStorage]:
    with dataset_fakes.reading(storage) as client:
        yield client


def _checked(reads: object_storage.CloudStorage) -> dict[str, object_storage.PinnedObject]:
    """The resource's files as the start checks them: the bucket first."""
    deadline = time.monotonic() + 60
    reference_data.require_readable(reads, _BUCKET, deadline=deadline)
    return reference_data.checked_files([_TABLE], bucket=_BUCKET, reads=reads, deadline=deadline)


def test_the_worker_serves_the_table_as_reference_data_under_the_directory_the_guest_looks_in() -> None:
    assert _TABLE in session_files.REFERENCE_DATA
    # The guest's SQL helper finds the files under the directory the contract states.
    assert f'{reference_data.GUEST_ROOT}/{_TABLE.id}' == spliceai2_scores.GUEST_DIRECTORY
    assert guest_paths.is_path_safe(_TABLE.id)


def test_the_files_of_the_pinned_build_are_in_the_map_under_fixed_names_without_its_build_id(
    reads: object_storage.CloudStorage,
) -> None:
    files = _checked(reads)
    assert len(files) == 49
    assert files['/reference/spliceai2-scores/snv/chrY.parquet'].name == f'{_PREFIX}/snv/chrY.parquet'
    assert files['/reference/spliceai2-scores/indel/chrX.parquet'].name == f'{_PREFIX}/indel/chrX.parquet'
    assert files['/reference/spliceai2-scores/genes.parquet'].name == f'{_PREFIX}/genes.parquet'
    assert files['/reference/spliceai2-scores/manifest.json'].name == f'{_PREFIX}/manifest.json'
    assert [guest_path for guest_path in files if _BUILD_ID in guest_path] == []


def test_no_family_can_take_a_guest_path_of_the_table() -> None:
    # Under /data any path-safe id is a family's directory, and the table lies outside that layout.
    with pytest.raises(guest_paths.GuestPathError):
        guest_paths.require_guest_path('/reference/spliceai2-scores/snv/chr1.parquet')


def test_the_resource_names_its_files_without_asking_storage(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    named = _TABLE.files(bucket=_BUCKET, reads=reads, deadline=time.monotonic() + 60)
    assert len(named) == 49
    assert storage.asked == []


@pytest.mark.parametrize('file_name', ['snv/chr1.parquet', 'indel/chr22.parquet', 'genes.parquet', 'manifest.json'])
def test_a_pinned_build_that_lacks_a_file_is_a_fault_that_names_the_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, file_name: str
) -> None:
    lacking = f'{_PREFIX}/{file_name}'
    storage.remove(_BUCKET, lacking)
    with pytest.raises(reference_data.ReferenceFaultError, match='exists in that storage') as fault:
        _checked(reads)
    assert lacking in str(fault.value)
    assert repr(_TABLE.id) in str(fault.value)


def test_a_bucket_that_holds_only_another_build_than_the_pinned_one_is_a_fault(
    reads: object_storage.CloudStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', 'ffffffffffffffff')
    with pytest.raises(reference_data.ReferenceFaultError, match='exists in that storage') as fault:
        _checked(reads)
    assert 'reference-spliceai2-scores/illumina/2.0_GRCh38/ffffffffffffffff/' in str(fault.value)
