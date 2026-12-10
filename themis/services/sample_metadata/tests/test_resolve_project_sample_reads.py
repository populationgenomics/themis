"""`ResolveProjectSampleReads` over an in-process server as deployed: behind the gate, over the fixture registry."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import override

import grpc
import pytest

from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, servicer
from themis.services.sample_metadata.tests import harness
from themis.testing import auth as auth_fixture

_Answer = sample_metadata_pb2.ResolveProjectSampleReadsResponse

_NO_DATASET = 'the registry holds no dataset for the Project'
_NO_SUCH_READS = "the Project's dataset holds no aligned reads of such a sample of such a family"


def _resolve(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    sample_id: str = 's-712',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer | harness.Refusal:
    return harness.resolve_reads_for_the_web(backend, project_id, family_id, sample_id, metadata)


def _answered(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    sample_id: str = 's-712',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer:
    result = _resolve(backend, project_id, family_id, sample_id, metadata)
    assert isinstance(result, _Answer), result
    return result


def _refused(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    family_id: str = 'f-7',
    sample_id: str = 's-712',
    metadata: auth_fixture.Metadata = harness.WEB,
) -> harness.Refusal:
    result = _resolve(backend, project_id, family_id, sample_id, metadata)
    assert isinstance(result, harness.Refusal), result
    return result


def _seeded(document: object) -> backend_mod.SampleMetadataBackend:
    return fixture.backend_from_seed(document, source='test')


def _toy() -> backend_mod.SampleMetadataBackend:
    return _seeded(harness.toy_seed())


def _cram(record_id: str, sample_id: str) -> dict[str, object]:
    """A seeded record of aligned reads at `cram/<record_id>.cram`, their index at that name plus `.idx`."""
    return harness.indexed(record_id, harness.ALIGNED_READS, [sample_id], f'cram/{record_id}.cram')


def _one_family(records: Sequence[object], families: Mapping[str, object] | None = None) -> object:
    """A seed of the family `f-1` with the samples `s-1` and `s-2`, beside a family `f-9` whose one sample is `s-9`."""
    held = {'f-1': harness.family('s-1', 's-2'), 'f-9': harness.family('s-9'), **(families or {})}
    return harness.seed({harness.PROJECT: harness.dataset(held, records)})


@pytest.mark.parametrize(
    ('family_id', 'sample_id', 'reads_uri', 'index_uri'),
    [
        pytest.param(
            'f-7',
            's-711',
            'gs://example-ds-a/exome/cram/inst-0042.cram',
            'gs://example-ds-a/exome/cram/inst-0042.cram.idx',
            id='one-sequencing-of-a-member',
        ),
        pytest.param(
            'f-7',
            's-712',
            'gs://example-ds-a/cram/inst-0042.cram',
            'gs://example-ds-a/cram/inst-0042.cram.idx',
            id='another-sequencing-of-the-same-member',
        ),
        pytest.param(
            'f-8',
            's-811',
            'gs://example-ds-a/cram/inst-0050.cram',
            'gs://example-ds-a/cram/inst-0050.cram.idx',
            id='a-sample-of-another-family',
        ),
    ],
)
def test_the_web_tier_is_told_where_a_sample_s_aligned_reads_and_their_index_lie(
    family_id: str, sample_id: str, reads_uri: str, index_uri: str
) -> None:
    answer = _answered(_toy(), family_id=family_id, sample_id=sample_id)
    assert answer == _Answer(reads_uri=reads_uri, index_uri=index_uri)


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
    assert _answered(_toy(), metadata=metadata).reads_uri == 'gs://example-ds-a/cram/inst-0042.cram'


def test_a_session_the_call_carries_does_not_decide_the_project() -> None:
    assert auth_fixture.SESSION.project.id != harness.PROJECT
    answer = _answered(_toy(), metadata=auth_fixture.WEB_WITH_SESSION)
    assert answer.reads_uri == 'gs://example-ds-a/cram/inst-0042.cram'


@pytest.mark.parametrize(
    ('project_id', 'family_id', 'sample_id', 'stated'),
    [
        pytest.param('', 'f-7', 's-712', 'a Project id is non-blank', id='no-project'),
        pytest.param(' \t', 'f-7', 's-712', 'a Project id is non-blank', id='a-blank-project'),
        pytest.param('p' * 256, 'f-7', 's-712', 'at most 255 characters', id='an-over-long-project'),
        pytest.param(harness.PROJECT, '', 's-712', 'a family id is path-safe', id='no-family'),
        pytest.param(harness.PROJECT, ' \n', 's-712', 'a family id is path-safe', id='a-blank-family'),
        pytest.param(harness.PROJECT, 'f' * 65, 's-712', 'a family id is path-safe', id='an-over-long-family'),
        pytest.param(harness.PROJECT, 'f-7', '', 'a sample id is path-safe', id='no-sample'),
        pytest.param(harness.PROJECT, 'f-7', ' \n', 'a sample id is path-safe', id='a-blank-sample'),
        pytest.param(harness.PROJECT, 'f-7', 's' * 65, 'a sample id is path-safe', id='an-over-long-sample'),
        pytest.param(harness.PROJECT, 'f-7', 's-712/../s-811', 'a sample id is path-safe', id='a-sample-with-a-slash'),
        *(
            pytest.param(
                harness.PROJECT, 'f-7', separator, 'a sample id is path-safe', id=f'a-sample-of-U+{ord(separator):04X}'
            )
            for separator in harness.SEPARATORS_PYTHON_STRIPS
        ),
    ],
)
def test_a_malformed_request_is_invalid_argument_and_says_how(
    project_id: str, family_id: str, sample_id: str, stated: str
) -> None:
    refusal = _refused(_toy(), project_id, family_id, sample_id)
    assert refusal.code is grpc.StatusCode.INVALID_ARGUMENT
    assert stated in refusal.details


def test_each_id_of_a_request_at_its_bound_is_asked_about() -> None:
    assert _refused(_toy(), 'p' * 255).details == _NO_DATASET
    assert _refused(_toy(), family_id='f' * 64).details == _NO_SUCH_READS
    assert _refused(_toy(), sample_id='s' * 64).details == _NO_SUCH_READS


def _two_projects() -> backend_mod.SampleMetadataBackend:
    """Project `ds-a` whose `f-1` has reads for `s-1` alone, and Project `ds-b` whose `f-5` has reads for `s-5`."""
    records = [
        _cram('21', 's-1'),
        harness.indexed('22', harness.GENOME_VCF, ['s-2'], 'gvcf/22.g.vcf.gz'),
        _cram('91', 's-9'),
        # Made from a sample of each family, so it is no family's file set.
        harness.indexed('92', harness.ALIGNED_READS, ['s-3', 's-9'], 'cram/92.cram'),
    ]
    families = {'f-1': harness.family('s-1', 's-2', 's-3'), 'f-9': harness.family('s-9')}
    other = harness.dataset({'f-5': harness.family('s-5')}, [_cram('51', 's-5')])
    return _seeded(harness.seed({harness.PROJECT: harness.dataset(families, records), 'ds-b': other}))


@pytest.mark.parametrize(
    ('family_id', 'sample_id'),
    [
        pytest.param('f-404', 's-1', id='no-such-family'),
        pytest.param('f-5', 's-5', id='a-family-of-another-project'),
        pytest.param('f-1', 's-9', id='a-sample-of-another-family'),
        pytest.param('f-1', 's-404', id='no-such-sample'),
        pytest.param('f-1', 's-2', id='a-sample-with-no-aligned-reads'),
        pytest.param('f-1', 's-3', id='a-sample-whose-reads-were-made-from-another-family-s-sample-too'),
    ],
)
def test_a_family_a_sample_or_reads_the_dataset_does_not_hold_are_not_found_in_one_wording(
    family_id: str, sample_id: str
) -> None:
    refusal = _refused(_two_projects(), family_id=family_id, sample_id=sample_id)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_READS)


def test_reads_are_resolved_for_the_sample_s_own_family_in_its_own_project_alone() -> None:
    # The registry of the test above: each sample it refuses elsewhere is answered where it belongs.
    backend = _two_projects()
    assert _answered(backend, family_id='f-1', sample_id='s-1').reads_uri == 'gs://example-ds-a/cram/21.cram'
    assert _answered(backend, family_id='f-9', sample_id='s-9').reads_uri == 'gs://example-ds-a/cram/91.cram'
    assert _answered(backend, 'ds-b', 'f-5', 's-5').reads_uri == 'gs://example-ds-a/cram/51.cram'


def test_a_project_the_registry_holds_no_dataset_for_is_not_found_in_a_wording_of_its_own() -> None:
    refusal = _refused(_toy(), 'ds-unseeded')
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_DATASET)


@pytest.mark.parametrize(
    ('records', 'named'),
    [
        pytest.param(
            [_cram('21', 's-1'), _cram('29', 's-1')],
            "sample 's-1' of family 'f-1' has 2 active file sets of kind FILE_SET_KIND_ALIGNED_READS, "
            "records '21' and '29'",
            id='two-active-sets-of-reads-for-the-sample',
        ),
        pytest.param(
            [_cram('21', 's-1'), harness.indexed('28', harness.ALIGNED_READS, ['s-1', 's-2'], 'cram/28.cram')],
            "record '28' of kind FILE_SET_KIND_ALIGNED_READS in family 'f-1': made from 2 samples",
            id='reads-made-from-two-samples-of-the-family',
        ),
        pytest.param(
            [_cram('2 1', 's-1')],
            "family 'f-1': a record of kind FILE_SET_KIND_ALIGNED_READS has an id that is not path-safe",
            id='a-record-id-that-is-not-path-safe',
        ),
        pytest.param(
            [
                _cram('21', 's-1'),
                harness.indexed('32', harness.GENOME_VCF, ['s-2'], 'gvcf/32.g.vcf.gz'),
                harness.indexed('33', harness.GENOME_VCF, ['s-2'], 'gvcf/33.g.vcf.gz'),
            ],
            "sample 's-2' of family 'f-1' has 2 active file sets of kind FILE_SET_KIND_GENOME_VCF",
            id='two-active-sets-of-another-kind-for-another-sample',
        ),
    ],
)
def test_a_fault_in_the_family_s_file_sets_is_failed_precondition_as_it_is_for_the_clinical_record(
    records: Sequence[object], named: str
) -> None:
    backend = _seeded(_one_family(records))
    refusal = _refused(backend, family_id='f-1', sample_id='s-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert named in refusal.details
    assert 'example-ds-a' not in refusal.details
    clinical_record = harness.describe_for_the_web(backend, harness.PROJECT, 'f-1')
    assert isinstance(clinical_record, harness.Refusal), clinical_record
    assert (clinical_record.code, clinical_record.details) == (refusal.code, refusal.details)


_GOOD_LOCATION = 'gs://example-ds-a/cram/a.cram'


@pytest.mark.parametrize(
    'location',
    [
        pytest.param('', id='empty'),
        pytest.param('/mnt/ds-a/cram/a.cram', id='a-local-path'),
        pytest.param('gs://example-ds-a/', id='an-empty-object-name'),
        pytest.param(f'gs://example-ds-a/{"a" * 495}', id='513-bytes'),
    ],
)
@pytest.mark.parametrize(('faulty', 'named'), [('file', 'its reads'), ('index', 'its index')])
def test_a_location_of_the_sample_s_reads_that_is_not_of_the_contract_s_form_is_a_fault_that_does_not_repeat_it(
    location: str, faulty: str, named: str
) -> None:
    # The other file of the set lies at a good location, so each of the two is checked on its own.
    files = {'file': _GOOD_LOCATION, 'index': _GOOD_LOCATION, faulty: location}
    refusal = _refused(_seeded(_one_family([{**_cram('21', 's-1'), 'files': files}])), family_id='f-1', sample_id='s-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert "record '21' of kind FILE_SET_KIND_ALIGNED_READS in family 'f-1'" in refusal.details
    assert f'the storage location registered for {named} is not' in refusal.details
    assert 'example-ds-a' not in refusal.details
    assert '/mnt' not in refusal.details


@pytest.mark.parametrize(
    'location',
    [
        pytest.param('gs://example-ds-a/../example-ds-b/cram/zq.cram', id='a-step-up-out-of-the-storage'),
        pytest.param('gs://example-ds-a/cram/../../example-ds-b/zq.cram', id='steps-up-below-a-directory'),
        pytest.param('gs://example-ds-a/zq/..', id='a-step-up-at-the-end'),
        pytest.param('gs://example-ds-a/./cram/zq.cram', id='a-dot-segment'),
        pytest.param('gs://example-ds-a/cram//zq.cram', id='an-empty-segment'),
        pytest.param('gs://example-ds-a//zq.cram', id='a-leading-slash'),
        pytest.param('gs://example-ds-a/cram/zq/', id='a-trailing-slash'),
    ],
)
@pytest.mark.parametrize(('faulty', 'named'), [('file', 'its reads'), ('index', 'its index')])
def test_a_location_of_the_sample_s_reads_whose_object_name_a_url_would_resolve_is_a_fault_that_does_not_repeat_it(
    location: str, faulty: str, named: str
) -> None:
    files = {'file': _GOOD_LOCATION, 'index': _GOOD_LOCATION, faulty: location}
    refusal = _refused(_seeded(_one_family([{**_cram('21', 's-1'), 'files': files}])), family_id='f-1', sample_id='s-1')
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert "record '21' of kind FILE_SET_KIND_ALIGNED_READS in family 'f-1'" in refusal.details
    assert f'the storage location registered for {named} does not have an object name with no empty' in refusal.details
    assert 'example-ds' not in refusal.details
    assert 'zq' not in refusal.details


def test_a_location_whose_segments_hold_dots_among_other_characters_is_answered() -> None:
    dotted = 'gs://example-ds-a/cram.v2/..inst-0042...final.cram'
    document = _one_family([{**_cram('21', 's-1'), 'files': {'file': dotted, 'index': dotted}}])
    answer = _answered(_seeded(document), family_id='f-1', sample_id='s-1')
    assert answer == _Answer(reads_uri=dotted, index_uri=dotted)


def test_a_location_of_512_bytes_is_answered() -> None:
    longest = f'gs://example-ds-a/{"a" * 494}'
    assert len(longest.encode()) == 512
    document = _one_family([{**_cram('21', 's-1'), 'files': {'file': longest, 'index': longest}}])
    answer = _answered(_seeded(document), family_id='f-1', sample_id='s-1')
    assert answer == _Answer(reads_uri=longest, index_uri=longest)


@pytest.mark.parametrize(
    'record',
    [
        pytest.param(harness.tables('57', ['s-1', 's-2'], ['variants.parquet']), id='tables-with-no-manifest'),
        pytest.param(
            {'id': '22', 'kind': harness.ALIGNED_READS, 'samples': ['s-2'], 'files': {'file': '', 'index': ''}},
            id='another-sample-s-reads-registered-at-no-location',
        ),
    ],
)
def test_a_fault_in_a_file_of_another_file_set_of_the_family_does_not_fail_the_sample_s_reads(record: object) -> None:
    document = _one_family([_cram('21', 's-1'), record])
    to_the_worker = harness.refused(document, harness.family_session('f-1'))
    assert to_the_worker.code is grpc.StatusCode.FAILED_PRECONDITION
    answer = _answered(_seeded(document), family_id='f-1', sample_id='s-1')
    assert answer.reads_uri == 'gs://example-ds-a/cram/21.cram'


def test_a_sample_that_is_not_the_family_s_is_not_found_whatever_fault_the_family_s_file_sets_hold() -> None:
    backend = _seeded(_one_family([_cram('21', 's-1'), _cram('29', 's-1'), _cram('91', 's-9')]))
    assert _refused(backend, family_id='f-1', sample_id='s-1').code is grpc.StatusCode.FAILED_PRECONDITION
    refusal = _refused(backend, family_id='f-1', sample_id='s-9')
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_READS)


def test_a_fault_in_a_member_s_record_fails_the_clinical_record_and_not_the_reads() -> None:
    nameless = harness.family(members={'p-1': harness.member(None, samples={'s-1': 'genome'})})
    backend = _seeded(_one_family([_cram('21', 's-1')], {'f-1': nameless}))
    clinical_record = harness.describe_for_the_web(backend, harness.PROJECT, 'f-1')
    assert isinstance(clinical_record, harness.Refusal), clinical_record
    assert clinical_record.code is grpc.StatusCode.FAILED_PRECONDITION
    assert _answered(backend, family_id='f-1', sample_id='s-1').reads_uri == 'gs://example-ds-a/cram/21.cram'


def _reads(record_id: str, sample_id: str) -> backend_mod.FileRecord:
    reads = f'{harness.STORAGE}/cram/{record_id}.cram'
    return backend_mod.FileRecord(
        record_id=record_id,
        kind=sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS,
        sample_ids=(sample_id,),
        files=backend_mod.IndexedFile(file_uri=reads, index_uri=f'{reads}.crai'),
    )


def _held(*records: backend_mod.FileRecord, project_id: str = harness.PROJECT) -> backend_mod.FamilyRecords:
    return backend_mod.FamilyRecords(project_id=project_id, sample_ids=frozenset({'s-1'}), records=records)


class _Answering(harness.FilesOnlyBackend):
    """Answers every question about families' files with `families`, whichever it is asked about."""

    def __init__(self, families: Mapping[str, backend_mod.FamilyRecords] | Exception) -> None:
        self._families = families

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        if isinstance(self._families, Exception):
            raise self._families
        return dict(self._families)


