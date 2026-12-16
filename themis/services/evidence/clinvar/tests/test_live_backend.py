"""Live `ClinVar` RPCs over in-process gRPC and `httpx2.MockTransport`."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
import json
import pathlib
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping, Sequence

import clinvar_proto
import grpc
import grpc.aio
import httpx2
import pytest

from themis.common import authored_status
from themis.rpc import auth_pb2, clinvar_pb2, clinvar_pb2_grpc
from themis.services.evidence import deps as deps_mod
from themis.services.evidence import provenance
from themis.services.evidence.clinvar import interface
from themis.services.evidence.tests import authz
from themis.services.evidence.upstreams import clinvar as clinvar_upstream
from themis.services.evidence.upstreams import destinations
from themis.testing import auth as auth_fixture
from themis.testing import reference_release

_RETRIEVED_AT = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)

_FIXTURES = pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures'
_NF1_TRANSCRIPT = 'NM_001042492.3'
_NF1_STRUCTURE = json.loads((_FIXTURES / 'transcript_structure.json').read_bytes())
_CLINVAR_JSON = json.loads((_FIXTURES / 'clinvar.json').read_bytes())
_EXPERT_PANEL_XML = (_FIXTURES / 'clinvar_vcv_expert_panel.xml').read_bytes()
_OBSERVATIONS_XML = (_FIXTURES / 'clinvar_vcv_observations.xml').read_bytes()
_VV_METADATA = {
    'metadata': {
        'variantvalidator_version': '4.0.1.dev7+gbdab9c72f',
        'vvdb_version': 'vvdb_2025_3',
        'vvta_version': 'vvta_2025_02',
    }
}


def _summary_item(
    uid: str,
    accession: str,
    title: str,
    classification: str,
    review_status: str,
    *,
    span: tuple[int, int] | None = None,
    alleles: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """One esummary record: placed by `span` alone, or holding `alleles` as `_allele` builds them."""
    locations = [{'assembly_name': 'GRCh38', 'start': str(span[0]), 'stop': str(span[1])}] if span is not None else []
    return {
        'uid': uid,
        'accession': accession,
        'title': title,
        'germline_classification': {
            'description': classification,
            'review_status': review_status,
            'trait_set': [{'trait_name': 'Neurofibromatosis, type 1'}],
        },
        'variation_set': [{'variation_loc': locations}] if alleles is None else list(alleles),
    }


def _allele(
    start: int,
    stop: int,
    *,
    chromosome: str = '2',
    spdi: str = '',
    assembly: str = 'GRCh38',
    outer: tuple[int, int] | None = None,
) -> dict[str, object]:
    """One allele of an esummary record as ClinVar places it: `spdi` where it states the exact change."""
    return {
        'canonical_spdi': spdi,
        'variation_loc': [
            {
                'assembly_name': assembly,
                'chr': chromosome,
                'start': str(start),
                'stop': str(stop),
                'inner_start': '',
                'inner_stop': '',
                'outer_start': '' if outer is None else str(outer[0]),
                'outer_stop': '' if outer is None else str(outer[1]),
            }
        ],
    }


def _eutils_handler(
    *,
    term_substrings: Sequence[str],
    items: Sequence[Mapping[str, object]],
    total: int,
    archives: Mapping[str, bytes] | None = None,
) -> Callable[[httpx2.Request], httpx2.Response]:
    uids = [str(item['uid']) for item in items]
    by_uid = {str(item['uid']): item for item in items}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith('/efetch.fcgi'):
            assert archives is not None, 'an unset accession names no archive to fetch'
            vcv = request.url.params.get('id') or ''
            assert vcv in archives
            return httpx2.Response(200, content=archives[vcv])
        if request.url.path.endswith('/esearch.fcgi'):
            term = request.url.params.get('term') or ''
            for substring in term_substrings:
                assert substring in term
            retstart = int(request.url.params.get('retstart') or '0')
            retmax = int(request.url.params.get('retmax') or '20')
            return httpx2.Response(
                200,
                json={'esearchresult': {'count': str(total), 'idlist': uids[retstart : retstart + retmax]}},
            )
        assert request.url.path.endswith('/esummary.fcgi')
        form = urllib.parse.parse_qs(request.content.decode())
        requested_uids = [u for u in form.get('id', [''])[0].split(',') if u]
        assert requested_uids
        return httpx2.Response(
            200,
            json={'result': {'uids': requested_uids, **{u: by_uid[u] for u in requested_uids}}},
        )

    return handler


def _run[T](
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx2.Request], httpx2.Response],
    call: Callable[[clinvar_pb2_grpc.ClinVarAsyncStub], Awaitable[T]],
    *,
    session: auth_pb2.SessionContext = auth_fixture.SESSION,
    caller: auth_fixture.Metadata = authz.AGENT,
) -> T:
    """Run `call` as `caller` against the live backend, the agent's session being `session`."""
    monkeypatch.setenv('THEMIS_CLINVAR_BACKEND', 'live')
    monkeypatch.setattr(clinvar_upstream, '_RATE_LIMIT_DELAY_S', 0)
    # One as-of time for every call of a test, so two answers can be compared whole.
    monkeypatch.setattr(provenance, 'utcnow', lambda: _RETRIEVED_AT)

    async def run() -> T:
        async with (
            contextlib.AsyncExitStack() as stack,
            destinations.admitting_client(
                timeout=httpx2.Timeout(10.0), transport=httpx2.MockTransport(handler)
            ) as http_client,
        ):
            deps = deps_mod.Deps(
                authorizer=authz.authorizer(),
                http_client=http_client,
                stack=stack,
                open_resources=reference_release.unused_resources,
                check_release=reference_release.unused,
            )
            register = functools.partial(interface.register, deps=deps)
            async with authz.gated(register, session=session, caller=caller) as channel:
                return await call(clinvar_pb2_grpc.ClinVarStub(channel))

    return asyncio.run(run())


