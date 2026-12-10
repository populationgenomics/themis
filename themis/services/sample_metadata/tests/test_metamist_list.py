"""The Metamist adapter's listing of a Project's families, over the stand-in for Metamist's GraphQL endpoint."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import graphql
import grpc
import pytest
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.clients.auth import claim as claim_mod
from themis.rpc import sample_metadata_pb2, sample_metadata_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import metamist
from themis.services.sample_metadata.tests import harness
from themis.services.sample_metadata.tests import metamist_fake as fake
from themis.testing import auth as auth_fixture


def _toy() -> fake.Registry:
    """Registry project `ds-a-test` as project-families.md lists it: the trio `7`, and `8` with one member."""
    child = fake.participant(
        fake.sequencing_group('s-711', sequencing_type='exome'),
        fake.sequencing_group('s-712'),
        participant_id=71,
        external_id='inst-0042',
    )
    mother = fake.participant(fake.sequencing_group('s-721'), participant_id=72, external_id='inst-0043')
    father = fake.participant(participant_id=73, external_id='inst-0044')
    other = fake.participant(fake.sequencing_group('s-811'), participant_id=81, external_id='inst-0051')
    rows = [
        fake.pedigree_row(7, 71, father=73, mother=72, sex=2, affected=2),
        fake.pedigree_row(7, 72, sex=2, affected=1),
        fake.pedigree_row(7, 73, sex=1, affected=1),
        fake.pedigree_row(8, 81, sex=1, affected=2),
    ]
    return fake.Registry(
        families={
            fake.REGISTRY_PROJECT: [
                fake.family(7, child, mother, father, external_id='fam-19'),
                fake.family(8, other, external_id='fam-20'),
            ]
        },
        pedigrees={fake.REGISTRY_PROJECT: rows},
    )


def _one_member(
    *groups: fake.Node, row: fake.Node | None = None, specimens: Sequence[fake.Node] | None = None
) -> fake.Registry:
    """A registry whose family `7` has the one participant `71`, with the pedigree row `row`."""
    participant = fake.participant(*groups, participant_id=71)
    if specimens is not None:
        participant['samples'] = list(specimens)
    rows = [fake.pedigree_row(7, 71) if row is None else row]
    return fake.Registry(
        families={fake.REGISTRY_PROJECT: [fake.family(7, participant)]}, pedigrees={fake.REGISTRY_PROJECT: rows}
    )


def _listed(
    registry: fake.Registry,
    project_id: str = fake.PROJECT,
    *,
    timeout_seconds: float = 10.0,
) -> list[backend_mod.ListedFamily]:
    """What the adapter lists for `project_id`, asked of `registry`."""

    async def ask(url: str) -> list[backend_mod.ListedFamily]:
        async with fake.backend(url, timeout_seconds=timeout_seconds) as backend:
            return await backend.list_project_families(project_id)

    with fake.serving(registry) as url:
        return asyncio.run(ask(url))


def _member(registry: fake.Registry) -> backend_mod.ListedMember:
    (family,) = _listed(registry)
    (member,) = family.members
    return member


def _unavailable(registry: fake.Registry) -> backend_mod.RegistryUnavailableError:
    with pytest.raises(backend_mod.RegistryUnavailableError) as raised:
        _listed(registry)
    return raised.value


def test_the_query_is_valid_against_the_schema_the_registry_s_client_bundles() -> None:
    assert graphql.validate(fake.SCHEMA, graphql.parse(metamist.LIST_QUERY)) == []


def test_a_listing_is_one_request_for_the_whole_registry_project_that_asks_for_no_analysis() -> None:
    registry = _toy()
    _listed(registry)
    (request,) = registry.received
    assert request.query == metamist.LIST_QUERY
    assert request.variables == {'project': fake.REGISTRY_PROJECT}
    assert registry.filters['pedigree'] == [
        {
            'replaceWithParticipantExternalIds': False,
            'replaceWithFamilyExternalIds': False,
            'includeParticipantsNotInFamilies': False,
        }
    ]
    # No filter on a specimen or a sequencing group is left to the registry's default.
    assert registry.filters['samples'] == [{'active': {'eq': True}}] * 4
    assert registry.filters['sequencingGroups'] == [{'activeOnly': {'eq': True}}] * 3
    assert 'families' not in registry.filters
    assert 'participants' not in registry.filters
    assert 'analyses' not in registry.filters


def test_a_project_s_families_are_listed_from_its_families_its_pedigree_rows_and_its_participants() -> None:
    trio, single = _listed(_toy())
    assert (trio.family_id, trio.project_id, trio.external_id) == ('7', fake.PROJECT, 'fam-19')
    assert trio.faulty_members == ()
    child, mother, father = trio.members
    assert child == backend_mod.ListedMember(
        participant_id='71',
        external_id='inst-0042',
        sex=sample_metadata_pb2.SEX_FEMALE,
        affected=sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
        father_participant_id='73',
        mother_participant_id='72',
        sequencing_types=('exome', 'genome'),
    )
    assert (mother.participant_id, mother.affected, mother.sequencing_types) == (
        '72',
        sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
        ('genome',),
    )
    # A member who was never sequenced is listed, with nothing sequenced.
    assert (father.participant_id, father.sex, father.sequencing_types) == ('73', sample_metadata_pb2.SEX_MALE, ())
    assert (single.family_id, single.external_id) == ('8', 'fam-20')
    assert [member.external_id for member in single.members] == ['inst-0051']


def test_a_family_no_pedigree_row_is_about_is_listed_with_no_member() -> None:
    registry = _toy()
    registry.families[fake.REGISTRY_PROJECT].append(fake.family(9, external_id='fam-21'))
    assert [(family.family_id, family.members) for family in _listed(registry)][-1] == ('9', ())


def test_a_pedigree_row_about_a_family_the_project_does_not_hold_is_passed_over() -> None:
    registry = _toy()
    registry.pedigrees[fake.REGISTRY_PROJECT].append(fake.pedigree_row(404, 72, sex=2, affected=1))
    assert [family.family_id for family in _listed(registry)] == ['7', '8']


def test_a_participant_in_no_family_is_no_member_of_any() -> None:
    registry = _toy()
    registry.participants[fake.REGISTRY_PROJECT] = [
        fake.participant(participant_id=participant_id) for participant_id in (71, 72, 73, 81, 91)
    ]
    members = [member.participant_id for family in _listed(registry) for member in family.members]
    assert members == ['71', '72', '73', '81']


def test_a_family_the_registry_places_in_a_project_the_template_yields_for_no_project_is_left_out() -> None:
    registry = _toy()
    registry.families[fake.REGISTRY_PROJECT][1]['project'] = {'name': 'ds-a-main'}
    assert [family.family_id for family in _listed(registry)] == ['7']


def test_a_sequencing_group_that_is_archived_or_of_an_inactive_specimen_is_no_sample() -> None:
    # The stand-in applies no filter, so each arrives as it would from a registry that ignored the query's.
    registry = _one_member(
        specimens=[
            fake.specimen(
                fake.sequencing_group('s-1', sequencing_type='exome'),
                fake.sequencing_group('s-2', sequencing_type='transcriptome', archived=True),
            ),
            fake.specimen(fake.sequencing_group('s-3', sequencing_type='genome'), active=False),
        ]
    )
    assert _member(registry).sequencing_types == ('exome',)


def test_what_was_sequenced_is_stated_once_for_each_sample() -> None:
    registry = _one_member(fake.sequencing_group('s-1'), fake.sequencing_group('s-2'))
    assert _member(registry).sequencing_types == ('genome', 'genome')


def test_an_answer_that_leaves_unstated_whether_a_group_is_archived_is_unavailable() -> None:
    # The schema allows the null, and without it nothing says whether the group is a sample.
    registry = _one_member(specimens=[fake.specimen(fake.sequencing_group('s-1', archived=None))])
    assert 'malformed' in str(_unavailable(registry))


@pytest.mark.parametrize(
    ('row', 'sex', 'affected'),
    [
        pytest.param(
            fake.pedigree_row(7, 71),
            sample_metadata_pb2.SEX_UNKNOWN,
            sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
            id='nothing-recorded',
        ),
        pytest.param(
            fake.pedigree_row(7, 71, sex=0, affected=-9),
            sample_metadata_pb2.SEX_UNKNOWN,
            sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
            id='the-codes-for-unknown',
        ),
        pytest.param(
            fake.pedigree_row(7, 71, sex=1, affected=1),
            sample_metadata_pb2.SEX_MALE,
            sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
            id='male-unaffected',
        ),
    ],
)
def test_a_pedigree_row_s_codes_are_read_as_a_description_reads_them(
    row: fake.Node, sex: sample_metadata_pb2.Sex, affected: sample_metadata_pb2.AffectedStatus
) -> None:
    member = _member(_one_member(row=row))
    assert (member.sex, member.affected) == (sex, affected)


@pytest.mark.parametrize(
    ('row', 'fault'),
    [
        pytest.param(fake.pedigree_row(7, 71, sex=7), backend_mod.MemberFault.UNDEFINED_SEX, id='sex'),
        pytest.param(
            fake.pedigree_row(7, 71, affected=5), backend_mod.MemberFault.UNDEFINED_AFFECTED_STATUS, id='affected'
        ),
        pytest.param(
            fake.pedigree_row(7, 404), backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS, id='no-such-participant'
        ),
    ],
)
def test_a_participant_the_records_hold_a_fault_about_is_listed_as_a_faulty_member(
    row: fake.Node, fault: backend_mod.MemberFault
) -> None:
    (family,) = _listed(_one_member(row=row))
    assert family.members == ()
    assert family.faulty_members == (backend_mod.FaultyMember(str(row['individual_id']), fault),)


def _twice(what: str) -> fake.Registry:
    registry = _toy()
    if what == 'family':
        registry.families[fake.REGISTRY_PROJECT].append(fake.family(7, external_id='fam-19'))
    elif what == 'participant':
        registry.participants[fake.REGISTRY_PROJECT] = [fake.participant(participant_id=71)] * 2
    else:
        registry.pedigrees[fake.REGISTRY_PROJECT].append(fake.pedigree_row(7, 71))
    return registry


@pytest.mark.parametrize(
    ('what', 'stated'),
    [
        ('family', 'project.families holds one family twice'),
        ('participant', 'project.participants holds one participant twice'),
        ('row', 'the pedigree holds two rows for one participant of one family'),
    ],
)
def test_an_answer_that_holds_one_record_twice_is_unavailable(what: str, stated: str) -> None:
    assert stated in str(_unavailable(_twice(what)))


def test_a_registry_project_the_registry_does_not_hold_for_the_account_is_no_dataset() -> None:
    with pytest.raises(backend_mod.NoDatasetError):
        _listed(_toy(), project_id='ds-b')


def test_a_listing_is_held_to_the_adapter_s_deadline() -> None:
    registry = _toy()
    registry.stall = True
    with pytest.raises(backend_mod.RegistryUnavailableError, match=r'did not answer within 0\.2 s'):
        _listed(registry, timeout_seconds=0.2)


def test_the_request_is_a_span_that_holds_the_time_the_registry_says_it_worked(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    registry = _toy()
    registry.process_seconds = 0.12344
    _listed(registry)
    (span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'metamist.graphql']
    assert dict(span.attributes or {}) == {
        'graphql.operation.name': 'ProjectFamilies',
        metamist.PROCESS_TIME_ATTRIBUTE: 123.4,
    }


def _listed_by_the_service(
    registry: fake.Registry, project_id: str = fake.PROJECT
) -> sample_metadata_pb2.ListProjectFamiliesResponse | harness.Refusal:
    """The web tier's `ListProjectFamilies` on the service over the adapter, asked of `registry`."""

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.ListProjectFamiliesResponse:
        request = sample_metadata_pb2.ListProjectFamiliesRequest(project_id=project_id)
        return await stub.ListProjectFamilies(request, metadata=claim_mod.pairs(harness.WEB))

    with fake.serving(registry) as url:
        resolver = auth_fixture.resolving_to(auth_fixture.SESSION)
        return asyncio.run(harness.call(fake.OpenedForEachCall(url), resolver, rpc))


