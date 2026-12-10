"""Which of a family's records are its file sets, and the bounds a file set is held to, over the port's types."""

from __future__ import annotations

from typing import cast

import pytest

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import file_sets

_TABLES = sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES
_SV_CALLS = sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS
_INDEXED = backend_mod.IndexedFile(file_uri='gs://example-ds-a/a', index_uri='gs://example-ds-a/a.idx')
_PER_SAMPLE_KINDS = sorted(guest_paths.PER_SAMPLE_KINDS)
_INDEXED_KINDS = sorted(guest_paths.INDEXED_KINDS)


def _name(kind: sample_metadata_pb2.FileSetKind) -> str:
    return sample_metadata_pb2.FileSetKind.Name(kind)


def _kind_id(value: object) -> str | None:
    """The contract's name for a kind as a test id; any other parameter keeps pytest's own."""
    return sample_metadata_pb2.FileSetKind.Name(value) if isinstance(value, int) else None


def _tables(record_id: str, sample_ids: tuple[str, ...], file_count: int = 1) -> backend_mod.FileRecord:
    names = [guest_paths.MANIFEST_FILE_NAME, *(f't{index}.parquet' for index in range(file_count - 1))]
    files = backend_mod.TableFiles(
        uri_by_key={f'k{index}': f'gs://example-ds-a/{record_id}/{name}' for index, name in enumerate(names)}
    )
    return backend_mod.FileRecord(record_id=record_id, kind=_TABLES, sample_ids=sample_ids, files=files)


_SET_DIRECTORY = '/data/f-1/annotation-tables-57'
_IN_STORAGE = 'gs://example-ds-a/tables/genome/fam-19'


def _table_set(uri_by_key: dict[str, str]) -> dict[str, str]:
    """The guest path of each file of the one set of tables `57` of family `f-1`, by the key it is registered under."""
    record = backend_mod.FileRecord(
        record_id='57', kind=_TABLES, sample_ids=('s-1',), files=backend_mod.TableFiles(uri_by_key=uri_by_key)
    )
    (file_set,) = file_sets.family_file_sets('f-1', _family(record))
    key_of_uri = {uri: key for key, uri in uri_by_key.items()}
    assert len(key_of_uri) == len(uri_by_key)
    return {key_of_uri[file.storage_uri]: file.guest_path for file in file_set.files}


def _table_set_fault(uri_by_key: dict[str, str]) -> str:
    """The fault that the set of tables `57` of family `f-1` is, which names no storage."""
    with pytest.raises(file_sets.RegistryFaultError, match="'57'") as caught:
        _table_set(uri_by_key)
    message = str(caught.value)
    assert 'example-ds-a' not in message
    return message


def _family(
    *records: backend_mod.FileRecord, sample_ids: frozenset[str] = frozenset({'s-1', 's-2'})
) -> backend_mod.FamilyRecords:
    return backend_mod.FamilyRecords(project_id='ds-a', sample_ids=sample_ids, records=records)


def _ids(family: backend_mod.FamilyRecords) -> list[str]:
    return [file_set.file_set_id for file_set in file_sets.family_file_sets('f-1', family)]


def test_a_record_made_only_from_the_family_s_samples_is_its_file_set() -> None:
    assert _ids(_family(_tables('57', ('s-1', 's-2')), _tables('56', ('s-2',)))) == ['57', '56']


def test_a_record_made_from_any_sample_outside_the_family_is_left_out() -> None:
    assert _ids(_family(_tables('57', ('s-1', 's-9')), _tables('58', ('s-9',)))) == []


def test_a_record_that_lists_no_samples_is_never_a_file_set() -> None:
    assert _ids(_family(_tables('57', ()))) == []


def test_a_family_may_have_several_file_sets_of_a_family_level_kind() -> None:
    sv = backend_mod.FileRecord(record_id='41', kind=_SV_CALLS, sample_ids=('s-1',), files=_INDEXED)
    assert _ids(_family(sv, _tables('56', ('s-1',)), _tables('57', ('s-1',)))) == ['41', '56', '57']


def test_a_sample_may_have_one_file_set_of_each_per_sample_kind() -> None:
    records = [
        backend_mod.FileRecord(record_id=str(kind), kind=kind, sample_ids=('s-1',), files=_INDEXED)
        for kind in _PER_SAMPLE_KINDS
    ]
    assert len(_ids(_family(*records))) == len(guest_paths.PER_SAMPLE_KINDS)