def test_clinvar_maps_records_and_the_pool_census(monkeypatch: pytest.MonkeyPatch) -> None:
    vcv = 'VCV000000576'
    handler = _eutils_handler(
        term_substrings=('PAH[gene]',),
        items=[
            _summary_item(
                '1',
                'VCV000000001',
                'NM_000277.3(PAH):c.1222C>T',
                'Pathogenic',
                'reviewed by expert panel',
            ),
            _summary_item(
                '2',
                'VCV000000002',
                'GRCh38/hg38 12q23.2(chr12:102836885-102917603)x1',
                'Pathogenic',
                'criteria provided, multiple submitters, no conflicts',
            ),
            _summary_item(
                '3',
                'VCV000000003',
                'NM_000277.3(PAH):c.1315+1G>A',
                'Pathogenic',
                'criteria provided, single submitter',
            ),
        ],
        total=731,
        archives={vcv: _EXPERT_PANEL_XML},
    )

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(vcv=vcv, gene='PAH', max_pool_records=2)),
    )
    assert resp.this_variant.clinvar_id == vcv
    assert resp.this_variant.classification == 'Pathogenic'
    assert 'Phenylketonuria' in resp.this_variant.conditions
    assert 'not provided' in resp.this_variant.conditions
    assert [r.clinvar_id for r in resp.classified_in_gene] == ['VCV000000001', 'VCV000000002']
    assert resp.classified_in_gene[0].review_stars == 3
    assert resp.provenance[0].source == 'NCBI ClinVar (E-utilities)'
    assert resp.total_in_gene == 731
    assert resp.considered_in_gene == 2
    assert resp.pool_truncated
    assert [s.scv for s in resp.this_variant.submissions] == ['SCV000110366', 'SCV000852099']
    lab, panel = resp.this_variant.submissions
    assert lab.organization_category == 'laboratory'
    assert lab.assertion_method == 'EGL Classification Definitions 2015'
    assert '23500595' in lab.pubmed_ids
    assert panel.erepo_url.startswith('https://erepo.clinicalgenome.org/')
    assert [(z.zygosity, z.count) for z in lab.observations[0].zygosities] == [
        ('Homozygote', 4),
        ('SingleHeterozygote', 67),
    ]
    assert lab.observations[0].variant_alleles == 71
    assert not resp.classified_in_gene[0].submissions
    coding = resp.classified_in_gene[0].coding_span
    assert coding.transcript == 'NM_000277.3'
    assert (coding.start.position, coding.end.position) == (1222, 1222)
    assert coding.start.region == clinvar_pb2.CODING_REGION_CDS
    assert not resp.classified_in_gene[1].HasField('coding_span')
    assert list(resp.records_with_unparsed_hgvs) == ['VCV000000002']
    assert 'PAH[gene]' in resp.esearch_term
    assert resp.variation_archive.accession == vcv
    assert resp.variation_archive.variation_type == 'single nucleotide variant'
    assert resp.variation_archive.record_type == clinvar_proto.clinvar_pb2.VariationArchiveType.RECORD_TYPE_CLASSIFIED


def test_clinvar_omits_an_unstated_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unstated count must stay absent — read as 0 it becomes an observation of nobody."""
    vcv = 'VCV000000009'
    unstated_zygosity_xml = _OBSERVATIONS_XML.replace(
        b'<Attribute Type="Homozygote" integerValue="1" />',
        b'<Attribute Type="Homozygote" />',
    )
    handler = _eutils_handler(
        term_substrings=('HFE[gene]',),
        items=[],
        total=0,
        archives={vcv: unstated_zygosity_xml},
    )

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(vcv=vcv, gene='HFE', max_pool_records=50)),
    )
    registry_sub = next(s for s in resp.this_variant.submissions if s.scv == 'SCV003931195')
    mapped = registry_sub.observations[0]
    assert not mapped.HasField('variant_alleles')
    assert [z.zygosity for z in mapped.zygosities] == ['Homozygote']
    assert not mapped.zygosities[0].HasField('count')


def test_clinvar_surfaces_the_review_status_phrase_behind_the_stars(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pool record carries no submissions, so the record itself must state its consensus tier."""
    handler = _eutils_handler(
        term_substrings=('BRCA1[gene]',),
        items=[
            _summary_item('1', 'VCV000000001', 'NM_007294.4(BRCA1):c.1A>G', 'Pathogenic', 'reviewed by expert panel'),
            _summary_item(
                '2', 'VCV000000002', 'NM_007294.4(BRCA1):c.2A>G', 'Pathogenic', 'criteria provided, single submitter'
            ),
        ],
        total=2,
    )

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(gene='BRCA1', max_pool_records=50)),
    )
    assert [r.review_status for r in resp.classified_in_gene] == [
        'reviewed by expert panel',
        'criteria provided, single submitter',
    ]
    assert [r.review_stars for r in resp.classified_in_gene] == [3, 1]