def _described_by_the_service(
    registry: fake.Registry, project_id: str = fake.PROJECT
) -> sample_metadata_pb2.DescribeProjectFamilyResponse | harness.Refusal:
    """The web tier's `DescribeProjectFamily` for family `7` on the service over the adapter, asked of `registry`."""

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.DescribeProjectFamilyResponse:
        request = sample_metadata_pb2.DescribeProjectFamilyRequest(project_id=project_id, family_id='7')
        return await stub.DescribeProjectFamily(request, metadata=claim_mod.pairs(harness.WEB))

    with fake.serving(registry) as url:
        resolver = auth_fixture.resolving_to(auth_fixture.SESSION)
        return asyncio.run(harness.call(fake.OpenedForEachCall(url), resolver, rpc))


def test_the_service_over_the_adapter_lists_the_project_s_families() -> None:
    answer = _listed_by_the_service(_toy())
    assert isinstance(answer, sample_metadata_pb2.ListProjectFamiliesResponse), answer
    assert [(family.family_id, family.external_id) for family in answer.families] == [('7', 'fam-19'), ('8', 'fam-20')]
    child = answer.families[0].members[0]
    assert (child.father_participant_id, child.mother_participant_id) == ('73', '72')
    assert list(child.sequencing_types) == ['exome', 'genome']


