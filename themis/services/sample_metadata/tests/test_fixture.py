"""The fixture registry: the seeds it refuses to start on, and the walk from a family to its records."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections.abc import Callable, Sequence

import pytest

from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness

_SECTION = 'list_family_file_locations'


def _records(document: object, project_id: str, family_ids: Sequence[str]) -> dict[str, backend_mod.FamilyRecords]:
    backend = fixture.backend_from_seed(document, source='test')
    return asyncio.run(backend.list_family_file_locations(project_id, family_ids))


def _toy(edit: Callable[[dict[str, object]], None]) -> object:
    """The toy seed with its `ds-a` dataset changed by `edit`."""
    dataset = copy.deepcopy(harness.toy_dataset())
    edit(dataset)
    return harness.seed({harness.PROJECT: dataset})


def _with_record(record: object) -> object:
    def edit(dataset: dict[str, object]) -> None:
        dataset['records'] = [record]

    return _toy(edit)


def _with_families(families: object) -> object:
    def edit(dataset: dict[str, object]) -> None:
        dataset['families'] = families
        dataset['records'] = []

    return _toy(edit)


def _with_family(family: object) -> object:
    return _with_families({'f-7': family})


_CRAM = harness.indexed('11', harness.ALIGNED_READS, ['s-711'], 'cram/a.cram')
_TABLES = harness.tables('56', ['s-711'], ['manifest.json', 'variants.parquet'])
_DS = f'{_SECTION}.ds-a'
_F7 = f'{_DS}.families.f-7'
_R0 = f'{_DS}.records[0]'
_FILES = {'file': 'gs://example-ds-a/a', 'index': 'gs://example-ds-a/b'}


@pytest.mark.parametrize(
    ('document', 'refusal'),
    [
        pytest.param([], 'the seed must be a JSON object, got list', id='not-an-object'),
        pytest.param({}, f"the seed must hold exactly the keys ['{_SECTION}'], got []", id='no-section'),
        pytest.param(
            {_SECTION: {}, 'describe_family': {}},
            f"the seed must hold exactly the keys ['{_SECTION}'], got ['describe_family', '{_SECTION}']",
            id='unknown-section',
        ),
        pytest.param({_SECTION: []}, f'{_SECTION} must be a JSON object, got list', id='section-not-an-object'),
        pytest.param(
            {_SECTION: {'': harness.toy_dataset()}}, f'a Project id of {_SECTION} is empty', id='empty-project-id'
        ),
        pytest.param({_SECTION: {'ds-a': []}}, f'{_DS} must be a JSON object, got list', id='dataset-not-an-object'),
        pytest.param(
            {_SECTION: {'ds-a': {'families': {}}}},
            f"{_DS} must hold exactly the keys ['families', 'records'], got ['families']",
            id='dataset-without-records',
        ),
        pytest.param(
            {_SECTION: {'ds-a': {'records': []}}},
            f"{_DS} must hold exactly the keys ['families', 'records'], got ['records']",
            id='dataset-without-families',
        ),
        pytest.param(
            {_SECTION: {'ds-a': {'families': {}, 'records': [], 'tier': 'test'}}},
            f"{_DS} must hold exactly the keys ['families', 'records'], got ['families', 'records', 'tier']",
            id='dataset-unknown-key',
        ),
        pytest.param(
            {_SECTION: {'ds-a': {'families': [], 'records': []}}},
            f'{_DS}.families must be a JSON object, got list',
            id='families-not-an-object',
        ),
        pytest.param(
            {_SECTION: {'ds-a': {'families': {}, 'records': {}}}},
            f'{_DS}.records must be a JSON array of records, got dict',
            id='records-not-an-array',
        ),
        pytest.param(
            _with_families({'': harness.family()}), f'a family id of {_DS}.families is empty', id='empty-family-id'
        ),
        pytest.param(_with_family([]), f'{_F7} must be a JSON object, got list', id='family-not-an-object'),
        pytest.param(_with_family({}), f"{_F7} must hold exactly the keys ['samples'], got []", id='family-no-samples'),
        pytest.param(
            _with_family({'samples': [], 'description': 'x'}),
            f"{_F7} must hold exactly the keys ['samples'], got ['description', 'samples']",
            id='family-unknown-key',
        ),
        pytest.param(
            _with_family({'members': {'p-71': {'samples': []}}}),
            f"{_F7} must hold exactly the keys ['samples'], got ['members']",
            id='family-with-a-participant-layer',
        ),
        pytest.param(
            _with_family({'samples': 's-711'}),
            f'{_F7}.samples must be a JSON array of strings, got str',
            id='samples-not-an-array',
        ),
        pytest.param(
            _with_family({'samples': [711]}), f'{_F7}.samples[0] must be a string, got int', id='sample-not-a-string'
        ),
        pytest.param(
            _with_family(harness.family('s-711', 's-711')),
            f"{_F7}.samples lists sample 's-711', which family 'f-7' already has",
            id='sample-twice-in-one-family',
        ),
        pytest.param(
            _with_families({'f-7': harness.family('s-711'), 'f-8': harness.family('s-811', 's-711')}),
            f"{_DS}.families.f-8.samples lists sample 's-711', which family 'f-7' already has",
            id='sample-in-two-families',
        ),
        pytest.param(_with_record([]), f'{_R0} must be a JSON object, got list', id='record-not-an-object'),
        pytest.param(
            _with_record({key: value for key, value in _CRAM.items() if key != 'samples'}),
            f"{_R0} must hold exactly the keys ['files', 'id', 'kind', 'samples'], got ['files', 'id', 'kind']",
            id='record-without-samples',
        ),
        pytest.param(
            _with_record({**_CRAM, 'active': True}),
            f"{_R0} must hold exactly the keys ['files', 'id', 'kind', 'samples'], got ['active', ",
            id='record-unknown-key',
        ),
        pytest.param(
            _with_record({**_CRAM, 'id': 11}), f'{_R0}.id must be a string, got int', id='record-id-not-a-string'
        ),
        pytest.param(
            _with_record({**_CRAM, 'kind': 'joint-call'}), f"{_R0}.kind is 'joint-call'; the kinds are", id='no-kind'
        ),
        pytest.param(
            _with_record({**_CRAM, 'kind': 'FILE_SET_KIND_UNSPECIFIED'}),
            f"{_R0}.kind is 'FILE_SET_KIND_UNSPECIFIED'; the kinds are",
            id='record-of-the-unspecified-kind',
        ),
        pytest.param(
            _with_record({**_CRAM, 'kind': 1}), f'{_R0}.kind must be a string, got int', id='record-kind-a-number'
        ),
        pytest.param(
            _with_record({**_CRAM, 'samples': 's-711'}),
            f'{_R0}.samples must be a JSON array of strings, got str',
            id='record-samples-not-an-array',
        ),
        pytest.param(
            _with_record({**_CRAM, 'samples': [None]}),
            f'{_R0}.samples[0] must be a string, got NoneType',
            id='record-sample-not-a-string',
        ),
        pytest.param(
            _with_record({**_CRAM, 'samples': ['s-711', 's-999']}),
            f"{_R0}.samples names sample 's-999', which no family of {_DS} has",
            id='record-of-a-sample-no-family-has',
        ),
        pytest.param(
            _with_record({**_CRAM, 'files': 'gs://example-ds-a/a.cram'}),
            f'{_R0}.files must be a JSON object, got str',
            id='files-not-an-object',
        ),
        pytest.param(
            _with_record({**_CRAM, 'files': {'file': 'gs://example-ds-a/a.cram'}}),
            f"{_R0}.files must hold exactly the keys ['file', 'index'], got ['file']",
            id='indexed-kind-without-index',
        ),
        pytest.param(
            _with_record({**_CRAM, 'files': {**_FILES, 'x': 'y'}}),
            f"{_R0}.files must hold exactly the keys ['file', 'index'], got ['file', 'index', 'x']",
            id='indexed-kind-with-a-third-file',
        ),
        pytest.param(
            _with_record({**_CRAM, 'files': {**_FILES, 'index': None}}),
            f'{_R0}.files.index must be a string, got NoneType',
            id='location-not-a-string',
        ),
        pytest.param(
            _with_record({**_TABLES, 'files': ['gs://example-ds-a/manifest.json']}),
            f'{_R0}.files must be a JSON object, got list',
            id='tables-files-not-an-object',
        ),
        pytest.param(
            _with_record({**_TABLES, 'files': {'manifest': 1}}),
            f'{_R0}.files.manifest must be a string, got int',
            id='tables-location-not-a-string',
        ),
    ],
)
def test_a_seed_that_is_not_of_the_fixture_s_shape_refuses_to_start(document: object, refusal: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(f'a-source: {refusal}')):
        fixture.backend_from_seed(document, source='a-source')


def test_two_records_under_one_id_refuse_to_start() -> None:
    def edit(dataset: dict[str, object]) -> None:
        dataset['records'] = [_CRAM, {**_TABLES, 'id': '11'}]

    with pytest.raises(SystemExit, match="two records share the id '11'"):
        fixture.backend_from_seed(_toy(edit), source='test')


@pytest.mark.parametrize(
    ('raw', 'repeated'),
    [
        pytest.param(f'{{"{_SECTION}": {{}}, "{_SECTION}": {{}}}}', _SECTION, id='a-section'),
        pytest.param(
            f'{{"{_SECTION}": {{"ds-a": {{"families": {{}}, "records": []}}, "ds-a": {{}}}}}}', 'ds-a', id='a-project'
        ),
        pytest.param(
            f'{{"{_SECTION}": {{"ds-a": {{"families": {{"f-7": {{"samples": []}}, "f-7": {{"samples": []}}}}, '
            '"records": []}}}',
            'f-7',
            id='a-family',
        ),
        pytest.param(
            f'{{"{_SECTION}": {{"ds-a": {{"families": {{"f-7": {{"samples": ["s-1"]}}}}, "records": ['
            '{"id": "56", "kind": "FILE_SET_KIND_ANNOTATION_TABLES", "samples": ["s-1"], '
            '"files": {"manifest": "gs://example-ds-a/a", "manifest": "gs://example-ds-a/b"}}]}}}',
            'manifest',
            id='a-table-key',
        ),
    ],
)
def test_a_key_given_twice_in_one_object_refuses_to_start_at_any_depth(
    monkeypatch: pytest.MonkeyPatch, raw: str, repeated: str
) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, raw)
    with pytest.raises(
        SystemExit, match=re.escape(f"{fixture.FIXTURE_VAR}: an object gives the key '{repeated}' twice")
    ):
        fixture.backend_from_env()


def test_the_seed_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(fixture.FIXTURE_VAR, raising=False)
    with pytest.raises(SystemExit, match=f'{fixture.FIXTURE_VAR} is required'):
        fixture.backend_from_env()


@pytest.mark.parametrize('raw', ['', 'not json', '{"list_family_file_locations": '])
def test_a_seed_that_is_not_json_refuses_to_start(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, raw)
    with pytest.raises(SystemExit, match=f'{fixture.FIXTURE_VAR} is not JSON'):
        fixture.backend_from_env()


@pytest.mark.parametrize('raw', ['[' * 100_000, '1' * 5_000], ids=['nested-too-deep', 'an-integer-too-long'])
def test_json_this_parser_cannot_decode_refuses_to_start(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, raw)
    with pytest.raises(SystemExit, match=f'{fixture.FIXTURE_VAR} is not JSON'):
        fixture.backend_from_env()


def test_a_refusal_of_the_seed_in_the_environment_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, '{}')
    with pytest.raises(SystemExit, match=f'^{fixture.FIXTURE_VAR}: the seed must hold'):
        fixture.backend_from_env()


def test_the_seed_in_the_environment_is_the_registry_served(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, json.dumps(harness.toy_seed()))
    held = asyncio.run(fixture.backend_from_env().list_family_file_locations(harness.PROJECT, ['f-8']))
    assert [record.record_id for record in held['f-8'].records] == ['81', '91']


def test_a_family_is_answered_with_its_samples_and_the_project_it_is_seeded_under() -> None:
    held = _records(harness.toy_seed(), harness.PROJECT, ['f-7'])
    assert held['f-7'].sample_ids == {'s-711', 's-712', 's-721'}
    assert held['f-7'].project_id == harness.PROJECT


def test_a_record_is_found_through_any_one_of_the_family_s_samples_with_all_the_samples_it_lists() -> None:
    held = _records(harness.toy_seed(), harness.PROJECT, ['f-8'])
    shared = next(record for record in held['f-8'].records if record.record_id == '91')
    assert shared.sample_ids == ('s-712', 's-811')


def test_a_record_that_lists_no_samples_is_never_found() -> None:
    def edit(dataset: dict[str, object]) -> None:
        dataset['records'] = [{**_CRAM, 'samples': []}]

    assert _records(_toy(edit), harness.PROJECT, ['f-7'])['f-7'].records == ()


def test_a_family_the_dataset_does_not_hold_is_absent_from_the_answer() -> None:
    assert set(_records(harness.toy_seed(), harness.PROJECT, ['f-7', 'f-404'])) == {'f-7'}


def test_a_family_with_no_sample_is_held_with_none() -> None:
    assert _records(_with_family(harness.family()), harness.PROJECT, ['f-7']) == {
        'f-7': backend_mod.FamilyRecords(project_id=harness.PROJECT, sample_ids=frozenset(), records=())
    }


@pytest.mark.parametrize('document', [{_SECTION: {}}, harness.toy_seed()], ids=['an-empty-registry', 'another-project'])
def test_a_project_with_no_seeded_dataset_gives_no_usable_answer(document: object) -> None:
    # An empty answer here would read as families without files.
    with pytest.raises(backend_mod.RegistryUnavailableError, match='ds-unseeded'):
        _records(document, 'ds-unseeded', ['f-7'])