def test_an_unnamed_variation_answers_with_the_gene_pool_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The crosswalk naming no ClinVar variation is the ordinary case for a novel allele.

    There is nothing to fetch, so nothing is fetched — and the absence of `this_variant` is the
    request's own, never a lookup that came back empty.
    """
    esearch_gene = _CLINVAR_JSON['esearch_gene']['esearchresult']
    esummary_result = _CLINVAR_JSON['esummary_gene']['result']
    fixture_items = [esummary_result[uid] for uid in esummary_result['uids']]
    handler = _eutils_handler(
        term_substrings=('NF1[gene]',),
        items=fixture_items,
        total=int(esearch_gene['count']),
    )

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(gene='NF1', max_pool_records=5)),
    )
    assert not resp.HasField('this_variant')
    assert not resp.HasField('variation_archive')
    assert len(resp.classified_in_gene) == 5
    assert [p.source for p in resp.provenance] == ['NCBI ClinVar (E-utilities)']


def test_search_coding_span_searches_the_projected_interval_and_keeps_every_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The census the classification-scoped pool cannot give: the benign and VUS arms of *_INF."""
    # c.3496..3498 on NF1 NM_001042492.3 spans exon 26's last base (31232881) into exon 27 (31233003).
    eutils = _eutils_handler(
        term_substrings=('NF1[gene]', '31232881:31233003[Base Position]'),
        items=[
            _summary_item(
                '1',
                'VCV000000001',
                f'{_NF1_TRANSCRIPT}(NF1):c.3496G>C',
                'Likely benign',
                'criteria provided, single submitter',
                span=(31232881, 31232881),
            ),
            _summary_item(
                '2',
                'VCV000000002',
                f'{_NF1_TRANSCRIPT}(NF1):c.3497T>G',
                'Uncertain significance',
                'criteria provided, single submitter',
                span=(31233002, 31233002),
            ),
            _summary_item(
                '3',
                'VCV000000003',
                'GRCh38/hg38 17q11.2(chr17:31232000-31234000)x1',
                'Pathogenic',
                'criteria provided, multiple submitters, no conflicts',
                span=(31232000, 31234000),
            ),
        ],
        total=3,
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == '/hello/':
            return httpx2.Response(200, json=_VV_METADATA)
        if request.url.host == 'rest.variantvalidator.org':
            assert request.url.path.endswith(f'/{_NF1_TRANSCRIPT}/{_NF1_TRANSCRIPT}/refseq/GRCh38')
            return httpx2.Response(200, json=_NF1_STRUCTURE)
        return eutils(request)

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.SearchCodingSpan(
            clinvar_pb2.SearchCodingSpanRequest(
                transcript=_NF1_TRANSCRIPT, cds_start=3496, cds_end=3498, max_records=50
            )
        ),
    )
    assert resp.gene == 'NF1'
    assert (resp.searched_span.start, resp.searched_span.end) == (31232881, 31233003)
    assert {r.classification for r in resp.records} == {'Likely benign', 'Uncertain significance', 'Pathogenic'}
    assert list(resp.records_with_unparsed_hgvs) == ['VCV000000003']
    assert (resp.total_in_span, resp.considered_in_span, resp.span_truncated) == (3, 3, False)
    assert {p.source for p in resp.provenance} == {
        'VariantValidator gene2transcripts',
        'NCBI ClinVar (E-utilities)',
    }
    assert '31232881:31233003[Base Position]' in resp.esearch_term
    assert resp.variantvalidator_transcript['reference'] == _NF1_TRANSCRIPT


# ---- The ClinVar mask (sandbox-rpc-exposure.md, "What a masked answer hides") --------------------
# Coordinates and accessions are invented, except where an answer has to be placed on the recorded
# exon table or archive of this suite's standing example, NF1 c.3496 on chromosome 17.

# Two small-variant entries and one structural-variant entry, on chromosome 2.
_MASK = authz.masked_session(
    small_variants=[('chr2', 5200, 5200), ('chr2', 5310, 5312)], structural_variants=[('chr2', 90000, 94999)]
)
# A mask none of whose entries lies on a chromosome any record below is placed on.
_MASK_ELSEWHERE = authz.masked_session(
    small_variants=[('chr3', 5200, 5200)], structural_variants=[('chr3', 1, 200_000_000)]
)

_CNV_TITLE = 'GRCh38/hg38 2p25.3(chr2:88000-91000)x1'

