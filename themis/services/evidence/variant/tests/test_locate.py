"""`Variant.Locate` over a synthetic release cut by hgvs-weaver-data's builder, with VEP faked at the HTTP boundary.

The release is `themis.testing.reference_release`'s; its docstring states the exons, CDS bounds and codons every
expected coordinate below follows from. A record shape it does not hold (a suppressed version, a gapped alignment) is
an edit of one of its records, through `reference_release.open_edited`. VEP cannot annotate an invented chromosome, so
the service's VEP adapter posts to `themis.testing.fake_vep.FakeVep`, which answers the terms each test seeds; the
adapter is checked against a recording of VEP in `upstreams/tests/test_vep.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from collections.abc import AsyncIterator, Callable

import grpc
import grpc.aio
import httpx2
import pytest
from weaver_data_provider.v1 import bundle_pb2

from themis.evidence.models import evidence_pb2
from themis.rpc import variant_pb2, variant_pb2_grpc
from themis.services.evidence import release as release_mod
from themis.services.evidence.tests import authz
from themis.services.evidence.variant import backend as variant_backend
from themis.services.evidence.variant import servicer as servicer_mod
from themis.testing import fake_vep as fake_vep_mod
from themis.testing import reference_release

# The synthetic chromosome's refget digest, a fact of the seeded genome `synthetic_sequences` writes.
_CHROMOSOME_DIGEST = 'SQ.NKXgqwbm2PEnxhKjjjmUWC5ZaO_qlSA7'


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'Locate reached the network: {request.url}')


@contextlib.asynccontextmanager
async def _serving(
    release: release_mod.Release, fake_vep: fake_vep_mod.FakeVep | None
) -> AsyncIterator[variant_pb2_grpc.VariantAsyncStub]:
    transport = httpx2.MockTransport(_no_network if fake_vep is None else fake_vep.answer)
    async with httpx2.AsyncClient(transport=transport) as http_client:
        backend = variant_backend.LiveBackend(http_client, reference_release.checked(release))

        def register(server: grpc.aio.Server) -> None:
            variant_pb2_grpc.add_VariantServicer_to_server(servicer_mod.Servicer(backend), server)

        async with authz.gated(register) as channel:
            yield variant_pb2_grpc.VariantStub(channel)


def _request(
    transcript: str, *items: variant_pb2.VariantExpression, build: str = 'GRCh38'
) -> variant_pb2.LocateRequest:
    return variant_pb2.LocateRequest(transcript=transcript, genome_build=build, variants=items)


def _hgvs(expression: str) -> variant_pb2.VariantExpression:
    return variant_pb2.VariantExpression(hgvs=expression)


@pytest.fixture(scope='module')
def built(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The synthetic release, cut once for the module: every test only reads it."""
    return reference_release.build(tmp_path_factory.mktemp('release'))


@pytest.fixture(scope='module')
def release(built: pathlib.Path) -> release_mod.Release:
    return reference_release.open_built(built)


def _locate(
    release: release_mod.Release, request: variant_pb2.LocateRequest, fake_vep: fake_vep_mod.FakeVep | None
) -> variant_pb2.LocateResponse:
    async def run() -> variant_pb2.LocateResponse:
        async with _serving(release, fake_vep) as stub:
            return await stub.Locate(request)

    return asyncio.run(run())


def _refused(release: release_mod.Release, request: variant_pb2.LocateRequest) -> grpc.aio.AioRpcError:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _locate(release, request, None)
    return caught.value


def _only(response: variant_pb2.LocateResponse) -> variant_pb2.LocatedVariant:
    [located] = response.variants
    return located


def test_a_coding_substitution_is_placed_on_the_genome_and_the_protein(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences)

    assert _only(response).location == variant_pb2.Location(
        genomic=evidence_pb2.GenomicSpan(start=343, end=343),
        residues=evidence_pb2.ResidueSpan(start=5, end=5),
        hgvs_c='NM_900001.2:c.13A>G',
        hgvs_p='NP_900001.2:p.(Lys5Glu)',
        consequence=evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT,
    )
    assert (response.protein, response.chromosome_accession) == ('NP_900001.2', 'NC_000099.1')


