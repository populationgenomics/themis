"""`DescribeProjectFamily` over an in-process server as deployed: behind the gate, over the fixture registry."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import override

import grpc
import pytest

from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, servicer
from themis.services.sample_metadata.tests import harness
from themis.testing import auth as auth_fixture

_Answer = sample_metadata_pb2.DescribeProjectFamilyResponse


def _describe(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer | harness.Refusal:
    return harness.describe_for_the_web(backend, project_id, family_id, metadata)


def _answered(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer:
    result = _describe(backend, project_id, family_id, metadata)
    assert isinstance(result, _Answer), result
    return result


def _refused(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> harness.Refusal:
    result = _describe(backend, project_id, family_id, metadata)
    assert isinstance(result, harness.Refusal), result
    return result


def _seeded(document: object) -> backend_mod.SampleMetadataBackend:
    return fixture.backend_from_seed(document, source='test')


def _toy() -> backend_mod.SampleMetadataBackend:
    return _seeded(harness.toy_seed())


def test_the_web_tier_is_described_a_family_as_the_agent_is_with_its_file_sets_and_none_of_their_files() -> None:
    answer = _answered(_toy())
    to_the_agent = harness.described(harness.toy_seed(), harness.family_session('f-7'), 'f-7')
    assert to_the_agent.file_sets
    assert answer == _Answer(
        family_id=to_the_agent.family_id,
        external_id=to_the_agent.external_id,
        description=to_the_agent.description,
        members=to_the_agent.members,
        phenotype_ontology_release=to_the_agent.phenotype_ontology_release,
        file_sets=[
            sample_metadata_pb2.ListedFileSet(kind=file_set.kind, sample_ids=file_set.sample_ids)
            for file_set in to_the_agent.file_sets
        ],
    )
    # What the page's opened row shows: the family, and a member's terms with their labels, onset and notes.
    assert (answer.external_id, answer.description) == (
        'fam-19',
        'Developmental delay in the child. Parents unaffected.',
    )
    child = answer.members[0]
    assert (child.external_id, child.age_of_onset, child.notes) == (
        'inst-0042',
        'Infantile onset',
        'Hypotonia from birth.',
    )
    assert [(label.term_id, label.label) for label in child.phenotype_term_labels] == [
        ('HP:0001263', 'Global developmental delay'),
        ('HP:0001250', 'Seizure'),
    ]
    assert [sample.sequencing_type for sample in child.samples] == ['exome', 'genome']
    assert answer.phenotype_ontology_release == harness.RELEASE


def test_a_clinical_record_names_no_file_and_no_storage_location() -> None:
    answer = str(_answered(_toy()))
    assert 'example-ds-a' not in answer
    assert '/data/' not in answer


def _kinds_and_samples(answer: _Answer) -> list[tuple[int, list[str]]]:
    """Each listed file set as its kind and its samples, in an order of this function's own."""
    return sorted((file_set.kind, list(file_set.sample_ids)) for file_set in answer.file_sets)


def test_a_clinical_record_lists_each_file_set_by_its_kind_and_the_samples_it_was_made_from() -> None:
    records = [
        harness.indexed('21', harness.ALIGNED_READS, ['s-1'], 'cram/a.cram'),
        harness.indexed('22', harness.ALIGNED_READS, ['s-2'], 'cram/b.cram'),
        harness.indexed('23', harness.GENOME_VCF, ['s-2'], 'gvcf/b.g.vcf.gz'),
        harness.indexed('41', harness.SV_CALLS, ['s-1', 's-2'], 'sv/both.vcf.gz'),
        harness.tables('57', ['s-1', 's-2'], ['manifest.json', 'variants.parquet']),
    ]
    document = harness.seed({harness.PROJECT: harness.dataset({'f-1': harness.family('s-1', 's-2')}, records)})
    assert _kinds_and_samples(_answered(_seeded(document), family_id='f-1')) == [
        (sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, ['s-1']),
        (sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, ['s-2']),
        (sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF, ['s-2']),
        (sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS, ['s-1', 's-2']),
        (sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES, ['s-1', 's-2']),
    ]


def test_a_family_with_no_file_set_has_a_clinical_record_that_lists_none() -> None:
    # The one record of the dataset is made from a sample of each family, so it is no family's file set.
    records = [harness.indexed('91', harness.SV_CALLS, ['s-1', 's-9'], 'sv/both.vcf.gz')]
    families = {'f-1': harness.family('s-1'), 'f-9': harness.family('s-9')}
    answer = _answered(_seeded(harness.seed({harness.PROJECT: harness.dataset(families, records)})), family_id='f-1')
    assert [sample.sample_id for member in answer.members for sample in member.samples] == ['s-1']
    assert _kinds_and_samples(answer) == []


