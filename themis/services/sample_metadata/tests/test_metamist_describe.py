"""The Metamist adapter's description of a family, over the stand-in for Metamist's GraphQL endpoint."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

import graphql
import grpc
import pytest

from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import metamist
from themis.services.sample_metadata.tests import harness
from themis.services.sample_metadata.tests import metamist_fake as fake

_PRESENT = 'HPO Terms (present)'
_ABSENT = 'HPO Terms (absent)'


def _cram(record_id: int, group_id: str) -> fake.Node:
    return fake.analysis(record_id, 'cram', [group_id], output=f'{fake.STORAGE}/cram/{record_id}.cram')


def _toy() -> fake.Registry:
    """Family `7` of family-data.md as Metamist holds it: a child with two sequencings, her mother and her father."""
    child = fake.participant(
        fake.sequencing_group('s-711', _cram(11, 's-711'), sequencing_type='exome'),
        fake.sequencing_group('s-712', _cram(21, 's-712'), fake.analysis(58, 'mito-cram', ['s-712'], output='x')),
        participant_id=71,
        external_id='inst-0042',
        phenotypes={
            _PRESENT: 'HP:0001263,HP:0000002',
            _ABSENT: 'HP:0001250',
            'Age of Onset': 'Infantile onset',
            'Individual Notes': 'Hypotonia from birth.',
            'Birth Year': '2019',
            'a key of the uploader': {'anything': 'at all'},
        },
    )
    mother = fake.participant(fake.sequencing_group('s-721'), participant_id=72, external_id='inst-0043')
    father = fake.participant(participant_id=73, external_id='inst-0044')
    family = fake.family(
        7,
        child,
        mother,
        father,
        external_id='fam-19',
        description='Developmental delay in the child. Parents unaffected.',
    )
    rows = [
        fake.pedigree_row(7, 71, father=73, mother=72, sex=2, affected=2),
        fake.pedigree_row(7, 72, sex=2, affected=1),
        fake.pedigree_row(7, 73, sex=1, affected=1),
        fake.pedigree_row(8, 81, sex=1, affected=2),
    ]
    return fake.Registry(families={fake.REGISTRY_PROJECT: [family]}, pedigrees={fake.REGISTRY_PROJECT: rows})


def _one_member(
    *, phenotypes: dict[str, object] | None = None, row: fake.Node | None = None, groups: Sequence[fake.Node] = ()
) -> fake.Registry:
    """A registry whose family `7` has the one participant `71`, with `phenotypes` and the pedigree row `row`."""
    participant = fake.participant(*groups, participant_id=71, phenotypes=phenotypes)
    rows = [fake.pedigree_row(7, 71) if row is None else row]
    return fake.Registry(
        families={fake.REGISTRY_PROJECT: [fake.family(7, participant)]}, pedigrees={fake.REGISTRY_PROJECT: rows}
    )


def _described(
    registry: fake.Registry, family_id: str = '7', project_id: str = fake.PROJECT
) -> backend_mod.FamilyDescription | None:
    """What the adapter answers for `family_id` in `project_id`, asked of `registry`."""

    async def ask(url: str) -> backend_mod.FamilyDescription | None:
        async with fake.backend(url) as backend:
            return await backend.describe_family(project_id, family_id)

    with fake.serving(registry) as url:
        return asyncio.run(ask(url))


def _member(registry: fake.Registry) -> backend_mod.MemberRecord:
    described = _described(registry)
    assert described is not None
    (member,) = described.members
    return member


def _unavailable(registry: fake.Registry) -> backend_mod.RegistryUnavailableError:
    with pytest.raises(backend_mod.RegistryUnavailableError) as raised:
        _described(registry)
    return raised.value


def test_the_query_is_valid_against_the_schema_the_registry_s_client_bundles() -> None:
    assert graphql.validate(fake.SCHEMA, graphql.parse(metamist.DESCRIBE_QUERY)) == []


def test_a_description_is_one_request_that_asks_for_the_one_family_by_the_registry_s_own_ids() -> None:
    registry = _toy()
    _described(registry)
    (request,) = registry.received
    assert request.query == metamist.DESCRIBE_QUERY
    assert (request.variables['project'], request.variables['familyIds']) == (fake.REGISTRY_PROJECT, [7])
    assert registry.filters['pedigree'] == [
        {
            'internalFamilyIds': [7],
            'replaceWithParticipantExternalIds': False,
            'replaceWithFamilyExternalIds': False,
            'includeParticipantsNotInFamilies': False,
        }
    ]


def test_a_family_is_described_from_its_own_fields_its_participants_and_its_pedigree_rows() -> None:
    described = _described(_toy())
    assert described is not None
    assert (described.project_id, described.external_id) == (fake.PROJECT, 'fam-19')
    assert described.description == 'Developmental delay in the child. Parents unaffected.'
    child, mother, father = described.members
    assert child == backend_mod.MemberRecord(
        participant_id='71',
        external_id='inst-0042',
        sex=sample_metadata_pb2.SEX_FEMALE,
        affected=sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
        father_participant_id='73',
        mother_participant_id='72',
        phenotype_terms_present=('HP:0001263', 'HP:0000002'),
        phenotype_terms_absent=('HP:0001250',),
        age_of_onset='Infantile onset',
        notes='Hypotonia from birth.',
        samples=(
            backend_mod.SampleRecord(sample_id='s-711', sequencing_type='exome'),
            backend_mod.SampleRecord(sample_id='s-712', sequencing_type='genome'),
        ),
    )
    assert (mother.participant_id, mother.affected) == ('72', sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED)
    assert (father.participant_id, father.sex, father.samples) == ('73', sample_metadata_pb2.SEX_MALE, ())
    assert father.father_participant_id is None


def test_a_record_of_a_type_that_is_no_kind_of_file_set_is_not_answered() -> None:
    # The stand-in applies no filter, so record 58 arrives as it would from a registry that ignored the type filter.
    described = _described(_toy())
    assert described is not None
    assert [record.record_id for record in described.records] == ['11', '21']


def test_a_description_asks_for_a_family_s_records_under_the_filters_the_file_listing_asks_under() -> None:
    async def list_files(url: str) -> None:
        async with fake.backend(url) as backend:
            await backend.list_family_file_locations(fake.PROJECT, ['7'])

    for_description, for_listing = _toy(), _toy()
    _described(for_description)
    with fake.serving(for_listing) as url:
        asyncio.run(list_files(url))
    assert for_description.filters['analyses'] == for_listing.filters['analyses']
    assert for_description.filters['analyses']
    assert all('type' in asked for asked in for_description.filters['analyses'])
    assert for_description.received[0].variables['types'] == for_listing.received[0].variables['types']


@pytest.mark.parametrize('family_id', ['8', '0', '07', 'f-7', '', str(2**31)], ids=repr)
def test_an_id_that_names_no_family_of_the_project_is_answered_as_not_held(family_id: str) -> None:
    assert _described(_toy(), family_id) is None


@pytest.mark.parametrize('family_id', ['0', '07', 'f-7', '', str(2**31)], ids=repr)
def test_an_id_that_is_no_family_id_of_metamist_is_not_asked_about(family_id: str) -> None:
    registry = _toy()
    _described(registry, family_id)
    assert registry.received == []


def test_a_family_placed_in_a_registry_project_that_names_no_project_is_not_held() -> None:
    registry = fake.Registry(families={fake.REGISTRY_PROJECT: [fake.family(7, placed_in='elsewhere')]})
    assert _described(registry) is None


def test_a_family_is_stated_to_belong_to_the_project_the_answer_places_it_in() -> None:
    registry = fake.Registry(families={fake.REGISTRY_PROJECT: [fake.family(7, placed_in='ds-b-test')]})
    described = _described(registry)
    assert described is not None
    assert described.project_id == 'ds-b'


@pytest.mark.parametrize(
    ('recorded', 'terms'),
    [
        pytest.param('HP:0001263', ('HP:0001263',), id='one'),
        pytest.param('HP:0001263,HP:0001250', ('HP:0001263', 'HP:0001250'), id='joined-by-commas'),
        pytest.param(' HP:0001263 , HP:0001250,', ('HP:0001263', 'HP:0001250'), id='spaces-and-a-trailing-comma'),
        pytest.param('', (), id='empty'),
        pytest.param(['HP:0001263', 'HP:0001250'], ('HP:0001263', 'HP:0001250'), id='a-list'),
        pytest.param('HP:0001263; HP:0001250', ('HP:0001263; HP:0001250',), id='another-separator-is-not-split'),
        pytest.param('seizures', ('seizures',), id='text-that-is-no-id-is-passed-on'),
        pytest.param(
            'HP:0001250,HP:0001263, HP:0001250',
            ('HP:0001250', 'HP:0001263'),
            id='a-repeated-id-once-where-it-first-stands',
        ),
        pytest.param(['HP:0001263', 'HP:0001263'], ('HP:0001263',), id='a-repeated-id-in-a-list-once'),
    ],
)
def test_the_terms_of_one_key_are_read_as_metamist_stores_them(recorded: object, terms: tuple[str, ...]) -> None:
    member = _member(_one_member(phenotypes={_PRESENT: recorded, _ABSENT: recorded}))
    assert (member.phenotype_terms_present, member.phenotype_terms_absent) == (terms, terms)


@pytest.mark.parametrize('recorded', [5, True, {'HP:0001263': 'present'}, ['HP:0001263', 5]], ids=repr)
def test_a_terms_value_of_another_shape_is_answered_with_a_term_that_is_no_id(recorded: object) -> None:
    # The service refuses such a member as a fault in the registry; the adapter has no status to give.
    assert '' in _member(_one_member(phenotypes={_PRESENT: recorded})).phenotype_terms_present


@pytest.mark.parametrize(
    ('recorded', 'text'),
    [
        pytest.param('Infantile onset', 'Infantile onset', id='a-string'),
        pytest.param(3, '3', id='a-number'),
        pytest.param(['a', 'é'], '["a", "é"]', id='a-list'),
    ],
)
def test_free_text_is_a_string_as_it_is_and_any_other_value_as_its_json_text(recorded: object, text: str) -> None:
    member = _member(_one_member(phenotypes={'Age of Onset': recorded, 'Individual Notes': recorded}))
    assert (member.age_of_onset, member.notes) == (text, text)


def test_a_participant_with_no_phenotype_values_has_no_terms_and_no_text() -> None:
    member = _member(_one_member())
    assert (member.phenotype_terms_present, member.phenotype_terms_absent) == ((), ())
    assert (member.age_of_onset, member.notes) == ('', '')


@pytest.mark.parametrize(
    ('sex', 'stated'),
    [
        (None, sample_metadata_pb2.SEX_UNKNOWN),
        (0, sample_metadata_pb2.SEX_UNKNOWN),
        (1, sample_metadata_pb2.SEX_MALE),
        (2, sample_metadata_pb2.SEX_FEMALE),
    ],
)
def test_a_pedigree_row_s_sex_is_read_by_metamist_s_codes(sex: object, stated: int) -> None:
    assert _member(_one_member(row=fake.pedigree_row(7, 71, sex=sex))).sex == stated


@pytest.mark.parametrize(
    ('affected', 'stated'),
    [
        (None, sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN),
        (-9, sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN),
        (0, sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN),
        (1, sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED),
        (2, sample_metadata_pb2.AFFECTED_STATUS_AFFECTED),
    ],
)
def test_a_pedigree_row_s_affected_status_is_read_by_metamist_s_codes(affected: object, stated: int) -> None:
    assert _member(_one_member(row=fake.pedigree_row(7, 71, affected=affected))).affected == stated


def test_the_same_id_recorded_as_present_and_as_absent_is_passed_on_in_both() -> None:
    # A repeat is collapsed within one list only, so the service still sees an id that stands in both.
    member = _member(_one_member(phenotypes={_PRESENT: 'HP:0001263', _ABSENT: 'HP:0001263'}))
    assert (member.phenotype_terms_present, member.phenotype_terms_absent) == (('HP:0001263',), ('HP:0001263',))


def _faulty(registry: fake.Registry) -> tuple[backend_mod.FaultyMember, ...]:
    described = _described(registry)
    assert described is not None
    return described.faulty_members


@pytest.mark.parametrize(
    ('row', 'fault'),
    [
        pytest.param(fake.pedigree_row(7, 71, sex=3), backend_mod.MemberFault.UNDEFINED_SEX, id='sex'),
        pytest.param(
            fake.pedigree_row(7, 71, affected=3), backend_mod.MemberFault.UNDEFINED_AFFECTED_STATUS, id='affected'
        ),
    ],
)
def test_a_code_metamist_does_not_define_makes_the_participant_a_faulty_member(
    row: fake.Node, fault: backend_mod.MemberFault
) -> None:
    described = _described(_one_member(row=row))
    assert described is not None
    assert described.faulty_members == (backend_mod.FaultyMember('71', fault),)
    assert described.members == ()


def test_a_participant_held_in_another_registry_project_than_the_family_is_a_faulty_member() -> None:
    # Metamist lists a family's participants whichever project holds each, and writes pedigree rows only for
    # those of the project asked.
    here = fake.participant(participant_id=71)
    elsewhere = fake.participant(fake.sequencing_group('s-721'), participant_id=72, held_in='ds-b-test')
    registry = fake.Registry(
        families={fake.REGISTRY_PROJECT: [fake.family(7, here, elsewhere)]},
        pedigrees={fake.REGISTRY_PROJECT: [fake.pedigree_row(7, 71, mother=72)]},
    )
    described = _described(registry)
    assert described is not None
    assert described.faulty_members == (
        backend_mod.FaultyMember('72', backend_mod.MemberFault.OUTSIDE_THE_FAMILYS_DATASET),
    )
    assert [member.participant_id for member in described.members] == ['71']


def test_a_pedigree_row_for_a_participant_the_family_does_not_list_is_a_faulty_member() -> None:
    registry = _one_member(row=fake.pedigree_row(7, 71, father=73, mother=72))
    registry.pedigrees[fake.REGISTRY_PROJECT] += [fake.pedigree_row(7, 72), fake.pedigree_row(7, 73)]
    assert _faulty(registry) == (
        backend_mod.FaultyMember('72', backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS),
        backend_mod.FaultyMember('73', backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS),
    )


def test_a_pedigree_row_of_another_family_is_no_faulty_member() -> None:
    registry = _one_member()
    registry.pedigrees[fake.REGISTRY_PROJECT].append(fake.pedigree_row(8, 81))
    assert _faulty(registry) == ()


@pytest.mark.parametrize(
    'row',
    [
        pytest.param(fake.pedigree_row(7, 71, sex='F'), id='a-sex-in-letters'),
        pytest.param(fake.pedigree_row(7, 71, sex=True), id='a-sex-that-is-a-flag'),
        pytest.param(fake.pedigree_row(7, 71, affected='2'), id='an-affected-status-in-text'),
        pytest.param({**fake.pedigree_row(7, 71), 'paternal_id': 'inst-0044'}, id='a-parent-by-external-id'),
        pytest.param({'family_id': '7', 'individual_id': 71}, id='a-row-without-its-fields'),
        pytest.param(fake.pedigree_row(7, 72), id='no-row-for-the-participant'),
    ],
)
def test_a_pedigree_the_adapter_cannot_read_is_no_usable_answer(row: fake.Node) -> None:
    assert 'malformed' in str(_unavailable(_one_member(row=row)))


def test_two_pedigree_rows_for_one_participant_are_no_usable_answer() -> None:
    registry = _one_member()
    registry.pedigrees[fake.REGISTRY_PROJECT].append(fake.pedigree_row(7, 71, sex=1))
    assert 'two rows for one participant' in str(_unavailable(registry))


def test_a_participant_whose_phenotypes_are_no_object_is_no_usable_answer() -> None:
    registry = _one_member()
    registry.families[fake.REGISTRY_PROJECT][0]['participants'] = [
        {**fake.participant(participant_id=71), 'phenotypes': ['HP:0001263']}
    ]
    assert 'phenotypes' in str(_unavailable(registry))


def test_only_the_sequencing_groups_of_active_specimens_that_are_not_archived_are_a_member_s_samples() -> None:
    participant = {
        **fake.participant(participant_id=71),
        'samples': [
            fake.specimen(fake.sequencing_group('s-1'), fake.sequencing_group('s-archived', archived=True)),
            fake.specimen(fake.sequencing_group('s-of-an-inactive-specimen'), active=False),
        ],
    }
    registry = fake.Registry(
        families={fake.REGISTRY_PROJECT: [fake.family(7, participant)]},
        pedigrees={fake.REGISTRY_PROJECT: [fake.pedigree_row(7, 71)]},
    )
    assert [sample.sample_id for sample in _member(registry).samples] == ['s-1']


def test_a_registry_failure_is_the_port_s_error_for_a_description_too() -> None:
    registry = _toy()
    registry.reply = fake.Reply(503, b'{"detail": "gs://example-ds-a is down"}')
    error = _unavailable(registry)
    assert 'HTTP 503' in str(error)
    assert 'gs://' not in str(error)


def test_the_service_describes_a_family_from_the_adapter_s_answer() -> None:
    with fake.serving(_toy()) as url:
        answer = harness.describe(fake.OpenedForEachCall(url), harness.family_session('7'), '7')
    assert isinstance(answer, sample_metadata_pb2.DescribeFamilyResponse)
    assert (answer.family_id, answer.external_id) == ('7', 'fam-19')
    child = answer.members[0]
    assert (child.participant_id, child.father_participant_id, child.mother_participant_id) == ('71', '73', '72')
    assert [label.label for label in child.phenotype_term_labels] == [
        'Global developmental delay',
        'A term no longer used',
        'Seizure',
    ]
    assert [file.path for file in answer.file_sets[0].guest_files.files] == [
        '/data/7/s-711/s-711.cram',
        '/data/7/s-711/s-711.cram.crai',
    ]


def test_the_service_describes_the_file_sets_it_lists_the_files_of() -> None:
    session = harness.family_session('7')
    with fake.serving(_toy()) as url:
        listed = harness.list_locations(fake.OpenedForEachCall(url), session)
        described = harness.describe(fake.OpenedForEachCall(url), session, '7')
    assert isinstance(listed, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert isinstance(described, sample_metadata_pb2.DescribeFamilyResponse)
    assert listed.file_sets
    assert {file_set.file_set_id: [file.guest_path for file in file_set.files] for file_set in listed.file_sets} == {
        file_set.file_set_id: [file.path for file in file_set.guest_files.files] for file_set in described.file_sets
    }


def test_the_service_describes_a_member_whose_terms_metamist_s_import_repeated() -> None:
    with fake.serving(_one_member(phenotypes={_PRESENT: 'HP:0001250,HP:0001263,HP:0001250'})) as url:
        answer = harness.describe(fake.OpenedForEachCall(url), harness.family_session('7'), '7')
    assert isinstance(answer, sample_metadata_pb2.DescribeFamilyResponse)
    assert list(answer.members[0].phenotype_terms_present) == ['HP:0001250', 'HP:0001263']


def _pedigree_of_three_with_one_participant_listed() -> fake.Registry:
    registry = _one_member(row=fake.pedigree_row(7, 71, father=73, mother=72))
    registry.pedigrees[fake.REGISTRY_PROJECT] += [fake.pedigree_row(7, 72), fake.pedigree_row(7, 73)]
    return registry


def _a_participant_held_elsewhere() -> fake.Registry:
    registry = _one_member()
    registry.families[fake.REGISTRY_PROJECT][0]['participants'] = [
        fake.participant(participant_id=71, held_in='ds-b-test')
    ]
    return registry


@pytest.mark.parametrize(
    ('make_registry', 'named', 'withheld'),
    [
        pytest.param(lambda: _one_member(row=fake.pedigree_row(7, 71, sex=5)), "member '71'", '5', id='sex'),
        pytest.param(lambda: _one_member(row=fake.pedigree_row(7, 71, affected=5)), "member '71'", '5', id='affected'),
        pytest.param(_a_participant_held_elsewhere, "member '71'", 'ds-b', id='held-in-another-project'),
        pytest.param(_pedigree_of_three_with_one_participant_listed, "member '72'", '73', id='row-without-participant'),
    ],
)
def test_the_service_answers_a_fault_in_metamist_s_records_about_a_member_as_a_fault_and_not_an_outage(
    make_registry: Callable[[], fake.Registry], named: str, withheld: str
) -> None:
    with fake.serving(make_registry()) as url:
        refusal = harness.describe(fake.OpenedForEachCall(url), harness.family_session('7'), '7')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert refusal.authored
    assert f"{named} of family '7'" in refusal.details
    assert withheld not in refusal.details


def test_the_service_refuses_a_member_whose_terms_metamist_holds_in_another_shape() -> None:
    with fake.serving(_one_member(phenotypes={_PRESENT: 5})) as url:
        refusal = harness.describe(fake.OpenedForEachCall(url), harness.family_session('7'), '7')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert "member '71'" in refusal.details