# A gene's pool of ten records, each with the alleles its esummary states and whether `_MASK` leaves it.
_POOL: Sequence[tuple[str, str, Sequence[Mapping[str, object]], bool]] = [
    ('VCV000000001', 'NM_000001.1(GENE1):c.10A>G', [_allele(5200, 5200, spdi='NC_000002.12:5199:A:G')], False),
    ('VCV000000002', 'NM_000001.1(GENE1):c.11C>T', [_allele(5201, 5201, spdi='NC_000002.12:5200:C:T')], True),
    ('VCV000000003', 'NM_000001.1(GENE1):c.121_122del', [_allele(5311, 5312, spdi='NC_000002.12:5310:TC:')], False),
    # An insertion, written as the two bases it lies between: 5312 is masked.
    ('VCV000000004', 'NM_000001.1(GENE1):c.122_123insA', [_allele(5312, 5313, spdi='NC_000002.12:5312::A')], False),
    # A haplotype: one of its two alleles is at a masked base.
    (
        'VCV000000005',
        'NM_000001.1(GENE1):c.[10A>C;900G>A]',
        [_allele(5200, 5200, spdi='NC_000002.12:5199:A:C'), _allele(7000, 7000, spdi='NC_000002.12:6999:G:A')],
        False,
    ),
    # An exon deletion with no canonical SPDI, across both small-variant entries.
    ('VCV000000006', 'NM_000001.1(GENE1):c.5-20_95+30del', [_allele(5100, 5899)], True),
    # A copy-number loss whose outer bounds alone reach the structural-variant entry.
    ('VCV000000007', _CNV_TITLE, [_allele(88500, 89500, outer=(88000, 91000))], False),
    # A substitution inside the structural-variant entry.
    ('VCV000000008', 'NM_000001.1(GENE1):c.700G>A', [_allele(90500, 90500, spdi='NC_000002.12:90499:G:A')], True),
    # A copy-number loss placed on GRCh37 only, at the structural-variant entry's own coordinates.
    ('VCV000000009', _CNV_TITLE, [_allele(90000, 94999, assembly='GRCh37')], True),
    # The second entry's deletion as another record writes it, two repeat units to the right.
    ('VCV000000010', 'NM_000001.1(GENE1):c.125_126del', [_allele(5315, 5316, spdi='NC_000002.12:5314:TC:')], True),
]


def _pool_handler(*, total: int = len(_POOL)) -> Callable[[httpx2.Request], httpx2.Response]:
    items = [
        _summary_item(str(uid), accession, title, 'Pathogenic', 'criteria provided, single submitter', alleles=alleles)
        for uid, (accession, title, alleles, _) in enumerate(_POOL, start=1)
    ]
    return _eutils_handler(term_substrings=('GENE1[gene]',), items=items, total=total)


def _describe_pool(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session: auth_pb2.SessionContext,
    caller: auth_fixture.Metadata = authz.AGENT,
    total: int = len(_POOL),
) -> clinvar_pb2.DescribeVariantResponse:
    return _run(
        monkeypatch,
        _pool_handler(total=total),
        lambda stub: stub.DescribeVariant(
            clinvar_pb2.DescribeVariantRequest(gene='GENE1', max_pool_records=len(_POOL))
        ),
        session=session,
        caller=caller,
    )


def test_the_gene_pool_holds_the_records_the_mask_leaves_and_counts_only_those(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resp = _describe_pool(monkeypatch, session=_MASK)

    assert [r.clinvar_id for r in resp.classified_in_gene] == [accession for accession, _, _, stays in _POOL if stays]
    assert (resp.total_in_gene, resp.considered_in_gene, resp.pool_truncated) == (5, 5, False)


def test_a_truncated_pool_keeps_the_records_it_never_fetched_in_its_matched_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Records beyond the bound cannot be placed, so only the five dropped ones leave either count."""
    resp = _describe_pool(monkeypatch, session=_MASK, total=40)

    assert (resp.total_in_gene, resp.considered_in_gene, resp.pool_truncated) == (35, 5, True)


def test_a_hidden_record_that_the_pool_s_filter_removes_leaves_both_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Of two benign records that the search matched, the one at a masked base is not counted."""
    single_submitter = 'criteria provided, single submitter'
    items = [
        _summary_item(
            '1',
            'VCV000000001',
            'NM_000001.1(GENE1):c.11C>T',
            'Pathogenic',
            single_submitter,
            alleles=[_allele(5201, 5201, spdi='NC_000002.12:5200:C:T')],
        ),
        _summary_item(
            '2',
            'VCV000000002',
            'NM_000001.1(GENE1):c.10A>G',
            'Likely benign',
            single_submitter,
            alleles=[_allele(5200, 5200, spdi='NC_000002.12:5199:A:G')],
        ),
        _summary_item(
            '3',
            'VCV000000003',
            'NM_000001.1(GENE1):c.900G>A',
            'Likely benign',
            single_submitter,
            alleles=[_allele(7000, 7000, spdi='NC_000002.12:6999:G:A')],
        ),
    ]
    session = authz.masked_session(small_variants=[('chr2', 5200, 5200)])

    resp = _run(
        monkeypatch,
        _eutils_handler(term_substrings=('GENE1[gene]',), items=items, total=3),
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(gene='GENE1', max_pool_records=10)),
        session=session,
    )

    assert [r.clinvar_id for r in resp.classified_in_gene] == ['VCV000000001']
    assert (resp.total_in_gene, resp.considered_in_gene, resp.pool_truncated) == (2, 2, False)


def test_a_masked_pool_states_the_search_that_was_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service sent the same requests, so the term and the provenance entries are those of any call."""
    masked = _describe_pool(monkeypatch, session=_MASK)
    unmasked = _describe_pool(monkeypatch, session=auth_fixture.SESSION)

    assert masked.esearch_term == unmasked.esearch_term
    assert masked.provenance == unmasked.provenance


def test_the_gene_pool_is_whole_for_a_call_without_a_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer identity acts for no Analysis, so no session's mask applies to its call."""
    resp = _describe_pool(monkeypatch, session=_MASK, caller=authz.CLU)

    assert [r.clinvar_id for r in resp.classified_in_gene] == [accession for accession, _, _, _ in _POOL]
    assert (resp.total_in_gene, resp.considered_in_gene) == (10, 10)


