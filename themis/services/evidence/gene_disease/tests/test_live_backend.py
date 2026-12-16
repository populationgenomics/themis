"""Live `GeneDisease.DescribeGene` over in-process gRPC and `fake-gcs-server`."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import functools
import pathlib
import re
from collections.abc import AsyncIterator, Mapping, Sequence

import grpc
import grpc.aio
import httpx2
import pytest
from google.cloud import storage

from themis.common import authored_status
from themis.rpc import gene_disease_pb2, gene_disease_pb2_grpc
from themis.services.evidence import deps as deps_mod
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.gene_disease import interface
from themis.services.evidence.gene_disease import servicer as servicer_mod
from themis.services.evidence.tests import authz
from themis.services.evidence.upstreams import clingen_dosage, clingen_validity, destinations, gencc, hgnc
from themis.testing import reference_release
from tools.resources import manifest

_FIXTURES = pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures'
_HGNC_VERSION = '2026-01-01'
# The release of each table in a test that asserts on no release.
_TABLE_RELEASE = '2026-01-01'
# The ids the tests query. The default HGNC set approves each, as the deployed set does for a curated gene.
_APPROVED = {'HGNC:1100': 'BRCA1', 'HGNC:2': 'GENE2', 'HGNC:3': 'GENE3', 'HGNC:9': 'GENE9'}
# A set holding none of those ids: the state of a gene the tables carry before the pinned set does.
_ANOTHER_GENE = {'HGNC:5': 'A1BG'}
# Two disease terms a gene is curated under. MONDO places the second above the first, which the rpc never reads.
_CURATED_TERM = 'MONDO:0000101'
_PARENT_TERM = 'MONDO:0000100'


# What a live adapter is built on where a test gives it its tables: resources that nothing reads.
_NEVER_READ = resources_mod.Resources(root='gs://tst-resources-never-read', storage_client=None)


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'unexpected network call: {request.url}')


def _tables(
    *,
    validity: clingen_validity.ClinGenValidity | None = None,
    dosage: clingen_dosage.ClinGenDosage | None = None,
    gencc_table: gencc.GenCC | None = None,
    hgnc_set: hgnc.HgncCompleteSet | None = None,
) -> gene_disease_backend.ReferenceTables:
    """The reference tables, each empty unless a seeded one is supplied, under an HGNC set."""
    return gene_disease_backend.ReferenceTables(
        validity=validity or clingen_validity.ClinGenValidity({}, _TABLE_RELEASE),
        dosage=dosage or clingen_dosage.ClinGenDosage({}, _TABLE_RELEASE),
        gencc=gencc_table or gencc.GenCC({}, _TABLE_RELEASE),
        hgnc=hgnc_set if hgnc_set is not None else _hgnc_set(_APPROVED),
    )


def _gene(
    symbol: str,
    *,
    previous: tuple[str, ...] = (),
    listed_previous: tuple[str, ...] = (),
    name: str = 'a gene',
    aliases: tuple[str, ...] = (),
    ensembl_gene_id: str | None = None,
    uniprot_ids: tuple[str, ...] = (),
) -> hgnc.ApprovedGene:
    """A gene as the HGNC set records it, with no alias or id unless one is given."""
    return hgnc.ApprovedGene(
        symbol=symbol,
        name=name,
        previous_symbols=previous,
        listed_previous_symbols=listed_previous,
        alias_symbols=aliases,
        ensembl_gene_id=ensembl_gene_id,
        uniprot_ids=uniprot_ids,
    )


def _hgnc_set(approved: Mapping[str, str]) -> hgnc.HgncCompleteSet:
    return hgnc.HgncCompleteSet({hgnc_id: _gene(symbol) for hgnc_id, symbol in approved.items()}, _HGNC_VERSION)


def _describe(
    tables: gene_disease_backend.ReferenceTables, request: gene_disease_pb2.DescribeGeneRequest
) -> gene_disease_pb2.DescribeGeneResponse:
    async def run() -> gene_disease_pb2.DescribeGeneResponse:
        backend = gene_disease_backend.LiveBackend(_NEVER_READ, lambda _resources: tables)

        def register(server: grpc.aio.Server) -> None:
            gene_disease_pb2_grpc.add_GeneDiseaseServicer_to_server(servicer_mod.Servicer(backend), server)

        async with authz.gated(register) as channel:
            return await gene_disease_pb2_grpc.GeneDiseaseStub(channel).DescribeGene(request)

    return asyncio.run(run())


def _assertions(entity: gene_disease_pb2.CuratedEntity) -> list[tuple[str, str]]:
    return [(a.submitter, a.validity_classification) for a in entity.assertions]


def _validity_table(
    hgnc_id: str,
    classification: str,
    moi: str,
    *,
    mondo_id: str = _CURATED_TERM,
    gene_symbol: str = 'GENE',
    release: str = _TABLE_RELEASE,
) -> clingen_validity.ClinGenValidity:
    row = {
        'GENE SYMBOL': gene_symbol,
        'GENE ID (HGNC)': hgnc_id,
        'DISEASE LABEL': 'condition',
        'DISEASE ID (MONDO)': mondo_id,
        'MOI': moi,
        'CLASSIFICATION': classification,
        'CLASSIFICATION DATE': '2020-01-01T00:00:00.000Z',
    }
    return clingen_validity.ClinGenValidity({hgnc_id.upper(): [row]}, release)


def _gencc_table(
    hgnc_id: str,
    classification: str,
    *,
    notes: str = '',
    mondo_id: str = _CURATED_TERM,
    moi_curie: str = 'HP:0000006',
    moi_title: str = 'Autosomal dominant',
    gene_symbol: str = 'GENE',
    release: str = _TABLE_RELEASE,
) -> gencc.GenCC:
    row = {
        'gene_curie': hgnc_id,
        'gene_symbol': gene_symbol,
        'disease_title': 'condition',
        'disease_curie': mondo_id,
        'classification_title': classification,
        'moi_curie': moi_curie,
        'moi_title': moi_title,
        'submitter_title': 'ClinGen',
        'submitted_as_date': '2020-01-01 00:00:00',
        'submitted_as_notes': notes,
        'submitted_run_date': release,
    }
    return gencc.GenCC({hgnc_id.upper(): [row]}, release)


def _dosage_table(hgnc_id: str, label: str, *, gene_symbol: str = 'GENE') -> clingen_dosage.ClinGenDosage:
    row = {'GENE SYMBOL': gene_symbol, 'HGNC ID': hgnc_id, 'HAPLOINSUFFICIENCY': label}
    return clingen_dosage.ClinGenDosage({hgnc_id.upper(): row}, _TABLE_RELEASE)


def _reference_blobs() -> dict[str, bytes]:
    """The reference objects read from the upstream fixtures, keyed by their bucket object name."""
    return {
        gene_disease_backend._GENCC_OBJECT: (_FIXTURES / 'gencc.tsv').read_bytes(),
        gene_disease_backend._VALIDITY_OBJECT: (_FIXTURES / 'clingen_validity.csv').read_bytes(),
        gene_disease_backend._DOSAGE_OBJECT: (_FIXTURES / 'clingen_dosage.csv').read_bytes(),
        gene_disease_backend._HGNC_OBJECT: (_FIXTURES / 'hgnc_complete_set.tsv').read_bytes(),
    }


def _seed_live_bucket(
    monkeypatch: pytest.MonkeyPatch,
    bucket: storage.Bucket,
    gcs_endpoint: str,
    *,
    omit: str | None = None,
) -> None:
    assert bucket.name is not None
    monkeypatch.setenv('THEMIS_GENE_DISEASE_BACKEND', 'live')
    monkeypatch.setenv('THEMIS_RESOURCES_BUCKET', bucket.name)
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'themis-test')
    for name, content in _reference_blobs().items():
        if name != omit:
            bucket.blob(name).upload_from_string(content)


def test_gene_disease_returns_every_curated_entity_unreduced() -> None:
    resp = _describe(
        _tables(
            validity=_validity_table('HGNC:1100', 'Moderate', 'AD'),
            gencc_table=_gencc_table('HGNC:1100', 'Strong'),
            dosage=_dosage_table('HGNC:1100', 'Sufficient Evidence for Haploinsufficiency'),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert [(e.source, _assertions(e)) for e in resp.entities] == [
        ('ClinGen Gene Validity', [('', 'Moderate')]),
        ('GenCC', [('ClinGen', 'Strong')]),
    ]
    assert resp.coverage == gene_disease_pb2.GENE_COVERAGE_CURATED
    assert resp.gene_scoped.haploinsufficiency_score == 3
    assert resp.gene_symbol == 'BRCA1'
    assert [p.source for p in resp.provenance] == [
        'HGNC',
        'ClinGen Gene Validity',
        'GenCC',
        'ClinGen Dosage Sensitivity',
    ]


def _validity_rows(
    hgnc_id: str,
    *curations: tuple[str, str, str],
    gene_symbol: str = 'GENE',
    dates: Sequence[str] | None = None,
) -> clingen_validity.ClinGenValidity:
    """ClinGen's table for one gene: a row per (term, mode, classification), each with its date from `dates`."""
    stated = dates if dates is not None else ['2020-01-01T00:00:00.000Z'] * len(curations)
    rows = [
        {
            'GENE SYMBOL': gene_symbol,
            'GENE ID (HGNC)': hgnc_id,
            'DISEASE LABEL': f'condition {mondo_id}',
            'DISEASE ID (MONDO)': mondo_id,
            'MOI': moi,
            'CLASSIFICATION': classification,
            'CLASSIFICATION DATE': date,
        }
        for (mondo_id, moi, classification), date in zip(curations, stated, strict=True)
    ]
    return clingen_validity.ClinGenValidity({hgnc_id.upper(): rows}, _TABLE_RELEASE)


