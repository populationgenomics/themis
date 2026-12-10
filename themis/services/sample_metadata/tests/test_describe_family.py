"""`DescribeFamily` over an in-process server as deployed: behind the gate, over the fixture registry."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import override

import grpc
import pytest

from themis.rpc import auth_pb2, sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import servicer
from themis.services.sample_metadata.tests import harness

_NO_SUCH_FAMILY = 'the session has no such family'


def _dataset_of(family: object, records: Sequence[object] = (), family_id: str = 'f-1') -> object:
    """A seed of the Project's dataset holding the one family `family`."""
    return harness.seed({harness.PROJECT: harness.dataset({family_id: family}, records)})


def _of_members(members: Mapping[str, object], records: Sequence[object] = ()) -> object:
    return _dataset_of(harness.family(members=members), records)


def _of_member(member: object) -> object:
    return _of_members({'p-1': member})


def _guest_paths(file_set: sample_metadata_pb2.FileSet) -> list[str]:
    return [file.path for file in file_set.guest_files.files]


def test_a_family_of_the_scope_is_described_with_its_members_file_sets_and_the_records_it_cannot_offer() -> None:
    answer = harness.described(harness.toy_seed(), harness.family_session('f-7'), 'f-7')
    assert (answer.family_id, answer.external_id) == ('f-7', 'fam-19')
    assert answer.description == 'Developmental delay in the child. Parents unaffected.'
    assert answer.phenotype_ontology_release == harness.RELEASE
    child, mother, father = answer.members
    assert child == sample_metadata_pb2.Member(
        participant_id='p-71',
        external_id='inst-0042',
        sex=sample_metadata_pb2.SEX_FEMALE,
        affected=sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
        father_participant_id='p-73',
        mother_participant_id='p-72',
        phenotype_terms_present=['HP:0001263'],
        phenotype_terms_absent=['HP:0001250'],
        age_of_onset='Infantile onset',
        notes='Hypotonia from birth.',
        samples=[
            sample_metadata_pb2.Sample(sample_id='s-711', sequencing_type='exome'),
            sample_metadata_pb2.Sample(sample_id='s-712', sequencing_type='genome'),
        ],
        phenotype_term_labels=[
            sample_metadata_pb2.PhenotypeTermLabel(term_id='HP:0001263', label='Global developmental delay'),
            sample_metadata_pb2.PhenotypeTermLabel(term_id='HP:0001250', label='Seizure'),
        ],
    )
    assert (mother.participant_id, mother.external_id, mother.affected) == (
        'p-72',
        'inst-0043',
        sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
    )
    assert (father.participant_id, father.sex, list(father.samples)) == ('p-73', sample_metadata_pb2.SEX_MALE, [])
    file_sets = {file_set.file_set_id: file_set for file_set in answer.file_sets}
    assert file_sets['21'].kind == sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS
    assert list(file_sets['21'].sample_ids) == ['s-712']
    assert _guest_paths(file_sets['21']) == ['/data/f-7/s-712/s-712.cram', '/data/f-7/s-712/s-712.cram.crai']
    assert list(file_sets['41'].sample_ids) == ['s-712', 's-721']
    # A file of a set of tables is described under its own file name, as the file under the key `notes` is.
    assert '/data/f-7/annotation-tables-57/manifest.json' in _guest_paths(file_sets['57'])
    assert '/data/f-7/annotation-tables-57/tables.md' in _guest_paths(file_sets['57'])


def test_the_families_descriptions_name_the_file_sets_and_guest_paths_the_file_listing_does() -> None:
    session = harness.family_session('f-7', 'f-8')
    listed = harness.answered(harness.toy_seed(), session)
    described = [harness.described(harness.toy_seed(), session, family_id) for family_id in ('f-7', 'f-8')]
    assert listed.file_sets
    assert {file_set.file_set_id: [file.guest_path for file in file_set.files] for file_set in listed.file_sets} == {
        file_set.file_set_id: [file.path for file in file_set.guest_files.files]
        for answer in described
        for file_set in answer.file_sets
    }


def test_a_description_names_no_storage_location() -> None:
    answer = harness.described(harness.toy_seed(), harness.family_session('f-7'), 'f-7')
    assert 'example-ds-a' not in str(answer)