@pytest.mark.parametrize('session', [auth_fixture.SESSION, _MASK_ELSEWHERE], ids=['the-empty-mask', 'a-mask-elsewhere'])
def test_a_mask_that_hides_nothing_leaves_describe_variant_s_answer_as_it_is(
    monkeypatch: pytest.MonkeyPatch, session: auth_pb2.SessionContext
) -> None:
    unmasked = _describe_pool(monkeypatch, session=_MASK, caller=authz.CLU)

    assert _describe_pool(monkeypatch, session=session) == unmasked


# The recorded archive of VCV001731988, and the attributes that place its allele on GRCh38.
_ARCHIVE_VCV = 'VCV001731988'
_ARCHIVE = (_FIXTURES / 'clinvar_vcv.xml').read_bytes()
_ARCHIVE_PLACEMENT = (
    b'start="31232881" stop="31232881" display_start="31232881" display_stop="31232881" variantLength="1" '
    b'positionVCF="31232881" referenceAlleleVCF="G" alternateAlleleVCF="C"'
)
# What efetch answered a never-issued accession with, recorded off the live endpoint.
_NO_RECORD_ENVELOPE = (_FIXTURES / 'clinvar_efetch_no_record.xml').read_bytes()


# Where the archive opens its allele, and where it states the allele's canonical SPDI.
_ARCHIVE_ALLELE = b'<SimpleAllele AlleleID="1789020" VariationID="1731988">'
_ARCHIVE_SPDI = b'<CanonicalSPDI>NC_000017.11:31232880:G:C</CanonicalSPDI>'


def _archive_placed(placement: bytes, *, spdi: bool = True) -> bytes:
    """The recorded archive with its allele placed otherwise on chromosome 17, at invented coordinates.

    Args:
        placement: The attributes that place the allele on GRCh38.
        spdi: Whether the allele keeps its canonical SPDI, which is what says its exact change is known.
    """
    for recorded in (_ARCHIVE_PLACEMENT, _ARCHIVE_SPDI, _ARCHIVE_ALLELE):
        assert _ARCHIVE.count(recorded) == 1, f'the fixture no longer holds {recorded!r} once'
    placed = _ARCHIVE.replace(_ARCHIVE_PLACEMENT, placement)
    return placed if spdi else placed.replace(_ARCHIVE_SPDI, b'')


def _wrapped(archive: bytes, *, opening: bytes, after: bytes, closing: bytes) -> bytes:
    """`archive` with `opening` before its allele and `closing` after the first `after`."""
    return archive.replace(_ARCHIVE_ALLELE, opening + _ARCHIVE_ALLELE).replace(after, after + closing, 1)


_SUBSTITUTION_AT_5200 = _archive_placed(
    b'start="5200" stop="5200" positionVCF="5200" referenceAlleleVCF="A" alternateAlleleVCF="G"'
)
# The same substitution on an alternate scaffold, which counts its own coordinates under the chromosome's name.
_SUBSTITUTION_ON_AN_ALTERNATE_SCAFFOLD = _SUBSTITUTION_AT_5200.replace(
    b'Accession="NC_000017.11" start="5200"', b'Accession="NW_025791803.1" start="5200"'
)
# A deletion of 5310 to 5312. The archive also gives its VCF form, which starts at the base before it.
_DELETION_FROM_5309 = _archive_placed(
    b'start="5310" stop="5312" positionVCF="5309" referenceAlleleVCF="ATCG" alternateAlleleVCF="A"'
)
# The same deletion without a canonical SPDI: a structural allele, although the archive gives its VCF form.
_DELETION_WITHOUT_SPDI = _archive_placed(
    b'start="5310" stop="5312" positionVCF="5309" referenceAlleleVCF="ATCG" alternateAlleleVCF="A"', spdi=False
)
_COPY_NUMBER_LOSS = _archive_placed(
    b'outerStart="88000" innerStart="88500" innerStop="89500" outerStop="91000"', spdi=False
)
# A second allele at 7000 and the end of the haplotype that holds it beside the recorded one.
_SECOND_ALLELE_OF_A_HAPLOTYPE = (
    b'<SimpleAllele AlleleID="7" VariationID="8"><Name>the second allele</Name>'
    b'<CanonicalSPDI>NC_000017.11:6999:C:T</CanonicalSPDI><Location>'
    b'<SequenceLocation Assembly="GRCh38" Chr="17" start="7000" stop="7000" positionVCF="7000" '
    b'referenceAlleleVCF="C" alternateAlleleVCF="T"/></Location></SimpleAllele>'
    b'<Name>both alleles</Name><VariationType>Haplotype</VariationType></Haplotype>'
)
_HAPLOTYPE = _wrapped(
    _ARCHIVE,
    opening=b'<Haplotype VariationID="1731988">',
    after=b'</SimpleAllele>',
    closing=_SECOND_ALLELE_OF_A_HAPLOTYPE,
)
_GENOTYPE_OF_AN_ALLELE = _wrapped(
    _SUBSTITUTION_AT_5200,
    opening=b'<Genotype VariationID="1731988">',
    after=b'</SimpleAllele>',
    closing=b'<Name>the genotype</Name><VariationType>CompoundHeterozygote</VariationType></Genotype>',
)
_GENOTYPE_OF_A_HAPLOTYPE = _wrapped(
    _ARCHIVE,
    opening=b'<Genotype VariationID="1731988"><Haplotype VariationID="1731988">',
    after=b'</SimpleAllele>',
    closing=(
        _SECOND_ALLELE_OF_A_HAPLOTYPE + b'<Name>the genotype</Name><VariationType>Diplotype</VariationType></Genotype>'
    ),
)
# A record ClinVar holds only because its allele arrived inside a larger submitted set.
_INCLUDED_RECORD = (
    _SUBSTITUTION_AT_5200[: _SUBSTITUTION_AT_5200.index(b'<ClassifiedRecord>')].replace(
        b'RecordType="classified"', b'RecordType="included"'
    )
    + b'<IncludedRecord>'
    + _SUBSTITUTION_AT_5200[
        _SUBSTITUTION_AT_5200.index(_ARCHIVE_ALLELE) : _SUBSTITUTION_AT_5200.index(b'</SimpleAllele>')
    ]
    + b'</SimpleAllele><Classifications/><SubmittedClassificationList/><ClassifiedVariationList/>'
    + b'</IncludedRecord></VariationArchive></ClinVarResult-Set>'
)
_PLACED_ON_GRCH37_ONLY = _ARCHIVE.replace(b'Assembly="GRCh38"', b'Assembly="NCBI36"')