@pytest.mark.parametrize(
    'item',
    [
        _hgvs('NM_900001.1:c.13A>G'),  # the replaced version, whose 5' UTR is ten bases shorter
        _hgvs('NC_000099.1:g.343A>G'),
        _hgvs('NP_900001.2:p.Lys5Glu'),  # AAA to GAA is the one single-base change giving Glu
        _hgvs('NM_900001.2(TSTFWD):c.13A>G (p.Lys5Glu)'),  # as ClinVar decorates it
        _hgvs(' NM_900001.2(TSTFWD):c.13A>G (p.Lys5Glu)\n'),  # copied with the whitespace around it
        variant_pb2.VariantExpression(
            vrs_allele_json=(
                '{"type": "Allele", "location": {"type": "SequenceLocation", "sequenceReference": '
                f'{{"type": "SequenceReference", "refgetAccession": "{_CHROMOSOME_DIGEST}"}}, "start": 342, '
                '"end": 343}, "state": {"type": "LiteralSequenceExpression", "sequence": "G"}}'
            )
        ),
    ],
    ids=['replaced-version', 'genomic', 'protein-unique', 'clinvar-decorated', 'clinvar-decorated-padded', 'vrs'],
)
def test_every_form_naming_the_same_allele_is_placed_where_the_target_holds_it(
    item: variant_pb2.VariantExpression, release: release_mod.Release
) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', item), consequences)).location

    assert located.genomic == evidence_pb2.GenomicSpan(start=343, end=343)
    assert located.hgvs_c == 'NM_900001.2:c.13A>G'