def _gencc_rows(
    hgnc_id: str,
    *rows_spec: tuple[str, str, str, str, str, str],
    gene_symbol: str = 'GENE',
    dates: Sequence[str] | None = None,
) -> gencc.GenCC:
    """GenCC's table for one gene: a row per submission, each with its `submitted_as_date` from `dates`."""
    stated = dates if dates is not None else ['2020-01-01 00:00:00'] * len(rows_spec)
    rows = [
        {
            'gene_curie': hgnc_id,
            'gene_symbol': gene_symbol,
            'disease_title': f'condition {mondo_id}',
            'disease_curie': mondo_id,
            'classification_title': classification,
            'moi_curie': moi_curie,
            'moi_title': moi_title,
            'submitter_title': submitter,
            'submitted_as_date': date,
            'submitted_as_notes': notes,
            'submitted_run_date': _TABLE_RELEASE,
        }
        for (mondo_id, moi_curie, moi_title, submitter, classification, notes), date in zip(
            rows_spec, stated, strict=True
        )
    ]
    return gencc.GenCC({hgnc_id.upper(): rows}, _TABLE_RELEASE)


def test_gene_disease_returns_the_records_on_every_term_the_gene_is_curated_under() -> None:
    resp = _describe(
        _tables(
            validity=_validity_rows(
                'HGNC:1100',
                (_PARENT_TERM, 'AD', 'Limited'),
                (_CURATED_TERM, 'AD', 'Definitive'),
            ),
            gencc_table=_gencc_table('HGNC:1100', 'Strong', mondo_id='OMIM:123456'),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    # The weaker curation on the broader term stays beside the stronger one on the narrower term, and a
    # term outside MONDO is returned as its source writes it.
    assert [(e.source, e.mondo_id, e.assertions[0].validity_classification) for e in resp.entities] == [
        ('ClinGen Gene Validity', _PARENT_TERM, 'Limited'),
        ('ClinGen Gene Validity', _CURATED_TERM, 'Definitive'),
        ('GenCC', 'OMIM:123456', 'Strong'),
    ]


def test_a_classification_off_the_clingen_levels_keeps_its_word() -> None:
    resp = _describe(
        _tables(
            validity=_validity_rows(
                'HGNC:2',
                (_CURATED_TERM, 'AD', 'Refuted'),
                ('MONDO:0000102', 'AR', 'No Known Disease Relationship'),
            ),
            gencc_table=_gencc_table('HGNC:2', 'Supportive', mondo_id=_PARENT_TERM),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:2'),
    )
    assert [_assertions(e) for e in resp.entities] == [
        [('', 'Refuted')],
        [('', 'No Known Disease Relationship')],
        [('ClinGen', 'Supportive')],
    ]


def test_each_record_states_its_sources_own_mode_term() -> None:
    resp = _describe(
        _tables(
            validity=_validity_table('HGNC:1100', 'Definitive', 'XL'),
            gencc_table=_gencc_rows(
                'HGNC:1100',
                (_CURATED_TERM, 'HP:0001419', 'X-linked recessive', 'Submitter X', 'Strong', ''),
            ),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert [e.inheritance_term for e in resp.entities] == ['XL', 'X-linked recessive']


def test_x_linked_dominant_and_recessive_assertions_stay_two_records() -> None:
    resp = _describe(
        _tables(
            gencc_table=_gencc_rows(
                'HGNC:1100',
                (_CURATED_TERM, 'HP:0001419', 'X-linked recessive', 'Submitter X', 'Limited', ''),
                (_CURATED_TERM, 'HP:0001423', 'X-linked dominant', 'Submitter Y', 'Definitive', 'a narrative'),
            ),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert [(e.inheritance_term, e.assertions[0].validity_classification) for e in resp.entities] == [
        ('X-linked recessive', 'Limited'),
        ('X-linked dominant', 'Definitive'),
    ]


def test_an_assertion_stating_no_mode_fails_loud() -> None:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _describe(
            _tables(validity=_validity_table('HGNC:1100', 'Definitive', ' ')),
            gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
        )
    assert caught.value.code() is grpc.StatusCode.UNKNOWN
    assert 'states no mode of inheritance' in (caught.value.details() or '')


def test_a_clingen_record_stated_twice_keeps_both_assertions_in_table_order_each_with_its_date() -> None:
    resp = _describe(
        _tables(
            validity=_validity_rows(
                'HGNC:1100',
                (_CURATED_TERM, 'AD', 'Limited'),
                (_CURATED_TERM, 'AD', 'Definitive'),
                dates=['2023-05-02T16:00:00.000Z', '2019-11-20T17:00:00.000Z'],
            )
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    [entity] = resp.entities
    assert entity.inheritance_term == 'AD'
    # The later curation is the weaker one, and the table's order is not an order in time.
    assert [(a.validity_classification, a.assertion_date) for a in entity.assertions] == [
        ('Limited', '2023-05-02T16:00:00.000Z'),
        ('Definitive', '2019-11-20T17:00:00.000Z'),
    ]


def test_gencc_submitters_who_disagree_each_keep_their_own_classification_and_note() -> None:
    resp = _describe(
        _tables(
            gencc_table=_gencc_rows(
                'HGNC:1100',
                (_CURATED_TERM, 'HP:0000006', 'Autosomal dominant', 'Submitter X', 'Disputed Evidence', ''),
                (_CURATED_TERM, 'HP:0000006', 'Autosomal dominant', 'Submitter Y', 'Definitive', 'a mechanism note'),
                (_CURATED_TERM, 'HP:0000006', 'Autosomal dominant', 'Submitter Z', 'Supportive', ''),
                dates=['2018-03-30 13:31:56', '2024-08-29T00:00:00.000000Z', '2021-09-14'],
            )
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    [entity] = resp.entities
    assert _assertions(entity) == [
        ('Submitter X', 'Disputed Evidence'),
        ('Submitter Y', 'Definitive'),
        ('Submitter Z', 'Supportive'),
    ]
    assert [a.assertion_date for a in entity.assertions] == [
        '2018-03-30 13:31:56',
        '2024-08-29T00:00:00.000000Z',
        '2021-09-14',
    ]
    assert [a.mechanism_note for a in entity.assertions] == ['', 'a mechanism note', '']
    assert [s.text for s in entity.mechanism_statements] == ['a mechanism note']


def test_gene_disease_tells_an_absent_gene_from_one_with_no_validity_assertion() -> None:
    absent = _describe(
        _tables(hgnc_set=_hgnc_set({'HGNC:404040': 'GENE'})),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:404040'),
    )
    assert absent.coverage == gene_disease_pb2.GENE_COVERAGE_ABSENT
    assert not absent.entities
    assert not absent.gene_scoped.sources_holding_the_gene
    assert not absent.gene_scoped.HasField('haploinsufficiency_score')
    assert absent.raw.fields['clingen_dosage'].WhichOneof('kind') == 'null_value'

    held = _describe(
        _tables(dosage=_dosage_table('HGNC:9', 'Sufficient Evidence for Haploinsufficiency')),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:9'),
    )
    assert held.coverage == gene_disease_pb2.GENE_COVERAGE_NO_VALIDITY_ASSERTION
    assert not held.entities
    assert held.gene_scoped.sources_holding_the_gene == ['ClinGen Dosage Sensitivity']


def test_gene_disease_states_the_release_of_a_table_that_does_not_carry_the_gene() -> None:
    resp = _describe(
        gene_disease_backend.ReferenceTables(
            validity=_validity_table('HGNC:2', 'Definitive', 'AD', release='2026-03-03'),
            gencc=_gencc_table('HGNC:1100', 'Strong', release='2026-02-02'),
            dosage=clingen_dosage.ClinGenDosage({}, '2026-04-04'),
            hgnc=hgnc.HgncCompleteSet({'HGNC:1100': _gene('BRCA1')}, '2026-01-01'),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert resp.gene_scoped.sources_holding_the_gene == ['GenCC']
    assert [(p.source, list(p.dataset_versions), p.query) for p in resp.provenance] == [
        ('HGNC', ['2026-01-01'], 'HGNC:1100'),
        ('ClinGen Gene Validity', ['2026-03-03'], 'HGNC:1100'),
        ('GenCC', ['2026-02-02'], 'HGNC:1100'),
        ('ClinGen Dosage Sensitivity', ['2026-04-04'], 'HGNC:1100'),
    ]


def test_gene_disease_states_every_tables_release_for_a_gene_no_table_carries() -> None:
    resp = _describe(
        gene_disease_backend.ReferenceTables(
            validity=clingen_validity.ClinGenValidity({}, '2026-03-03'),
            gencc=gencc.GenCC({}, '2026-02-02'),
            dosage=clingen_dosage.ClinGenDosage({}, '2026-04-04'),
            hgnc=hgnc.HgncCompleteSet({'HGNC:404040': _gene('UNCURATED1')}, '2026-01-01'),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:404040'),
    )
    assert resp.coverage == gene_disease_pb2.GENE_COVERAGE_ABSENT
    assert [(p.source, list(p.dataset_versions)) for p in resp.provenance] == [
        ('HGNC', ['2026-01-01']),
        ('ClinGen Gene Validity', ['2026-03-03']),
        ('GenCC', ['2026-02-02']),
        ('ClinGen Dosage Sensitivity', ['2026-04-04']),
    ]


@pytest.mark.parametrize(
    'tables',
    [
        _tables(
            validity=_validity_table('HGNC:1100', 'Definitive', 'AD', gene_symbol='TABLE1'),
            hgnc_set=_hgnc_set(_ANOTHER_GENE),
        ),
        _tables(
            gencc_table=_gencc_table('HGNC:1100', 'Definitive', gene_symbol='TABLE1'),
            hgnc_set=_hgnc_set(_ANOTHER_GENE),
        ),
        _tables(
            dosage=_dosage_table('HGNC:1100', 'No Evidence for Haploinsufficiency', gene_symbol='TABLE1'),
            hgnc_set=_hgnc_set(_ANOTHER_GENE),
        ),
    ],
    ids=['clingen_validity', 'gencc', 'clingen_dosage'],
)
def test_gene_disease_names_a_gene_the_hgnc_set_lacks_from_whichever_table_carries_it(
    tables: gene_disease_backend.ReferenceTables,
) -> None:
    resp = _describe(tables, gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'))
    assert resp.gene_symbol == 'TABLE1'
    assert not resp.previous_symbols
    assert not resp.HasField('hgnc')
    assert 'HGNC' not in [p.source for p in resp.provenance]


def test_gene_disease_names_an_uncurated_gene_from_the_hgnc_set() -> None:
    resp = _describe(
        _tables(
            validity=_validity_table('HGNC:1100', 'Definitive', 'AD'),
            hgnc_set=_hgnc_set({'HGNC:404040': 'UNCURATED1'}),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:404040'),
    )
    assert resp.coverage == gene_disease_pb2.GENE_COVERAGE_ABSENT
    assert resp.gene_symbol == 'UNCURATED1'
    assert [list(p.dataset_versions) for p in resp.provenance if p.source == 'HGNC'] == [[_HGNC_VERSION]]


def test_gene_disease_answers_a_renamed_gene_under_its_approved_symbol_with_its_previous_ones() -> None:
    renamed = hgnc.HgncCompleteSet({'HGNC:1100': _gene('CURRENT1', previous=('FORMER1', 'FORMER0'))}, _HGNC_VERSION)
    resp = _describe(
        _tables(validity=_validity_table('HGNC:1100', 'Definitive', 'AD', gene_symbol='FORMER1'), hgnc_set=renamed),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert resp.gene_symbol == 'CURRENT1'
    assert resp.previous_symbols == ['FORMER1', 'FORMER0']
    assert resp.coverage == gene_disease_pb2.GENE_COVERAGE_CURATED
    assert 'HGNC' in [p.source for p in resp.provenance]
    rows = resp.raw.fields['clingen_validity'].struct_value.fields['rows'].list_value.values
    assert rows[0].struct_value.fields['GENE SYMBOL'].string_value == 'FORMER1'


def test_gene_disease_carries_what_the_hgnc_set_records_of_the_gene() -> None:
    recorded = _gene(
        'CURRENT1',
        previous=('FORMER1',),
        listed_previous=('FORMER1', 'MOVED1'),
        name='current gene 1',
        aliases=('ALIAS1', 'ALIAS2'),
        ensembl_gene_id='ENSG00000000101',
        uniprot_ids=('P00101', 'Q00102'),
    )
    resp = _describe(
        _tables(hgnc_set=hgnc.HgncCompleteSet({'HGNC:1100': recorded}, _HGNC_VERSION)),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert resp.hgnc == gene_disease_pb2.HgncGene(
        name='current gene 1',
        alias_symbols=['ALIAS1', 'ALIAS2'],
        ensembl_gene_id='ENSG00000000101',
        uniprot_ids=['P00101', 'Q00102'],
        previous_symbols=['FORMER1', 'MOVED1'],
    )


def test_gene_disease_states_no_ensembl_id_for_a_gene_the_hgnc_set_records_none_for() -> None:
    resp = _describe(
        _tables(hgnc_set=hgnc.HgncCompleteSet({'HGNC:1100': _gene('CURRENT1', name='current gene 1')}, _HGNC_VERSION)),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert resp.hgnc.name == 'current gene 1'
    assert resp.hgnc.ensembl_gene_id == ''


def test_gene_disease_fails_an_id_neither_the_hgnc_set_nor_a_table_holds() -> None:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _describe(
            _tables(
                validity=_validity_table('HGNC:1100', 'Definitive', 'AD'),
                hgnc_set=_hgnc_set({'HGNC:1100': 'BRCA1'}),
            ),
            gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:404040'),
        )
    assert caught.value.code() is grpc.StatusCode.NOT_FOUND
    assert authored_status.authored(caught.value)
    assert 'no gene under HGNC:404040' in (caught.value.details() or '')


def test_gene_disease_reads_an_id_hgnc_holds_unapproved_as_one_the_set_lacks() -> None:
    unapproved = hgnc.HgncCompleteSet.from_bytes(
        b'hgnc_id\tsymbol\tname\tstatus\talias_symbol\tprev_symbol\tensembl_gene_id\tuniprot_ids\n'
        b'HGNC:1100\tBRCA1\tBRCA1 DNA repair associated\tApproved\t\t\t\t\n'
        b'HGNC:2\tGONE\tgone gene\tEntry Withdrawn\t\t\t\t\n',
        version=_HGNC_VERSION,
    )
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _describe(
            _tables(hgnc_set=unapproved),
            gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:2'),
        )
    assert caught.value.code() is grpc.StatusCode.NOT_FOUND
    assert 'no gene under HGNC:2' in (caught.value.details() or '')

    held = _describe(
        _tables(dosage=_dosage_table('HGNC:2', 'No Evidence for Haploinsufficiency'), hgnc_set=unapproved),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:2'),
    )
    assert held.gene_symbol == 'GENE'
    assert 'HGNC' not in [p.source for p in held.provenance]


def test_gene_disease_takes_the_first_table_symbol_where_two_spell_it_differently() -> None:
    resp = _describe(
        _tables(
            validity=_validity_table('HGNC:1100', 'Definitive', 'AD', gene_symbol='CURRENT1'),
            dosage=_dosage_table('HGNC:1100', 'No Evidence for Haploinsufficiency', gene_symbol='FORMER1'),
            hgnc_set=_hgnc_set(_ANOTHER_GENE),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert resp.gene_symbol == 'CURRENT1'
    row = resp.raw.fields['clingen_dosage'].struct_value.fields['row'].struct_value
    assert row.fields['GENE SYMBOL'].string_value == 'FORMER1'


def test_gene_disease_dosage_zero_is_present_not_absent() -> None:
    resp = _describe(
        _tables(dosage=_dosage_table('HGNC:3', 'No Evidence for Haploinsufficiency')),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:3'),
    )
    assert resp.gene_scoped.HasField('haploinsufficiency_score')
    assert resp.gene_scoped.haploinsufficiency_score == 0


def test_gene_disease_carries_a_mechanism_narrative_on_the_entity_it_was_filed_under() -> None:
    resp = _describe(
        _tables(gencc_table=_gencc_table('HGNC:1100', 'Definitive', notes='loss-of-function mechanism')),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    entity_statements = [s for entity in resp.entities for s in entity.mechanism_statements]
    assert [(s.source, s.context, s.text) for s in entity_statements] == [
        ('GenCC', 'condition', 'loss-of-function mechanism')
    ]


def test_gene_disease_answers_a_gene_carrying_a_mode_outside_the_framework() -> None:
    resp = _describe(
        _tables(
            validity=_validity_table('HGNC:1100', 'Definitive', 'AR'),
            gencc_table=_gencc_table(
                'HGNC:1100', 'Supportive', moi_curie='HP:0010984', moi_title='Digenic inheritance'
            ),
        ),
        gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100'),
    )
    assert [(e.source, e.inheritance_term) for e in resp.entities] == [
        ('ClinGen Gene Validity', 'AR'),
        ('GenCC', 'Digenic inheritance'),
    ]


def test_gene_disease_is_served_from_the_reference_dumps(
    monkeypatch: pytest.MonkeyPatch,
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
) -> None:
    _seed_live_bucket(monkeypatch, gcs_bucket, gcs_endpoint)

    async def run() -> gene_disease_pb2.DescribeGeneResponse:
        async with (
            contextlib.AsyncExitStack() as stack,
            destinations.admitting_client(
                timeout=httpx2.Timeout(10.0), transport=httpx2.MockTransport(_no_network)
            ) as http_client,
        ):
            deps = deps_mod.Deps(
                authorizer=authz.authorizer(),
                http_client=http_client,
                stack=stack,
                open_resources=resources_mod.opener_from_env(stack),
                check_release=reference_release.unused,
            )
            async with authz.gated(functools.partial(interface.register, deps=deps)) as channel:
                return await gene_disease_pb2_grpc.GeneDiseaseStub(channel).DescribeGene(
                    gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100')
                )

    resp = asyncio.run(run())
    assert resp.gene_symbol == 'BRCA1'
    hgnc_stamps = [p for p in resp.provenance if p.source == 'HGNC']
    assert [list(p.dataset_versions) for p in hgnc_stamps] == [[gene_disease_backend._HGNC_VERSION]]
    assert {e.source for e in resp.entities} == {'ClinGen Gene Validity', 'GenCC'}
    assert all(e.mondo_id.startswith('MONDO:') for e in resp.entities)
    assert all(e.assertions for e in resp.entities)


@contextlib.asynccontextmanager
async def _registered_on_the_bucket() -> AsyncIterator[gene_disease_pb2_grpc.GeneDiseaseAsyncStub]:
    """The interface registered as the image registers it, live, on the bucket the environment names."""
    async with (
        contextlib.AsyncExitStack() as stack,
        destinations.admitting_client(
            timeout=httpx2.Timeout(10.0), transport=httpx2.MockTransport(_no_network)
        ) as http_client,
    ):
        deps = deps_mod.Deps(
            authorizer=authz.authorizer(),
            http_client=http_client,
            stack=stack,
            open_resources=resources_mod.opener_from_env(stack),
            check_release=reference_release.unused,
        )
        async with authz.gated(functools.partial(interface.register, deps=deps)) as channel:
            yield gene_disease_pb2_grpc.GeneDiseaseStub(channel)


_BRCA1 = gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:1100')


def test_calls_after_the_first_read_nothing_from_the_bucket(
    monkeypatch: pytest.MonkeyPatch,
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
) -> None:
    _seed_live_bucket(monkeypatch, gcs_bucket, gcs_endpoint)

    async def run() -> tuple[gene_disease_pb2.DescribeGeneResponse, gene_disease_pb2.DescribeGeneResponse]:
        async with _registered_on_the_bucket() as stub:
            first = await stub.DescribeGene(_BRCA1)
            for blob in list(gcs_bucket.list_blobs()):
                blob.delete()
            return first, await stub.DescribeGene(_BRCA1)

    first, second = asyncio.run(run())
    assert first.gene_symbol == 'BRCA1'
    assert second.gene_symbol == 'BRCA1'
    assert {e.source for e in second.entities} == {'ClinGen Gene Validity', 'GenCC'}


def test_a_dump_that_does_not_parse_fails_the_call_as_a_fault_and_never_as_an_uncurated_gene(
    monkeypatch: pytest.MonkeyPatch,
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
) -> None:
    _seed_live_bucket(monkeypatch, gcs_bucket, gcs_endpoint)
    gcs_bucket.blob(gene_disease_backend._GENCC_OBJECT).upload_from_string(b'not a GenCC table')

    async def run() -> grpc.aio.AioRpcError:
        async with _registered_on_the_bucket() as stub:
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.DescribeGene(_BRCA1)
            return failed.value

    failure = asyncio.run(run())
    assert failure.code() == grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'the gene-disease reference tables' in details
    assert gcs_bucket.name is not None
    assert gcs_bucket.name not in details


def test_the_call_after_a_failed_load_loads_the_dumps_again(
    monkeypatch: pytest.MonkeyPatch,
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
) -> None:
    _seed_live_bucket(monkeypatch, gcs_bucket, gcs_endpoint)
    dumps = _reference_blobs()

    async def run() -> tuple[grpc.StatusCode, gene_disease_pb2.DescribeGeneResponse]:
        async with _registered_on_the_bucket() as stub:
            gcs_bucket.blob(gene_disease_backend._VALIDITY_OBJECT).delete()
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.DescribeGene(_BRCA1)
            gcs_bucket.blob(gene_disease_backend._VALIDITY_OBJECT).upload_from_string(
                dumps[gene_disease_backend._VALIDITY_OBJECT]
            )
            return failed.value.code(), await stub.DescribeGene(_BRCA1)

    code, answer = asyncio.run(run())
    assert code == grpc.StatusCode.UNAVAILABLE
    assert answer.gene_symbol == 'BRCA1'
    assert 'ClinGen Gene Validity' in {e.source for e in answer.entities}


@pytest.mark.parametrize('missing', gene_disease_backend._REFERENCE_OBJECTS)
def test_registration_fails_when_a_reference_object_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
    missing: str,
) -> None:
    _seed_live_bucket(monkeypatch, gcs_bucket, gcs_endpoint, omit=missing)

    async def run() -> None:
        async with (
            contextlib.AsyncExitStack() as stack,
            destinations.admitting_client(
                timeout=httpx2.Timeout(10.0), transport=httpx2.MockTransport(_no_network)
            ) as http_client,
        ):
            deps = deps_mod.Deps(
                authorizer=authz.authorizer(),
                http_client=http_client,
                stack=stack,
                open_resources=resources_mod.opener_from_env(stack),
                check_release=reference_release.unused,
            )
            async with authz.gated(functools.partial(interface.register, deps=deps)):
                pass

    with pytest.raises(RuntimeError, match=re.escape(missing)):
        asyncio.run(run())


def test_the_hgnc_object_is_where_the_mirror_writes_the_complete_set() -> None:
    pinned = manifest.load()
    read = dataclasses.replace(pinned.table('hgnc-complete-set'), version=gene_disease_backend._HGNC_VERSION)
    assert f'{pinned.dataset}/{read.object}' == gene_disease_backend._HGNC_OBJECT


def test_the_hgnc_release_is_not_ahead_of_the_one_the_manifest_pins() -> None:
    pinned = dt.date.fromisoformat(manifest.load().table('hgnc-complete-set').version)
    assert dt.date.fromisoformat(gene_disease_backend._HGNC_VERSION) <= pinned
