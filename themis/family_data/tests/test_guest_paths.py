"""The guest layout of a family's files."""

from __future__ import annotations

import re

import pytest

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2

_LONGEST_ID = 'a' * 64

# The grammar and the length bound `sample_metadata.proto` states for a guest path.
_CONTRACT_GRAMMAR = re.compile(r'/data/[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)?/[A-Za-z0-9_-]+(\.[a-z0-9]+)+')
_CONTRACT_MAX_CHARS = 240
# The form and the length bound it states for a file name.
_CONTRACT_FILE_NAME = re.compile(r'[A-Za-z0-9_-]+(\.[a-z0-9]+)+')
_CONTRACT_MAX_FILE_NAME_CHARS = 80

_LONGEST_FILE_NAME = f'{"a" * (_CONTRACT_MAX_FILE_NAME_CHARS - len(".parquet"))}.parquet'

_FILE_NAMES = [
    'manifest.json',
    'variants.parquet',
    'tables.md',
    'calls.vcf.gz',
    'A-z_0.b2',
    '-.a',
    '_.0',
    _LONGEST_FILE_NAME,
]

# What no file name may be for its form, since each becomes the last segment of a path.
_NOT_OF_THE_FORM = [
    pytest.param('', id='empty'),
    pytest.param('.', id='dot'),
    pytest.param('..', id='dot-dot'),
    pytest.param('../variants.parquet', id='parent-directory'),
    pytest.param('run-1/variants.parquet', id='separator'),
    pytest.param('variants.parquet/', id='trailing-separator'),
    pytest.param('run-1\\variants.parquet', id='backslash'),
    pytest.param('.hidden', id='leading-dot'),
    pytest.param('.hidden.md', id='leading-dot-with-an-extension'),
    pytest.param('README', id='no-extension'),
    pytest.param('variants.PARQUET', id='upper-case-extension'),
    pytest.param('variants..parquet', id='empty-extension'),
    pytest.param('variants.parquet.', id='trailing-dot'),
    pytest.param('variants.par-quet', id='hyphen-in-an-extension'),
    pytest.param('Tables v2.md', id='space'),
    pytest.param('tables.md\n', id='trailing-newline'),
    pytest.param('tables\x00.md', id='nul'),
    pytest.param('tablés.md', id='non-ascii-letter'),
    pytest.param(f'tables{chr(0x661)}.md', id='non-ascii-digit'),
    pytest.param('tables.md?generation=3', id='query'),
]
_NO_FILE_NAME = [*_NOT_OF_THE_FORM, pytest.param(f'a{_LONGEST_FILE_NAME}', id='too-long')]

# What no id may be, since each becomes a path component.
_UNSAFE = [
    pytest.param('', id='empty'),
    pytest.param('.', id='dot'),
    pytest.param('..', id='dot-dot'),
    pytest.param('a/b', id='separator'),
    pytest.param('a\\b', id='backslash'),
    pytest.param('a.b', id='extension'),
    pytest.param('a b', id='space'),
    pytest.param('a\n', id='trailing-newline'),
    pytest.param('\x00', id='nul'),
    pytest.param('é', id='non-ascii-letter'),
    pytest.param('\u0661', id='non-ascii-digit'),
    pytest.param('a' * 65, id='too-long'),
]

_TABLES = sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES
_FAMILY_LEVEL_KINDS = [
    sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS,
    sample_metadata_pb2.FILE_SET_KIND_COPY_NUMBER_CALLS,
]
_PER_SAMPLE_KINDS = sorted(guest_paths.PER_SAMPLE_KINDS)
# Every kind the contract declares.
_KINDS = [
    kind for kind in sample_metadata_pb2.FileSetKind.values() if kind != sample_metadata_pb2.FILE_SET_KIND_UNSPECIFIED
]


def _name(kind: sample_metadata_pb2.FileSetKind) -> str:
    return sample_metadata_pb2.FileSetKind.Name(kind)


def _kind_id(value: object) -> str | None:
    """The contract's name for a kind as a test id; any other parameter keeps pytest's own."""
    return sample_metadata_pb2.FileSetKind.Name(value) if isinstance(value, int) else None


def _indexed(kind: sample_metadata_pb2.FileSetKind, *, family_id: str, sample_id: str, file_set_id: str) -> list[str]:
    if kind in guest_paths.PER_SAMPLE_KINDS:
        paths = guest_paths.per_sample_paths(kind, family_id=family_id, sample_id=sample_id)
    else:
        paths = guest_paths.family_level_paths(kind, family_id=family_id, file_set_id=file_set_id)
    return [paths.file, paths.index]


