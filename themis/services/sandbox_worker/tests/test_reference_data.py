"""The reference data of a session: what each resource is asked, and how the files it names become the map's.

The resources here are stand-ins that a case states. Each resource the worker serves has its own tests: the
reference genome (`test_reference_genome.py`) and the snapshot of PanelApp Australia (`test_panelapp_australia.py`).
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Iterator, Sequence

import pytest

from themis.services.sandbox_worker import object_storage, reference_data, reference_genome
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage

_GENOME = reference_genome.BROAD_HG38
_BUCKET = dataset_fakes.RESOURCES_BUCKET


@dataclasses.dataclass
class _Resource:
    """A resource whose answer a case states.

    Attributes:
        id: The resource's id.
        named: The files it has.
        fault: What it raises in place of an answer.
    """

    id: str
    named: Sequence[reference_data.ReferenceFile] = ()
    fault: Exception | None = None

    @property
    def directory(self) -> str:
        """The directory of the bucket its objects lie under."""
        return f'toy/{self.id}'

    def files(
        self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float
    ) -> Sequence[reference_data.ReferenceFile]:
        del bucket, reads, deadline
        if self.fault is not None:
            raise self.fault
        return self.named


def _file(resource_id: str, name: str) -> reference_data.ReferenceFile:
    """A file `name` of the resource `resource_id`, in that resource's directory on both sides."""
    return reference_data.ReferenceFile(
        f'toy/{resource_id}/{name}', f'{reference_data.GUEST_ROOT}/{resource_id}/{name}'
    )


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


def _objects_asked_about(storage: fake_storage.FakeStorage) -> list[str]:
    """The path of each request that storage received about one object."""
    return [asked.path for asked in storage.asked if '/o/' in asked.path]


def _checked(
    resources: Sequence[reference_data.Resource], reads: object_storage.CloudStorage
) -> dict[str, object_storage.PinnedObject]:
    return reference_data.checked_files(resources, bucket=_BUCKET, reads=reads, deadline=time.monotonic() + 60)


