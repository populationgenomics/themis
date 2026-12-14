"""The Metamist adapter over a stand-in for Metamist's GraphQL endpoint, and the service over the adapter."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Callable, Sequence
from typing import override

import anyio
import google.auth.exceptions
import graphql
import grpc
import httpx2
import pytest
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.family_data import naming_template
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import metamist
from themis.services.sample_metadata.tests import harness
from themis.services.sample_metadata.tests import metamist_fake as fake

_CRAM = f'{fake.STORAGE}/cram/inst-0042.cram'

# Each analysis type that is a kind: the record as Metamist holds it, and the kind and index the port is answered.
_INDEXED_TYPES = [
    pytest.param('cram', {}, sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, '.crai', id='cram'),
    pytest.param('gvcf', {}, sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF, '.tbi', id='gvcf'),
    pytest.param(
        'vcf',
        {'variant_type': 'tr'},
        sample_metadata_pb2.FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS,
        '.tbi',
        id='repeats-vcf',
    ),
    pytest.param('sv', {}, sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS, '.tbi', id='sv'),
    pytest.param('cnv', {}, sample_metadata_pb2.FILE_SET_KIND_COPY_NUMBER_CALLS, '.tbi', id='cnv'),
]
_TABLES_TYPE = 'family-annotation-tables'
# How long a listener of a test waits for the connection the code under test is to open.
_ACCEPT_TIMEOUT_SECONDS = 5.0


def _registry(*families: fake.Node) -> fake.Registry:
    return fake.Registry(families={fake.REGISTRY_PROJECT: list(families)})


def _one_family(*groups: fake.Node, family_id: int = 7) -> fake.Registry:
    """A registry whose project holds one family, of one participant with `groups`."""
    return _registry(fake.family(family_id, fake.participant(*groups)))


def _cram(record_id: int, group_id: str, **fields: object) -> fake.Node:
    return {**fake.analysis(record_id, 'cram', [group_id], output=f'{fake.STORAGE}/cram/{record_id}.cram'), **fields}


async def _ask(
    url: str,
    family_ids: Sequence[str],
    *,
    project_id: str = fake.PROJECT,
    template: str = fake.TEMPLATE,
    authorization: Callable[[], str] = lambda: fake.AUTHORIZATION,
    timeout_seconds: float = 10.0,
) -> dict[str, backend_mod.FamilyRecords]:
    """One call of the adapter pointed at `url`."""
    async with fake.backend(
        url, template=template, authorization=authorization, timeout_seconds=timeout_seconds
    ) as backend:
        return await backend.list_family_file_locations(project_id, family_ids)


def _held(registry: fake.Registry, *family_ids: str) -> dict[str, backend_mod.FamilyRecords]:
    """What the adapter answers for `family_ids` in Project `ds-a`, asked of `registry`."""
    with fake.serving(registry) as url:
        return asyncio.run(_ask(url, family_ids))


def _unavailable(
    registry: fake.Registry,
    *,
    authorization: Callable[[], str] = lambda: fake.AUTHORIZATION,
    timeout_seconds: float = 10.0,
) -> backend_mod.RegistryUnavailableError:
    """The error of a call for family `7` asked of `registry`; an answer fails the test."""
    with fake.serving(registry) as url, pytest.raises(backend_mod.RegistryUnavailableError) as raised:
        asyncio.run(_ask(url, ['7'], authorization=authorization, timeout_seconds=timeout_seconds))
    return raised.value


def _discloses_nothing(error: BaseException) -> bool:
    """Whether neither the error nor anything it would be logged with names a location or the token."""
    texts = []
    link: BaseException | None = error
    while link is not None:
        texts.append(str(link))
        link = link.__cause__ or (None if link.__suppress_context__ else link.__context__)
    return not any('gs://' in text or fake.TOKEN in text for text in texts)


def test_the_query_is_valid_against_the_schema_the_registry_s_client_bundles() -> None:
    assert graphql.validate(fake.SCHEMA, graphql.parse(metamist.QUERY)) == []


def test_the_schema_refuses_a_query_that_selects_a_field_it_does_not_hold() -> None:
    selecting_more = metamist.QUERY.replace('archived', 'archived noSuchField', 1)
    assert selecting_more != metamist.QUERY
    assert [error.message for error in graphql.validate(fake.SCHEMA, graphql.parse(selecting_more))] == [
        "Cannot query field 'noSuchField' on type 'GraphQLSequencingGroup'."
    ]


def test_the_query_is_sent_as_it_is_written() -> None:
    registry = _registry(fake.family(7))
    _held(registry, '7')
    assert [request.query for request in registry.received] == [metamist.QUERY]


@pytest.mark.parametrize(('analysis_type', 'meta', 'kind', 'index_suffix'), _INDEXED_TYPES)
def test_a_record_of_one_output_is_answered_as_its_kind_with_the_index_beside_the_file(
    analysis_type: str, meta: dict[str, object], kind: sample_metadata_pb2.FileSetKind, index_suffix: str
) -> None:
    location = f'{fake.STORAGE}/out/inst-0042.dat'
    record = fake.analysis(41, analysis_type, ['SG711'], output=location, meta=meta)
    held = _held(_one_family(fake.sequencing_group('SG711', record)), '7')
    assert held['7'].records == (
        backend_mod.FileRecord(
            record_id='41',
            kind=kind,
            sample_ids=('SG711',),
            files=backend_mod.IndexedFile(file_uri=location, index_uri=location + index_suffix),
        ),
    )


_CRAI_BESIDE = f'{_CRAM}.crai'
_CRAI_ELSEWHERE = f'{fake.STORAGE}/index/inst-0042.crai'
_INDEX_ELSEWHERE = fake.file_object(_CRAI_ELSEWHERE)
_CHECKSUM = fake.file_object(f'{_CRAM}.md5')


def _nested(levels: int, leaf: object) -> object:
    """`leaf` under `levels` keys, each inside the one before."""
    node = leaf
    for _ in range(levels):
        node = {'key': node}
    return node


@pytest.mark.parametrize(
    ('output', 'outputs', 'index'),
    [
        pytest.param(_CRAM, fake.file_object(_CRAM), f'{_CRAM}.crai', id='registered-as-a-string'),
        pytest.param('', {'cram': fake.file_object(_CRAM)}, f'{_CRAM}.crai', id='a-file-object-under-a-key'),
        pytest.param('', fake.file_object(_CRAM), f'{_CRAM}.crai', id='a-file-object-at-the-root'),
        pytest.param('', {'cram': {'filtered': fake.file_object(_CRAM)}}, f'{_CRAM}.crai', id='under-nested-keys'),
        pytest.param(
            '',
            {'cram': fake.file_object(_CRAM, md5=_CHECKSUM, crai=fake.file_object(_CRAI_ELSEWHERE))},
            _CRAI_ELSEWHERE,
            id='with-its-index-registered',
        ),
        pytest.param(
            '',
            fake.file_object(_CRAM, index=fake.file_object(_CRAI_ELSEWHERE)),
            _CRAI_ELSEWHERE,
            id='at-the-root-with-its-index-registered',
        ),
        pytest.param(
            '',
            {'cram': fake.file_object(_CRAM, md5=_CHECKSUM)},
            f'{_CRAM}.crai',
            id='with-secondary-files-and-no-index-among-them',
        ),
        pytest.param(
            '',
            {'cram': fake.file_object(_CRAM, a=fake.file_object(_CRAI_ELSEWHERE), b=fake.file_object(_CRAI_BESIDE))},
            '',
            id='with-two-indexes-registered',
        ),
        pytest.param(
            '',
            # A secondary file registered under the key `cram.crai` reads back one object deeper.
            {'cram': {**fake.file_object(_CRAM), 'secondary_files': {'cram': {'crai': _INDEX_ELSEWHERE}}}},
            _CRAI_ELSEWHERE,
            id='with-its-index-under-a-dotted-key',
        ),
        pytest.param('', _nested(10, fake.file_object(_CRAM)), f'{_CRAM}.crai', id='ten-keys-deep'),
    ],
)
def test_the_one_file_of_a_record_is_located_in_each_form_metamist_holds_it(
    output: str, outputs: object, index: str
) -> None:
    record = fake.analysis(11, 'cram', ['SG711'], output=output, outputs=outputs)
    (answered,) = _held(_one_family(fake.sequencing_group('SG711', record)), '7')['7'].records
    assert answered.files == backend_mod.IndexedFile(file_uri=_CRAM, index_uri=index)


_LOG = f'{fake.STORAGE}/logs/inst-0042.log'


@pytest.mark.parametrize(
    ('output', 'outputs'),
    [
        # Registered as `{'cram': {'basename': …}, 'log': '<location>'}`: Metamist merges the string's file
        # into the root, beside the key, and `output` is the string's location or empty by the rows' order.
        pytest.param(_LOG, {**fake.file_object(_LOG), 'cram': fake.file_object(_CRAM)}, id='a-string-beside-a-key'),
        pytest.param('', {**fake.file_object(_LOG), 'cram': fake.file_object(_CRAM)}, id='a-key-beside-a-string'),
        pytest.param('', {'cram': fake.file_object(_CRAM), 'report': fake.file_object(_LOG)}, id='two-keys'),
        pytest.param('', {'cram': [fake.file_object(_CRAM), fake.file_object(_LOG)]}, id='a-list-of-two'),
        # Registered as `{'cram': '<cram>', 'crai': '<crai>'}`: of plain strings Metamist keeps the last alone.
        pytest.param(_CRAI_BESIDE, fake.file_object(_CRAI_BESIDE), id='the-index-alone-as-a-string'),
        pytest.param('', {'cram': fake.file_object(_CRAI_BESIDE)}, id='the-index-alone-under-a-key'),
        pytest.param(_LOG, fake.file_object(_CRAM), id='an-output-that-is-not-the-file-object'),
        pytest.param('', {}, id='nothing-registered'),
        pytest.param(None, None, id='null-output-and-outputs'),
        pytest.param('', {'cram': {'secondary_files': {'crai': _INDEX_ELSEWHERE}}}, id='a-secondary-file-alone'),
        pytest.param('', {'cram': fake.file_object('')}, id='a-file-object-with-an-empty-path'),
    ],
)
def test_a_record_that_does_not_register_exactly_one_file_has_no_location(output: str | None, outputs: object) -> None:
    record = {**fake.analysis(11, 'cram', ['SG711']), 'output': output, 'outputs': outputs}
    (answered,) = _held(_one_family(fake.sequencing_group('SG711', record)), '7')['7'].records
    assert answered.files == backend_mod.IndexedFile(file_uri='', index_uri='')


def test_outputs_nested_deeper_than_the_adapter_reads_are_a_malformed_answer() -> None:
    record = fake.analysis(11, 'cram', ['SG711'], outputs=_nested(40, fake.file_object(_CRAM)))
    error = _unavailable(_one_family(fake.sequencing_group('SG711', record)))
    assert str(error) == (
        "the registry's answer is malformed: the outputs of an analysis are nested deeper than 16 levels"
    )


def test_secondary_files_nested_deeper_than_the_adapter_reads_are_a_malformed_answer() -> None:
    deep = {**fake.file_object(_CRAM), 'secondary_files': _nested(40, _INDEX_ELSEWHERE)}
    record = fake.analysis(11, 'cram', ['SG711'], outputs={'cram': deep})
    error = _unavailable(_one_family(fake.sequencing_group('SG711', record)))
    assert 'nested deeper than 16 levels' in str(error)


def test_an_answer_nested_too_deep_to_parse_is_the_port_s_error() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, b'{"data": ' + b'[' * 200_000 + b']' * 200_000 + b'}')
    assert str(_unavailable(registry)) == "the registry's answer is not a GraphQL result"


def test_a_set_of_annotation_tables_is_answered_with_each_file_under_its_own_key() -> None:
    outputs = {
        'manifest': fake.file_object(f'{fake.STORAGE}/tables/fam-19/manifest.json'),
        'variants': fake.file_object(f'{fake.STORAGE}/tables/fam-19/variants.parquet'),
        'a_table_themis_has_never_seen': fake.file_object(f'{fake.STORAGE}/tables/fam-19/new.parquet'),
    }
    # A record of keyed outputs reads back with an empty single output.
    record = fake.analysis(57, _TABLES_TYPE, ['SG711', 'SG721'], outputs=outputs)
    held = _held(_one_family(fake.sequencing_group('SG711', record), fake.sequencing_group('SG721', record)), '7')
    assert held['7'].records == (
        backend_mod.FileRecord(
            record_id='57',
            kind=sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES,
            sample_ids=('SG711', 'SG721'),
            files=backend_mod.TableFiles(
                uri_by_key={
                    'manifest': f'{fake.STORAGE}/tables/fam-19/manifest.json',
                    'variants': f'{fake.STORAGE}/tables/fam-19/variants.parquet',
                    'a_table_themis_has_never_seen': f'{fake.STORAGE}/tables/fam-19/new.parquet',
                }
            ),
        ),
    )


def test_the_registry_is_asked_for_exactly_the_types_that_are_a_kind() -> None:
    registry = _one_family(fake.sequencing_group('SG711'))
    _held(registry, '7')
    (request,) = registry.received
    mapped = {str(param.values[0]) for param in _INDEXED_TYPES} | {_TABLES_TYPE}
    assert request.variables['types'] == sorted(mapped)


@pytest.mark.parametrize(
    'record',
    [
        pytest.param(fake.analysis(41, 'vcf', ['SG711'], output=_CRAM), id='vcf-of-no-variant-type'),
        pytest.param(
            fake.analysis(41, 'vcf', ['SG711'], output=_CRAM, meta={'variant_type': 'snv'}), id='vcf-of-another-type'
        ),
        pytest.param(fake.analysis(41, 'mito-joint-call', ['SG711'], output=_CRAM), id='type-with-no-kind'),
        pytest.param(fake.analysis(41, 'CRAM', ['SG711'], output=_CRAM), id='another-spelling'),
    ],
)
def test_a_record_whose_type_maps_to_no_kind_is_no_file_record(record: fake.Node) -> None:
    held = _held(_one_family(fake.sequencing_group('SG711', record)), '7')
    assert held['7'] == backend_mod.FamilyRecords(project_id=fake.PROJECT, sample_ids=frozenset({'SG711'}), records=())


@pytest.mark.parametrize(
    'fields',
    [
        pytest.param({'active': False}, id='inactive'),
        pytest.param({'active': None}, id='no-active-flag'),
        pytest.param({'status': 'IN_PROGRESS'}, id='in-progress'),
        pytest.param({'status': 'FAILED'}, id='failed'),
        pytest.param({'project': {'name': 'ds-b-test'}}, id='registered-in-another-registry-project'),
    ],
)
def test_only_a_completed_active_record_of_the_family_s_registry_project_is_answered(
    fields: dict[str, object],
) -> None:
    registry = _one_family(fake.sequencing_group('SG711', _cram(11, 'SG711'), _cram(12, 'SG711', **fields)))
    assert [record.record_id for record in _held(registry, '7')['7'].records] == ['11']


def test_a_family_s_samples_are_its_members_sequencing_groups_that_are_not_archived() -> None:
    trio_tables = fake.analysis(
        57,
        _TABLES_TYPE,
        ['SG711', 'SG700', 'SG721'],
        outputs={'manifest': fake.file_object(f'{fake.STORAGE}/tables/manifest.json')},
    )
    registry = _registry(
        fake.family(
            7,
            # The child was sequenced twice, and the earlier sequencing group is archived.
            fake.participant(
                fake.sequencing_group('SG700', _cram(10, 'SG700'), trio_tables, archived=True),
                fake.sequencing_group('SG711', _cram(11, 'SG711'), trio_tables),
            ),
            fake.participant(fake.sequencing_group('SG721', trio_tables)),
            fake.participant(),  # never sequenced
        )
    )
    held = _held(registry, '7')['7']
    assert held.sample_ids == frozenset({'SG711', 'SG721'})
    # The archived group's CRAM is reached through no sample. The tables are, and they list every group they cover.
    assert {record.record_id: record.sample_ids for record in held.records} == {
        '11': ('SG711',),
        '57': ('SG711', 'SG700', 'SG721'),
    }


def test_the_sequencing_groups_of_an_inactive_specimen_are_no_samples() -> None:
    withdrawn = fake.specimen(fake.sequencing_group('SG700', _cram(10, 'SG700')), active=False)
    current = fake.specimen(fake.sequencing_group('SG711', _cram(11, 'SG711')))
    held = _held(_registry(fake.family(7, {'samples': [withdrawn, current]})), '7')['7']
    assert held.sample_ids == frozenset({'SG711'})
    assert [record.record_id for record in held.records] == ['11']


def test_a_family_whose_sequencing_groups_are_all_archived_has_no_samples_and_no_records() -> None:
    registry = _one_family(fake.sequencing_group('SG700', _cram(10, 'SG700'), archived=True))
    assert _held(registry, '7') == {
        '7': backend_mod.FamilyRecords(project_id=fake.PROJECT, sample_ids=frozenset(), records=())
    }


def test_a_record_the_registry_answers_under_each_of_its_samples_is_answered_once() -> None:
    calls = fake.analysis(41, 'sv', ['SG712', 'SG721'], output=f'{fake.STORAGE}/sv/fam-19.vcf.gz')
    registry = _registry(
        fake.family(
            7,
            fake.participant(fake.sequencing_group('SG712', calls)),
            fake.participant(fake.sequencing_group('SG721', calls)),
        )
    )
    (record,) = _held(registry, '7')['7'].records
    assert (record.record_id, record.sample_ids) == ('41', ('SG712', 'SG721'))


def test_an_answer_with_two_records_that_differ_under_one_id_is_unavailable() -> None:
    registry = _registry(
        fake.family(
            7,
            fake.participant(fake.sequencing_group('SG712', _cram(21, 'SG712'))),
            fake.participant(fake.sequencing_group('SG721', _cram(21, 'SG721'))),
        )
    )
    error = _unavailable(registry)
    assert str(error) == "the registry's answer is malformed: two analyses that differ share one id"


def test_two_active_records_of_one_kind_for_one_sample_are_both_passed_on() -> None:
    registry = _one_family(fake.sequencing_group('SG711', _cram(11, 'SG711'), _cram(12, 'SG711')))
    assert [record.record_id for record in _held(registry, '7')['7'].records] == ['11', '12']


@pytest.mark.parametrize(
    ('record', 'files'),
    [
        pytest.param(
            fake.analysis(
                57,
                _TABLES_TYPE,
                ['SG711'],
                outputs={
                    'manifest': fake.file_object(_CRAM),
                    'nested': {'deeper': fake.file_object(_CRAM)},
                    'text': 'x',
                },
            ),
            backend_mod.TableFiles(uri_by_key={'manifest': _CRAM, 'nested': '', 'text': ''}),
            id='keys-that-hold-no-file',
        ),
        pytest.param(
            fake.analysis(57, _TABLES_TYPE, ['SG711'], output=_CRAM),
            backend_mod.TableFiles(uri_by_key={}),
            id='tables-registered-as-one-string',
        ),
        pytest.param(
            fake.analysis(57, _TABLES_TYPE, ['SG711']),
            backend_mod.TableFiles(uri_by_key={}),
            id='tables-with-nothing-registered',
        ),
    ],
)
def test_a_table_set_that_registers_no_file_under_a_key_is_passed_on_with_an_empty_location_there(
    record: fake.Node, files: backend_mod.IndexedFile | backend_mod.TableFiles
) -> None:
    (answered,) = _held(_one_family(fake.sequencing_group('SG711', record)), '7')['7'].records
    assert answered.files == files


def test_a_scope_of_several_families_is_one_request() -> None:
    registry = _registry(
        fake.family(7, fake.participant(fake.sequencing_group('SG711', _cram(11, 'SG711')))),
        fake.family(8, fake.participant(fake.sequencing_group('SG811', _cram(81, 'SG811')))),
        fake.family(9, fake.participant()),
    )
    held = _held(registry, '8', '7', '9', '7')
    assert {family_id: family.sample_ids for family_id, family in held.items()} == {
        '7': frozenset({'SG711'}),
        '8': frozenset({'SG811'}),
        '9': frozenset(),
    }
    assert [record.record_id for record in held['8'].records] == ['81']
    (request,) = registry.received
    assert request.variables['familyIds'] == [7, 8, 9]


def test_the_registry_project_asked_is_the_one_the_template_yields_for_the_project() -> None:
    registry = fake.Registry(families={'site-ds-c-main': [fake.family(7, placed_in='site-ds-c-main')]})
    with fake.serving(registry) as url:
        held = asyncio.run(_ask(url, ['7'], project_id='ds-c', template='site-{project}-main'))
    assert [request.variables['project'] for request in registry.received] == ['site-ds-c-main']
    assert held['7'].project_id == 'ds-c'


def test_a_family_s_project_is_the_one_the_registry_s_answer_places_it_in() -> None:
    # Asked about `ds-a`, the registry answers a family that it says belongs to the registry project of `ds-b`.
    registry = _registry(fake.family(7, placed_in='ds-b-test'), fake.family(8))
    held = _held(registry, '7', '8')
    assert {family_id: family.project_id for family_id, family in held.items()} == {'7': 'ds-b', '8': 'ds-a'}


@pytest.mark.parametrize('placed_in', ['ds-a', 'ds-a-main', '-test'])
def test_a_family_in_a_registry_project_that_is_no_project_s_is_absent(placed_in: str) -> None:
    assert _held(_registry(fake.family(7, placed_in=placed_in)), '7') == {}


def test_a_family_the_registry_does_not_hold_is_absent() -> None:
    assert set(_held(_registry(fake.family(7)), '7', '404')) == {'7'}


def test_a_family_the_registry_answers_unasked_is_not_answered() -> None:
    assert set(_held(_registry(fake.family(7), fake.family(8)), '7')) == {'7'}


@pytest.mark.parametrize(
    'family_id',
    [
        pytest.param('f-7', id='no-integer'),
        pytest.param('07', id='leading-zero'),
        pytest.param('+7', id='sign'),
        pytest.param(' 7', id='space'),
        pytest.param('7\n', id='trailing-newline'),
        pytest.param('\u0667', id='non-ascii-digit'),
        pytest.param('0', id='zero'),
        pytest.param('2147483648', id='beyond-a-graphql-int'),
        pytest.param('', id='empty'),
    ],
)
def test_an_id_that_can_name_no_family_of_the_registry_is_absent_and_never_sent(family_id: str) -> None:
    registry = _registry(fake.family(7))
    assert set(_held(registry, family_id, '7')) == {'7'}
    assert [request.variables['familyIds'] for request in registry.received] == [[7]]


def test_a_scope_of_ids_that_can_name_no_family_is_answered_empty_without_a_request() -> None:
    registry = _registry(fake.family(7))
    assert _held(registry, 'f-7', '07') == {}
    assert registry.received == []


def test_the_largest_id_a_family_can_have_is_asked() -> None:
    registry = _registry(fake.family(2147483647))
    assert set(_held(registry, '2147483647')) == {'2147483647'}


def test_every_filter_is_stated_to_the_registry() -> None:
    registry = _one_family(fake.sequencing_group('SG711', _cram(11, 'SG711')))
    _held(registry, '7')
    types = registry.received[0].variables['types']
    assert registry.filters == {
        'project': [{'name': fake.REGISTRY_PROJECT}],
        'families': [{'id': {'in_': [7]}}],
        'samples': [{'active': {'eq': True}}],
        'sequencingGroups': [{'activeOnly': {'eq': True}}],
        'analyses': [
            {
                'project': {'eq': fake.REGISTRY_PROJECT},
                'type': {'in_': types},
                'status': {'eq': 'COMPLETED'},
                'active': {'eq': True},
            }
        ],
    }


def test_each_call_asks_for_its_authorization_and_presents_it_to_the_graphql_endpoint() -> None:
    registry = _registry(fake.family(7))
    answered: list[str] = []

    def authorization() -> str:
        answered.append(f'Bearer token-{len(answered) + 1}')
        return answered[-1]

    async def ask_twice(url: str) -> None:
        async with fake.backend(url, authorization=authorization) as backend:
            await backend.list_family_file_locations(fake.PROJECT, ['7'])
            await backend.list_family_file_locations(fake.PROJECT, ['7'])

    with fake.serving(registry) as url:
        asyncio.run(ask_twice(url))
    assert [(request.path, request.authorization) for request in registry.received] == [
        ('/graphql', 'Bearer token-1'),
        ('/graphql', 'Bearer token-2'),
    ]


@pytest.mark.parametrize('max_open_requests', [1, 2])
def test_no_more_requests_are_open_at_once_than_the_bound(max_open_requests: int) -> None:
    registry = _registry(fake.family(7))
    registry.hold = True
    # How long the requests are given to be open at the stand-in, which holds them for that long at most. It is
    # below the client's read timeout, `metamist.REQUEST_TIMEOUT_SECONDS`, which would end a held request first.
    open_within_seconds = 20.0
    # How long a request beyond the bound is given to join them. A run of correct code waits all of it.
    one_more_within_seconds = 0.2

    async def ask_together(url: str) -> tuple[bool, bool]:
        """Whether as many requests as the bound came to be open at once, and whether one more joined them."""
        async with fake.backend(
            url, max_open_requests=max_open_requests, timeout_seconds=metamist.REQUEST_TIMEOUT_SECONDS
        ) as backend:
            calls = asyncio.gather(*(backend.list_family_file_locations(fake.PROJECT, ['7']) for _ in range(4)))
            as_many = await asyncio.to_thread(registry.wait_until_open, max_open_requests, open_within_seconds)
            one_more = await asyncio.to_thread(registry.wait_until_open, max_open_requests + 1, one_more_within_seconds)
            registry.release()
            await calls
        return as_many, one_more

    with fake.serving(registry) as url:
        as_many, one_more = asyncio.run(ask_together(url))
    assert as_many, f'{max_open_requests} requests were not open at once within {open_within_seconds:g} s'
    assert not one_more, f'more than {max_open_requests} requests were open at once'
    assert len(registry.received) == 4
    assert registry.most_open == max_open_requests


def test_a_call_waiting_for_a_request_slot_fails_within_its_own_deadline() -> None:
    registry = _registry(fake.family(7))
    registry.stall = True
    deadline = 1.0

    async def timed(backend: metamist.MetamistBackend) -> tuple[str, float, int]:
        """How a call ended, after how long, and how many requests the registry had received by then."""
        started = time.monotonic()
        try:
            await backend.list_family_file_locations(fake.PROJECT, ['7'])
        except backend_mod.RegistryUnavailableError as e:
            return str(e), time.monotonic() - started, len(registry.received)
        return 'answered', time.monotonic() - started, len(registry.received)

    async def ask_together(url: str) -> list[tuple[str, float, int]]:
        async with fake.backend(url, max_open_requests=1, timeout_seconds=deadline) as backend:
            return await asyncio.gather(*(timed(backend) for _ in range(3)))

    with fake.serving(registry) as url:
        outcomes = asyncio.run(ask_together(url))
    assert [message for message, _, _ in outcomes] == ['the registry did not answer within 1 s'] * 3
    _, first_elapsed, received_when_the_first_call_ended = outcomes[0]
    # A call that began its deadline only once it had the slot would take one deadline longer than the first
    # call, and the call behind it two. The calls are compared with one another because a loaded machine delays
    # all three alike.
    longer_than_the_first = [elapsed - first_elapsed for _, elapsed, _ in outcomes[1:]]
    assert max(longer_than_the_first) < 1.5 * deadline
    # The first call holds the slot until it ends, so a request of another call before then is a second open
    # one. After that a waiting call may send in what is left of its own deadline.
    assert received_when_the_first_call_ended <= 1


class _OpensAsTheDeadlineEnds(httpx2.AsyncBaseTransport):
    """A connection that opens as the call's deadline ends, to a registry that then sends nothing.

    It opens as anyio's connect does: a task of a group cancels the group's scope while the call waits in it.
    """

    def __init__(self, *, busy_seconds: float, read_timeout_seconds: float) -> None:
        self._busy_seconds = busy_seconds
        self._read_timeout_seconds = read_timeout_seconds

    @override
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        async with anyio.create_task_group() as opening:
            opening.start_soon(self._opened, opening.cancel_scope)
            # The blocking sleep waits for no asynchronous work: it is the loop kept busy until the deadline has
            # passed. The loop's next iteration then runs `_opened` and the deadline's timer, and both cancel the
            # call at the wait below.
            time.sleep(self._busy_seconds)
            await anyio.sleep_forever()
        await anyio.sleep(self._read_timeout_seconds)
        raise httpx2.ReadTimeout('the registry sent nothing', request=request)

    async def _opened(self, opening: anyio.CancelScope) -> None:
        opening.cancel()


def test_a_call_whose_deadline_ends_while_its_connection_opens_fails_at_its_deadline() -> None:
    # Long enough for the call to reach the transport first: it gets its token on a thread before it sends.
    deadline = 0.1
    transport = _OpensAsTheDeadlineEnds(busy_seconds=2 * deadline, read_timeout_seconds=0.5)

    async def ask() -> None:
        async with httpx2.AsyncClient(transport=transport) as http_client:
            backend = metamist.MetamistBackend(
                http_client=http_client,
                graphql_url='https://registry.invalid/graphql',
                registry_project=naming_template.NamingTemplate.parse(fake.TEMPLATE),
                authorization=lambda: fake.AUTHORIZATION,
                timeout_seconds=deadline,
                max_open_requests=1,
            )
            await backend.list_family_file_locations(fake.PROJECT, ['7'])

    with pytest.raises(backend_mod.RegistryUnavailableError) as raised:
        asyncio.run(ask())
    # A call that lost its deadline ends at the read timeout, as 'the registry did not answer in time (ReadTimeout)'.
    assert str(raised.value) == 'the registry did not answer within 0.1 s'


def _span_attributes(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, registry: fake.Registry
) -> dict[str, object]:
    """The attributes of the one `metamist.graphql` span a call for family `7` asked of `registry` makes."""
    with fake.serving(registry) as url, contextlib.suppress(backend_mod.RegistryUnavailableError):
        asyncio.run(_ask(url, ['7']))
    (span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'metamist.graphql']
    return dict(span.attributes or {})


def test_the_request_is_a_span(recorded_spans: in_memory_span_exporter.InMemorySpanExporter) -> None:
    assert _span_attributes(recorded_spans, _registry(fake.family(7))) == {
        'graphql.operation.name': 'FamilyFileRecords'
    }


def test_the_time_the_registry_says_it_worked_is_on_the_span_in_milliseconds(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    registry = _registry(fake.family(7))
    registry.process_seconds = 0.12344
    assert _span_attributes(recorded_spans, registry) == {
        'graphql.operation.name': 'FamilyFileRecords',
        metamist.PROCESS_TIME_ATTRIBUTE: 123.4,
    }


def test_the_time_the_registry_says_it_worked_is_on_the_span_of_a_refused_request_too(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(403, b'')
    registry.process_seconds = 0.002
    assert _span_attributes(recorded_spans, registry)[metamist.PROCESS_TIME_ATTRIBUTE] == 2.0


@pytest.mark.parametrize('header', ['', '0.125', '123.4', '123.4 ms', '1e3ms', '-1.0ms', 'ms', '12.5s', 'soon'])
def test_a_time_stated_in_another_form_sets_nothing_on_the_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, header: str
) -> None:
    registry = _registry(fake.family(7))
    registry.process_time_header = header
    assert _span_attributes(recorded_spans, registry) == {'graphql.operation.name': 'FamilyFileRecords'}


def _named(recorded_spans: in_memory_span_exporter.InMemorySpanExporter, name: str) -> list[sdk_trace.ReadableSpan]:
    return [span for span in recorded_spans.get_finished_spans() if span.name == name]


def _failed_with(span: sdk_trace.ReadableSpan) -> object:
    """The `error.type` of a span that failed; a span that also holds something of the error's text fails the test."""
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.status.description is None
    assert not span.events
    return (span.attributes or {}).get('error.type')


