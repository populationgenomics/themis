"""`ListFamilyFileLocations` over an in-process server as deployed: behind the gate, over the fixture registry."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import override

import grpc
import pytest

from themis.rpc import auth_pb2, sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import servicer
from themis.services.sample_metadata.tests import harness
from themis.testing import auth as auth_fixture

_OTHER_STORAGE = 'gs://example-ds-b'
_EMPTY = sample_metadata_pb2.ListFamilyFileLocationsResponse()


def _triples(response: sample_metadata_pb2.ListFamilyFileLocationsResponse) -> set[tuple[str, str, str]]:
    return {
        (file_set.file_set_id, file.storage_uri, file.guest_path)
        for file_set in response.file_sets
        for file in file_set.files
    }


def _file_set_ids(response: sample_metadata_pb2.ListFamilyFileLocationsResponse) -> list[str]:
    return [file_set.file_set_id for file_set in response.file_sets]


def _one_family(records: Sequence[object], samples: Sequence[str] = ('s-1', 's-2'), family_id: str = 'f-1') -> object:
    """A seed of the family under test with `samples`, beside a family `f-9` whose one sample is `s-9`."""
    families = {family_id: harness.family(*samples), 'f-9': harness.family('s-9')}
    return harness.seed({harness.PROJECT: harness.dataset(families, records)})


def _cram(record_id: str = '21', sample_id: str = 's-1') -> dict[str, object]:
    return harness.indexed(record_id, harness.ALIGNED_READS, [sample_id], f'cram/{record_id}.cram')


_GOOD_LOCATION = 'gs://example-ds-a/cram/a.cram'


def _located(file: str, index: str) -> object:
    """A seed whose one record has its file at `file` and its index at `index` in storage."""
    return _one_family([{**_cram(), 'files': {'file': file, 'index': index}}])


def test_the_worker_is_told_each_file_s_storage_location_and_guest_path() -> None:
    document = _one_family(
        [
            harness.indexed('21', harness.ALIGNED_READS, ['s-1'], 'cram/inst-0042.cram'),
            harness.indexed('41', harness.SV_CALLS, ['s-1', 's-2'], 'sv/fam-19.vcf.gz'),
            harness.tables('57', ['s-1', 's-2'], ['manifest.json', 'variants.parquet']),
        ]
    )
    assert _triples(harness.answered(document, harness.family_session('f-1'))) == {
        ('21', 'gs://example-ds-a/cram/inst-0042.cram', '/data/f-1/s-1/s-1.cram'),
        ('21', 'gs://example-ds-a/cram/inst-0042.cram.idx', '/data/f-1/s-1/s-1.cram.crai'),
        ('41', 'gs://example-ds-a/sv/fam-19.vcf.gz', '/data/f-1/sv-41.vcf.gz'),
        ('41', 'gs://example-ds-a/sv/fam-19.vcf.gz.idx', '/data/f-1/sv-41.vcf.gz.tbi'),
        ('57', 'gs://example-ds-a/tables/57/manifest.json', '/data/f-1/annotation-tables-57/manifest.json'),
        ('57', 'gs://example-ds-a/tables/57/variants.parquet', '/data/f-1/annotation-tables-57/variants.parquet'),
    }


def test_every_file_of_an_answer_has_a_guest_path_of_its_own() -> None:
    response = harness.answered(harness.toy_seed(), harness.family_session('f-7', 'f-8'))
    paths = [file.guest_path for file_set in response.file_sets for file in file_set.files]
    assert paths
    assert len(set(paths)) == len(paths)


def test_a_family_outside_the_scope_adds_nothing() -> None:
    response = harness.answered(harness.toy_seed(), harness.family_session('f-7'))
    file_set_ids = _file_set_ids(response)
    assert '21' in file_set_ids  # a CRAM of the family in scope
    assert '81' not in file_set_ids  # the CRAM of the family outside it
    paths = [file.guest_path for file_set in response.file_sets for file in file_set.files]
    assert paths
    assert all(path.startswith('/data/f-7/') for path in paths)


@pytest.mark.parametrize(
    ('scope', 'answered'),
    [(('f-7',), {'41'}), (('f-7', 'f-8'), {'41', '81'})],
    ids=['one-in-scope', 'both-in-scope'],
)
def test_a_record_made_from_two_families_is_no_family_s_file_set(scope: tuple[str, ...], answered: set[str]) -> None:
    file_set_ids = set(_file_set_ids(harness.answered(harness.toy_seed(), harness.family_session(*scope))))
    # `41` is made from two samples of `f-7` alone; `91` is made from one sample of each family.
    assert answered <= file_set_ids
    assert '91' not in file_set_ids


def test_each_file_of_annotation_tables_is_paired_with_the_guest_path_of_its_own_file_name() -> None:
    # No key is the stem of its file's name, and the Markdown file is registered under `notes`.
    objects = {
        'small_variants': 'tables/fam-19/variants.parquet',
        'the_manifest': 'tables/fam-19/manifest.json',
        'notes': 'tables/fam-19/tables.md',
        'manifest': 'elsewhere/sv.parquet',
    }
    document = _one_family([harness.keyed_tables('57', ['s-1'], objects)])
    response = harness.answered(document, harness.family_session('f-1'))
    assert {file.storage_uri: file.guest_path for file in response.file_sets[0].files} == {
        'gs://example-ds-a/tables/fam-19/variants.parquet': '/data/f-1/annotation-tables-57/variants.parquet',
        'gs://example-ds-a/tables/fam-19/manifest.json': '/data/f-1/annotation-tables-57/manifest.json',
        'gs://example-ds-a/tables/fam-19/tables.md': '/data/f-1/annotation-tables-57/tables.md',
        'gs://example-ds-a/elsewhere/sv.parquet': '/data/f-1/annotation-tables-57/sv.parquet',
    }


@pytest.mark.parametrize(
    'record',
    [
        pytest.param(harness.indexed('bad id', harness.SV_CALLS, ['s-1', 's-9'], 'sv/x.vcf.gz'), id='id'),
        pytest.param(harness.tables('70', ['s-1', 's-9'], ['variants.parquet']), id='no-manifest'),
        pytest.param(harness.tables('73', ['s-1', 's-9'], ['manifest.json', 'README']), id='file-name'),
        pytest.param(harness.indexed('71', harness.ALIGNED_READS, ['s-1', 's-9'], 'cram/x.cram'), id='two-samples'),
        pytest.param(
            {
                **harness.indexed('72', harness.CNV_CALLS, ['s-1', 's-9'], 'cnv/x.vcf.gz'),
                'files': {'file': 'x', 'index': 'y'},
            },
            id='storage-location',
        ),
    ],
)
def test_a_faulty_record_made_from_a_sample_outside_the_family_is_left_out_and_fails_nothing(record: object) -> None:
    # `s-9` is a sample of another family, so the record is out before any rule is checked.
    document = _one_family([_cram(), record])
    assert _file_set_ids(harness.answered(document, harness.family_session('f-1'))) == ['21']


def test_a_family_the_scope_lists_and_the_dataset_does_not_hold_adds_nothing() -> None:
    response = harness.answered(harness.toy_seed(), harness.family_session('f-8', 'f-404'))
    assert _file_set_ids(response) == ['81']


def test_a_scope_of_families_the_dataset_does_not_hold_is_answered_empty() -> None:
    assert harness.answered(harness.toy_seed(), harness.family_session('f-404')) == _EMPTY


def test_a_family_of_another_project_s_dataset_adds_nothing() -> None:
    other = harness.dataset(
        {'f-9': harness.family('s-911')},
        [harness.indexed('95', harness.ALIGNED_READS, ['s-911'], 'cram/b.cram', storage=_OTHER_STORAGE)],
    )
    document = harness.seed({harness.PROJECT: harness.toy_dataset(), 'ds-b': other})
    assert _file_set_ids(harness.answered(document, harness.family_session('f-8', 'f-9'))) == ['81']
    # The same family is answered in a session of its own Project, so the seed holds it.
    assert _file_set_ids(harness.answered(document, harness.family_session('f-9', project='ds-b'))) == ['95']


class _StatingProject(backend_mod.SampleMetadataBackend):
    """Answers every family asked about with one CRAM, stating that the family belongs to `project_id`."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        files = backend_mod.IndexedFile(file_uri='gs://example-ds-b/a.cram', index_uri='gs://example-ds-b/a.cram.crai')
        record = backend_mod.FileRecord(
            record_id='95', kind=sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, sample_ids=('s-911',), files=files
        )
        family = backend_mod.FamilyRecords(
            project_id=self._project_id, sample_ids=frozenset({'s-911'}), records=(record,)
        )
        return dict.fromkeys(family_ids, family)