def _all_paths(
    kind: sample_metadata_pb2.FileSetKind,
    *,
    family_id: str,
    sample_id: str,
    file_set_id: str,
    table_file_name: str = 'variants.parquet',
) -> list[str]:
    """Every path the layout gives a file set of `kind`, tables with a manifest and the file `table_file_name`."""
    if kind == _TABLES:
        names = [guest_paths.MANIFEST_FILE_NAME, table_file_name]
        return list(
            guest_paths.annotation_tables_paths(family_id=family_id, file_set_id=file_set_id, file_names=names).values()
        )
    return _indexed(kind, family_id=family_id, sample_id=sample_id, file_set_id=file_set_id)


@pytest.mark.parametrize(
    ('kind', 'expected'),
    [
        (
            sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS,
            ['/data/f-7/s-712/s-712.cram', '/data/f-7/s-712/s-712.cram.crai'],
        ),
        (
            sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF,
            ['/data/f-7/s-712/s-712.g.vcf.gz', '/data/f-7/s-712/s-712.g.vcf.gz.tbi'],
        ),
        (
            sample_metadata_pb2.FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS,
            ['/data/f-7/s-712/s-712.repeats.vcf.gz', '/data/f-7/s-712/s-712.repeats.vcf.gz.tbi'],
        ),
        (
            sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS,
            ['/data/f-7/sv-41.vcf.gz', '/data/f-7/sv-41.vcf.gz.tbi'],
        ),
        (
            sample_metadata_pb2.FILE_SET_KIND_COPY_NUMBER_CALLS,
            ['/data/f-7/cnv-41.vcf.gz', '/data/f-7/cnv-41.vcf.gz.tbi'],
        ),
    ],
    ids=_kind_id,
)
def test_an_indexed_kind_lies_where_the_contract_names_it(
    kind: sample_metadata_pb2.FileSetKind, expected: list[str]
) -> None:
    assert _indexed(kind, family_id='f-7', sample_id='s-712', file_set_id='41') == expected


def test_a_file_of_annotation_tables_lies_in_the_set_s_directory_under_its_own_name() -> None:
    paths = guest_paths.annotation_tables_paths(family_id='f-7', file_set_id='57', file_names=_FILE_NAMES)
    assert paths == {name: f'/data/f-7/annotation-tables-57/{name}' for name in _FILE_NAMES}


@pytest.mark.parametrize('file_set_id', ['57', 'a', '-', '_', 'annotation-tables-57', _LONGEST_ID])
def test_a_sets_directory_gives_back_the_id_it_was_named_from(file_set_id: str) -> None:
    paths = guest_paths.annotation_tables_paths(
        family_id='f-7', file_set_id=file_set_id, file_names=[guest_paths.MANIFEST_FILE_NAME, 'variants.parquet']
    )
    for name, path in paths.items():
        family, directory, last = path.removeprefix(f'{guest_paths.ROOT}/').split('/')
        assert family == 'f-7'
        assert guest_paths.annotation_tables_file_set_id(directory) == file_set_id
        assert last == name


@pytest.mark.parametrize('kind', sorted(guest_paths.INDEXED_KINDS), ids=_kind_id)
def test_an_entry_of_a_family_directory_from_another_kind_is_no_set_of_tables(
    kind: sample_metadata_pb2.FileSetKind,
) -> None:
    for path in _indexed(kind, family_id='f-7', sample_id='s-712', file_set_id='57'):
        entry = path.removeprefix(f'{guest_paths.ROOT}/f-7/').split('/')[0]
        assert guest_paths.annotation_tables_file_set_id(entry) is None


@pytest.mark.parametrize(
    'name', ['', 'annotation-tables', 'annotation-tables-', 'annotation-tables-5.7', 'annotation-tables-5 7', 's-711']
)
def test_a_name_the_layout_gives_no_set_of_tables_has_no_file_set_id(name: str) -> None:
    assert guest_paths.annotation_tables_file_set_id(name) is None


@pytest.mark.parametrize('name', ['manifest.json', 'variants.parquet'])
def test_a_file_name_given_twice_is_refused_and_not_collapsed(name: str) -> None:
    names = ['manifest.json', 'variants.parquet', name]
    with pytest.raises(ValueError, match='twice'):
        guest_paths.annotation_tables_paths(family_id='f-7', file_set_id='57', file_names=names)


@pytest.mark.parametrize('name', _FILE_NAMES)
def test_a_name_of_the_contract_s_form_and_length_is_a_file_name(name: str) -> None:
    assert _CONTRACT_FILE_NAME.fullmatch(name)
    assert len(name) <= _CONTRACT_MAX_FILE_NAME_CHARS
    assert guest_paths.is_file_name(name)