def _describe_failure(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    session: auth_pb2.SessionContext,
) -> tuple[grpc.StatusCode, str, bool]:
    """How `DescribeVariant` by accession fails: its code, its details, and whether the servicer marked them."""
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _run(
            monkeypatch,
            handler,
            lambda stub: stub.DescribeVariant(
                clinvar_pb2.DescribeVariantRequest(vcv=_ARCHIVE_VCV, gene='NF1', max_pool_records=50)
            ),
            session=session,
        )
    return caught.value.code(), caught.value.details() or '', authored_status.authored(caught.value)


@pytest.mark.parametrize(
    ('archive', 'session'),
    [
        pytest.param(
            _SUBSTITUTION_AT_5200,
            authz.masked_session(small_variants=[('chr17', 5200, 5200)]),
            id='a-substitution-at-a-small-variant-entry',
        ),
        pytest.param(
            _DELETION_FROM_5309,
            authz.masked_session(small_variants=[('chr17', 5312, 5312)]),
            id='a-deletion-masked-at-its-last-base',
        ),
        pytest.param(
            _COPY_NUMBER_LOSS,
            authz.masked_session(structural_variants=[('chr17', 90000, 94999)]),
            id='a-copy-number-loss-whose-outer-bound-reaches-a-structural-variant-entry',
        ),
        pytest.param(
            _DELETION_WITHOUT_SPDI,
            authz.masked_session(structural_variants=[('chr17', 5312, 5999)]),
            id='a-deletion-without-a-canonical-spdi-at-a-structural-variant-entry',
        ),
        pytest.param(
            _HAPLOTYPE,
            authz.masked_session(small_variants=[('chr17', 7000, 7000)]),
            id='a-haplotype-with-one-masked-allele',
        ),
        pytest.param(
            _GENOTYPE_OF_AN_ALLELE,
            authz.masked_session(small_variants=[('chr17', 5200, 5200)]),
            id='a-genotype-of-a-masked-allele',
        ),
        pytest.param(
            _GENOTYPE_OF_A_HAPLOTYPE,
            authz.masked_session(small_variants=[('chr17', 7000, 7000)]),
            id='a-genotype-of-a-haplotype-with-one-masked-allele',
        ),
        pytest.param(
            _INCLUDED_RECORD,
            authz.masked_session(small_variants=[('chr17', 5200, 5200)]),
            id='an-included-record-of-a-masked-allele',
        ),
    ],
)
def test_a_hidden_accession_fails_as_one_clinvar_never_issued_does(
    monkeypatch: pytest.MonkeyPatch, archive: bytes, session: auth_pb2.SessionContext
) -> None:
    """Same code, same words, same mark, and like the never-issued one it ends before the gene pool is searched."""

    def the_archive_and_nothing_else(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith('/efetch.fcgi'), f'the call went on to {request.url.path}'
        return httpx2.Response(200, content=archive)

    hidden = _describe_failure(monkeypatch, the_archive_and_nothing_else, session=session)
    never_issued = _describe_failure(
        monkeypatch, lambda _request: httpx2.Response(400, content=_NO_RECORD_ENVELOPE), session=session
    )

    assert hidden == never_issued
    assert hidden[0] is grpc.StatusCode.FAILED_PRECONDITION


@pytest.mark.parametrize(
    ('archive', 'session'),
    [
        pytest.param(
            _SUBSTITUTION_AT_5200,
            authz.masked_session(small_variants=[('chr17', 5201, 5201)]),
            id='a-substitution-beside-a-small-variant-entry',
        ),
        pytest.param(
            _DELETION_FROM_5309,
            authz.masked_session(small_variants=[('chr17', 5313, 5313)]),
            id='a-deletion-that-ends-one-base-before-the-entry',
        ),
        pytest.param(
            _DELETION_FROM_5309,
            authz.masked_session(small_variants=[('chr17', 5309, 5309)]),
            id='a-deletion-masked-at-the-base-before-it-alone',
        ),
        pytest.param(
            _SUBSTITUTION_ON_AN_ALTERNATE_SCAFFOLD,
            authz.masked_session(small_variants=[('chr17', 5200, 5200)]),
            id='a-location-on-an-alternate-scaffold-of-the-chromosome',
        ),
        pytest.param(
            _SUBSTITUTION_AT_5200,
            authz.masked_session(structural_variants=[('chr17', 5000, 5999)]),
            id='a-substitution-inside-a-structural-variant-entry',
        ),
        pytest.param(
            _COPY_NUMBER_LOSS,
            authz.masked_session(small_variants=[('chr17', 89000, 89000)]),
            id='a-copy-number-loss-across-a-small-variant-entry',
        ),
        pytest.param(
            _DELETION_WITHOUT_SPDI,
            authz.masked_session(small_variants=[('chr17', 5309, 5312)]),
            id='a-deletion-without-a-canonical-spdi-at-a-small-variant-entry',
        ),
        pytest.param(
            _PLACED_ON_GRCH37_ONLY,
            authz.masked_session(
                small_variants=[('chr17', 31232881, 31232881)], structural_variants=[('chr17', 1, 83_000_000)]
            ),
            id='a-record-that-states-no-grch38-placement',
        ),
    ],
)
def test_an_accession_the_mask_misses_is_answered_with_its_record(
    monkeypatch: pytest.MonkeyPatch, archive: bytes, session: auth_pb2.SessionContext
) -> None:
    handler = _eutils_handler(term_substrings=('NF1[gene]',), items=[], total=0, archives={_ARCHIVE_VCV: archive})

    resp = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(
            clinvar_pb2.DescribeVariantRequest(vcv=_ARCHIVE_VCV, gene='NF1', max_pool_records=50)
        ),
        session=session,
    )

    assert resp.this_variant.clinvar_id == _ARCHIVE_VCV
    assert resp.variation_archive.accession == _ARCHIVE_VCV