def test_a_record_made_from_a_sample_of_another_family_is_left_out_without_a_trace() -> None:
    document = harness.seed(
        {
            harness.PROJECT: harness.dataset(
                {'f-1': harness.family('s-1'), 'f-2': harness.family('s-2')},
                [
                    harness.indexed('41', harness.SV_CALLS, ['s-1', 's-2'], 'sv/a.vcf.gz'),
                    harness.indexed('21', harness.ALIGNED_READS, ['s-1'], 'cram/a.cram'),
                ],
            )
        }
    )
    answer = harness.described(document, harness.family_session('f-1', 'f-2'), 'f-1')
    assert [file_set.file_set_id for file_set in answer.file_sets] == ['21']


def _other_project_seed() -> object:
    other = harness.dataset({'f-9': harness.family('s-911')}, [])
    return harness.seed({harness.PROJECT: harness.toy_dataset(), 'ds-b': other})


@pytest.mark.parametrize(
    ('session', 'family_id'),
    [
        pytest.param(harness.family_session('f-7'), 'f-8', id='a-family-of-the-dataset-outside-the-scope'),
        pytest.param(harness.family_session('f-7'), 'f-404', id='outside-the-scope-and-naming-nothing'),
        pytest.param(harness.family_session('f-7', 'f-404'), 'f-404', id='in-the-scope-and-naming-nothing'),
        pytest.param(harness.family_session('f-7'), 'f 1', id='an-id-no-scope-can-list'),
        pytest.param(harness.family_session('f-9'), 'f-9', id='in-the-scope-and-a-family-of-another-project'),
        pytest.param(harness.empty_scope_session(), 'f-7', id='the-empty-scope-and-a-family-of-the-dataset'),
        pytest.param(harness.empty_scope_session(), 'f-404', id='the-empty-scope-and-naming-nothing'),
    ],
)
def test_a_family_the_session_may_not_read_is_not_found_in_one_wording(
    session: auth_pb2.SessionContext, family_id: str
) -> None:
    refusal = harness.not_described(_other_project_seed(), session, family_id)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_FAMILY)
    assert refusal.authored


class _Describing(backend_mod.SampleMetadataBackend):
    """Answers every description with `described`, and counts how often it was asked."""

    def __init__(self, described: backend_mod.FamilyDescription | Exception | None) -> None:
        self._described = described
        self.asked = 0

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise AssertionError('this test lists no files')

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        raise AssertionError("this test lists no Project's families")

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        self.asked += 1
        if isinstance(self._described, Exception):
            raise self._described
        return self._described


def _held(
    *members: backend_mod.MemberRecord,
    project_id: str = harness.PROJECT,
    faulty_members: Sequence[backend_mod.FaultyMember] = (),
    records: Sequence[backend_mod.FileRecord] = (),
) -> backend_mod.FamilyDescription:
    return backend_mod.FamilyDescription(
        project_id=project_id,
        external_id='fam-01',
        description='',
        members=members,
        faulty_members=tuple(faulty_members),
        records=tuple(records),
    )


def _file_record(record_id: str, sample_id: str) -> backend_mod.FileRecord:
    reads = f'{harness.STORAGE}/cram/{record_id}.cram'
    return backend_mod.FileRecord(
        record_id=record_id,
        kind=sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS,
        sample_ids=(sample_id,),
        files=backend_mod.IndexedFile(file_uri=reads, index_uri=f'{reads}.crai'),
    )


def _member_record(participant_id: str, *sample_ids: str) -> backend_mod.MemberRecord:
    return backend_mod.MemberRecord(
        participant_id=participant_id,
        external_id=f'inst-{participant_id}',
        sex=sample_metadata_pb2.SEX_UNKNOWN,
        affected=sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
        father_participant_id=None,
        mother_participant_id=None,
        phenotype_terms_present=(),
        phenotype_terms_absent=(),
        age_of_onset='',
        notes='',
        samples=tuple(
            backend_mod.SampleRecord(sample_id=sample_id, sequencing_type='genome') for sample_id in sample_ids
        ),
    )


def test_a_family_outside_the_scope_is_refused_without_asking_the_registry() -> None:
    backend = _Describing(_held())
    refusal = harness.describe(backend, harness.family_session('f-7'), 'f-8')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.NOT_FOUND
    assert backend.asked == 0