@pytest.mark.parametrize('name', _FILE_NAMES)
def test_every_file_name_gives_a_path_the_worker_s_check_admits_at_the_longest_ids(name: str) -> None:
    paths = guest_paths.annotation_tables_paths(family_id=_LONGEST_ID, file_set_id=_LONGEST_ID, file_names=[name])
    guest_paths.require_guest_path(paths[name])


@pytest.mark.parametrize('name', _NO_FILE_NAME)
def test_any_other_name_is_no_file_name_and_no_file_is_placed_under_it(name: str) -> None:
    assert not guest_paths.is_file_name(name)
    with pytest.raises(guest_paths.FileNameError):
        guest_paths.annotation_tables_paths(
            family_id='f-7', file_set_id='57', file_names=[guest_paths.MANIFEST_FILE_NAME, name]
        )


@pytest.mark.parametrize('name', _NOT_OF_THE_FORM)
def test_a_name_that_is_not_of_a_file_name_s_form_would_make_no_guest_path(name: str) -> None:
    # The form of a file name is the form of a guest path's last segment: neither check admits what the other refuses.
    with pytest.raises(guest_paths.GuestPathError):
        guest_paths.require_guest_path(f'/data/f-7/annotation-tables-57/{name}')


def test_a_refused_file_name_is_not_repeated() -> None:
    with pytest.raises(guest_paths.FileNameError) as caught:
        guest_paths.annotation_tables_paths(family_id='f-7', file_set_id='57', file_names=['Not Safe.md'])
    assert 'Not Safe' not in str(caught.value)


@pytest.mark.parametrize('kind', _KINDS, ids=_kind_id)
def test_every_kind_s_paths_meet_the_contract_s_grammar_at_the_longest_ids(
    kind: sample_metadata_pb2.FileSetKind,
) -> None:
    paths = _all_paths(
        kind,
        family_id=_LONGEST_ID,
        sample_id=_LONGEST_ID,
        file_set_id=_LONGEST_ID,
        table_file_name=_LONGEST_FILE_NAME,
    )
    assert paths
    for path in paths:
        assert _CONTRACT_GRAMMAR.fullmatch(path)
        assert len(path) <= _CONTRACT_MAX_CHARS


@pytest.mark.parametrize('kind', _KINDS, ids=_kind_id)
def test_every_kind_of_the_contract_has_exactly_one_placement(kind: sample_metadata_pb2.FileSetKind) -> None:
    placements = [kind in guest_paths.PER_SAMPLE_KINDS, kind in _FAMILY_LEVEL_KINDS, kind == _TABLES]
    assert placements.count(True) == 1


def test_the_indexed_kinds_are_every_kind_but_annotation_tables() -> None:
    assert set(_KINDS) - {_TABLES} == guest_paths.INDEXED_KINDS


@pytest.mark.parametrize('kind', _PER_SAMPLE_KINDS, ids=_kind_id)
def test_a_per_sample_kind_has_no_family_level_place(kind: sample_metadata_pb2.FileSetKind) -> None:
    with pytest.raises(ValueError, match='family-level'):
        guest_paths.family_level_paths(kind, family_id='f-7', file_set_id='41')


@pytest.mark.parametrize('kind', [*_FAMILY_LEVEL_KINDS, _TABLES], ids=_kind_id)
def test_a_family_level_kind_has_no_place_under_a_sample(kind: sample_metadata_pb2.FileSetKind) -> None:
    with pytest.raises(ValueError, match='per-sample'):
        guest_paths.per_sample_paths(kind, family_id='f-7', sample_id='s-712')


def test_annotation_tables_are_no_indexed_file() -> None:
    with pytest.raises(ValueError, match='family-level'):
        guest_paths.family_level_paths(_TABLES, family_id='f-7', file_set_id='57')


@pytest.mark.parametrize('kind', _KINDS, ids=_kind_id)
@pytest.mark.parametrize('unsafe', _UNSAFE)
def test_a_family_id_that_is_not_path_safe_is_refused(kind: sample_metadata_pb2.FileSetKind, unsafe: str) -> None:
    with pytest.raises(guest_paths.NotPathSafeError) as caught:
        _all_paths(kind, family_id=unsafe, sample_id='s-712', file_set_id='41')
    assert caught.value.what == 'family id'


@pytest.mark.parametrize('kind', _PER_SAMPLE_KINDS, ids=_kind_id)
@pytest.mark.parametrize('unsafe', _UNSAFE)
def test_a_sample_id_that_is_not_path_safe_is_refused(kind: sample_metadata_pb2.FileSetKind, unsafe: str) -> None:
    with pytest.raises(guest_paths.NotPathSafeError) as caught:
        guest_paths.per_sample_paths(kind, family_id='f-7', sample_id=unsafe)
    assert caught.value.what == 'sample id'