def test_an_intronic_variant_changes_no_residue(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.365G>A': ('intron_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.30+5G>A')), consequences))

    assert located.location.genomic == evidence_pb2.GenomicSpan(start=365, end=365)
    assert not located.location.HasField('residues')
    # weaver predicts no protein effect for it, and says so rather than leaving hgvs_p empty.
    assert located.location.hgvs_p == 'NP_900001.2:p.?'
    assert located.location.consequence == evidence_pb2.MOLECULAR_CONSEQUENCE_INTRON_VARIANT


def test_a_frameshift_names_its_first_changed_residue(release: release_mod.Release) -> None:
    # c.14del shifts 3' to c.15del, the last A of codon 5's run; the first residue it changes is Glu6.
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.345del': ('frameshift_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.14del')), consequences)).location

    assert located.genomic == evidence_pb2.GenomicSpan(start=345, end=345)
    assert located.residues == evidence_pb2.ResidueSpan(start=6, end=6)
    assert located.hgvs_c == 'NM_900001.2:c.15del'


def test_an_insertion_spans_the_two_bases_it_falls_between(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343_344insT': ('frameshift_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13_14insT')), consequences))

    assert located.location.genomic == evidence_pb2.GenomicSpan(start=343, end=344)


def test_a_minus_strand_targets_residues_count_from_its_own_start_codon(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.2685del': ('frameshift_variant',)}, on='NM_900002.1')
    located = _only(_locate(release, _request('NM_900002.1', _hgvs('NM_900002.1:c.6del')), consequences)).location

    assert located.genomic == evidence_pb2.GenomicSpan(start=2685, end=2685)
    assert located.residues == evidence_pb2.ResidueSpan(start=2, end=2)


@pytest.mark.parametrize(
    ('expression', 'allele', 'residues'),
    [
        # From the 5' UTR into codon 2: the coding residues it overlaps, though p. names Met1 alone.
        ('NM_900001.2:c.-5_6del', 'NC_000099.1:g.326_336del', (1, 2)),
        # The last two codons and into the 3' UTR, though p. names the first changed residue alone.
        ('NM_900001.2:c.195_*3del', 'NC_000099.1:g.875_884del', (65, 67)),
        # Codon 10 and the donor after it, though p. names no residue.
        ('NM_900001.2:c.28_30+5del', 'NC_000099.1:g.358_365del', (10, 10)),
    ],
    ids=['utr-into-cds', 'cds-into-utr', 'exon-into-intron'],
)
def test_a_change_reaching_outside_the_cds_names_the_residues_whose_codons_it_overlaps(
    expression: str, allele: str, residues: tuple[int, int], release: release_mod.Release
) -> None:
    consequences = fake_vep_mod.FakeVep({allele: ('coding_sequence_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs(expression)), consequences))

    assert located.location.residues == evidence_pb2.ResidueSpan(start=residues[0], end=residues[1])


def test_on_a_minus_strand_target_the_genomic_span_and_hgvs_c_name_the_same_shifted_base(
    release: release_mod.Release,
) -> None:
    # c.4 and c.5 are one base repeated: the duplication shifts 3' on the transcript to c.5, which is g.2686.
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.2686dup': ('frameshift_variant',)}, on='NM_900002.1')
    located = _only(_locate(release, _request('NM_900002.1', _hgvs('NM_900002.1:c.4dup')), consequences)).location

    assert located.hgvs_c == 'NM_900002.1:c.5dup'
    assert located.genomic == evidence_pb2.GenomicSpan(start=2686, end=2686)


def test_an_allele_vep_rejects_fails_alone_with_veps_reason(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep(
        {'NC_000099.1:g.343A>G': ('missense_variant',)}, rejected={'NC_000099.1:g.365G>A': 'unreadable'}
    )
    response = _locate(
        release,
        _request('NM_900001.2', _hgvs('NM_900001.2:c.30+5G>A'), _hgvs('NM_900001.2:c.13A>G')),
        consequences,
    )

    assert response.variants[0].failure.startswith('VEP rejected NC_000099.1:g.365G>A: 400: ')
    assert 'unreadable' in response.variants[0].failure
    assert response.variants[1].location.genomic.start == 343


@pytest.mark.parametrize(
    ('transcript', 'expression'),
    [
        ('NM_900001.2', 'NM_900001.2:c.30_31del'),  # c.30 ends exon 1, c.31 starts exon 2
        ('NM_900002.1', 'NM_900002.1:c.90_91del'),  # the same junction on the minus strand
        ('NM_900001.2', 'NC_000099.1:g.359_502del'),  # both splice sites and the intron, read back as c.29_32del
    ],
    ids=['plus-strand', 'minus-strand', 'genomic-across-the-intron'],
)
def test_a_change_reaching_across_an_exon_junction_is_not_placed_as_another_allele(
    transcript: str, expression: str, release: release_mod.Release
) -> None:
    located = _only(_locate(release, _request(transcript, _hgvs(expression)), None))

    assert 'across an exon junction' in located.failure


def test_a_non_coding_position_on_the_target_is_placed(release: release_mod.Release) -> None:
    # n.43 is c.13: the 5' UTR is 30 bases.
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:n.43A>G')), consequences))

    assert located.location.hgvs_c == 'NM_900001.2:c.13A>G'


def test_an_extension_names_the_stop_codon_it_reads_through(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.881A>C': ('stop_lost',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.201A>C')), consequences))

    assert located.location.residues == evidence_pb2.ResidueSpan(start=67, end=67)


def test_an_insertion_in_an_intron_beside_the_cds_changes_no_residue(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.360_361insA': ('splice_region_variant',)})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.30_30+1insA')), consequences))

    assert located.WhichOneof('result') == 'location'
    assert not located.location.HasField('residues')


def test_more_variants_than_one_call_places_is_an_invalid_argument(release: release_mod.Release) -> None:
    request = _request('NM_900001.2', *[_hgvs('NM_900001.2:c.13A>G')] * 201)

    failure = _refused(release, request)

    assert failure.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert 'at most 200' in (failure.details() or '')


def test_the_consequence_is_the_most_severe_term_vep_states_on_the_target(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('splice_region_variant', 'missense_variant')})
    located = _only(_locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences))

    assert located.location.consequence == evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT


@pytest.mark.parametrize(
    ('expression', 'reason'),
    [
        ('c.13A>G', 'does not parse'),
        ('NM_900001.2:c.13C>G', 'ReferenceMismatchError'),
        ('NM_900003.1:c.13A>G', 'does not hold NM_900003.1'),
        ('NP_900001.2:p.Glu6Asp', 'no single genomic allele'),  # GAG to GAT and to GAC both give Asp
        ('NP_900002.1:p.Met1Val', 'not the protein NM_900001.2 encodes'),
        ('NM_900001.2:c.[13A>G;16G>C]', 'allele in cis'),
    ],
    ids=['bare', 'wrong-base', 'not-held', 'protein-ambiguous', 'other-protein', 'cis'],
)
def test_an_item_that_cannot_be_placed_says_why_and_is_not_sent_to_vep(
    expression: str, reason: str, release: release_mod.Release
) -> None:
    located = _only(_locate(release, _request('NM_900001.2', _hgvs(expression)), None))

    assert reason in located.failure