@pytest.mark.parametrize('kind', _PER_SAMPLE_KINDS, ids=_kind_id)
def test_two_active_file_sets_of_a_per_sample_kind_for_one_sample_are_a_fault(
    kind: sample_metadata_pb2.FileSetKind,
) -> None:
    records = [
        backend_mod.FileRecord(record_id=record_id, kind=kind, sample_ids=('s-1',), files=_INDEXED)
        for record_id in ('21', '29')
    ]
    with pytest.raises(file_sets.RegistryFaultError, match=f"'s-1'.*{_name(kind)}"):
        file_sets.family_file_sets('f-1', _family(*records))


@pytest.mark.parametrize('kind', _INDEXED_KINDS, ids=_kind_id)
def test_a_sample_id_that_is_not_path_safe_is_a_fault_whether_or_not_it_names_a_file(
    kind: sample_metadata_pb2.FileSetKind,
) -> None:
    record = backend_mod.FileRecord(record_id='41', kind=kind, sample_ids=('s/1',), files=_INDEXED)
    with pytest.raises(file_sets.RegistryFaultError, match='a sample it was made from') as caught:
        file_sets.family_file_sets('f-1', _family(record, sample_ids=frozenset({'s/1'})))
    assert 's/1' not in str(caught.value)


def test_a_file_of_annotation_tables_is_bound_under_the_file_name_its_location_ends_in_whatever_its_key() -> None:
    uri_by_key = {
        'notes': f'{_IN_STORAGE}/tables.md',
        'not a path-safe key/': f'{_IN_STORAGE}/manifest.json',
        'manifest': f'{_IN_STORAGE}/variants.parquet',
        'variants': 'gs://example-ds-a/another/directory/sv.parquet',
        '': f'{_IN_STORAGE}/calls.vcf.gz',
        'at_the_root': 'gs://example-ds-a/notes.txt',
    }
    bound = _table_set(uri_by_key)
    assert bound == {key: f'{_SET_DIRECTORY}/{uri.rpartition("/")[2]}' for key, uri in uri_by_key.items()}
    assert bound['notes'] == f'{_SET_DIRECTORY}/tables.md'


def test_a_set_registered_under_the_stems_of_its_file_names_lies_at_manifest_json_and_one_parquet_file_a_key() -> None:
    # The registration this pins: the manifest under `manifest`, each table under its file name without `.parquet`.
    tables = ['variants', 'transcripts', 'sv', 'repeats', 'mito']
    uri_by_key = {
        'manifest': f'{_IN_STORAGE}/manifest.json',
        **{table: f'{_IN_STORAGE}/{table}.parquet' for table in tables},
    }
    assert _table_set(uri_by_key) == {
        'manifest': f'{_SET_DIRECTORY}/manifest.json',
        **{table: f'{_SET_DIRECTORY}/{table}.parquet' for table in tables},
    }


@pytest.mark.parametrize(
    ('location', 'withheld'),
    [
        pytest.param(f'{_IN_STORAGE}/Tables v2.md', 'Tables v2', id='space'),
        pytest.param(f'{_IN_STORAGE}/README', 'README', id='no-extension'),
        pytest.param(f'{_IN_STORAGE}/tables.MD', 'tables.MD', id='upper-case-extension'),
        pytest.param(f'{_IN_STORAGE}/.tables.md', '.tables.md', id='leading-dot'),
        pytest.param(f'{_IN_STORAGE}/tables.md?generation=3', 'generation', id='query'),
        pytest.param(f'{_IN_STORAGE}/tables.md#section', 'section', id='fragment'),
        pytest.param(f'{_IN_STORAGE}/tables%20v2.md', '%20', id='percent-encoded'),
        pytest.param(f'{_IN_STORAGE}/{"t" * 78}.md', 'ttt', id='81-characters'),
        pytest.param(f'{_IN_STORAGE}/', None, id='an-object-name-that-ends-in-a-separator'),
    ],
)
def test_a_file_whose_object_has_no_file_name_is_a_fault_that_names_its_key_and_not_the_name(
    location: str, withheld: str | None
) -> None:
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/manifest.json', 'notes': location})
    assert "the file under the key 'notes'" in message
    assert 'no file name of the contract' in message
    if withheld is not None:
        assert withheld not in message