_DELETION_VCF = b'positionVCF="5309" referenceAlleleVCF="ATCG" alternateAlleleVCF="A"'
_INSERTION_VCF = b'positionVCF="5312" referenceAlleleVCF="A" alternateAlleleVCF="AT"'


def _lookup_status(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    session: auth_pb2.SessionContext,
) -> grpc.StatusCode:
    """The status a lookup of `_ARCHIVE_VCV` ends with: OK where it is answered."""
    try:
        _run(
            monkeypatch,
            handler,
            lambda stub: stub.DescribeVariant(
                clinvar_pb2.DescribeVariantRequest(vcv=_ARCHIVE_VCV, gene='NF1', max_pool_records=50)
            ),
            session=session,
        )
    except grpc.aio.AioRpcError as failure:
        return failure.code()
    return grpc.StatusCode.OK


@pytest.mark.parametrize(
    ('start', 'stop', 'vcf', 'entry', 'shown'),
    [
        pytest.param(
            5200,
            5200,
            b'positionVCF="5200" referenceAlleleVCF="A" alternateAlleleVCF="G"',
            ('chr17', 5200, 5200),
            False,
            id='the-masked-allele-itself',
        ),
        pytest.param(5310, 5312, _DELETION_VCF, ('chr17', 5309, 5309), True, id='a-deletion-after-the-masked-base'),
        pytest.param(5310, 5312, _DELETION_VCF, ('chr17', 5313, 5313), True, id='a-deletion-before-the-masked-base'),
        pytest.param(5310, 5312, _DELETION_VCF, ('chr17', 5310, 5310), False, id='a-deletion-of-the-masked-base'),
        # ClinVar gives an insertion the two bases it lies between as its start and stop.
        pytest.param(5312, 5313, _INSERTION_VCF, ('chr17', 5311, 5311), True, id='an-insertion-after-the-masked-base'),
        pytest.param(5312, 5313, _INSERTION_VCF, ('chr17', 5314, 5314), True, id='an-insertion-before-the-masked-base'),
        pytest.param(
            5312, 5313, _INSERTION_VCF, ('chr17', 5313, 5313), False, id='an-insertion-flanked-by-the-masked-base'
        ),
    ],
)
def test_a_lookup_and_a_list_agree_on_whether_a_record_is_shown(
    monkeypatch: pytest.MonkeyPatch, start: int, stop: int, vcf: bytes, entry: authz.MaskEntry, shown: bool
) -> None:
    """One allele, stated once by an archive and once by a summary: a record a list shows is one a lookup answers.

    The archive's VCF form of an indel starts one base before the allele, and neither answer reads it.
    """
    session = authz.masked_session(small_variants=[entry])
    archive = _archive_placed(b'start="%d" stop="%d" ' % (start, stop) + vcf)
    summary = _summary_item(
        '1',
        _ARCHIVE_VCV,
        f'{_NF1_TRANSCRIPT}(NF1):c.3496G>C',
        'Pathogenic',
        'criteria provided, single submitter',
        alleles=[_allele(start, stop, chromosome='17', spdi='NC_000017.11:31232880:G:C')],
    )
    handler = _eutils_handler(
        term_substrings=('NF1[gene]',), items=[summary], total=1, archives={_ARCHIVE_VCV: archive}
    )

    listed = _run(
        monkeypatch,
        handler,
        lambda stub: stub.DescribeVariant(clinvar_pb2.DescribeVariantRequest(gene='NF1', max_pool_records=50)),
        session=session,
    )

    looked_up = _lookup_status(monkeypatch, handler, session=session)

    assert [r.clinvar_id for r in listed.classified_in_gene] == ([_ARCHIVE_VCV] if shown else [])
    assert looked_up is (grpc.StatusCode.OK if shown else grpc.StatusCode.FAILED_PRECONDITION)