def test_each_file_of_each_resource_is_in_the_map_at_the_generation_the_bucket_holds(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    named = [_file('toy', name) for name in ('a.json', 'b.json', 'part/c.json')]
    generations = [storage.put(_BUCKET, file.object_name, file.guest_path.encode()) for file in named]
    files = _checked([_GENOME, _Resource('toy', named)], reads)
    assert set(files) == {_GENOME.guest_fasta, _GENOME.guest_index, *(file.guest_path for file in named)}
    for file, generation in zip(named, generations, strict=True):
        assert files[file.guest_path] == object_storage.PinnedObject(
            _BUCKET, file.object_name, generation, len(file.guest_path)
        )
    # One request for each file. The request about the bucket itself is `require_readable`'s.
    assert len(storage.asked) == len(files)


def test_a_resource_with_no_file_adds_nothing_and_is_no_fault(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    assert set(_checked([_GENOME, _Resource('toy')], reads)) == {_GENOME.guest_fasta, _GENOME.guest_index}
    storage.asked.clear()
    assert _checked([_Resource('toy')], reads) == {}
    assert storage.asked == []


def test_a_bucket_that_can_be_read_passes_with_one_request_whatever_it_holds(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    reference_data.require_readable(reads, _BUCKET, deadline=time.monotonic() + 60)
    assert len(storage.asked) == 1
    assert _objects_asked_about(storage) == []


def test_a_bucket_that_refuses_the_account_is_a_fault_before_any_resource_is_asked(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    # A verdict when the storage is a Project's, and a fault here: the bucket and its grant are the deployment's.
    storage.refuse(_BUCKET)
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        reference_data.require_readable(reads, _BUCKET, deadline=time.monotonic() + 60)


def test_a_bucket_that_does_not_exist_is_the_same_fault() -> None:
    with (
        dataset_fakes.reading(fake_storage.FakeStorage()) as of_no_bucket,
        pytest.raises(reference_data.ReferenceFaultError, match='does not exist under the name'),
    ):
        reference_data.require_readable(of_no_bucket, _BUCKET, deadline=time.monotonic() + 60)


def test_a_bucket_whose_answer_is_past_its_deadline_is_a_fault(reads: object_storage.CloudStorage) -> None:
    with pytest.raises(TimeoutError, match='deadline'):
        reference_data.require_readable(reads, _BUCKET, deadline=time.monotonic() - 1)


def test_a_fault_that_a_resource_reports_is_the_starts_fault(reads: object_storage.CloudStorage) -> None:
    fault = reference_data.ReferenceFaultError('the bucket holds nothing of the resource')
    with pytest.raises(reference_data.ReferenceFaultError) as raised:
        _checked([_GENOME, _Resource('toy', fault=fault)], reads)
    assert raised.value is fault


def test_a_resource_that_storage_refuses_while_it_looks_for_its_objects_is_the_same_fault_as_a_refusing_bucket(
    reads: object_storage.CloudStorage,
) -> None:
    refused = _Resource('toy', fault=object_storage.StorageRefusedError())
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        _checked([refused], reads)


def test_a_missing_object_is_named_with_the_resource_it_is_of(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    held, lacking = _file('toy', 'a.json'), _file('toy', 'b.json')
    storage.put(_BUCKET, held.object_name)
    with pytest.raises(reference_data.ReferenceFaultError, match='exists in that storage') as fault:
        _checked([_GENOME, _Resource('toy', [held, lacking])], reads)
    assert lacking.object_name in str(fault.value)
    assert "'toy'" in str(fault.value)
    assert _GENOME.id not in str(fault.value)


@pytest.mark.parametrize(
    'guest_path',
    [
        '/data/f-7/s-712/s-712.cram',
        f'{reference_data.GUEST_ROOT}/{_GENOME.id}/genome.fa',
        f'{reference_data.GUEST_ROOT}/toy',
        f'{reference_data.GUEST_ROOT}/toy/',
        f'{reference_data.GUEST_ROOT}/toys/a.json',
    ],
    ids=["a family's path", "another resource's directory", 'its directory as a file', 'its directory', 'a longer id'],
)
def test_a_resource_that_names_a_file_outside_its_own_guest_directory_is_refused_before_storage_is_asked_about_it(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, guest_path: str
) -> None:
    # A family's file and another resource's keep their names, whatever a resource answers.
    outside = _Resource('toy', [dataclasses.replace(_file('toy', 'a.json'), guest_path=guest_path)])
    with pytest.raises(ValueError, match='outside its guest directory') as refused:
        _checked([_GENOME, outside], reads)
    assert "'toy'" in str(refused.value)
    assert _objects_asked_about(storage) == []


@pytest.mark.parametrize(
    'name',
    ['./a.json', '../toy/a.json', 'part/../a.json', 'part//a.json', 'part/', 'a b.json', 'a.json?alt=media', 'a%2Fb'],
    ids=repr,
)
def test_a_guest_path_that_is_not_plain_segments_below_the_resources_directory_is_refused_and_names_the_resource(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, name: str
) -> None:
    # The file channel refuses some of these names with an error that names no resource, and takes a dot segment.
    named = dataclasses.replace(_file('toy', 'a.json'), guest_path=f'{reference_data.GUEST_ROOT}/toy/{name}')
    with pytest.raises(ValueError, match='followed by plain segments') as refused:
        _checked([_GENOME, _Resource('toy', [named])], reads)
    assert "'toy'" in str(refused.value)
    assert _objects_asked_about(storage) == []


@pytest.mark.parametrize(
    'object_name',
    [_GENOME.fasta_object, 'toy/a.json', 'toy/toys/a.json', 'toy/toy', '/toy/toy/a.json', 'other/toy/toy/a.json'],
    ids=[
        "another resource's object",
        'the directory above',
        'a longer directory',
        'its directory',
        'a slash',
        'deeper',
    ],
)
def test_a_resource_that_names_an_object_outside_the_directory_it_declares_is_refused_before_storage_is_asked_about_it(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, object_name: str
) -> None:
    # The bucket holds more than the reference data, and the worker's account reads all of it.
    storage.put(_BUCKET, object_name.removeprefix('/'))
    outside = _Resource('toy', [dataclasses.replace(_file('toy', 'a.json'), object_name=object_name)])
    with pytest.raises(ValueError, match='outside its directory toy/toy/ of the resources bucket') as refused:
        _checked([_GENOME, outside], reads)
    assert "'toy'" in str(refused.value)
    assert _objects_asked_about(storage) == []


@pytest.mark.parametrize(
    'object_name',
    [
        'toy/toy/',
        'toy/toy//a.json',
        'toy/toy/./a.json',
        'toy/toy/../other/a.json',
        'toy/toy/part/..',
        'toy/toy/a\x00.json',
    ],
    ids=repr,
)
def test_an_object_name_that_is_no_plain_path_is_refused_and_names_the_resource(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, object_name: str
) -> None:
    named = dataclasses.replace(_file('toy', 'a.json'), object_name=object_name)
    with pytest.raises(ValueError, match=re.escape('an empty, "." or ".." segment')) as refused:
        _checked([_GENOME, _Resource('toy', [named])], reads)
    assert "'toy'" in str(refused.value)
    assert _objects_asked_about(storage) == []


def test_two_files_of_a_resource_under_one_guest_path_are_refused(reads: object_storage.CloudStorage) -> None:
    twice = [_file('toy', 'a.json'), dataclasses.replace(_file('toy', 'a.json'), object_name='toy/toy/other.json')]
    with pytest.raises(ValueError, match='two files under one guest path'):
        _checked([_Resource('toy', twice)], reads)


def test_two_resources_under_one_id_are_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage
) -> None:
    with pytest.raises(ValueError, match='share an id'):
        _checked([_Resource('toy'), _Resource('toy')], reads)
    assert storage.asked == []


@pytest.mark.parametrize('resource_id', ['toy/part', '', '..', 'toy.v2'], ids=repr)
def test_a_resource_whose_id_is_not_one_path_safe_segment_is_refused(
    storage: fake_storage.FakeStorage, reads: object_storage.CloudStorage, resource_id: str
) -> None:
    # An id with a slash would put one resource's directory inside another's.
    with pytest.raises(ValueError, match='not one path-safe segment'):
        _checked([_Resource('toy'), _Resource(resource_id)], reads)
    assert storage.asked == []