def test_an_allele_vep_states_nothing_for_on_the_target_fails_alone(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    response = _locate(
        release,
        _request('NM_900001.2', _hgvs('NM_900001.2:c.30+5G>A'), _hgvs('NM_900001.2:c.13A>G')),
        consequences,
    )

    assert 'VEP states no consequence for NC_000099.1:g.365G>A' in response.variants[0].failure
    assert response.variants[1].location.genomic.start == 343


def test_items_are_answered_in_order_and_one_allele_named_twice_is_placed_for_each(
    release: release_mod.Release,
) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    response = _locate(
        release,
        _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G'), _hgvs('c.13A>G'), _hgvs('NC_000099.1:g.343A>G')),
        consequences,
    )

    assert [v.WhichOneof('result') for v in response.variants] == ['location', 'failure', 'location']
    assert consequences.posted == ['NC_000099.1:g.343A>G']


def test_provenance_names_the_release_and_the_vep_release(release: release_mod.Release) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences)

    release_source, vep_source = response.provenance
    assert 'RefSeq SYN_1-historical+SYN_2' in release_source.dataset_versions
    assert tuple(vep_source.dataset_versions) == (f'VEP {fake_vep_mod.RELEASE}', 'GRCh38')


def test_a_target_the_release_does_not_hold_is_not_found(release: release_mod.Release) -> None:
    failure = _refused(release, _request('NM_900003.1', _hgvs('NM_900003.1:c.13A>G')))

    assert failure.code() == grpc.StatusCode.NOT_FOUND


def test_a_replaced_target_fails_its_precondition_naming_the_current_version(release: release_mod.Release) -> None:
    failure = _refused(release, _request('NM_900001.1', _hgvs('NM_900001.1:c.13A>G')))

    assert failure.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert 'NM_900001.2' in (failure.details() or '')


def _suppress_2(record: bundle_pb2.Transcript) -> None:
    if (record.accession, record.version) == ('NM_900001', 2):
        record.status = bundle_pb2.TRANSCRIPT_STATUS_SUPPRESSED


def _current_1_beside_a_suppressed_2(record: bundle_pb2.Transcript) -> None:
    _suppress_2(record)
    if (record.accession, record.version) == ('NM_900001', 1):
        record.status = bundle_pb2.TRANSCRIPT_STATUS_CURRENT


def test_a_current_target_beside_a_later_suppressed_version_is_placed(built: pathlib.Path) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)}, on='NM_900001.1')
    response = _locate(
        reference_release.open_edited(built, _current_1_beside_a_suppressed_2),
        _request('NM_900001.1', _hgvs('NM_900001.1:c.13A>G')),
        consequences,
    )

    assert _only(response).location.genomic == evidence_pb2.GenomicSpan(start=343, end=343)


def test_a_replaced_target_names_no_later_version_where_the_release_suppressed_it(built: pathlib.Path) -> None:
    failure = _refused(
        reference_release.open_edited(built, _suppress_2), _request('NM_900001.1', _hgvs('NM_900001.1:c.13A>G'))
    )

    assert failure.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert (failure.details() or '').endswith('the release holds NM_900001.1 as superseded')


def test_a_build_whose_release_is_not_open_fails_its_precondition(release: release_mod.Release) -> None:
    failure = _refused(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G'), build='GRCh37'))

    assert failure.code() == grpc.StatusCode.FAILED_PRECONDITION


@pytest.mark.parametrize(
    'request_',
    [
        _request('NM_900001', _hgvs('NM_900001.2:c.13A>G')),
        _request('ENST00000000001.1', _hgvs('NM_900001.2:c.13A>G')),
        _request('NR_900001.1', _hgvs('NR_900001.1:n.13A>G')),
        _request('NM_900001.2'),
        _request('NM_900001.2', variant_pb2.VariantExpression()),
    ],
    ids=['unversioned-target', 'ensembl-target', 'non-coding-target', 'no-variants', 'item-with-no-expression'],
)
def test_a_malformed_request_is_an_invalid_argument(
    request_: variant_pb2.LocateRequest, release: release_mod.Release
) -> None:
    assert _refused(release, request_).code() == grpc.StatusCode.INVALID_ARGUMENT


def test_an_older_version_vep_annotates_stands_for_the_target_when_their_cds_and_placement_agree(
    release: release_mod.Release,
) -> None:
    # NM_900001.1 differs from NM_900001.2 only in a 5' UTR ten bases shorter.
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)}, on='NM_900001.1')
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences)

    assert _only(response).location.consequence == evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT
    _, vep_source = response.provenance
    assert 'VEP annotates NM_900001.1' in vep_source.query