# Four records of the c.3496..3498 span on chromosome 17: two substitutions and two copy-number losses.
_SPAN: Sequence[Mapping[str, object]] = [
    _summary_item(
        '1',
        'VCV000000001',
        f'{_NF1_TRANSCRIPT}(NF1):c.3496G>C',
        'Likely benign',
        'criteria provided, single submitter',
        alleles=[_allele(31232881, 31232881, chromosome='17', spdi='NC_000017.11:31232880:G:C')],
    ),
    _summary_item(
        '2',
        'VCV000000002',
        f'{_NF1_TRANSCRIPT}(NF1):c.3497T>G',
        'Uncertain significance',
        'criteria provided, single submitter',
        alleles=[_allele(31233002, 31233002, chromosome='17', spdi='NC_000017.11:31233001:T:G')],
    ),
    _summary_item(
        '3',
        'VCV000000003',
        'GRCh38/hg38 17q11.2(chr17:31232000-31234000)x1',
        'Pathogenic',
        'criteria provided, single submitter',
        alleles=[_allele(31232000, 31234000, chromosome='17')],
    ),
    _summary_item(
        '4',
        'VCV000000004',
        'GRCh38/hg38 17q11.2(chr17:31232500-31233100)x1',
        'Pathogenic',
        'criteria provided, single submitter',
        alleles=[_allele(31232500, 31233100, chromosome='17')],
    ),
]


def _span_handler(items: Sequence[Mapping[str, object]]) -> Callable[[httpx2.Request], httpx2.Response]:
    """ClinVar's answer to a search of an NF1 span, holding `items`, and the transcript's recorded exon table."""
    eutils = _eutils_handler(term_substrings=('NF1[gene]',), items=items, total=len(items))

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == '/hello/':
            return httpx2.Response(200, json=_VV_METADATA)
        if request.url.host == 'rest.variantvalidator.org':
            return httpx2.Response(200, json=_NF1_STRUCTURE)
        return eutils(request)

    return handler


def _search_span(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session: auth_pb2.SessionContext,
    caller: auth_fixture.Metadata = authz.AGENT,
    items: Sequence[Mapping[str, object]] = _SPAN,
) -> clinvar_pb2.SearchCodingSpanResponse:
    """The answer for the c.3496..3498 span of NF1, ClinVar holding `items`: by default the four of `_SPAN`."""
    return _run(
        monkeypatch,
        _span_handler(items),
        lambda stub: stub.SearchCodingSpan(
            clinvar_pb2.SearchCodingSpanRequest(
                transcript=_NF1_TRANSCRIPT, cds_start=3496, cds_end=3498, max_records=50
            )
        ),
        session=session,
        caller=caller,
    )


def test_the_span_holds_the_records_the_mask_leaves_and_lists_and_counts_only_those(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A small-variant entry at the first substitution, and a structural-variant entry inside the wider loss alone."""
    session = authz.masked_session(
        small_variants=[('chr17', 31232881, 31232881)], structural_variants=[('chr17', 31233500, 31233600)]
    )

    resp = _search_span(monkeypatch, session=session)

    assert [r.clinvar_id for r in resp.records] == ['VCV000000002', 'VCV000000004']
    assert list(resp.records_with_unparsed_hgvs) == ['VCV000000004']
    assert (resp.total_in_span, resp.considered_in_span, resp.span_truncated) == (2, 2, False)


def test_a_hidden_record_that_misses_the_span_leaves_both_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Of two substitutions that the search matched beyond the span, the one at a masked base is not counted."""
    single_submitter = 'criteria provided, single submitter'
    items = [
        _summary_item(
            '1',
            'VCV000000001',
            f'{_NF1_TRANSCRIPT}(NF1):c.3496G>C',
            'Likely benign',
            single_submitter,
            alleles=[_allele(31232881, 31232881, chromosome='17', spdi='NC_000017.11:31232880:G:C')],
        ),
        _summary_item(
            '2',
            'VCV000000002',
            f'{_NF1_TRANSCRIPT}(NF1):c.3400A>G',
            'Likely benign',
            single_submitter,
            alleles=[_allele(31232400, 31232400, chromosome='17', spdi='NC_000017.11:31232399:A:G')],
        ),
        _summary_item(
            '3',
            'VCV000000003',
            f'{_NF1_TRANSCRIPT}(NF1):c.3401C>T',
            'Likely benign',
            single_submitter,
            alleles=[_allele(31232401, 31232401, chromosome='17', spdi='NC_000017.11:31232400:C:T')],
        ),
    ]
    session = authz.masked_session(small_variants=[('chr17', 31232400, 31232400)])

    resp = _search_span(monkeypatch, session=session, items=items)

    assert [r.clinvar_id for r in resp.records] == ['VCV000000001']
    assert (resp.total_in_span, resp.considered_in_span, resp.span_truncated) == (2, 2, False)


@pytest.mark.parametrize('session', [auth_fixture.SESSION, _MASK_ELSEWHERE], ids=['the-empty-mask', 'a-mask-elsewhere'])
def test_a_mask_that_hides_nothing_leaves_search_coding_span_s_answer_as_it_is(
    monkeypatch: pytest.MonkeyPatch, session: auth_pb2.SessionContext
) -> None:
    masked_at_a_record = authz.masked_session(small_variants=[('chr17', 31232881, 31232881)])
    unmasked = _search_span(monkeypatch, session=masked_at_a_record, caller=authz.CLU)

    assert len(unmasked.records) == 4
    assert _search_span(monkeypatch, session=session) == unmasked