def test_under_the_empty_scope_no_family_is_described_and_the_registry_is_not_asked() -> None:
    backend = _Describing(_held())
    for family_id in ('f-1', 'f-7', 'f-404'):
        refusal = harness.describe(backend, harness.empty_scope_session(), family_id)
        assert isinstance(refusal, harness.Refusal)
        assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_FAMILY)
    assert backend.asked == 0


def test_a_family_an_adapter_answers_from_another_project_is_not_found() -> None:
    session = harness.family_session('f-1')
    refusal = harness.describe(_Describing(_held(project_id='ds-b')), session, 'f-1')
    assert isinstance(refusal, harness.Refusal)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_FAMILY)
    # The same adapter is answered once it states the session's Project, so the Project is what decides.
    answer = harness.describe(_Describing(_held()), session, 'f-1')
    assert isinstance(answer, sample_metadata_pb2.DescribeFamilyResponse)


@pytest.mark.parametrize('family_id', ['', ' ', '\t\n', 'f' * 256], ids=['empty', 'a-space', 'whitespace', '256'])
def test_a_family_id_that_is_blank_or_too_long_is_invalid_argument(family_id: str) -> None:
    refusal = harness.not_described(harness.toy_seed(), harness.family_session('f-7'), family_id)
    assert refusal.code is grpc.StatusCode.INVALID_ARGUMENT
    assert refusal.authored


def test_a_family_id_of_255_characters_is_within_the_request_s_bound() -> None:
    refusal = harness.not_described(harness.toy_seed(), harness.family_session('f-7'), 'f' * 255)
    assert refusal.code is grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize(
    ('metadata', 'code'),
    [
        pytest.param(harness.WORKER, grpc.StatusCode.PERMISSION_DENIED, id='the-worker-calling-as-itself'),
        pytest.param(harness.WEB, grpc.StatusCode.PERMISSION_DENIED, id='the-web-tier'),
        pytest.param(harness.WEB_IN_SESSION, grpc.StatusCode.PERMISSION_DENIED, id='the-web-tier-in-a-session'),
        pytest.param(
            harness.agent_in_session('a-token-that-does-not-resolve'),
            grpc.StatusCode.PERMISSION_DENIED,
            id='the-agent-in-an-unresolved-session',
        ),
        pytest.param((), grpc.StatusCode.UNAUTHENTICATED, id='no-caller'),
        pytest.param(harness.OPERATOR, grpc.StatusCode.INVALID_ARGUMENT, id='the-operator-naming-no-session'),
    ],
)
def test_only_the_agent_in_its_session_is_admitted(
    metadata: harness.auth_fixture.Metadata, code: grpc.StatusCode
) -> None:
    refusal = harness.not_described(harness.toy_seed(), harness.family_session('f-7'), 'f-7', metadata)
    assert refusal.code is code


def test_the_operator_s_account_is_answered_for_the_session_it_names() -> None:
    backend = harness.fixture.backend_from_seed(harness.toy_seed(), source='test')
    answer = harness.describe(backend, harness.family_session('f-7'), 'f-7', harness.OPERATOR_IN_SESSION)
    assert isinstance(answer, sample_metadata_pb2.DescribeFamilyResponse)


@pytest.mark.parametrize(
    ('session', 'stated'),
    [
        pytest.param(harness.scopeless_session(), 'states no data scope', id='no-scope-stated'),
        pytest.param(harness.projectless_session(), 'states no Project', id='no-project'),
        # A data scope the auth service may not state, which reaches the service only from one that did.
        pytest.param(harness.family_session('f-7', 'f-7'), 'lists a family twice', id='a-family-listed-twice'),
        pytest.param(harness.family_session('f-7', 'f 8'), 'not path-safe', id='a-family-id-that-is-not-path-safe'),
    ],
)
def test_a_session_that_breaks_an_invariant_is_internal(session: auth_pb2.SessionContext, stated: str) -> None:
    refusal = harness.not_described(harness.toy_seed(), session, 'f-7')
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert stated in refusal.details