def test_a_version_vep_annotates_that_the_release_does_not_hold_fails_each_placed_item(
    release: release_mod.Release,
) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)}, on='NM_900001.3')
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences)

    assert _only(response).failure.startswith(
        'VEP annotates NM_900001.3 rather than NM_900001.2, and the release cannot compare them'
    )


def test_an_older_versions_terms_do_not_stand_for_a_variant_outside_the_coding_stretch(
    release: release_mod.Release,
) -> None:
    # g.305 is in NM_900001.2's exon 1 but before NM_900001.1's first base, g.311: VEP would call it upstream of .1.
    consequences = fake_vep_mod.FakeVep({}, every=('upstream_gene_variant',), on='NM_900001.1')
    response = _locate(release, _request('NM_900001.2', _hgvs('NC_000099.1:g.305del')), consequences)

    assert 'lies outside the coding stretch' in _only(response).failure


def _old_exons_1_and_2_as_one_with_a_genome_gap(record: bundle_pb2.Transcript) -> None:
    """NM_900001.1's exons 1 (n.1-50 on g.311-360) and 2 (n.51-140 on g.501-590) as one exon skipping g.361-500."""
    if (record.accession, record.version) == ('NM_900001', 1):
        [alignment] = record.alignments
        first = alignment.exons[0]
        first.transcript_end, first.genome_end_inclusive, first.cigar = 140, 589, '50=140D90='
        del alignment.exons[1]


def _old_exon_1_split_at_c1(record: bundle_pb2.Transcript) -> None:
    """NM_900001.1's exon 1 (n.1-50 on g.311-360, c.1 at n.21) split where c.1 starts: n.1-20 on g.201-220."""
    if (record.accession, record.version) == ('NM_900001', 1):
        [alignment] = record.alignments
        first = alignment.exons[0]
        first.transcript_start, first.genome_start, first.cigar = 20, 330, '30='
        alignment.exons.add(
            transcript_start=0, transcript_end=20, genome_start=200, genome_end_inclusive=219, cigar='20='
        )


@pytest.mark.parametrize(
    'edit',
    [_old_exons_1_and_2_as_one_with_a_genome_gap, _old_exon_1_split_at_c1],
    ids=['gap-inside-one-exon', 'exon-edge-at-c1'],
)
def test_an_older_version_whose_coding_bases_lie_alike_on_different_exons_does_not_stand_for_the_target(
    edit: Callable[[bundle_pb2.Transcript], None], built: pathlib.Path
) -> None:
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)}, on='NM_900001.1')
    response = _locate(
        reference_release.open_edited(built, edit),
        _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')),
        consequences,
    )

    assert _only(response).failure == (
        'VEP annotates NM_900001.1 rather than NM_900001.2, '
        'and their coding sequences or the exons carrying them differ'
    )


def test_several_versions_vep_annotates_in_place_of_the_target_fail_each_placed_item(
    release: release_mod.Release,
) -> None:
    consequences = fake_vep_mod.FakeVep(
        {'NC_000099.1:g.343A>G': ('missense_variant',)}, on=('NM_900001.1', 'NM_900001.3')
    )
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.13A>G')), consequences)

    assert _only(response).failure == (
        'VEP annotates NM_900001.1, NM_900001.3 rather than NM_900001.2, so no one version stands for it'
    )


def test_an_older_versions_terms_do_not_stand_for_a_change_to_the_termination_codon(
    release: release_mod.Release,
) -> None:
    # NM_900001.2's CDS is 67 codons, so c.199-201 is its termination codon; NM_900001.1's CDS is the same.
    consequences = fake_vep_mod.FakeVep({}, every=('stop_lost',), on='NM_900001.1')
    response = _locate(release, _request('NM_900001.2', _hgvs('NM_900001.2:c.200del')), consequences)

    assert 'changes the termination codon' in _only(response).failure


_GENOME_ONLY_PLUS = 'g.1141-1143, which the chromosome holds'
_GENOME_ONLY_MINUS = 'g.1541-1543, which the chromosome holds'
_TRANSCRIPT_ONLY_PLUS = 'beside g.1029-1030, which the chromosome lacks'
_TRANSCRIPT_ONLY_MINUS = 'beside g.1723-1724, which the chromosome lacks'


