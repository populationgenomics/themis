"""The fixture registry: the seeds it refuses to start on, and the walk from a family to its records."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections.abc import Callable, Sequence

import pytest

from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness

_SECTION = 'datasets'


def _records(document: object, project_id: str, family_ids: Sequence[str]) -> dict[str, backend_mod.FamilyRecords]:
    backend = fixture.backend_from_seed(document, source='test')
    return asyncio.run(backend.list_family_file_locations(project_id, family_ids))


def _description(document: object, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
    backend = fixture.backend_from_seed(document, source='test')
    return asyncio.run(backend.describe_family(project_id, family_id))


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


def _with_member(member: object) -> object:
    return _with_family(harness.family(members={'p-71': member}))


_CRAM = harness.indexed('11', harness.ALIGNED_READS, ['s-711'], 'cram/a.cram')
_TABLES = harness.tables('56', ['s-711'], ['manifest.json', 'variants.parquet'])
_MEMBER = harness.member('inst-0042', samples={'s-711': 'exome'})
_DS = f'{_SECTION}.ds-a'
_F7 = f'{_DS}.families.f-7'
_P71 = f'{_F7}.members.p-71'
_R0 = f'{_DS}.records[0]'
_FILES = {'file': 'gs://example-ds-a/a', 'index': 'gs://example-ds-a/b'}
_FAMILY_KEYS = "['description', 'external_id', 'members']"
_FILE_RECORD_KEYS = "['files', 'id', 'kind', 'samples']"


def _without(entry: dict[str, object], key: str) -> dict[str, object]:
    return {name: value for name, value in entry.items() if name != key}


@pytest.mark.parametrize(
    ('document', 'refusal'),
    [
        pytest.param([], 'the seed must be a JSON object, got list', id='not-an-object'),
        pytest.param({}, f"the seed must hold exactly the keys ['{_SECTION}'], got []", id='no-section'),
        pytest.param(
            {_SECTION: {}, 'describe_family': {}},
            f"the seed must hold exactly the keys ['{_SECTION}'], got ['{_SECTION}', 'describe_family']",
            id='a-section-for-a-port-method',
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
        pytest.param(
            _with_family(_without(harness.family(), 'external_id')),
            f"{_F7} must hold exactly the keys {_FAMILY_KEYS}, got ['description', 'members']",
            id='family-without-an-external-id-key',
        ),
        pytest.param(
            _with_family({**harness.family(), 'samples': []}),
            f"{_F7} must hold exactly the keys {_FAMILY_KEYS}, got ['description', 'external_id', 'members', 'sam",
            id='family-unknown-key',
        ),
        pytest.param(
            _with_family({**harness.family(), 'external_id': 19}),
            f'{_F7}.external_id must be a string or null, got int',
            id='family-external-id-a-number',
        ),
        pytest.param(
            _with_family({**harness.family(), 'description': None}),
            f'{_F7}.description must be a string, got NoneType',
            id='family-description-null',
        ),
        pytest.param(
            _with_family({**harness.family(), 'members': []}),
            f'{_F7}.members must be a JSON object, got list',
            id='members-not-an-object',
        ),
        pytest.param(
            _with_family(harness.family(members={'': _MEMBER})),
            f'a participant id of {_F7}.members is empty',
            id='empty-participant-id',
        ),
        pytest.param(_with_member([]), f'{_P71} must be a JSON object, got list', id='member-not-an-object'),
        pytest.param(
            _with_member(_without(_MEMBER, 'notes')), f'{_P71} must hold exactly the keys', id='member-without-notes'
        ),
        pytest.param(
            _with_member({**_MEMBER, 'birth_year': 2019}), f'{_P71} must hold exactly the keys', id='member-unknown-key'
        ),
        pytest.param(
            _with_member({**_MEMBER, 'sex': 'female'}), f"{_P71}.sex is 'female'; it is one of", id='sex-not-a-name'
        ),
        pytest.param(
            _with_member({**_MEMBER, 'sex': 'SEX_UNSPECIFIED'}),
            f"{_P71}.sex is 'SEX_UNSPECIFIED'; it is one of",
            id='sex-unspecified',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'affected': True}),
            f'{_P71}.affected must be a string, got bool',
            id='affected-not-a-name',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'father': 73}),
            f'{_P71}.father must be a string or null, got int',
            id='father-a-number',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'phenotype_terms_present': 'HP:0001263'}),
            f'{_P71}.phenotype_terms_present must be a JSON array of strings, got str',
            id='terms-not-an-array',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'phenotype_terms_absent': [1250]}),
            f'{_P71}.phenotype_terms_absent[0] must be a string, got int',
            id='term-not-a-string',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'age_of_onset': None}),
            f'{_P71}.age_of_onset must be a string, got NoneType',
            id='age-of-onset-null',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'samples': ['s-711']}),
            f'{_P71}.samples must be a JSON object, got list',
            id='samples-not-an-object',
        ),
        pytest.param(
            _with_member({**_MEMBER, 'samples': {'s-711': 1}}),
            f'{_P71}.samples.s-711 must be a string, got int',
            id='sequencing-type-not-a-string',
        ),
        pytest.param(
            _with_family(harness.family(members={'p-71': _MEMBER, 'p-72': _MEMBER})),
            f"{_F7}.members.p-72.samples holds sample 's-711', which member 'p-71' already has",
            id='sample-under-two-members',
        ),
        pytest.param(
            _with_families({'f-7': harness.family('s-711'), 'f-8': harness.family('s-711')}),
            f"{_DS}.families.f-8.members.p-of-s-711.samples holds sample 's-711', which member 'p-of-s-711' already",
            id='sample-in-two-families',
        ),
        pytest.param(_with_record([]), f'{_R0} must be a JSON object, got list', id='record-not-an-object'),
        pytest.param(
            _with_record(_without(_CRAM, 'samples')),
            f"{_R0} must hold exactly the keys {_FILE_RECORD_KEYS}, got ['files', 'id', 'kind']",
            id='record-without-samples',
        ),
        pytest.param(
            _with_record({**_CRAM, 'active': True}),
            f"{_R0} must hold exactly the keys {_FILE_RECORD_KEYS}, got ['active', ",
            id='record-unknown-key',
        ),
        pytest.param(
            _with_record({**_CRAM, 'id': 11}), f'{_R0}.id must be a string, got int', id='record-id-not-a-string'
        ),
        pytest.param(
            _with_record({**_CRAM, 'kind': 'joint-call'}), f"{_R0}.kind is 'joint-call'; it is one of", id='no-kind'
        ),
        pytest.param(
            _with_record({**_CRAM, 'kind': 'FILE_SET_KIND_UNSPECIFIED'}),
            f"{_R0}.kind is 'FILE_SET_KIND_UNSPECIFIED'; it is one of",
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
            _with_record({**_CRAM, 'samples': ['s-711', 's-999']}),
            f"{_R0}.samples names sample 's-999', which no member of {_DS} has",
            id='record-of-a-sample-no-member-has',
        ),
        pytest.param(
            _with_record({**_CRAM, 'files': {'file': 'gs://example-ds-a/a.cram'}}),
            f"{_R0}.files must hold exactly the keys ['file', 'index'], got ['file']",
            id='indexed-kind-without-index',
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
        dataset['records'] = [_CRAM, harness.indexed('11', harness.GENOME_VCF, ['s-711'], 'gvcf/a.g.vcf.gz')]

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
            f'{{"{_SECTION}": {{"ds-a": {{"families": {{"f-7": {{}}, "f-7": {{}}}}, "records": []}}}}}}',
            'f-7',
            id='a-family',
        ),
        pytest.param(
            f'{{"{_SECTION}": {{"ds-a": {{"families": {{}}, "records": ['
            '{"id": "56", "kind": "FILE_SET_KIND_ANNOTATION_TABLES", "samples": [], '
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


@pytest.mark.parametrize('raw', ['', 'not json', '{"datasets": '])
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

    described = _description(_toy(edit), harness.PROJECT, 'f-7')
    assert described is not None
    assert described.records == ()
    assert _records(_toy(edit), harness.PROJECT, ['f-7'])['f-7'].records == ()


def test_a_family_the_dataset_does_not_hold_is_absent_from_the_answer() -> None:
    assert set(_records(harness.toy_seed(), harness.PROJECT, ['f-7', 'f-404'])) == {'f-7'}
    assert _description(harness.toy_seed(), harness.PROJECT, 'f-404') is None


def test_a_family_with_no_sample_is_held_with_none() -> None:
    assert _records(_with_family(harness.family()), harness.PROJECT, ['f-7']) == {
        'f-7': backend_mod.FamilyRecords(project_id=harness.PROJECT, sample_ids=frozenset(), records=())
    }


def test_a_family_is_described_as_it_is_seeded() -> None:
    described = _description(harness.toy_seed(), harness.PROJECT, 'f-7')
    assert described is not None
    assert (described.project_id, described.external_id) == (harness.PROJECT, 'fam-19')
    child, mother, father = described.members
    assert child == backend_mod.MemberRecord(
        participant_id='p-71',
        external_id='inst-0042',
        sex=sample_metadata_pb2.SEX_FEMALE,
        affected=sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
        father_participant_id='p-73',
        mother_participant_id='p-72',
        phenotype_terms_present=('HP:0001263',),
        phenotype_terms_absent=('HP:0001250',),
        age_of_onset='Infantile onset',
        notes='Hypotonia from birth.',
        samples=(
            backend_mod.SampleRecord(sample_id='s-711', sequencing_type='exome'),
            backend_mod.SampleRecord(sample_id='s-712', sequencing_type='genome'),
        ),
    )
    assert (mother.participant_id, father.participant_id, father.samples) == ('p-72', 'p-73', ())


def test_a_description_holds_the_records_that_any_sample_of_the_family_reaches() -> None:
    described = _description(harness.toy_seed(), harness.PROJECT, 'f-7')
    assert described is not None
    assert '91' in {record.record_id for record in described.records}  # made from a sample of each family
    assert '81' not in {record.record_id for record in described.records}  # made from the other family alone


def test_a_name_the_registry_does_not_hold_is_seeded_as_null_and_answered_as_none() -> None:
    document = _with_family(harness.family(external_id=None, members={'p-71': harness.member(None)}))
    described = _description(document, harness.PROJECT, 'f-7')
    assert described is not None
    assert (described.external_id, described.members[0].external_id) == ('', '')


@pytest.mark.parametrize('document', [{_SECTION: {}}, harness.toy_seed()], ids=['an-empty-registry', 'another-project'])
def test_a_project_with_no_seeded_dataset_has_no_dataset_whatever_is_asked_about_it(document: object) -> None:
    # An empty answer here would read as families without files.
    with pytest.raises(backend_mod.NoDatasetError, match='ds-unseeded'):
        _records(document, 'ds-unseeded', ['f-7'])
    with pytest.raises(backend_mod.NoDatasetError, match='ds-unseeded'):
        _description(document, 'ds-unseeded', 'f-7')
    with pytest.raises(backend_mod.NoDatasetError, match='ds-unseeded'):
        asyncio.run(fixture.backend_from_seed(document, source='test').list_project_families('ds-unseeded'))


def test_a_project_s_listing_holds_its_families_as_their_descriptions_state_them() -> None:
    backend = fixture.backend_from_seed(harness.toy_seed(), source='test')
    listed = {family.family_id: family for family in asyncio.run(backend.list_project_families(harness.PROJECT))}
    assert set(listed) == {'f-7', 'f-8'}
    described = _description(harness.toy_seed(), harness.PROJECT, 'f-7')
    assert described is not None
    assert (listed['f-7'].project_id, listed['f-7'].external_id) == (harness.PROJECT, described.external_id)
    assert [
        (member.participant_id, member.external_id, member.sex, member.affected, member.sequencing_types)
        for member in listed['f-7'].members
    ] == [
        (
            member.participant_id,
            member.external_id,
            member.sex,
            member.affected,
            tuple(sample.sequencing_type for sample in member.samples),
        )
        for member in described.members
    ]