def test_a_request_the_registry_answers_with_errors_is_a_failed_span_that_holds_the_error_s_type_alone(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    registry = _registry(fake.family(7))
    errors = [{'message': f'cannot read {_CRAM}', 'path': ['project', 'families', 0]}]
    registry.reply = fake.Reply(200, json.dumps({'data': None, 'errors': errors}).encode())
    _unavailable(registry)
    (request,) = _named(recorded_spans, 'metamist.graphql')
    assert _failed_with(request) == 'themis.services.sample_metadata.backend.RegistryUnavailableError'
    assert dict(request.attributes or {}) == {
        'graphql.operation.name': 'FamilyFileRecords',
        'error.type': 'themis.services.sample_metadata.backend.RegistryUnavailableError',
    }


def test_a_request_that_reaches_no_registry_is_a_failed_span_of_the_error_as_it_was_raised(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with fake.unused_url() as url, pytest.raises(backend_mod.RegistryUnavailableError, match='could not be reached'):
        asyncio.run(_ask(url, ['7']))
    (request,) = _named(recorded_spans, 'metamist.graphql')
    assert _failed_with(request) == 'httpx2.ConnectError'


def test_a_request_the_deadline_cuts_off_is_a_failed_span_of_the_timeout(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    registry = _registry(fake.family(7))
    registry.stall = True
    assert str(_unavailable(registry, timeout_seconds=0.2)) == 'the registry did not answer within 0.2 s'
    (request,) = _named(recorded_spans, 'metamist.graphql')
    assert _failed_with(request) == 'builtins.TimeoutError'


def test_the_identity_token_of_a_request_is_a_span_under_the_request_s_that_lasts_as_long_as_the_mint(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    mint_seconds = 0.05

    def minted_slowly() -> str:
        time.sleep(mint_seconds)
        return fake.AUTHORIZATION

    with fake.serving(_registry(fake.family(7))) as url:
        asyncio.run(_ask(url, ['7'], authorization=minted_slowly))
    (request,) = _named(recorded_spans, 'metamist.graphql')
    (token,) = _named(recorded_spans, 'metamist.id_token')
    (connect,) = _named(recorded_spans, 'metamist.connect_tcp')
    assert token.parent is not None
    assert request.context is not None
    assert token.parent.span_id == request.context.span_id
    assert token.status.status_code is trace.StatusCode.UNSET
    assert not token.attributes
    assert not token.events
    assert token.start_time is not None
    assert token.end_time is not None
    assert connect.start_time is not None
    assert token.end_time - token.start_time >= mint_seconds * 1e9
    assert token.end_time <= connect.start_time


def test_a_token_that_cannot_be_minted_is_a_failed_span_that_holds_the_error_s_type_alone(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    def no_token() -> str:
        raise google.auth.exceptions.RefreshError(f'the metadata server answered {fake.TOKEN}')

    _unavailable(_registry(fake.family(7)), authorization=no_token)
    (token,) = _named(recorded_spans, 'metamist.id_token')
    assert _failed_with(token) == 'google.auth.exceptions.RefreshError'
    assert dict(token.attributes or {}) == {'error.type': 'google.auth.exceptions.RefreshError'}
    (request,) = _named(recorded_spans, 'metamist.graphql')
    assert _failed_with(request) == 'google.auth.exceptions.RefreshError'


def test_the_connection_a_request_opens_is_a_span_under_the_request_s(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with fake.serving(_registry(fake.family(7))) as url:
        asyncio.run(_ask(url, ['7']))
    (request,) = _named(recorded_spans, 'metamist.graphql')
    (connect,) = _named(recorded_spans, 'metamist.connect_tcp')
    assert connect.parent is not None
    assert request.context is not None
    assert connect.parent.span_id == request.context.span_id
    assert connect.status.status_code is trace.StatusCode.UNSET
    assert not connect.attributes
    # The stand-in is served in the clear, so no handshake follows the connection.
    assert not _named(recorded_spans, 'metamist.start_tls')


def test_a_request_sent_on_a_pooled_connection_records_no_span_of_a_connection(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def ask_twice(url: str) -> None:
        async with fake.backend(url) as backend:
            for _ in range(2):
                await backend.list_family_file_locations(fake.PROJECT, ['7'])

    with fake.serving(_registry(fake.family(7)), keep_alive=True) as url:
        asyncio.run(ask_twice(url))
    first, second = _named(recorded_spans, 'metamist.graphql')
    assert first.context is not None
    assert second.context is not None
    opened_under = {
        span.parent.span_id
        for span in recorded_spans.get_finished_spans()
        if span.name in {'metamist.connect_tcp', 'metamist.start_tls'} and span.parent is not None
    }
    assert opened_under == {first.context.span_id}


def test_a_connection_that_is_refused_is_a_failed_span_that_holds_the_error_s_type_alone(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with fake.unused_url() as url, pytest.raises(backend_mod.RegistryUnavailableError, match='could not be reached'):
        asyncio.run(_ask(url, ['7']))
    (connect,) = _named(recorded_spans, 'metamist.connect_tcp')
    assert connect.status.status_code is trace.StatusCode.ERROR
    assert dict(connect.attributes or {}) == {'error.type': 'httpcore2.ConnectError'}
    assert not connect.events


def test_a_handshake_that_fails_is_a_failed_span_after_the_connection_s(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # A listener that accepts a connection and hangs up on it: the TCP connection opens and the handshake cannot.
    with socket.create_server(('127.0.0.1', 0)) as listener:
        listener.settimeout(_ACCEPT_TIMEOUT_SECONDS)
        port = listener.getsockname()[1]

        def hang_up() -> None:
            # Where nothing connects in time the thread ends, and the spans asserted below are missing.
            with contextlib.suppress(TimeoutError):
                accepted, _ = listener.accept()
                accepted.close()

        hanging_up = threading.Thread(target=hang_up, daemon=True)
        hanging_up.start()
        try:
            with pytest.raises(backend_mod.RegistryUnavailableError):
                asyncio.run(_ask(f'https://127.0.0.1:{port}', ['7']))
        finally:
            hanging_up.join()
    (connect,) = _named(recorded_spans, 'metamist.connect_tcp')
    (handshake,) = _named(recorded_spans, 'metamist.start_tls')
    assert connect.status.status_code is trace.StatusCode.UNSET
    assert handshake.status.status_code is trace.StatusCode.ERROR
    assert set(handshake.attributes or {}) == {'error.type'}
    assert connect.end_time is not None
    assert handshake.start_time is not None
    assert connect.end_time <= handshake.start_time


@pytest.mark.parametrize(
    'event',
    [
        pytest.param('connection.connect_tcp.complete', id='an-end-without-a-start'),
        pytest.param('connection.start_tls.failed', id='a-failure-without-a-start'),
        pytest.param('connection.connect_tcp.paused', id='a-state-it-does-not-know'),
        pytest.param('http11.send_request_headers.started', id='another-phase'),
        pytest.param('started', id='no-phase'),
        pytest.param('', id='empty'),
    ],
)
def test_an_event_the_connection_spans_cannot_place_is_ignored(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, event: str
) -> None:
    # The HTTP client awaits the hook inside the request, so the hook raising here would fail a request.
    asyncio.run(metamist._ConnectionSpans().on_event(event, {'exception': OSError('refused')}))
    assert not recorded_spans.get_finished_spans()


def test_a_phase_still_ends_as_one_span_after_events_that_were_ignored(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def fed() -> None:
        spans = metamist._ConnectionSpans()
        for event in [
            'connection.connect_tcp.complete',
            'connection.connect_tcp.started',
            'connection.connect_tcp.paused',
            'connection.connect_tcp.complete',
            'connection.connect_tcp.complete',
        ]:
            await spans.on_event(event, {})

    asyncio.run(fed())
    (connect,) = recorded_spans.get_finished_spans()
    assert connect.name == 'metamist.connect_tcp'
    assert connect.status.status_code is trace.StatusCode.UNSET


def test_an_unreachable_registry_is_unavailable() -> None:
    with (
        fake.unused_url() as url,
        pytest.raises(backend_mod.RegistryUnavailableError, match='could not be reached') as raised,
    ):
        asyncio.run(_ask(url, ['7']))
    assert _discloses_nothing(raised.value)


@pytest.mark.parametrize(
    ('status', 'message'),
    [
        (401, r"refused the service's account \(HTTP 401\)"),
        (403, r"refused the service's account \(HTTP 403\)"),
        (404, r'failed \(HTTP 404\)'),
        (500, r'failed \(HTTP 500\)'),
        (503, r'failed \(HTTP 503\)'),
    ],
)
def test_an_http_error_is_unavailable(status: int, message: str) -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(status, f'no: {_CRAM}'.encode())
    error = _unavailable(registry)
    assert re.search(message, str(error))
    assert _discloses_nothing(error)
    assert len(registry.received) == 1  # no retry


def test_a_redirect_is_not_followed_and_is_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(302, b'', location='/elsewhere')
    error = _unavailable(registry)
    assert str(error) == "the registry's answer is not a GraphQL result (HTTP 302)"
    assert [request.path for request in registry.received] == ['/graphql']


def test_a_success_status_other_than_200_is_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(204, b'')
    assert str(_unavailable(registry)) == "the registry's answer is not a GraphQL result (HTTP 204)"


@pytest.mark.parametrize(
    'body',
    [
        pytest.param(f'<html>sign in to read {_CRAM}</html>'.encode(), id='not-json'),
        pytest.param(json.dumps({'detail': _CRAM}).encode(), id='json-that-is-no-graphql-result'),
        pytest.param(b'null', id='json-null'),
        pytest.param(b'', id='empty'),
    ],
)
def test_an_answer_that_is_no_graphql_result_is_unavailable(body: bytes) -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, body)
    error = _unavailable(registry)
    assert 'not a GraphQL result' in str(error)
    assert _discloses_nothing(error)


def test_a_registry_project_the_registry_does_not_hold_for_the_account_is_no_dataset() -> None:
    error = _unavailable(fake.Registry(families={'ds-b-test': [fake.family(7)]}))
    assert isinstance(error, backend_mod.NoDatasetError)
    assert str(error) == 'the registry answered 1 GraphQL error(s) at project'
    assert _discloses_nothing(error)


def test_a_registry_project_the_account_has_no_reading_role_in_is_unavailable_and_no_missing_dataset() -> None:
    registry = _registry(fake.family(7))
    registry.no_read_role.add(fake.REGISTRY_PROJECT)
    error = _unavailable(registry)
    assert not isinstance(error, backend_mod.NoDatasetError)
    assert str(error) == 'the registry answered 1 GraphQL error(s) at project'
    assert fake.CALLER not in str(error)


@pytest.mark.parametrize(
    'errors',
    [
        pytest.param([{'message': 'No project is called that', 'path': ['project']}], id='another-wording'),
        pytest.param(
            [{'message': 'Could not find projects with names: "ds-a-test"', 'path': ['project', 'families']}],
            id='at-another-field',
        ),
        pytest.param([{'message': 'Could not find projects with names: "ds-a-test"'}], id='at-no-field'),
        pytest.param(
            [
                {'message': 'Could not find projects with names: "ds-a-test"', 'path': ['project']},
                {'message': 'and something else failed', 'path': ['project']},
            ],
            id='beside-another-error',
        ),
        pytest.param('Could not find projects with names: "ds-a-test"', id='no-list-of-errors'),
    ],
)
def test_only_metamist_s_own_answer_for_a_project_it_does_not_hold_is_read_as_no_dataset(errors: object) -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, json.dumps({'data': None, 'errors': errors}).encode())
    assert not isinstance(_unavailable(registry), backend_mod.NoDatasetError)


def test_graphql_errors_beside_data_are_unavailable() -> None:
    registry = _registry(fake.family(7))
    answer = {
        'data': {'project': {'families': []}},
        'errors': [{'message': f'cannot read {_CRAM}', 'path': ['project', 'families', 0, f'{fake.STORAGE}/x']}],
    }
    registry.reply = fake.Reply(200, json.dumps(answer).encode())
    error = _unavailable(registry)
    assert str(error) == 'the registry answered 1 GraphQL error(s) at project.families'
    assert _discloses_nothing(error)


def test_errors_that_are_no_list_are_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, json.dumps({'data': {'project': {'families': []}}, 'errors': _CRAM}).encode())
    error = _unavailable(registry)
    assert str(error) == 'the registry answered 1 GraphQL error(s)'
    assert _discloses_nothing(error)


def test_the_messages_and_paths_of_graphql_errors_go_to_the_service_s_log_and_not_to_the_caller(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = _registry(fake.family(7))
    errors = [
        {'message': 'Cannot query field "nope" on type "GraphQLFamily".', 'path': None},
        {'message': f'no access to the project of {_CRAM}', 'path': ['project', 'families', 0]},
        'an error that is no object',
    ]
    registry.reply = fake.Reply(200, json.dumps({'data': None, 'errors': errors}).encode())
    with caplog.at_level(logging.WARNING, logger=metamist.__name__):
        error = _unavailable(registry)
    assert str(error) == 'the registry answered 3 GraphQL error(s) at project.families'
    assert _discloses_nothing(error)
    (logged,) = [record for record in caplog.records if record.name == metamist.__name__]
    assert logged.levelno == logging.WARNING
    assert logged.getMessage() == 'the registry answered 3 GraphQL error(s), of which the first 3: ' + json.dumps(
        [
            {'message': 'Cannot query field "nope" on type "GraphQLFamily".', 'path': None},
            {'message': f'no access to the project of {_CRAM}', 'path': ['project', 'families', 0]},
            {'message': 'an error that is no object', 'path': None},
        ]
    )


def test_the_log_holds_a_bounded_part_of_many_or_long_graphql_errors(caplog: pytest.LogCaptureFixture) -> None:
    registry = _registry(fake.family(7))
    errors = [{'message': 'x' * 10_000, 'path': ['project']} for _ in range(50)]
    registry.reply = fake.Reply(200, json.dumps({'errors': errors}).encode())
    with caplog.at_level(logging.WARNING, logger=metamist.__name__):
        _unavailable(registry)
    (logged,) = [record for record in caplog.records if record.name == metamist.__name__]
    assert logged.getMessage().startswith('the registry answered 50 GraphQL error(s), of which the first 10: ')
    assert len(logged.getMessage()) < 10_000


_HOSTILE_STEPS = ['project', {'a': 1}, 1.5, True, -1, 10**30, None, f'{fake.STORAGE}/x', 'x' * 33, 'families', 3]


@pytest.mark.parametrize(
    ('path', 'logged_path', 'fields'),
    [
        pytest.param('x' * 2_000_000, None, '', id='a-two-megabyte-string'),
        pytest.param(
            ['project'] * 200_000, [*['project'] * 12, '...'], ' at ' + '.'.join(['project'] * 12), id='200k-steps'
        ),
        pytest.param(
            ['project', 'x' * 2_000_000, 'families'],
            ['project', '?', 'families'],
            ' at project.families',
            id='a-two-megabyte-step',
        ),
        pytest.param(
            _HOSTILE_STEPS,
            ['project', '?', '?', '?', '?', '?', '?', '?', '?', 'families', 3],
            ' at project.families',
            id='steps-that-are-no-field-name-or-index',
        ),
        pytest.param({'project': 'families'}, None, '', id='an-object'),
    ],
)
def test_a_hostile_error_path_is_bounded_in_the_log_and_in_what_the_caller_s_error_says(
    caplog: pytest.LogCaptureFixture, path: object, logged_path: object, fields: str
) -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, json.dumps({'errors': [{'message': 'no', 'path': path}]}).encode())
    with caplog.at_level(logging.WARNING, logger=metamist.__name__):
        error = _unavailable(registry)
    assert str(error) == f'the registry answered 1 GraphQL error(s){fields}'
    (logged,) = [record for record in caplog.records if record.name == metamist.__name__]
    assert logged.getMessage() == 'the registry answered 1 GraphQL error(s), of which the first 1: ' + json.dumps(
        [{'message': 'no', 'path': logged_path}]
    )


def test_the_caller_s_error_names_the_fields_of_the_logged_errors_alone() -> None:
    registry = _registry(fake.family(7))
    errors = [{'message': 'no', 'path': [f'field{number}']} for number in range(500)]
    registry.reply = fake.Reply(200, json.dumps({'errors': errors}).encode())
    said = str(_unavailable(registry))
    assert said == 'the registry answered 500 GraphQL error(s) at ' + ', '.join(f'field{n}' for n in range(10))


def test_a_project_without_an_id_is_the_port_s_error_and_asks_nothing() -> None:
    registry = _registry(fake.family(7))
    with fake.serving(registry) as url, pytest.raises(backend_mod.RegistryUnavailableError, match='without an id'):
        asyncio.run(_ask(url, ['7'], project_id=''))
    assert registry.received == []


@pytest.mark.parametrize('errors', [[], None])
def test_an_answer_whose_errors_are_empty_is_an_answer(errors: object) -> None:
    registry = _registry()
    answer = {'data': {'project': {'families': [fake.family(7)]}}, 'errors': errors}
    registry.reply = fake.Reply(200, json.dumps(answer).encode())
    assert set(_held(registry, '7')) == {'7'}


def test_a_registry_that_closes_the_connection_without_answering_is_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(200, b'{"data": ', declared_length=4096)
    error = _unavailable(registry)
    assert re.fullmatch(r'the request to the registry failed \(\w+\)', str(error))
    assert _discloses_nothing(error)


def _family_with(**fields: object) -> dict[str, object]:
    return {'project': {'families': [{**fake.family(7, fake.participant()), **fields}]}}


def _group_with(**fields: object) -> dict[str, object]:
    group = {**fake.sequencing_group('SG711', _cram(11, 'SG711')), **fields}
    return {'project': {'families': [fake.family(7, fake.participant(group))]}}


def _analysis_with(**fields: object) -> dict[str, object]:
    return _group_with(analyses=[{**_cram(11, 'SG711'), **fields}])


def _without(node: dict[str, object], field: str) -> dict[str, object]:
    return {name: value for name, value in node.items() if name != field}


@pytest.mark.parametrize(
    ('data', 'names'),
    [
        pytest.param({}, 'the answer holds no field project', id='no-project'),
        pytest.param({'project': None}, 'project holds no field families', id='null-project'),
        pytest.param({'project': {'families': None}}, 'the field families of project is no list', id='null-families'),
        pytest.param({'project': {'families': [_CRAM]}}, 'a family holds no field id', id='family-is-a-string'),
        pytest.param(_family_with(id='7'), 'the field id of a family is no integer', id='family-id-is-a-string'),
        pytest.param(_family_with(id=True), 'the field id of a family is no integer', id='family-id-is-a-flag'),
        pytest.param(_family_with(project=None), "a family's project holds no field name", id='family-of-no-project'),
        pytest.param(
            _family_with(project={'name': None}), "name of a family's project is no string", id='project-of-no-name'
        ),
        pytest.param(_family_with(participants=None), 'participants of a family is no list', id='null-participants'),
        pytest.param(
            _family_with(participants=[{'samples': None}]), 'samples of a participant is no list', id='null-specimens'
        ),
        pytest.param(
            _family_with(participants=[{'samples': [fake.specimen(active=None)]}]),
            'active of a specimen is neither true nor false',
            id='null-specimen-active',
        ),
        pytest.param(
            _group_with(archived=None), 'archived of a sequencing group is neither true nor false', id='null-archived'
        ),
        pytest.param(_group_with(id=None), 'id of a sequencing group is no string', id='null-group-id'),
        pytest.param(_group_with(analyses=None), 'analyses of a sequencing group is no list', id='null-analyses'),
        pytest.param(_analysis_with(id='11'), 'id of an analysis is no integer', id='analysis-id-is-a-string'),
        pytest.param(_analysis_with(type=None), 'type of an analysis is no string', id='null-type'),
        pytest.param(_analysis_with(status=None), 'status of an analysis is no string', id='null-status'),
        pytest.param(
            _analysis_with(sequencingGroups=None), 'sequencingGroups of an analysis is no list', id='null-covered'
        ),
        pytest.param(
            _analysis_with(sequencingGroups=[{'id': None}]),
            "id of an analysis's sequencing group is no string",
            id='null-covered-id',
        ),
        pytest.param(
            _group_with(analyses=[_without(_cram(11, 'SG711'), 'output')]),
            'an analysis holds no field output',
            id='no-output-field',
        ),
        pytest.param(
            {'project': {'families': [fake.family(7), fake.family(7)]}},
            'project.families holds one family twice',
            id='a-family-twice',
        ),
    ],
)
def test_an_answer_that_is_not_of_the_schema_s_shape_is_unavailable(data: dict[str, object], names: str) -> None:
    registry = _registry()
    registry.reply = fake.Reply(200, json.dumps({'data': data}).encode())
    error = _unavailable(registry)
    assert str(error).startswith("the registry's answer is malformed: ")
    assert names in str(error)
    assert _discloses_nothing(error)


def test_a_registry_that_does_not_answer_by_the_deadline_is_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.stall = True
    error = _unavailable(registry, timeout_seconds=0.2)
    assert str(error) == 'the registry did not answer within 0.2 s'
    # No retry. The deadline can pass before the one request has arrived, so none is no failure.
    assert len(registry.received) <= 1


@pytest.mark.parametrize(
    ('failure', 'message'),
    [
        pytest.param(
            google.auth.exceptions.RefreshError(f'refused {fake.TOKEN}'),
            r"no identity token of the service's account could be had \(RefreshError\)",
            id='refused',
        ),
        pytest.param(
            google.auth.exceptions.TransportError('metadata server unavailable'),
            r"no identity token of the service's account could be had \(TransportError\)",
            id='metadata-server',
        ),
        pytest.param(
            OSError(f'something else about {_CRAM}'),
            r'the request to the registry failed \(OSError\)',
            id='another-error',
        ),
    ],
)
def test_a_call_that_gets_no_identity_token_is_unavailable_and_asks_nothing(failure: Exception, message: str) -> None:
    def authorization() -> str:
        raise failure

    registry = _registry(fake.family(7))
    error = _unavailable(registry, authorization=authorization)
    assert re.search(message, str(error))
    assert _discloses_nothing(error)
    assert registry.received == []


def _answered_by_the_service(
    registry: fake.Registry, *family_ids: str
) -> sample_metadata_pb2.ListFamilyFileLocationsResponse | harness.Refusal:
    """`ListFamilyFileLocations` served over the adapter, in a session of Project `ds-a` with `family_ids` in scope."""
    with fake.serving(registry) as url:
        session = harness.family_session(*family_ids, project=fake.PROJECT)
        return harness.list_locations(fake.OpenedForEachCall(url), session)


def _two_families(*, second_placed_in: str) -> fake.Registry:
    return _registry(
        fake.family(7, fake.participant(fake.sequencing_group('SG711', _cram(11, 'SG711')))),
        fake.family(
            8, fake.participant(fake.sequencing_group('SG811', _cram(81, 'SG811'))), placed_in=second_placed_in
        ),
    )


def test_the_service_over_the_adapter_binds_only_families_the_registry_places_in_the_session_s_project() -> None:
    # Both families are in the session's scope, and the registry's answer places `8` in another Project's dataset.
    response = _answered_by_the_service(_two_families(second_placed_in='ds-b-test'), '7', '8')
    assert isinstance(response, sample_metadata_pb2.ListFamilyFileLocationsResponse), response
    assert [
        (file_set.file_set_id, file.storage_uri, file.guest_path)
        for file_set in response.file_sets
        for file in file_set.files
    ] == [
        ('11', f'{fake.STORAGE}/cram/11.cram', '/data/7/SG711/SG711.cram'),
        ('11', f'{fake.STORAGE}/cram/11.cram.crai', '/data/7/SG711/SG711.cram.crai'),
    ]
    both = _answered_by_the_service(_two_families(second_placed_in=fake.REGISTRY_PROJECT), '7', '8')
    assert isinstance(both, sample_metadata_pb2.ListFamilyFileLocationsResponse), both
    assert [file_set.file_set_id for file_set in both.file_sets] == ['11', '81']


def test_the_service_over_the_adapter_refuses_two_active_crams_of_one_sample_as_a_fault() -> None:
    registry = _one_family(fake.sequencing_group('SG711', _cram(11, 'SG711'), _cram(12, 'SG711')))
    refusal = _answered_by_the_service(registry, '7')
    assert isinstance(refusal, harness.Refusal), refusal
    assert refusal.code == grpc.StatusCode.FAILED_PRECONDITION
    assert "sample 'SG711' of family '7' has 2 active file sets of kind FILE_SET_KIND_ALIGNED_READS" in refusal.details


def test_the_service_over_the_adapter_resolves_a_sample_s_reads_in_one_request_about_the_one_family() -> None:
    registry = _two_families(second_placed_in=fake.REGISTRY_PROJECT)
    with fake.serving(registry) as url:
        answer = harness.resolve_reads_for_the_web(fake.OpenedForEachCall(url), fake.PROJECT, '8', 'SG811')
    assert answer == sample_metadata_pb2.ResolveProjectSampleReadsResponse(
        reads_uri=f'{fake.STORAGE}/cram/81.cram', index_uri=f'{fake.STORAGE}/cram/81.cram.crai'
    )
    (request,) = registry.received
    assert request.query == metamist.QUERY
    assert (request.variables['project'], request.variables['familyIds']) == (fake.REGISTRY_PROJECT, [8])


def test_the_service_over_the_adapter_finds_no_reads_of_a_family_the_registry_places_in_another_project() -> None:
    with fake.serving(_two_families(second_placed_in='ds-b-test')) as url:
        refusal = harness.resolve_reads_for_the_web(fake.OpenedForEachCall(url), fake.PROJECT, '8', 'SG811')
    assert refusal == harness.Refusal(
        grpc.StatusCode.NOT_FOUND, "the Project's dataset holds no aligned reads of such a sample of such a family"
    )


def test_the_service_over_the_adapter_answers_a_registry_failure_as_unavailable() -> None:
    registry = _registry(fake.family(7))
    registry.reply = fake.Reply(403, f'no: {_CRAM}'.encode())
    refusal = _answered_by_the_service(registry, '7')
    assert refusal == harness.Refusal(grpc.StatusCode.UNAVAILABLE, 'the sample registry gave no usable answer')