@pytest.mark.parametrize(
    ('transcript', 'expression', 'gap'),
    [
        ('NM_900011.1', 'NM_900011.1:c.70_71insG', _GENOME_ONLY_PLUS),
        ('NM_900011.1', 'NC_000099.1:g.1141_1143del', _GENOME_ONLY_PLUS),
        ('NM_900011.1', 'NC_000099.1:g.1140del', _GENOME_ONLY_PLUS),
        ('NM_900011.1', 'NM_900011.1:c.70del', _GENOME_ONLY_PLUS),
        ('NM_900011.1', 'NM_900011.1:c.6_7dup', _TRANSCRIPT_ONLY_PLUS),
        ('NM_900011.1', 'NM_900011.1:c.7_8del', _TRANSCRIPT_ONLY_PLUS),
        ('NM_900011.1', 'NM_900011.1:c.5del', _TRANSCRIPT_ONLY_PLUS),
        ('NM_900011.1', 'NC_000099.1:g.1029del', _TRANSCRIPT_ONLY_PLUS),
        ('NM_900012.1', 'NM_900012.1:c.70_71insG', _GENOME_ONLY_MINUS),
        ('NM_900012.1', 'NM_900012.1:c.6_7dup', _TRANSCRIPT_ONLY_MINUS),
        ('NM_900012.1', 'NM_900012.1:c.7_8del', _TRANSCRIPT_ONLY_MINUS),
        ('NM_900012.1', 'NC_000099.1:g.1723del', _TRANSCRIPT_ONLY_MINUS),
    ],
    ids=[
        'plus-insertion-at-genome-only',
        'plus-deletion-of-genome-only',
        'plus-deletion-abutting-genome-only',
        'plus-deletion-normalising-across-genome-only',
        'plus-dup-of-transcript-only',
        'plus-deletion-ending-on-transcript-only',
        'plus-deletion-normalising-across-transcript-only',
        'plus-genomic-deletion-beside-transcript-only',
        'minus-insertion-at-genome-only',
        'minus-dup-of-transcript-only',
        'minus-deletion-ending-on-transcript-only',
        'minus-genomic-deletion-beside-transcript-only',
    ],
)
def test_a_change_at_a_gap_in_the_targets_alignment_is_refused_rather_than_placed(
    transcript: str, expression: str, gap: str, release: release_mod.Release
) -> None:
    # synthetic_sequences states the gaps: genome-only bases after c.70, and c.6-7 (GA, in c.1-12 ATGGAGAAGTTT) on
    # the transcript alone, so a change beside either can be normalised across it.
    consequences = fake_vep_mod.FakeVep({}, every=('missense_variant',), on=transcript)
    located = _only(_locate(release, _request(transcript, _hgvs(expression)), consequences))

    assert gap in located.failure


def _poly_a_tail_on_exon_3(record: bundle_pb2.Transcript) -> None:
    """NM_900001.2's exon 3 (n.151-270 on g.801-920) with its last ten bases on the transcript alone, as a tail."""
    if (record.accession, record.version) == ('NM_900001', 2):
        last = record.alignments[0].exons[2]
        last.genome_end_inclusive, last.cigar = 909, '110=10I'


def test_a_change_beside_transcript_only_bases_at_an_exons_edge_is_refused(built: pathlib.Path) -> None:
    consequences = fake_vep_mod.FakeVep({}, every=('3_prime_UTR_variant',), on='NM_900001.2')
    response = _locate(
        reference_release.open_edited(built, _poly_a_tail_on_exon_3),
        _request('NM_900001.2', _hgvs('NC_000099.1:g.910del')),
        consequences,
    )

    assert 'beside g.910-910, which the chromosome lacks' in _only(response).failure


def test_a_change_two_bases_from_a_gap_in_the_targets_alignment_is_placed(release: release_mod.Release) -> None:
    # c.73 is two bases after NM_900011.1's genome-only g.1141-1143, on g.1146.
    consequences = fake_vep_mod.FakeVep({'NC_000099.1:g.1146T>C': ('missense_variant',)}, on='NM_900011.1')
    located = _only(_locate(release, _request('NM_900011.1', _hgvs('NM_900011.1:c.73T>C')), consequences)).location

    assert located.genomic == evidence_pb2.GenomicSpan(start=1146, end=1146)