def test_the_service_over_the_adapter_fails_a_listing_with_a_faulty_member_and_names_them() -> None:
    registry = _toy()
    registry.pedigrees[fake.REGISTRY_PROJECT].append(fake.pedigree_row(8, 404))
    refusal = _listed_by_the_service(registry)
    assert isinstance(refusal, harness.Refusal), refusal
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert refusal.details.startswith("member '404' of family '8': the registry's pedigree names them")


def test_the_service_over_the_adapter_answers_a_project_the_registry_does_not_hold_as_not_found() -> None:
    refusal = _listed_by_the_service(_toy(), 'ds-b')
    assert refusal == harness.Refusal(grpc.StatusCode.NOT_FOUND, 'the registry holds no dataset for the Project')
    assert _described_by_the_service(_toy(), 'ds-b') == refusal


def test_the_service_over_the_adapter_describes_a_listed_family_with_the_members_the_listing_names() -> None:
    listed = _listed_by_the_service(_toy())
    assert isinstance(listed, sample_metadata_pb2.ListProjectFamiliesResponse), listed
    described = _described_by_the_service(_toy())
    assert isinstance(described, sample_metadata_pb2.DescribeProjectFamilyResponse), described
    assert [
        (member.participant_id, member.external_id, member.sex, member.affected)
        for member in listed.families[0].members
    ] == [(member.participant_id, member.external_id, member.sex, member.affected) for member in described.members]