@pytest.mark.parametrize(
    ('metadata', 'code'),
    [
        pytest.param(auth_fixture.AGENT, grpc.StatusCode.PERMISSION_DENIED, id='the-agent-through-the-hatch'),
        pytest.param(auth_fixture.WORKER, grpc.StatusCode.PERMISSION_DENIED, id='the-worker-as-itself'),
        pytest.param((), grpc.StatusCode.UNAUTHENTICATED, id='no-caller'),
    ],
)
def test_no_caller_on_the_agent_path_is_admitted(metadata: auth_fixture.Metadata, code: grpc.StatusCode) -> None:
    # Each presents a session that resolves, so what refuses it is the rpc's admission and nothing else.
    assert _refused(_toy(), metadata=metadata).code is code


@pytest.mark.parametrize(
    'metadata',
    [
        pytest.param(harness.WEB, id='the-web-tier'),
        pytest.param(harness.OPERATOR, id='the-operator'),
    ],
)
def test_the_web_tier_and_the_operator_are_answered_with_no_session(metadata: auth_fixture.Metadata) -> None:
    assert _answered(_toy(), metadata=metadata).family_id == 'f-7'


def test_a_session_the_call_carries_does_not_decide_the_project() -> None:
    assert auth_fixture.SESSION.project.id != harness.PROJECT
    assert _answered(_toy(), metadata=auth_fixture.WEB_WITH_SESSION).family_id == 'f-7'


@pytest.mark.parametrize(
    ('project_id', 'family_id', 'stated'),
    [
        pytest.param('', 'f-7', 'a Project id is non-blank', id='no-project'),
        pytest.param(' \t', 'f-7', 'a Project id is non-blank', id='a-blank-project'),
        pytest.param('p' * 256, 'f-7', 'at most 255 characters', id='an-over-long-project'),
        pytest.param(harness.PROJECT, '', 'a family id is path-safe', id='no-family'),
        pytest.param(harness.PROJECT, ' \n', 'a family id is path-safe', id='a-blank-family'),
        pytest.param(harness.PROJECT, 'f' * 65, 'a family id is path-safe', id='an-over-long-family'),
        *(
            pytest.param(
                harness.PROJECT, separator, 'a family id is path-safe', id=f'a-family-of-U+{ord(separator):04X}'
            )
            for separator in harness.SEPARATORS_PYTHON_STRIPS
        ),
    ],
)
def test_a_malformed_request_is_invalid_argument_and_says_how(project_id: str, family_id: str, stated: str) -> None:
    refusal = _refused(_toy(), project_id, family_id)
    assert refusal.code is grpc.StatusCode.INVALID_ARGUMENT
    assert stated in refusal.details


def test_a_project_id_and_a_family_id_at_their_bounds_are_asked_about() -> None:
    assert _refused(_toy(), 'p' * 255).details == 'the registry holds no dataset for the Project'
    assert _refused(_toy(), family_id='f' * 64).details == "the Project's dataset holds no such family"


def _two_projects() -> backend_mod.SampleMetadataBackend:
    other = harness.dataset({'f-9': harness.family('s-911')}, [])
    return _seeded(harness.seed({harness.PROJECT: harness.toy_dataset(), 'ds-b': other}))


@pytest.mark.parametrize(
    ('project_id', 'family_id', 'details'),
    [
        pytest.param('ds-unseeded', 'f-7', 'the registry holds no dataset for the Project', id='no-dataset'),
        pytest.param(harness.PROJECT, 'f-404', "the Project's dataset holds no such family", id='no-such-family'),
        pytest.param(
            harness.PROJECT, 'f-9', "the Project's dataset holds no such family", id='a-family-of-another-project'
        ),
    ],
)
def test_a_project_without_a_dataset_and_a_family_the_dataset_does_not_hold_are_not_found(
    project_id: str, family_id: str, details: str
) -> None:
    refusal = _refused(_two_projects(), project_id, family_id)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, details)
    # The same family is described where it is asked for in its own Project.
    assert _answered(_two_projects(), 'ds-b', 'f-9').family_id == 'f-9'


def test_a_project_without_a_dataset_stays_unavailable_to_the_rpcs_of_a_session() -> None:
    # One registry, asked about one Project it holds no dataset for: no answer to a session, not found to the web tier.
    session = harness.family_session('f-7', project='ds-unseeded')
    to_the_agent = harness.not_described(harness.toy_seed(), session, 'f-7')
    to_the_worker = harness.refused(harness.toy_seed(), session)
    assert (to_the_agent.code, to_the_agent.details) == (
        grpc.StatusCode.UNAVAILABLE,
        'the sample registry gave no usable answer',
    )
    assert (to_the_worker.code, to_the_worker.details) == (to_the_agent.code, to_the_agent.details)
    assert _refused(_toy(), 'ds-unseeded').code is grpc.StatusCode.NOT_FOUND