def test_a_family_an_adapter_answers_from_another_project_is_not_found() -> None:
    elsewhere = _Answering({'f-1': _held(_reads('21', 's-1'), project_id='ds-b')})
    refusal = _refused(elsewhere, family_id='f-1', sample_id='s-1')
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_READS)
    here = _Answering({'f-1': _held(_reads('21', 's-1'))})
    assert _answered(here, family_id='f-1', sample_id='s-1').reads_uri == 'gs://example-ds-a/cram/21.cram'


def test_a_family_an_adapter_answers_unasked_is_not_read() -> None:
    backend = _Answering({'f-2': _held(_reads('21', 's-1'))})
    refusal = _refused(backend, family_id='f-1', sample_id='s-1')
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_SUCH_READS)


def test_a_record_an_adapter_answers_twice_is_internal_and_no_fault_of_the_registry() -> None:
    record = _reads('21', 's-1')
    refusal = _refused(_Answering({'f-1': _held(record, record)}), family_id='f-1', sample_id='s-1')
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert "record '21' twice for family 'f-1'" in refusal.details


def test_an_adapter_that_says_there_is_no_dataset_is_not_found() -> None:
    backend = _Answering(backend_mod.NoDatasetError('registry.internal.example holds no such project'))
    refusal = _refused(backend)
    assert (refusal.code, refusal.details) == (grpc.StatusCode.NOT_FOUND, _NO_DATASET)


def test_a_registry_that_gives_no_usable_answer_is_unavailable_and_its_detail_goes_to_the_log_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = _Answering(backend_mod.RegistryUnavailableError('registry.internal.example refused token abc123'))
    with caplog.at_level(logging.ERROR, logger=servicer.__name__):
        refusal = _refused(backend)
    assert refusal.code is grpc.StatusCode.UNAVAILABLE
    assert refusal.details == 'the sample registry gave no usable answer'
    assert 'registry.internal.example refused token abc123' in caplog.text
