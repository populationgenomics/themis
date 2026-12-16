"""Behaviour tests for the gene_disease servicer over an in-process grpc.aio server."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from typing import override

import grpc
import grpc.aio
import pytest

from themis.common import authored_status
from themis.rpc import gene_disease_pb2, gene_disease_pb2_grpc
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.gene_disease import servicer as servicer_mod
from themis.services.evidence.tests import authz
from themis.services.evidence.upstreams import clingen_dosage, clingen_validity, gencc, hgnc


def _backend(
    describe_gene: Mapping[str, gene_disease_pb2.DescribeGeneResponse] | None = None,
) -> gene_disease_backend.FixtureBackend:
    return gene_disease_backend.FixtureBackend({} if describe_gene is None else describe_gene)


_FIXTURE_VAR = 'THEMIS_GENE_DISEASE_FIXTURE'
# What a live adapter is built on here. No test reads a bucket: each gives the adapter what loads its tables.
_RESOURCES = resources_mod.Resources(root='gs://tst-resources', storage_client=None)
_HGNC_RELEASE = '2026-01-01'
# What a seeded answer states of the three reference tables, as every answer of the rpc does.
_TABLE_RELEASES = [
    {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-01-01']},
    {'source': 'GenCC', 'dataset_versions': ['2026-01-01']},
    {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-01-01']},
]


def _seeded_with_one_gene() -> gene_disease_backend.GeneDiseaseBackend:
    """The fixture adapter as an operator seeds it, through the seed document's own checks."""
    seeded = {'gene_symbol': 'SEEDED1', 'coverage': 'GENE_COVERAGE_ABSENT', 'provenance': _TABLE_RELEASES}
    seed = {'describe_gene': {'HGNC:1100': seeded}}
    return gene_disease_backend.fixture_backend_from_json(json.dumps(seed), var_name=_FIXTURE_VAR)


def _tables_with_one_gene() -> gene_disease_backend.ReferenceTables:
    """An HGNC set naming one gene, which no reference table curates."""
    return gene_disease_backend.ReferenceTables(
        validity=clingen_validity.ClinGenValidity({}, '2026-01-01'),
        dosage=clingen_dosage.ClinGenDosage({}, '2026-01-01'),
        gencc=gencc.GenCC({}, '2026-01-01'),
        hgnc=hgnc.HgncCompleteSet(
            {
                'HGNC:1100': hgnc.ApprovedGene(
                    symbol='APPROVED1',
                    name='approved gene 1',
                    previous_symbols=(),
                    listed_previous_symbols=(),
                    alias_symbols=(),
                    ensembl_gene_id=None,
                    uniprot_ids=(),
                )
            },
            _HGNC_RELEASE,
        ),
    )


def _live_with_one_gene() -> gene_disease_backend.GeneDiseaseBackend:
    """The live adapter over those tables, on resources that nothing reads."""
    tables = _tables_with_one_gene()
    return gene_disease_backend.LiveBackend(_RESOURCES, lambda _resources: tables)


@contextlib.asynccontextmanager
async def _serving(
    backend: gene_disease_backend.GeneDiseaseBackend,
) -> AsyncIterator[gene_disease_pb2_grpc.GeneDiseaseAsyncStub]:
    def register(server: grpc.aio.Server) -> None:
        gene_disease_pb2_grpc.add_GeneDiseaseServicer_to_server(servicer_mod.Servicer(backend), server)

    async with authz.gated(register) as channel:
        yield gene_disease_pb2_grpc.GeneDiseaseStub(channel)