def _member_record(participant_id: str, *sample_ids: str, external_id: str = 'inst-0001') -> backend_mod.MemberRecord:
    return backend_mod.MemberRecord(
        participant_id=participant_id,
        external_id=external_id,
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


def _file_record(record_id: str, sample_id: str) -> backend_mod.FileRecord:
    reads = f'{harness.STORAGE}/cram/{record_id}.cram'
    return backend_mod.FileRecord(
        record_id=record_id,
        kind=sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS,
        sample_ids=(sample_id,),
        files=backend_mod.IndexedFile(file_uri=reads, index_uri=f'{reads}.crai'),
    )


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


class _Describing(backend_mod.SampleMetadataBackend):
    """Answers every description with `described`, and is asked nothing else."""

    def __init__(self, described: backend_mod.FamilyDescription | Exception | None) -> None:
        self._described = described

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        if isinstance(self._described, Exception):
            raise self._described
        return self._described

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        raise AssertionError("this test lists no Project's families")

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise AssertionError('this test binds no files')


def test_the_clinical_record_orders_the_members_and_the_agent_s_description_keeps_the_port_s_order() -> None:
    backend = _Describing(_held(_member_record('p-10'), _member_record('p-9'), _member_record('p-2')))
    assert [member.participant_id for member in _answered(backend, family_id='f-1').members] == ['p-2', 'p-9', 'p-10']
    to_the_agent = harness.describe(backend, harness.family_session('f-1'), 'f-1')
    assert isinstance(to_the_agent, sample_metadata_pb2.DescribeFamilyResponse), to_the_agent
    assert [member.participant_id for member in to_the_agent.members] == ['p-10', 'p-9', 'p-2']


def test_a_family_an_adapter_answers_from_another_project_is_not_found() -> None:
    refusal = _refused(_Describing(_held(project_id='ds-b')), family_id='f-1')
    assert refusal.code is grpc.StatusCode.NOT_FOUND
    assert _answered(_Describing(_held()), family_id='f-1').family_id == 'f-1'


def test_an_adapter_that_says_there_is_no_dataset_is_not_found_to_the_web_tier_and_unavailable_to_the_agent() -> None:
    backend = _Describing(backend_mod.NoDatasetError('registry.internal.example holds no such project'))
    refusal = _refused(backend)
    assert (refusal.code, refusal.details) == (
        grpc.StatusCode.NOT_FOUND,
        'the registry holds no dataset for the Project',
    )
    to_the_agent = harness.describe(backend, harness.family_session('f-7'), 'f-7')
    assert isinstance(to_the_agent, harness.Refusal)
    assert (to_the_agent.code, to_the_agent.details) == (
        grpc.StatusCode.UNAVAILABLE,
        'the sample registry gave no usable answer',
    )


def _one_family(records: Sequence[object]) -> object:
    """A seed of the family `f-1` with the samples `s-1` and `s-2`, and `records`."""
    return harness.seed({harness.PROJECT: harness.dataset({'f-1': harness.family('s-1', 's-2')}, records)})


@pytest.mark.parametrize(
    ('record', 'kind'),
    [
        pytest.param(
            harness.tables('57', ['s-1'], ['variants.parquet']),
            sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES,
            id='tables-with-no-manifest',
        ),
        pytest.param(
            {'id': '21', 'kind': harness.ALIGNED_READS, 'samples': ['s-1'], 'files': {'file': '', 'index': ''}},
            sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS,
            id='reads-registered-at-no-location',
        ),
    ],
)
def test_a_fault_in_a_file_of_a_file_set_fails_the_worker_s_listing_and_not_the_clinical_record(
    record: object, kind: sample_metadata_pb2.FileSetKind
) -> None:
    document = _one_family([record])
    to_the_worker = harness.refused(document, harness.family_session('f-1'))
    assert to_the_worker.code is grpc.StatusCode.FAILED_PRECONDITION
    answer = _answered(_seeded(document), family_id='f-1')
    assert _kinds_and_samples(answer) == [(kind, ['s-1'])]


@pytest.mark.parametrize(
    ('records', 'named'),
    [
        pytest.param(
            [
                harness.indexed('21', harness.ALIGNED_READS, ['s-1'], 'cram/a.cram'),
                harness.indexed('22', harness.ALIGNED_READS, ['s-1'], 'cram/b.cram'),
            ],
            "sample 's-1' of family 'f-1' has 2 active file sets of kind FILE_SET_KIND_ALIGNED_READS, "
            "records '21' and '22'",
            id='two-active-sets-of-a-per-sample-kind',
        ),
        pytest.param(
            [harness.indexed('21', harness.GENOME_VCF, ['s-1', 's-2'], 'gvcf/a.g.vcf.gz')],
            "record '21' of kind FILE_SET_KIND_GENOME_VCF in family 'f-1': made from 2 samples",
            id='a-per-sample-kind-made-from-two-samples',
        ),
        pytest.param(
            [harness.indexed('41', harness.SV_CALLS, ['s-1', 's-1'], 'sv/a.vcf.gz')],
            "record '41' of kind FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS in family 'f-1': lists a sample more than once",
            id='a-sample-listed-twice',
        ),
        pytest.param(
            [harness.indexed('4 1', harness.SV_CALLS, ['s-1'], 'sv/a.vcf.gz')],
            "family 'f-1': a record of kind FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS has an id that is not path-safe",
            id='a-record-id-that-is-not-path-safe',
        ),
        pytest.param(
            [harness.tables(str(index), ['s-1'], ['manifest.json']) for index in range(129)],
            "family 'f-1' has 129 file sets; a family has at most 128",
            id='a-family-of-more-file-sets-than-the-contract-allows',
        ),
    ],
)
def test_a_fault_in_a_file_set_s_id_kind_or_samples_fails_the_clinical_record_as_it_fails_the_agent_s_description(
    records: Sequence[object], named: str
) -> None:
    document = _one_family(records)
    refusal = _refused(_seeded(document), family_id='f-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert named in refusal.details
    assert 'example-ds-a' not in refusal.details
    to_the_agent = harness.not_described(document, harness.family_session('f-1'), 'f-1')
    assert (to_the_agent.code, to_the_agent.details) == (refusal.code, refusal.details)


@pytest.mark.parametrize(
    ('described', 'stated'),
    [
        pytest.param(
            _held(_member_record('p-1', 's-1'), records=[_file_record('21', 's-1'), _file_record('21', 's-1')]),
            "one record twice for family 'f-1'",
            id='a-record',
        ),
        pytest.param(
            _held(_member_record('p-1'), _member_record('p-1')), "one member twice for family 'f-1'", id='a-member'
        ),
        pytest.param(
            _held(
                _member_record('p-1'),
                faulty_members=[backend_mod.FaultyMember('p-1', backend_mod.MemberFault.UNDEFINED_SEX)],
            ),
            "one member twice for family 'f-1'",
            id='a-member-stated-and-faulty',
        ),
        pytest.param(
            _held(_member_record('p-1', 's-1'), _member_record('p-2', 's-1')),
            "one sample twice for family 'f-1'",
            id='a-sample',
        ),
    ],
)
def test_a_member_a_sample_or_a_record_an_adapter_answers_twice_is_internal(
    described: backend_mod.FamilyDescription, stated: str
) -> None:
    refusal = _refused(_Describing(described), family_id='f-1')
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert stated in refusal.details


_SECRET = 'not-to-be-repeated'


@pytest.mark.parametrize(
    ('described', 'named'),
    [
        pytest.param(
            _held(_member_record('p-1', external_id='')),
            "member 'p-1' of family 'f-1': the registry holds no external id for them",
            id='member-without-an-external-id',
        ),
        pytest.param(
            _held(_member_record('p-1', external_id=_SECRET + 'x' * 256)),
            "member 'p-1' of family 'f-1': their external id is longer than 255 characters",
            id='member-external-id-too-long',
        ),
        pytest.param(
            _held(*(_member_record(f'p-{number}') for number in range(65))),
            "family 'f-1' has 65 members; a family has at most 64",
            id='family-of-65-members',
        ),
        pytest.param(
            _held(
                _member_record('p-1'),
                faulty_members=[backend_mod.FaultyMember('p-2', backend_mod.MemberFault.OUTSIDE_THE_FAMILYS_DATASET)],
            ),
            "member 'p-2' of family 'f-1': the registry holds them in another dataset",
            id='a-faulty-member',
        ),
    ],
)
def test_a_fault_in_the_family_or_a_member_is_failed_precondition_as_it_is_to_the_agent(
    described: backend_mod.FamilyDescription, named: str
) -> None:
    refusal = _refused(_Describing(described), family_id='f-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert named in refusal.details
    assert _SECRET not in refusal.details
    to_the_agent = harness.describe(_Describing(described), harness.family_session('f-1'), 'f-1')
    assert isinstance(to_the_agent, harness.Refusal)
    assert (to_the_agent.code, to_the_agent.details) == (refusal.code, refusal.details)


def test_a_registry_that_gives_no_usable_answer_is_unavailable_and_its_detail_goes_to_the_log_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = _Describing(backend_mod.RegistryUnavailableError('registry.internal.example refused token abc123'))
    with caplog.at_level(logging.ERROR, logger=servicer.__name__):
        refusal = _refused(backend)
    assert refusal.code is grpc.StatusCode.UNAVAILABLE
    assert refusal.details == 'the sample registry gave no usable answer'
    assert 'registry.internal.example refused token abc123' in caplog.text