@pytest.mark.parametrize(
    ('location', 'withheld'),
    [
        pytest.param('gs://example-ds-a/', None, id='a-storage-with-a-trailing-separator-and-no-object'),
        pytest.param('tables.md', 'tables.md', id='a-bare-file-name'),
        pytest.param('tables/genome/tables.md', 'genome', id='no-scheme'),
        pytest.param('/mnt/ds-a/tables/tables.md', '/mnt', id='a-local-path'),
        pytest.param('gs://example.storage.org', 'example.storage', id='a-storage-with-no-object'),
        pytest.param('gs://manifest.json', 'manifest.json', id='a-storage-named-as-a-file'),
        pytest.param('gs:///tables.md', 'tables.md', id='no-storage-name'),
        pytest.param(f'gs://example-ds-a/{"d" * 500}/tables.md', 'ddd', id='longer-than-512-bytes'),
        pytest.param('gs://example-ds-a/\udc80/tables.md', 'tables.md', id='not-encodable'),
    ],
)
def test_a_file_name_is_read_from_no_location_but_one_of_the_contract_s_form(
    location: str, withheld: str | None
) -> None:
    # A location that names no object would otherwise lend a part of itself, such as the storage's name, to a path.
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/manifest.json', 'notes': location})
    assert "the storage location registered for the file under the key 'notes'" in message
    assert file_sets.STORAGE_URI_RULE in message
    if withheld is not None:
        assert withheld not in message


@pytest.mark.parametrize(
    ('key', 'named', 'withheld'),
    [
        pytest.param('tables', "under the key 'tables'", None, id='a-path-safe-key'),
        pytest.param('ta bles', 'under a key that is not path-safe', 'ta bles', id='a-key-that-is-not-path-safe'),
    ],
)
def test_a_key_under_which_the_registry_states_no_location_is_a_fault_that_says_so(
    key: str, named: str, withheld: str | None
) -> None:
    # What an adapter answers where the registry holds no file under a key, as for a key it reads back as nested keys.
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/manifest.json', key: ''})
    assert f'no storage location {named}' in message
    assert 'further keys' in message
    if withheld is not None:
        assert withheld not in message


def test_two_files_whose_names_differ_only_in_case_are_two_files_of_the_set() -> None:
    # The guest's file system tells the two paths apart, as the worker's check of distinct guest paths does.
    bound = _table_set(
        {
            'manifest': f'{_IN_STORAGE}/manifest.json',
            'upper': f'{_IN_STORAGE}/Variants.parquet',
            'lower': f'{_IN_STORAGE}/variants.parquet',
        }
    )
    assert bound['upper'] == f'{_SET_DIRECTORY}/Variants.parquet'
    assert bound['lower'] == f'{_SET_DIRECTORY}/variants.parquet'


@pytest.mark.parametrize('directory', ['tables#1', 'tables?v=1', 'tables%20v2', 'Tables v2'])
def test_a_directory_of_the_object_s_name_is_verbatim_and_no_part_of_the_file_name(directory: str) -> None:
    location = f'gs://example-ds-a/{directory}/tables.md'
    bound = _table_set({'manifest': f'{_IN_STORAGE}/manifest.json', 'notes': location})
    assert bound['notes'] == f'{_SET_DIRECTORY}/tables.md'


def test_a_file_name_of_80_characters_is_bound_and_one_of_81_is_a_fault() -> None:
    longest = f'{"t" * 77}.md'
    assert len(longest) == 80
    bound = _table_set({'manifest': f'{_IN_STORAGE}/manifest.json', 'notes': f'{_IN_STORAGE}/{longest}'})
    assert bound['notes'] == f'{_SET_DIRECTORY}/{longest}'
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/manifest.json', 'notes': f'{_IN_STORAGE}/t{longest}'})
    assert 'no file name of the contract' in message


def test_a_fault_names_a_file_by_its_key_only_where_the_key_is_path_safe() -> None:
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/manifest.json', '../refer ence': f'{_IN_STORAGE}/README'})
    assert 'the file under a key that is not path-safe' in message
    assert 'refer ence' not in message