def test_gene_disease_is_keyed_by_hgnc_id() -> None:
    tables = _backend(
        describe_gene={
            'HGNC:1100': gene_disease_pb2.DescribeGeneResponse(
                entities=[gene_disease_pb2.CuratedEntity(mondo_id='MONDO:0011450')]
            )
        }
    )

    async def run() -> gene_disease_pb2.DescribeGeneResponse:
        async with _serving(tables) as stub:
            return await stub.DescribeGene(gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'))

    assert [entity.mondo_id for entity in asyncio.run(run()).entities] == ['MONDO:0011450']


@pytest.mark.parametrize(
    'seeded', [{'coverage': 'GENE_COVERAGE_ABSENT'}, {'gene_symbol': ' '}], ids=['no_symbol', 'blank_symbol']
)
def test_a_fixture_seed_that_names_no_gene_is_rejected(seeded: dict[str, str]) -> None:
    # The contract never answers with an empty gene_symbol, and the seed is the fixture's only source of one.
    seed = {'describe_gene': {'HGNC:1100': {**seeded, 'provenance': _TABLE_RELEASES}}}
    with pytest.raises(
        SystemExit, match=f"{_FIXTURE_VAR} section 'describe_gene' entry 'HGNC:1100' has no gene_symbol"
    ):
        gene_disease_backend.fixture_backend_from_json(json.dumps(seed), var_name=_FIXTURE_VAR)


@pytest.mark.parametrize(
    'provenance',
    [
        [],
        [
            {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-03-03']},
            {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-04-04']},
        ],
        [
            {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-03-03']},
            {'source': 'GenCC'},
            {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-04-04']},
        ],
        [
            {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-03-03']},
            {'source': 'GenCC', 'dataset_versions': ['']},
            {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-04-04']},
        ],
        [
            {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-03-03']},
            {'source': 'GenCC', 'dataset_versions': [' ']},
            {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-04-04']},
        ],
        [
            {'source': 'ClinGen Gene Validity', 'dataset_versions': ['2026-03-03']},
            {'source': 'GenCC', 'dataset_versions': ['2026-02-02', ' ']},
            {'source': 'ClinGen Dosage Sensitivity', 'dataset_versions': ['2026-04-04']},
        ],
    ],
    ids=[
        'no_provenance',
        'table_left_out',
        'table_without_a_release',
        'table_with_an_empty_release',
        'table_with_a_release_of_one_space',
        'table_with_a_blank_release_beside_a_stated_one',
    ],
)
def test_a_fixture_seed_that_leaves_out_a_reference_tables_release_is_rejected(
    provenance: list[dict[str, object]],
) -> None:
    # The contract states each table's release for every gene, and the seed is the fixture's only source of them.
    seed = {'describe_gene': {'HGNC:1100': {'gene_symbol': 'SEEDED1', 'provenance': provenance}}}
    with pytest.raises(
        SystemExit, match=f"{_FIXTURE_VAR} section 'describe_gene' entry 'HGNC:1100' states no release of .*'GenCC'"
    ):
        gene_disease_backend.fixture_backend_from_json(json.dumps(seed), var_name=_FIXTURE_VAR)


@dataclasses.dataclass(frozen=True)
class _Answer:
    """What one backend answers an id with: the status, and the symbol or the status text."""

    code: grpc.StatusCode
    gene_symbol: str
    details: str


def _answer(backend: Callable[[], gene_disease_backend.GeneDiseaseBackend], hgnc_id: str) -> _Answer:
    async def describe() -> _Answer:
        async with _serving(backend()) as stub:
            try:
                response = await stub.DescribeGene(gene_disease_pb2.DescribeGeneRequest(hgnc_id=hgnc_id))
            except grpc.aio.AioRpcError as e:
                return _Answer(e.code(), '', e.details() or '')
            return _Answer(grpc.StatusCode.OK, response.gene_symbol, '')

    return asyncio.run(describe())


def test_the_fixture_and_live_backends_answer_a_held_and_an_unknown_id_alike() -> None:
    # A caller handles an id the same way offline and deployed: a held one is answered under a
    # symbol, an unknown one fails with one status.
    backends = {'fixture': _seeded_with_one_gene, 'live': _live_with_one_gene}
    held = {name: _answer(backend, 'HGNC:1100') for name, backend in backends.items()}
    unknown = {name: _answer(backend, 'HGNC:404040') for name, backend in backends.items()}

    # Each backend names the gene from its own source, so the failure below is the id's and not the backend's.
    assert held == {
        'fixture': _Answer(grpc.StatusCode.OK, 'SEEDED1', ''),
        'live': _Answer(grpc.StatusCode.OK, 'APPROVED1', ''),
    }
    assert unknown['fixture'].code == unknown['live'].code == grpc.StatusCode.NOT_FOUND
    assert all('HGNC:404040' in answer.details for answer in unknown.values())
    # The live status text states the release the id is missing from, which a later release may hold.
    assert f'release {_HGNC_RELEASE} of the HGNC complete set' in unknown['live'].details


def test_gene_disease_accepts_a_lowercase_hgnc_id_the_live_tables_resolve() -> None:
    # The reference tables key on the id upper-cased, so refusing the lowercase form at the
    # servicer boundary would reject a request the live backend answers.
    assert _answer(_live_with_one_gene, 'hgnc:1100') == _Answer(grpc.StatusCode.OK, 'APPROVED1', '')


def test_an_unset_hgnc_id_is_refused_as_unset_and_not_as_the_wrong_shape() -> None:
    async def run() -> gene_disease_pb2.DescribeGeneResponse:
        async with _serving(_backend(describe_gene={'HGNC:1100': gene_disease_pb2.DescribeGeneResponse()})) as stub:
            return await stub.DescribeGene(gene_disease_pb2.DescribeGeneRequest(hgnc_id=''))

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        asyncio.run(run())
    assert caught.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert authored_status.authored(caught.value)
    details = caught.value.details() or ''
    assert 'no hgnc_id' in details
    assert 'and digits' not in details


@pytest.mark.parametrize(
    'hgnc_id',
    [
        '  ',
        'BRCA1',
        'HGNC:',
        'HGNC:1100.1',
        '1100',
        ' HGNC:1100 ',
        'HGNC:01100',
        'HGNC:0',
        'HGNC:12345678',
        'HGNC:11\N{ARABIC-INDIC DIGIT ZERO}\N{ARABIC-INDIC DIGIT ZERO}',
        'HGNC:1\N{FULLWIDTH DIGIT ONE}',
    ],
)
def test_gene_disease_requires_the_hgnc_id_the_tables_key_on(hgnc_id: str) -> None:
    # The precondition sits above the backends, so the seeded one refuses the request rather than
    # answering "nothing seeded under that key" — a statement about the tables, not about the request.
    async def run() -> gene_disease_pb2.DescribeGeneResponse:
        async with _serving(_backend(describe_gene={'HGNC:1100': gene_disease_pb2.DescribeGeneResponse()})) as stub:
            return await stub.DescribeGene(gene_disease_pb2.DescribeGeneRequest(hgnc_id=hgnc_id))

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        asyncio.run(run())
    assert caught.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert authored_status.authored(caught.value)
    assert '"HGNC:" and digits' in (caught.value.details() or '')


_APPROVED1 = gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100')


def test_the_live_tables_are_loaded_by_the_first_call_and_not_again_by_the_second() -> None:
    tables = _tables_with_one_gene()
    loads: list[resources_mod.Resources] = []

    def load(resources: resources_mod.Resources) -> gene_disease_backend.ReferenceTables:
        loads.append(resources)
        return tables

    async def run() -> tuple[int, int, int]:
        async with _serving(gene_disease_backend.LiveBackend(_RESOURCES, load)) as stub:
            before = len(loads)
            await stub.DescribeGene(_APPROVED1)
            after_the_first = len(loads)
            await stub.DescribeGene(_APPROVED1)
            return before, after_the_first, len(loads)

    assert asyncio.run(run()) == (0, 1, 1)
    assert loads == [_RESOURCES]


class _Arrivals(gene_disease_backend.LiveBackend):
    """The live backend, telling a test when two `DescribeGene` calls have reached it."""

    def __init__(
        self,
        resources: resources_mod.Resources,
        load: Callable[[resources_mod.Resources], gene_disease_backend.ReferenceTables],
    ) -> None:
        super().__init__(resources, load)
        self._arrived = 0
        self.two_arrived = asyncio.Event()

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        self._arrived += 1
        if self._arrived == 2:
            self.two_arrived.set()
        return await super().describe_gene(request)


def test_two_first_calls_at_once_wait_for_one_load_of_the_live_tables() -> None:
    tables = _tables_with_one_gene()
    loads: list[resources_mod.Resources] = []
    let_through = threading.Event()

    def load(resources: resources_mod.Resources) -> gene_disease_backend.ReferenceTables:
        loads.append(resources)
        if not let_through.wait(timeout=30):
            raise AssertionError('the test never let the load through')
        return tables

    async def run() -> list[str]:
        backend = _Arrivals(_RESOURCES, load)
        async with _serving(backend) as stub:
            first = asyncio.ensure_future(stub.DescribeGene(_APPROVED1))
            second = asyncio.ensure_future(stub.DescribeGene(_APPROVED1))
            # Both calls are waiting for the tables before their load may finish.
            await backend.two_arrived.wait()
            let_through.set()
            return [(await first).gene_symbol, (await second).gene_symbol]

    assert asyncio.run(run()) == ['APPROVED1', 'APPROVED1']
    assert loads == [_RESOURCES]
