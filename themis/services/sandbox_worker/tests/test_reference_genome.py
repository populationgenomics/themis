"""The reference genome the worker serves: the pinned one, where the mirror puts it, checked as a dataset file is."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator

import pytest

from themis.family_data import guest_paths
from themis.services.sandbox_worker import object_storage, reference_data, reference_genome, session_files
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage
from tools.resources import manifest

_GENOME = reference_genome.BROAD_HG38
_BUCKET = dataset_fakes.RESOURCES_BUCKET


@pytest.fixture
def storage() -> fake_storage.FakeStorage:
    """Storage whose resources bucket holds the reference data, the genome's two objects among it."""
    held = fake_storage.FakeStorage()
    dataset_fakes.put_reference(held)
    return held


@pytest.fixture
def reads(storage: fake_storage.FakeStorage) -> Iterator[object_storage.CloudStorage]:
    with dataset_fakes.reading(storage) as client:
        yield client


def _files(reads: object_storage.CloudStorage, *, deadline_in: float = 60) -> dict[str, object_storage.PinnedObject]:
    """The genome's files as the start checks them: the bucket, then the files."""
    deadline = time.monotonic() + deadline_in
    reference_data.require_readable(reads, _BUCKET, deadline=deadline)
    return reference_data.checked_files([_GENOME], bucket=_BUCKET, reads=reads, deadline=deadline)


def test_the_worker_serves_the_genome_to_every_session() -> None:
    assert _GENOME in session_files.REFERENCE_DATA


def test_the_worker_serves_the_objects_the_reference_build_mirrors() -> None:
    # The build job writes each pinned object where the manifest composes its name. A worker looking anywhere
    # else finds no object, at the start of every execution.
    pinned = manifest.load()
    assembly = pinned.assembly(_GENOME.id)
    assert _GENOME.fasta_object == f'{pinned.dataset}/{assembly.object("genome").object}'
    assert _GENOME.index_object == f'{pinned.dataset}/{assembly.object("index").object}'


def test_no_family_can_take_the_guest_paths_and_the_index_lies_where_htslib_looks() -> None:
    # Under /data any path-safe id is a family's directory, so a fixed path there could be a family's own.
    for guest_path in (_GENOME.guest_fasta, _GENOME.guest_index):
        assert guest_path.startswith(f'{reference_data.GUEST_ROOT}/{_GENOME.id}/')
        assert not guest_path.startswith(f'{guest_paths.ROOT}/')
        with pytest.raises(guest_paths.GuestPathError):
            guest_paths.require_guest_path(guest_path)
    # htslib asks for the index under the FASTA's own name plus `.fai`.
    assert _GENOME.guest_index == f'{_GENOME.guest_fasta}.fai'


def test_the_genome_has_its_two_files_and_asks_storage_nothing(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    files = _GENOME.files(bucket=_BUCKET, reads=reads, deadline=time.monotonic() + 60)
    assert list(files) == [
        reference_data.ReferenceFile(_GENOME.fasta_object, _GENOME.guest_fasta),
        reference_data.ReferenceFile(_GENOME.index_object, _GENOME.guest_index),
    ]
    assert storage.asked == []


def test_both_files_that_pass_are_in_the_map_at_the_generation_the_bucket_holds(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    fasta = storage.put(_BUCKET, _GENOME.fasta_object, b'>chr1\nACGT\n')
    files = _files(reads)
    assert set(files) == {_GENOME.guest_fasta, _GENOME.guest_index}
    assert files[_GENOME.guest_fasta] == object_storage.PinnedObject(_BUCKET, _GENOME.fasta_object, fasta, 11)
    assert files[_GENOME.guest_index].name == _GENOME.index_object


@pytest.mark.parametrize('lacking', [_GENOME.fasta_object, _GENOME.index_object], ids=['the FASTA', 'its index'])
def test_a_missing_file_is_a_fault_that_names_the_object(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, lacking: str
) -> None:
    storage.remove(_BUCKET, lacking)
    with pytest.raises(reference_data.ReferenceFaultError, match='exists in that storage') as fault:
        _files(reads)
    # The object's name is the tracked manifest's, and tells whoever reads the log what the mirror lacks.
    assert lacking in str(fault.value)
    assert _GENOME.id in str(fault.value)


def test_a_bucket_that_holds_nothing_of_the_reference_is_a_fault() -> None:
    empty = fake_storage.FakeStorage()
    empty.create_bucket(_BUCKET)
    with (
        dataset_fakes.reading(empty) as of_an_empty_bucket,
        pytest.raises(reference_data.ReferenceFaultError, match=re.escape(_GENOME.fasta_object)),
    ):
        _files(of_an_empty_bucket)


def test_a_resources_bucket_that_refuses_the_account_is_a_fault_that_says_so(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # A verdict when the storage is a Project's, and a fault here: the bucket and its grant are the deployment's.
    storage.refuse(_BUCKET)
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        _files(reads)


def test_a_resources_bucket_that_does_not_exist_is_the_same_fault() -> None:
    with (
        dataset_fakes.reading(fake_storage.FakeStorage()) as of_no_bucket,
        pytest.raises(reference_data.ReferenceFaultError, match='does not exist under the name'),
    ):
        _files(of_no_bucket)


def test_storage_that_cannot_answer_is_storages_own_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    storage.failing.append(501)
    with pytest.raises(object_storage.StorageFaultError) as raised:
        _files(reads)
    assert not isinstance(raised.value, reference_data.ReferenceFaultError)


def test_checks_that_run_past_their_deadline_are_a_fault(reads: object_storage.CloudStorage) -> None:
    with pytest.raises(TimeoutError, match='deadline'):
        _files(reads, deadline_in=-1)