def test_a_family_an_adapter_answers_from_another_project_is_dropped_like_one_the_registry_does_not_hold() -> None:
    session = harness.family_session('f-9')
    assert harness.list_locations(_StatingProject('ds-b'), session) == _EMPTY
    # The same adapter is answered once it states the session's Project, so the Project is what decides.
    answered = harness.list_locations(_StatingProject(harness.PROJECT), session)
    assert isinstance(answered, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert _file_set_ids(answered) == ['95']


class _Overanswering(backend_mod.SampleMetadataBackend):
    """Answers with a family nobody asked about, in the Project asked for."""

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        files = backend_mod.IndexedFile(file_uri='gs://example-ds-a/a.cram', index_uri='gs://example-ds-a/a.cram.crai')
        record = backend_mod.FileRecord(
            record_id='99', kind=sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, sample_ids=('s-999',), files=files
        )
        family = backend_mod.FamilyRecords(project_id=project_id, sample_ids=frozenset({'s-999'}), records=(record,))
        return {'f-999': family}


def test_a_family_the_port_answers_unasked_is_not_passed_on() -> None:
    assert harness.list_locations(_Overanswering(), harness.family_session('f-7')) == _EMPTY


class _Answering(backend_mod.SampleMetadataBackend):
    """Answers every call with the same families, whatever the port promises of an answer."""

    def __init__(self, families: dict[str, backend_mod.FamilyRecords]) -> None:
        self._families = families

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        return dict(self._families)


def _record(record_id: str, kind: sample_metadata_pb2.FileSetKind, *sample_ids: str) -> backend_mod.FileRecord:
    files = backend_mod.IndexedFile(file_uri=_GOOD_LOCATION, index_uri=f'{_GOOD_LOCATION}.crai')
    return backend_mod.FileRecord(record_id=record_id, kind=kind, sample_ids=sample_ids, files=files)


def _held(*records: backend_mod.FileRecord, sample_ids: Sequence[str] = ('s-1',)) -> backend_mod.FamilyRecords:
    return backend_mod.FamilyRecords(project_id=harness.PROJECT, sample_ids=frozenset(sample_ids), records=records)


@pytest.mark.parametrize(
    'kind',
    [sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS],
    ids=['a-per-sample-kind', 'a-family-level-kind'],
)
def test_a_record_an_adapter_answers_twice_for_one_family_is_internal_and_no_fault_of_the_registry(
    kind: sample_metadata_pb2.FileSetKind,
) -> None:
    record = _record('41', kind, 's-1')
    refusal = harness.list_locations(_Answering({'f-1': _held(record, record)}), harness.family_session('f-1'))
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert "record '41' twice" in refusal.details
    # Answered once, the same record is a file set, so the repetition is what is refused.
    once = harness.list_locations(_Answering({'f-1': _held(record)}), harness.family_session('f-1'))
    assert isinstance(once, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert _file_set_ids(once) == ['41']


def test_a_record_answered_twice_under_an_id_that_is_not_path_safe_is_not_named_by_it() -> None:
    record = _record('4/1', sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS, 's-1')
    refusal = harness.list_locations(_Answering({'f-1': _held(record, record)}), harness.family_session('f-1'))
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert '4/1' not in refusal.details


def test_a_sample_an_adapter_answers_for_two_families_of_the_scope_is_internal() -> None:
    families = {'f-1': _held(sample_ids=['s-1', 's-2']), 'f-2': _held(sample_ids=['s-2', 's-3'])}
    refusal = harness.list_locations(_Answering(families), harness.family_session('f-1', 'f-2'))
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert "family 'f-1'" in refusal.details
    assert "family 'f-2'" in refusal.details
    # The second family outside the scope, the answer is no longer about two of the scope's families.
    assert harness.list_locations(_Answering(families), harness.family_session('f-1')) == _EMPTY


def test_a_family_dropped_for_its_project_breaks_no_promise_of_the_port() -> None:
    # A family of another Project has no effect on the status, whatever its answer holds.
    record = _record('41', sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, 's-1')
    elsewhere = backend_mod.FamilyRecords(project_id='ds-b', sample_ids=frozenset({'s-1'}), records=(record, record))
    families = {'f-1': _held(record), 'f-2': elsewhere}
    response = harness.list_locations(_Answering(families), harness.family_session('f-1', 'f-2'))
    assert isinstance(response, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert _file_set_ids(response) == ['41']


@pytest.mark.parametrize(
    ('metadata', 'code'),
    [
        pytest.param(harness.AGENT, grpc.StatusCode.PERMISSION_DENIED, id='the-agent-through-the-hatch'),
        pytest.param(harness.WEB, grpc.StatusCode.PERMISSION_DENIED, id='the-web-tier'),
        pytest.param(harness.WEB_IN_SESSION, grpc.StatusCode.PERMISSION_DENIED, id='the-web-tier-in-a-session'),
        pytest.param(
            harness.WORKER_UNRESOLVED_SESSION,
            grpc.StatusCode.PERMISSION_DENIED,
            id='the-worker-unresolved-session',
        ),
        pytest.param((), grpc.StatusCode.UNAUTHENTICATED, id='no-caller'),
    ],
)
def test_only_the_worker_calling_as_itself_in_its_session_is_admitted(
    metadata: auth_fixture.Metadata, code: grpc.StatusCode
) -> None:
    assert harness.refused(harness.toy_seed(), harness.family_session('f-7'), metadata).code is code


def test_an_admitted_call_that_names_no_session_is_invalid_argument() -> None:
    # Only the operator's account is admitted without a session.
    refusal = harness.refused(harness.toy_seed(), harness.family_session('f-7'), harness.OPERATOR)
    assert refusal.code is grpc.StatusCode.INVALID_ARGUMENT


def test_the_operator_s_account_is_answered_for_the_session_it_names() -> None:
    response = harness.answered(harness.toy_seed(), harness.family_session('f-8'), harness.OPERATOR_IN_SESSION)
    assert _file_set_ids(response) == ['81']


@pytest.mark.parametrize(
    ('session', 'stated'),
    [
        pytest.param(harness.scopeless_session(), 'states no data scope', id='no-scope-stated'),
        pytest.param(harness.projectless_session(), 'states no Project', id='no-project'),
        # The auth service refuses a stored data scope of each form below as a malformed record
        # (`session.validate_data_scope`), and the fixture authorizer refuses one in its seed. So each reaches
        # this service only from an auth service that broke its contract.
        pytest.param(harness.family_session('f-8', 'f-8'), 'lists a family twice', id='a-family-listed-twice'),
        pytest.param(harness.family_session('f-8', 'f 7'), 'not path-safe', id='a-family-id-that-is-not-path-safe'),
    ],
)
def test_a_session_that_breaks_an_invariant_is_internal_and_says_which(
    session: auth_pb2.SessionContext, stated: str
) -> None:
    refusal = harness.refused(harness.toy_seed(), session)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert stated in refusal.details


@pytest.mark.parametrize(
    ('document', 'named', 'withheld'),
    [
        pytest.param(
            _one_family([_cram('21'), _cram('29')]),
            ["'s-1'", harness.ALIGNED_READS, "'21'", "'29'"],
            None,
            id='two-active-sets-of-a-per-sample-kind',
        ),
        pytest.param(
            _one_family([harness.indexed('21', harness.GENOME_VCF, ['s-1', 's-2'], 'gvcf/a.g.vcf.gz')]),
            ["'21'", harness.GENOME_VCF, '2 samples'],
            None,
            id='a-per-sample-kind-made-from-two-samples',
        ),
        pytest.param(
            _one_family([harness.indexed('4 1', harness.SV_CALLS, ['s-1'], 'sv/a.vcf.gz')]),
            ["'f-1'", harness.SV_CALLS, 'has an id that is not path-safe'],
            '4 1',
            id='a-record-id-that-is-not-path-safe',
        ),
        pytest.param(
            _one_family([harness.indexed('4/1', harness.ALIGNED_READS, ['s-1'], 'cram/a.cram')]),
            ["'f-1'", harness.ALIGNED_READS, 'has an id that is not path-safe'],
            '4/1',
            id='a-record-id-that-is-not-path-safe-of-a-kind-named-by-sample',
        ),
        pytest.param(
            _one_family([_cram('21', 's/1')], samples=['s/1']),
            ["'21'", harness.ALIGNED_READS, 'a sample it was made from'],
            's/1',
            id='a-sample-id-that-is-not-path-safe',
        ),
        pytest.param(
            _one_family(
                [harness.indexed('41', harness.SV_CALLS, ['s-1', 's/2'], 'sv/a.vcf.gz')], samples=['s-1', 's/2']
            ),
            ["'41'", harness.SV_CALLS, 'a sample it was made from'],
            's/2',
            id='a-sample-id-that-is-not-path-safe-in-a-family-level-set',
        ),
        pytest.param(
            _one_family([harness.tables('57', ['s-1', 's 2'], ['manifest.json'])], samples=['s-1', 's 2']),
            ["'57'", harness.TABLES, 'a sample it was made from'],
            's 2',
            id='a-sample-id-that-is-not-path-safe-in-a-set-of-tables',
        ),
        pytest.param(
            _one_family(
                [
                    harness.keyed_tables(
                        '57', ['s-1'], {'manifest': 'tables/manifest.json', 'notes': 'tables/Tables v2.md'}
                    )
                ]
            ),
            ["'57'", "the file under the key 'notes'", 'file name'],
            'Tables v2',
            id='a-file-of-tables-whose-name-is-no-file-name',
        ),
        pytest.param(
            _one_family(
                [harness.keyed_tables('57', ['s-1'], {'manifest': 'tables/manifest.json', '../refer ence': 'tables/'})]
            ),
            ["'57'", 'the file under a key that is not path-safe', 'file name'],
            'refer ence',
            id='a-file-of-tables-with-no-file-name-under-a-key-that-is-not-path-safe',
        ),
        pytest.param(
            _one_family(
                [
                    harness.keyed_tables(
                        '57',
                        ['s-1'],
                        {
                            'manifest': 'tables/manifest.json',
                            'first': 'run-1/variants.parquet',
                            'second': 'run-2/variants.parquet',
                        },
                    )
                ]
            ),
            ["'57'", "'first'", "'second'", 'same file name'],
            'variants.parquet',
            id='two-files-of-tables-with-one-file-name',
        ),
        pytest.param(
            _one_family([harness.tables('57', ['s-1'], ['variants.parquet', 'transcripts.parquet'])]),
            ["'57'", "'manifest.json'"],
            None,
            id='tables-with-no-manifest',
        ),
        pytest.param(
            _one_family(
                [harness.keyed_tables('57', ['s-1'], {'manifest': 'tables/index.json', 'variants': 'tables/v.parquet'})]
            ),
            ["'57'", "'manifest.json'"],
            None,
            id='tables-whose-manifest-key-holds-a-file-of-another-name',
        ),
        pytest.param(
            _one_family(
                [harness.tables('57', ['s-1'], ['manifest.json', *(f't{index}.parquet' for index in range(16))])]
            ),
            ["'57'", '17 files'],
            None,
            id='tables-of-more-files-than-a-file-set-holds',
        ),
        pytest.param(
            _one_family([harness.indexed('41', harness.SV_CALLS, ['s-1', 's-1'], 'sv/a.vcf.gz')]),
            ["'41'", 'more than once'],
            None,
            id='a-sample-listed-twice',
        ),
        pytest.param(
            _one_family(
                [harness.tables('57', [f'm-{index}' for index in range(65)], ['manifest.json'])],
                samples=[f'm-{index}' for index in range(65)],
            ),
            ["'57'", '65 samples'],
            None,
            id='a-file-set-of-more-samples-than-the-contract-allows',
        ),
        pytest.param(
            _one_family([harness.tables(str(index), ['s-1'], ['manifest.json']) for index in range(129)]),
            ["'f-1'", '129 file sets'],
            None,
            id='a-family-of-more-file-sets-than-the-contract-allows',
        ),
    ],
)
def test_a_fault_in_the_registry_s_records_is_failed_precondition_and_names_what_is_at_fault(
    document: object, named: list[str], withheld: str | None
) -> None:
    refusal = harness.refused(document, harness.family_session('f-1'))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    for name in named:
        assert name in refusal.details
    # A value that failed its check is not repeated, and no fault names a storage location.
    if withheld is not None:
        assert withheld not in refusal.details
    assert 'example-ds-a' not in refusal.details


class _Unasked(backend_mod.SampleMetadataBackend):
    """Fails the test when the registry is asked which files a scope's families have."""

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise AssertionError('the registry is asked about no family of such a scope')


def test_the_empty_scope_is_answered_with_no_file_set_and_the_registry_is_not_asked() -> None:
    response = harness.list_locations(_Unasked(), harness.empty_scope_session())
    assert response == _EMPTY


def test_a_scope_the_auth_service_may_not_state_is_refused_before_the_registry_is_asked_and_repeats_no_id() -> None:
    refusal = harness.list_locations(_Unasked(), harness.family_session('f 1'))
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert 'f 1' not in refusal.details


def test_a_fault_in_a_later_family_of_the_scope_fails_the_call_though_the_first_is_clean() -> None:
    families = {'f-ok': harness.family('s-1'), 'f-bad': harness.family('s-2')}
    records = [_cram('21', 's-1'), harness.tables('57', ['s-2'], ['variants.parquet'])]
    document = harness.seed({harness.PROJECT: harness.dataset(families, records)})
    assert _file_set_ids(harness.answered(document, harness.family_session('f-ok'))) == ['21']
    refusal = harness.refused(document, harness.family_session('f-ok', 'f-bad'))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert "'f-bad'" in refusal.details


def test_an_id_of_any_length_that_is_not_path_safe_stays_out_of_the_status() -> None:
    # A status over the transport's metadata limit is dropped whole and arrives as RESOURCE_EXHAUSTED.
    document = _one_family([harness.indexed('x' * 100_000, harness.SV_CALLS, ['s-1'], 'sv/a.vcf.gz')])
    refusal = harness.refused(document, harness.family_session('f-1'))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert 'xxx' not in refusal.details


@pytest.mark.parametrize(
    'location',
    [
        pytest.param('', id='empty'),
        pytest.param('exome/cram/a.cram', id='no-scheme'),
        pytest.param('/mnt/ds-a/cram/a.cram', id='a-local-path'),
        pytest.param('gs://example-ds-a', id='no-object'),
        pytest.param('gs://example-ds-a/', id='an-empty-object-name'),
        pytest.param('gs:///cram/a.cram', id='no-storage-name'),
        pytest.param('://example-ds-a/cram/a.cram', id='an-empty-scheme'),
        pytest.param('gs:example-ds-a/cram/a.cram', id='no-authority-separator'),
        pytest.param('1s://example-ds-a/cram/a.cram', id='a-scheme-that-starts-with-a-digit'),
        pytest.param('gs://example-ds-a/\udc80', id='not-encodable'),
    ],
)
@pytest.mark.parametrize('faulty', ['file', 'index'])
def test_a_storage_location_that_is_not_of_the_contract_s_form_is_a_fault_that_does_not_repeat_it(
    location: str, faulty: str
) -> None:
    # The other file of the set lies at a good location, so each file is checked on its own.
    document = _located(**{'file': _GOOD_LOCATION, 'index': _GOOD_LOCATION, faulty: location})
    refusal = harness.refused(document, harness.family_session('f-1'))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert "'21'" in refusal.details
    assert 'example-ds-a' not in refusal.details
    assert '/mnt' not in refusal.details


@pytest.mark.parametrize('character', ['a', 'é'], ids=['ascii', 'two-byte'])
def test_a_storage_location_of_512_bytes_is_answered_and_one_of_513_is_a_fault(character: str) -> None:
    prefix = 'gs://example-ds-a/'
    longest = prefix + character * ((512 - len(prefix)) // len(character.encode()))
    assert len(longest.encode()) == 512
    response = harness.answered(_located(longest, longest), harness.family_session('f-1'))
    assert {file.storage_uri for file in response.file_sets[0].files} == {longest}
    refusal = harness.refused(_located(f'{longest}a', _GOOD_LOCATION), harness.family_session('f-1'))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION


def test_an_object_name_is_taken_verbatim() -> None:
    location = 'gs://example-ds-a/dir with space/a?b#c%20/..//\n.cram'
    response = harness.answered(_located(location, location), harness.family_session('f-1'))
    assert {file.storage_uri for file in response.file_sets[0].files} == {location}


def _families_of_tables(file_counts: Sequence[Sequence[int]]) -> tuple[object, list[str]]:
    """A seed of one family for each entry of `file_counts`, with a set of annotation tables of each size in it."""
    families: dict[str, object] = {}
    records: list[object] = []
    for f, counts in enumerate(file_counts):
        families[f'f-{f}'] = harness.family(f's-{f}')
        for r, count in enumerate(counts):
            names = ['manifest.json', *(f't{index}.parquet' for index in range(count - 1))]
            records.append(harness.tables(f'{f}-{r}', [f's-{f}'], names))
    return harness.seed({harness.PROJECT: harness.dataset(families, records)}), list(families)


# 128 file sets of 16 files each, the most the contract allows one family: 2048 files.
_FULL_FAMILY = [16] * 128


def test_a_scope_of_2048_files_is_answered_whole() -> None:
    document, family_ids = _families_of_tables([_FULL_FAMILY])
    response = harness.answered(document, harness.family_session(*family_ids))
    assert sum(len(file_set.files) for file_set in response.file_sets) == 2048


def test_a_scope_of_2049_files_is_failed_precondition_and_never_answered_in_part() -> None:
    document, family_ids = _families_of_tables([_FULL_FAMILY, [1]])
    refusal = harness.refused(document, harness.family_session(*family_ids))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert '2049 files' in refusal.details


def test_a_project_the_registry_holds_no_dataset_for_is_unavailable() -> None:
    refusal = harness.refused(harness.toy_seed(), harness.family_session('f-7', project='ds-unseeded'))
    assert refusal.code is grpc.StatusCode.UNAVAILABLE


class _Unreachable(backend_mod.SampleMetadataBackend):
    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise backend_mod.RegistryUnavailableError('registry.internal.example refused token abc123')


def test_a_registry_that_gives_no_usable_answer_is_unavailable_and_its_detail_goes_to_the_log_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger=servicer.__name__):
        refusal = harness.list_locations(_Unreachable(), harness.family_session('f-7'))
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.UNAVAILABLE
    assert refusal.details == 'the sample registry gave no usable answer'
    assert 'registry.internal.example refused token abc123' in caplog.text