@pytest.mark.parametrize('kind', [*_FAMILY_LEVEL_KINDS, _TABLES], ids=_kind_id)
@pytest.mark.parametrize('unsafe', _UNSAFE)
def test_a_file_set_id_that_is_not_path_safe_is_refused(kind: sample_metadata_pb2.FileSetKind, unsafe: str) -> None:
    with pytest.raises(guest_paths.NotPathSafeError) as caught:
        _all_paths(kind, family_id='f-7', sample_id='s-712', file_set_id=unsafe)
    assert caught.value.what == 'file set id'


def test_a_refusal_does_not_repeat_the_value_it_refuses() -> None:
    with pytest.raises(guest_paths.NotPathSafeError) as caught:
        guest_paths.per_sample_paths(
            sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, family_id='f-7', sample_id='not/safe'
        )
    assert 'not/safe' not in str(caught.value)


@pytest.mark.parametrize('unsafe', _UNSAFE)
def test_only_the_path_safe_class_is_path_safe(unsafe: str) -> None:
    assert not guest_paths.is_path_safe(unsafe)


@pytest.mark.parametrize('safe', ['a', 'A-z_0', '-', '_', _LONGEST_ID])
def test_the_path_safe_class_is_path_safe(safe: str) -> None:
    assert guest_paths.is_path_safe(safe)


@pytest.mark.parametrize('kind', _KINDS, ids=_kind_id)
def test_the_check_admits_every_kind_s_paths_at_the_longest_ids(kind: sample_metadata_pb2.FileSetKind) -> None:
    # The builders and the worker's check have to agree, or a path the service states could never be bound.
    paths = _all_paths(
        kind,
        family_id=_LONGEST_ID,
        sample_id=_LONGEST_ID,
        file_set_id=_LONGEST_ID,
        table_file_name=_LONGEST_FILE_NAME,
    )
    assert paths
    for path in paths:
        guest_paths.require_guest_path(path)


@pytest.mark.parametrize(
    'path',
    [
        pytest.param('', id='empty'),
        pytest.param('/data', id='root-alone'),
        pytest.param('/data/f-7', id='family-directory'),
        pytest.param('/data/f-7/', id='trailing-slash'),
        pytest.param('/data/s-712.cram', id='no-family-directory'),
        pytest.param('/data/f-7/s-712/extra/s-712.cram', id='too-deep'),
        pytest.param('/data/f-7/s-712/s-712', id='no-extension'),
        pytest.param('/data/f-7/s-712/s-712.CRAM', id='upper-case-extension'),
        pytest.param('/data/f-7/s-712/.cram', id='no-stem'),
        pytest.param('/data/f-7/../etc/passwd.txt', id='dot-dot'),
        pytest.param('/data/f-7/./s-712.cram', id='dot'),
        pytest.param('/data/f-7//s-712.cram', id='empty-component'),
        pytest.param('/data/f.7/s-712.cram', id='dotted-directory'),
        pytest.param('/etc/f-7/s-712.cram', id='outside-the-root'),
        pytest.param('/database/f-7/s-712.cram', id='root-as-a-prefix'),
        pytest.param('data/f-7/s-712.cram', id='relative'),
        pytest.param('/data/f-7/s-712.cram\n', id='trailing-newline'),
        pytest.param('/data/f-7/s-712.cram.', id='trailing-dot'),
        pytest.param('/data/f-7/s 712.cram', id='space'),
        pytest.param('/data/f-7/sé.cram', id='non-ascii'),
        pytest.param('/data/f-7/s-712.cram\x00', id='nul'),
        pytest.param(f'/data/{"f" * 240}/s-712.cram', id='too-long'),
    ],
)
def test_a_path_outside_the_grammar_is_no_guest_path(path: str) -> None:
    with pytest.raises(guest_paths.GuestPathError):
        guest_paths.require_guest_path(path)


def test_a_guest_path_of_exactly_the_longest_length_is_one() -> None:
    path = f'/data/{"f" * (_CONTRACT_MAX_CHARS - len("/data//s.cram"))}/s.cram'
    assert len(path) == _CONTRACT_MAX_CHARS
    guest_paths.require_guest_path(path)
    with pytest.raises(guest_paths.GuestPathError, match='at most'):
        guest_paths.require_guest_path(path.replace('/s.cram', '/ss.cram'))


def test_a_refused_guest_path_is_not_repeated() -> None:
    with pytest.raises(guest_paths.GuestPathError) as caught:
        guest_paths.require_guest_path('/data/f-7/../not-safe.txt')
    assert 'not-safe' not in str(caught.value)