def test_a_registry_that_gives_no_usable_answer_is_unavailable_and_never_reads_as_no_such_family(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = _Describing(backend_mod.RegistryUnavailableError('registry.internal.example refused token abc123'))
    with caplog.at_level(logging.ERROR, logger=servicer.__name__):
        refusal = harness.describe(backend, harness.family_session('f-1'), 'f-1')
    assert isinstance(refusal, harness.Refusal)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.UNAVAILABLE, 'the sample registry gave no usable answer')
    assert refusal.authored
    assert 'registry.internal.example refused token abc123' in caplog.text


# The faults below state the contract's numbers, so that a changed constant fails a test.


@pytest.mark.parametrize(
    ('document', 'named', 'withheld'),
    [
        pytest.param(
            _dataset_of(harness.family('s-1', external_id=None)),
            ["family 'f-1'", 'no external id'],
            None,
            id='a-family-without-an-external-id',
        ),
        pytest.param(
            _dataset_of(harness.family('s-1', external_id='   ')),
            ["family 'f-1'", 'no external id'],
            None,
            id='a-family-whose-external-id-is-blank',
        ),
        pytest.param(
            _dataset_of(harness.family('s-1', external_id='x' * 256)),
            ["family 'f-1'", '255 characters'],
            'xxx',
            id='a-family-external-id-of-256-characters',
        ),
        pytest.param(
            _dataset_of(harness.family('s-1', description='d' * 4001)),
            ["family 'f-1'", '4000 bytes'],
            'ddd',
            id='a-description-of-4001-bytes',
        ),
        pytest.param(
            _of_members({f'p-{index}': harness.member() for index in range(65)}),
            ["family 'f-1'", '65 members'],
            None,
            id='65-members',
        ),
        pytest.param(
            _of_member(harness.member(None)),
            ["member 'p-1'", 'no external id'],
            None,
            id='a-member-without-an-external-id',
        ),
        pytest.param(
            _of_member(harness.member('x' * 256)),
            ["member 'p-1'", '255 characters'],
            'xxx',
            id='a-member-external-id-of-256',
        ),
        pytest.param(
            _of_members({'p' * 65: harness.member()}),
            ["family 'f-1'", 'a member has an id'],
            'ppp',
            id='a-participant-id-of-65-bytes',
        ),
        pytest.param(
            _of_member(harness.member(present=['HP:0001263', 'not a term'])),
            ["member 'p-1'", 'recorded as present'],
            'not a term',
            id='a-term-that-is-no-ontology-id',
        ),
        pytest.param(
            _of_member(harness.member(absent=['HP:' + '9' * 30])),
            ["member 'p-1'", 'recorded as absent'],
            '999',
            id='a-term-of-33-characters',
        ),
        pytest.param(
            _of_member(harness.member(present=['HP:0001263', 'HP:0001263'])),
            ["member 'p-1'", 'more than once'],
            None,
            id='a-term-listed-twice',
        ),
        pytest.param(
            _of_member(harness.member(absent=[f'HP:{index:07d}' for index in range(129)])),
            ["member 'p-1'", '129 phenotype terms'],
            None,
            id='129-terms',
        ),
        pytest.param(
            _of_member(harness.member(age_of_onset='a' * 256)),
            ["member 'p-1'", '255 bytes'],
            'aaa',
            id='an-age-of-onset-of-256-bytes',
        ),
        pytest.param(
            _of_member(harness.member(notes='é' * 2001)),
            ["member 'p-1'", '4000 bytes'],
            'ééé',
            id='notes-of-4002-bytes',
        ),
        pytest.param(
            _of_member(harness.member(samples={f's-{index}': 'genome' for index in range(9)})),
            ["member 'p-1'", '9 samples'],
            None,
            id='9-samples',
        ),
        pytest.param(
            _of_member(harness.member(samples={'s/1': 'genome'})),
            ["member 'p-1'", 'not path-safe'],
            's/1',
            id='a-sample-id-that-is-not-path-safe',
        ),
        pytest.param(
            _of_member(harness.member(samples={'s-1': 'Whole Genome'})),
            ["member 'p-1'", "sample 's-1'"],
            'Whole Genome',
            id='a-sequencing-type-outside-its-form',
        ),
        pytest.param(
            _of_member(harness.member(samples={'s-1': 'g' * 33})),
            ["member 'p-1'", "sample 's-1'"],
            'ggg',
            id='a-sequencing-type-of-33-characters',
        ),
        pytest.param(
            _dataset_of(
                harness.family('s-1'),
                [
                    harness.indexed('21', harness.ALIGNED_READS, ['s-1'], 'cram/a.cram'),
                    harness.indexed('29', harness.ALIGNED_READS, ['s-1'], 'cram/b.cram'),
                ],
            ),
            ["sample 's-1'", harness.ALIGNED_READS, "'21'", "'29'"],
            None,
            id='two-active-file-sets-of-a-per-sample-kind',
        ),
        pytest.param(
            _dataset_of(
                harness.family('s-1'),
                [
                    harness.keyed_tables(
                        '57', ['s-1'], {'manifest': 'tables/manifest.json', 'notes': 'tables/Tables v2.md'}
                    )
                ],
            ),
            ["'57'", "the file under the key 'notes'", 'file name'],
            'Tables v2',
            id='a-file-of-tables-whose-name-is-no-file-name',
        ),
        pytest.param(
            _dataset_of(
                harness.family('s-1'),
                [
                    harness.keyed_tables(
                        '57', ['s-1'], {'manifest': 'run-1/manifest.json', 'second': 'run-2/manifest.json'}
                    )
                ],
            ),
            ["'57'", "'manifest'", "'second'", 'same file name'],
            None,
            id='two-files-of-tables-with-one-file-name',
        ),
        pytest.param(
            _dataset_of(
                harness.family('s-1'),
                [
                    {
                        **harness.tables('57', ['s-1'], ['manifest.json']),
                        'files': {
                            'manifest': 'gs://example-ds-a/tables/manifest.json',
                            'notes': 'gs://example.storage.org',
                        },
                    }
                ],
            ),
            ["'57'", "the file under the key 'notes'", 'storage location'],
            'example.storage',
            id='a-file-of-tables-at-a-location-that-names-no-object',
        ),
    ],
)
def test_a_fault_in_the_registry_s_records_is_failed_precondition_and_names_what_is_at_fault(
    document: object, named: list[str], withheld: str | None
) -> None:
    refusal = harness.not_described(document, harness.family_session('f-1'), 'f-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert refusal.authored
    for name in named:
        assert name in refusal.details
    if withheld is not None:
        assert withheld not in refusal.details
    assert 'example-ds-a' not in refusal.details


@pytest.mark.parametrize(
    'document',
    [
        pytest.param(
            _dataset_of(harness.family('s-1', external_id='x' * 255, description='é' * 2000)), id='family-texts'
        ),
        pytest.param(_of_members({f'p-{index}': harness.member() for index in range(64)}), id='64-members'),
        pytest.param(_of_members({'p' * 64: harness.member('x' * 255)}), id='member-ids'),
        pytest.param(
            _of_member(
                harness.member(
                    present=[f'HP:{index:07d}' for index in range(128)],
                    absent=['HP:' + '0' * 29],
                    age_of_onset='a' * 255,
                    notes='n' * 4000,
                    samples={f's-{index}': 'g' * 32 for index in range(8)},
                )
            ),
            id='member-values',
        ),
    ],
)
def test_a_family_at_the_contract_s_bounds_is_described(document: object) -> None:
    assert harness.described(document, harness.family_session('f-1'), 'f-1').family_id == 'f-1'


def test_a_parent_who_is_no_member_of_the_family_is_not_named() -> None:
    members = {
        'p-1': harness.member(father='p-2', mother='p-outside'),
        'p-2': harness.member(father='p-other-family'),
    }
    child, father = harness.described(_of_members(members), harness.family_session('f-1'), 'f-1').members
    assert child.father_participant_id == 'p-2'
    assert not child.HasField('mother_participant_id')
    assert not father.HasField('father_participant_id')


def test_each_recorded_term_is_labelled_once_from_the_release_and_never_dropped_or_rewritten() -> None:
    recorded = harness.member(present=['HP:0001263', 'HP:0000003', 'HP:0000002'], absent=['HP:9999999', 'HP:0001263'])
    (member,) = harness.described(_of_member(recorded), harness.family_session('f-1'), 'f-1').members
    assert list(member.phenotype_terms_present) == ['HP:0001263', 'HP:0000003', 'HP:0000002']
    assert list(member.phenotype_terms_absent) == ['HP:9999999', 'HP:0001263']
    assert list(member.phenotype_term_labels) == [
        sample_metadata_pb2.PhenotypeTermLabel(term_id='HP:0001263', label='Global developmental delay'),
        # An alternative id merged into another term carries that term's label.
        sample_metadata_pb2.PhenotypeTermLabel(term_id='HP:0000003', label='Global developmental delay'),
        sample_metadata_pb2.PhenotypeTermLabel(
            term_id='HP:0000002',
            label='A term no longer used',
            obsolete=True,
            replaced_by_term_id='HP:0001250',
            replaced_by_label='Seizure',
        ),
        # An id the release does not know carries no label.
        sample_metadata_pb2.PhenotypeTermLabel(term_id='HP:9999999'),
    ]


@pytest.mark.parametrize(
    'described',
    [
        pytest.param(_held(_member_record('p-1'), _member_record('p-1')), id='a-member-twice'),
        pytest.param(
            _held(
                _member_record('p-1'),
                faulty_members=[backend_mod.FaultyMember('p-1', backend_mod.MemberFault.UNDEFINED_SEX)],
            ),
            id='a-member-stated-and-faulty',
        ),
        pytest.param(
            _held(_member_record('p-1', 's-1'), _member_record('p-2', 's-1')), id='a-sample-under-two-members'
        ),
        pytest.param(
            _held(_member_record('p-1', 's-1'), records=[_file_record('21', 's-1'), _file_record('21', 's-1')]),
            id='a-record-twice',
        ),
    ],
)
def test_a_description_an_adapter_answers_against_the_port_s_promises_is_internal(
    described: backend_mod.FamilyDescription,
) -> None:
    refusal = harness.describe(_Describing(described), harness.family_session('f-1'), 'f-1')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert 'the registry adapter answered' in refusal.details


@pytest.mark.parametrize('fault', list(backend_mod.MemberFault), ids=lambda fault: fault.value)
def test_a_member_the_adapter_states_as_faulty_is_a_fault_that_names_them_and_describes_no_one(
    fault: backend_mod.MemberFault,
) -> None:
    described = _held(_member_record('p-1', 's-1'), faulty_members=[backend_mod.FaultyMember('p-2', fault)])
    refusal = harness.describe(_Describing(described), harness.family_session('f-1'), 'f-1')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert refusal.authored
    assert "member 'p-2' of family 'f-1'" in refusal.details
    assert 'p-1' not in refusal.details


def test_each_fault_of_a_member_is_worded_apart_from_the_others() -> None:
    def details(fault: backend_mod.MemberFault) -> str:
        described = _held(faulty_members=[backend_mod.FaultyMember('p-2', fault)])
        refusal = harness.describe(_Describing(described), harness.family_session('f-1'), 'f-1')
        assert isinstance(refusal, harness.Refusal)
        return refusal.details

    assert len({details(fault) for fault in backend_mod.MemberFault}) == len(backend_mod.MemberFault)


def test_a_faulty_member_whose_id_is_beyond_the_bound_is_a_fault_that_does_not_repeat_the_id() -> None:
    faulty = backend_mod.FaultyMember('p' * 65, backend_mod.MemberFault.UNDEFINED_SEX)
    refusal = harness.describe(_Describing(_held(faulty_members=[faulty])), harness.family_session('f-1'), 'f-1')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert 'p' * 65 not in refusal.details


@pytest.mark.parametrize('sex', [sample_metadata_pb2.SEX_UNSPECIFIED, 99], ids=['unspecified', 'unknown'])
def test_a_member_of_no_stated_sex_cannot_be_built(sex: int) -> None:
    with pytest.raises(ValueError, match='no sex'):
        backend_mod.MemberRecord(
            participant_id='p-1',
            external_id='inst-1',
            sex=sex,  # pyright: ignore[reportArgumentType]
            affected=sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
            father_participant_id=None,
            mother_participant_id=None,
            phenotype_terms_present=(),
            phenotype_terms_absent=(),
            age_of_onset='',
            notes='',
            samples=(),
        )