@pytest.mark.parametrize('name', ['variants.parquet', 'manifest.json'])
def test_two_files_of_a_set_with_one_file_name_are_a_fault_and_neither_is_dropped(name: str) -> None:
    message = _table_set_fault(
        {
            'manifest': f'{_IN_STORAGE}/manifest.json',
            'first': f'gs://example-ds-a/run-1/{name}',
            'second': f'gs://example-ds-a/run-2/{name}',
        }
    )
    assert "the file under the key 'first'" in message
    assert 'same file name' in message


def test_a_fault_of_two_files_with_one_name_repeats_no_key_that_is_not_path_safe() -> None:
    message = _table_set_fault(
        {
            'manifest': f'{_IN_STORAGE}/manifest.json',
            'fir st': 'gs://example-ds-a/run-1/variants.parquet',
            'second': 'gs://example-ds-a/run-2/variants.parquet',
        }
    )
    assert 'the file under a key that is not path-safe' in message
    assert "the file under the key 'second'" in message
    assert 'fir st' not in message


def test_a_set_with_no_file_named_as_the_manifest_is_a_fault_whatever_key_a_file_is_under() -> None:
    message = _table_set_fault({'manifest': f'{_IN_STORAGE}/index.json', 'variants': f'{_IN_STORAGE}/variants.parquet'})
    assert repr(guest_paths.MANIFEST_FILE_NAME) in message


def test_a_set_of_no_files_is_a_fault_for_its_missing_manifest() -> None:
    assert repr(guest_paths.MANIFEST_FILE_NAME) in _table_set_fault({})


# The bounds below are the contract's numbers, stated here so a changed constant fails a test.


def test_a_file_set_holds_16_files_and_no_more() -> None:
    at_the_bound = _family(_tables('57', ('s-1',), file_count=16))
    (file_set,) = file_sets.family_file_sets('f-1', at_the_bound)
    assert len(file_set.files) == 16
    with pytest.raises(file_sets.RegistryFaultError, match='at most'):
        file_sets.family_file_sets('f-1', _family(_tables('57', ('s-1',), 17)))


def test_a_file_set_is_made_from_64_samples_and_no_more() -> None:
    sample_ids = tuple(f's-{index}' for index in range(65))
    family_samples = frozenset(sample_ids)
    assert _ids(_family(_tables('57', sample_ids[:-1]), sample_ids=family_samples)) == ['57']
    with pytest.raises(file_sets.RegistryFaultError, match='at most'):
        file_sets.family_file_sets('f-1', _family(_tables('57', sample_ids), sample_ids=family_samples))


def test_a_family_has_128_file_sets_and_no_more() -> None:
    records = [_tables(str(index), ('s-1',)) for index in range(129)]
    assert len(_ids(_family(*records[:-1]))) == 128
    with pytest.raises(file_sets.RegistryFaultError, match='at most'):
        file_sets.family_file_sets('f-1', _family(*records))


def test_records_left_out_do_not_count_toward_a_family_s_file_sets() -> None:
    offered = [_tables(str(index), ('s-1',)) for index in range(128)]
    assert len(_ids(_family(*offered, _tables('shared', ('s-1', 's-9'))))) == 128


@pytest.mark.parametrize('kind', _INDEXED_KINDS, ids=_kind_id)
def test_an_indexed_kind_cannot_hold_keyed_files(kind: sample_metadata_pb2.FileSetKind) -> None:
    with pytest.raises(ValueError, match=_name(kind)):
        backend_mod.FileRecord(
            record_id='1', kind=kind, sample_ids=('s-1',), files=backend_mod.TableFiles(uri_by_key={})
        )


def test_annotation_tables_cannot_hold_a_file_and_its_index() -> None:
    with pytest.raises(ValueError, match=_name(_TABLES)):
        backend_mod.FileRecord(record_id='1', kind=_TABLES, sample_ids=('s-1',), files=_INDEXED)


@pytest.mark.parametrize('kind', [sample_metadata_pb2.FILE_SET_KIND_UNSPECIFIED, 99], ids=['unspecified', 'unknown'])
def test_a_record_of_no_kind_of_the_contract_cannot_be_built(kind: int) -> None:
    with pytest.raises(ValueError, match='no kind'):
        backend_mod.FileRecord(
            record_id='1', kind=cast('sample_metadata_pb2.FileSetKind', kind), sample_ids=('s-1',), files=_INDEXED
        )
