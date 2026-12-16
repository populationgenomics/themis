"""`Splice.PredictSpliceAi2` on the live backend, over an in-process server, a small score table and a model double.

Each test writes the rows of the table it reads (`spliceai2_sources.write_table`). The genome is the synthetic
one, as chromosome 1: its bases are seeded, so a test names the base at a position, and a wrong one fails as a
reference allele that does not match. Two genes of the synthetic RefSeq release matter here: TSTFWD on the plus
strand over 301 to 920 and TSTREV on the minus strand over 2301 to 2950. Position 2000 lies in no gene.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
import pathlib
from collections.abc import AsyncIterator, Mapping, Sequence

import grpc
import grpc.aio
import httpx2
import pytest
from weaver_data_provider.v1 import bundle_pb2

from themis.common import authored_status
from themis.reference_data import spliceai2_scores
from themis.rpc import splice_pb2, splice_pb2_grpc
from themis.services.evidence import reference_load
from themis.services.evidence import release as release_mod
from themis.services.evidence.splice import backend as splice_backend
from themis.services.evidence.splice import score_table, spliceai2, spliceai2_model
from themis.services.evidence.splice import servicer as servicer_mod
from themis.services.evidence.splice.tests import fake_spliceai2_model, spliceai2_sources
from themis.services.evidence.tests import authz
from themis.testing import reference_release
from themis.testing import spliceai2_table_files as table_files

# The table's genes in most tests: one on each strand, both over 1350 to 1400.
_PLUS_GENE = table_files.gene('ENSG90000000001', 'chr1', 1200, 1400, '+', symbol='TSTONE', hgnc_id='HGNC:9000001')
_MINUS_GENE = table_files.gene('ENSG90000000002', 'chr1', 1350, 1450, '-', symbol='TSTTWO', hgnc_id='HGNC:9000002')
_GENES = (_PLUS_GENE, _MINUS_GENE)
_TSTONE = splice_pb2.SpliceAi2Gene(symbol='TSTONE', hgnc_id='HGNC:9000001', ensembl_gene_id='ENSG90000000001')
_TSTTWO = splice_pb2.SpliceAi2Gene(symbol='TSTTWO', hgnc_id='HGNC:9000002', ensembl_gene_id='ENSG90000000002')
_TSTFWD = splice_pb2.SpliceAi2Gene(symbol='TSTFWD', hgnc_id='HGNC:900001')
_TSTREV = splice_pb2.SpliceAi2Gene(symbol='TSTREV', hgnc_id='HGNC:900002')
_COMPUTED_WITHIN_S = 65.0

type Rows = Mapping[str, Sequence[Mapping[str, object]]]


@pytest.fixture(scope='module')
def built(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    return spliceai2_sources.build_release(tmp_path_factory.mktemp('release'))


@pytest.fixture(scope='module')
def release(built: pathlib.Path) -> release_mod.Release:
    return spliceai2_sources.open_release(built)


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'unexpected network call: {request.url}')


@contextlib.asynccontextmanager
async def _serving(
    release: release_mod.CheckedRelease,
    table: score_table.ScoreTable,
    model: spliceai2_model.SpliceAi2Model,
    *,
    computed_within_s: float = _COMPUTED_WITHIN_S,
) -> AsyncIterator[splice_pb2_grpc.SpliceAsyncStub]:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network)) as http_client:
        backend = splice_backend.LiveBackend(
            http_client, spliceai2.SpliceAi2(release, table, model, computed_within_s=computed_within_s)
        )

        def register(server: grpc.aio.Server) -> None:
            splice_pb2_grpc.add_SpliceServicer_to_server(servicer_mod.Servicer(backend), server)

        async with authz.gated(register) as channel:
            yield splice_pb2_grpc.SpliceStub(channel)


def _table(
    tmp_path: pathlib.Path,
    *,
    snvs: Rows | None = None,
    indels: Rows | None = None,
    genes: Sequence[Mapping[str, object]] = _GENES,
) -> score_table.ScoreTable:
    prefix = spliceai2_sources.write_table(tmp_path, snvs=snvs, indels=indels, genes=genes)
    return score_table.open_table(str(tmp_path), prefix, None)


def _predict(
    release: release_mod.Release,
    table: score_table.ScoreTable,
    variant: str,
    model: spliceai2_model.SpliceAi2Model,
) -> splice_pb2.PredictSpliceAi2Response:
    async def run() -> splice_pb2.PredictSpliceAi2Response:
        async with _serving(reference_release.checked(release), table, model) as stub:
            return await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant=variant))

    return asyncio.run(run())


def _refused(
    release: release_mod.Release,
    table: score_table.ScoreTable,
    variant: str,
    model: spliceai2_model.SpliceAi2Model,
) -> grpc.aio.AioRpcError:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _predict(release, table, variant, model)
    return caught.value


# ---- the table ----------------------------------------------------------------------------------


def test_a_substitution_with_a_row_is_answered_with_the_sites_of_the_row_strongest_first(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(
        tmp_path,
        snvs={
            'chr1': [
                table_files.score(
                    chrom='chr1',
                    pos=1250,
                    ref='T',
                    alt='C',
                    strand='+',
                    donor_loss=[(0.62, -3, 0.71, 0.09), (0.31, 118, 0.9, 0.59), (0.07, -40, 0.3, 0.23)],
                    acceptor_gain=[(0.11, 25, 0.02, 0.13), (0.05, 26, 0.01, 0.06)],
                )
            ]
        },
    )

    answer = _predict(release, table, '1-1250-T-C', fake_spliceai2_model.UnusedModel())

    assert answer.WhichOneof('answer') == 'precomputed'
    assert answer.precomputed.score_cutoff == 0.05
    [strand] = answer.precomputed.strands
    assert strand.strand == 1
    assert list(strand.genes) == [_TSTONE]
    assert list(strand.donor_loss) == [
        splice_pb2.SpliceAi2Site(delta_score=0.62, distance=-3, reference_score=0.71, alternate_score=0.09),
        splice_pb2.SpliceAi2Site(delta_score=0.31, distance=118, reference_score=0.9, alternate_score=0.59),
        splice_pb2.SpliceAi2Site(delta_score=0.07, distance=-40, reference_score=0.3, alternate_score=0.23),
    ]
    assert list(strand.acceptor_gain) == [
        splice_pb2.SpliceAi2Site(delta_score=0.11, distance=25, reference_score=0.02, alternate_score=0.13),
        splice_pb2.SpliceAi2Site(delta_score=0.05, distance=26, reference_score=0.01, alternate_score=0.06),
    ]


def test_an_effect_that_a_row_leaves_empty_lists_no_site(release: release_mod.Release, tmp_path: pathlib.Path) -> None:
    table = _table(
        tmp_path,
        snvs={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)]
                )
            ]
        },
    )

    [strand] = _predict(release, table, '1-1250-T-C', fake_spliceai2_model.UnusedModel()).precomputed.strands

    assert (list(strand.donor_gain), list(strand.acceptor_gain), list(strand.acceptor_loss)) == ([], [], [])


def test_a_substitution_inside_a_gene_interval_without_a_row_lists_no_site_of_any_effect(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    # The row is of another substitution at the position: 1-1250-T-G has none.
    table = _table(
        tmp_path,
        snvs={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)]
                )
            ]
        },
    )

    answer = _predict(release, table, '1-1250-T-G', fake_spliceai2_model.UnusedModel())

    [strand] = answer.precomputed.strands
    assert strand.strand == 1
    assert list(strand.genes) == [_TSTONE]
    assert [
        list(sites) for sites in (strand.donor_gain, strand.donor_loss, strand.acceptor_gain, strand.acceptor_loss)
    ] == [[], [], [], []]


def test_a_position_with_a_gene_on_each_strand_is_answered_for_both_strands(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(
        tmp_path,
        snvs={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1375, ref='A', alt='G', strand='-', acceptor_gain=[(0.31, 12, 0.02, 0.33)]
                )
            ]
        },
    )

    plus, minus = _predict(release, table, '1-1375-A-G', fake_spliceai2_model.UnusedModel()).precomputed.strands

    assert (plus.strand, list(plus.genes), list(plus.acceptor_gain)) == (1, [_TSTONE], [])
    assert (minus.strand, list(minus.genes)) == (-1, [_TSTTWO])
    assert list(minus.acceptor_gain) == [
        splice_pb2.SpliceAi2Site(delta_score=0.31, distance=12, reference_score=0.02, alternate_score=0.33)
    ]


@pytest.mark.parametrize('variant', ['1-1200-G-A', '1-1400-A-C'], ids=['first-position', 'last-position'])
def test_the_ends_of_a_gene_interval_are_inside_it(
    release: release_mod.Release, tmp_path: pathlib.Path, variant: str
) -> None:
    # TSTONE's interval is 1200 to 1400.
    answer = _predict(release, _table(tmp_path, genes=[_PLUS_GENE]), variant, fake_spliceai2_model.UnusedModel())

    assert [list(strand.genes) for strand in answer.precomputed.strands] == [[_TSTONE]]


@pytest.mark.parametrize('variant', ['1-1199-A-C', '1-1401-G-A'], ids=['before-the-first', 'after-the-last'])
def test_a_position_beside_a_gene_interval_is_outside_it_and_computed(
    release: release_mod.Release, tmp_path: pathlib.Path, variant: str
) -> None:
    answer = _predict(release, _table(tmp_path, genes=[_PLUS_GENE]), variant, fake_spliceai2_model.FakeModel())

    assert answer.WhichOneof('answer') == 'computed'


def test_a_deletion_with_a_row_on_each_strand_is_answered_for_both(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(
        tmp_path,
        indels={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1375, ref='AA', alt='A', strand='+', donor_gain=[(0.08, 40, 0.01, 0.09)]
                ),
                table_files.score(
                    chrom='chr1', pos=1375, ref='AA', alt='A', strand='-', donor_loss=[(0.55, -9, 0.75, 0.2)]
                ),
            ]
        },
    )

    plus, minus = _predict(release, table, '1-1375-AA-A', fake_spliceai2_model.UnusedModel()).precomputed.strands

    assert (plus.strand, list(plus.genes), [site.delta_score for site in plus.donor_gain]) == (1, [_TSTONE], [0.08])
    assert (minus.strand, list(minus.genes), [site.delta_score for site in minus.donor_loss]) == (
        -1,
        [_TSTTWO],
        [0.55],
    )


def test_a_precomputed_answer_states_the_release_of_the_tables_manifest(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    answer = _predict(release, _table(tmp_path), '1-1250-T-G', fake_spliceai2_model.UnusedModel())

    assert answer.spliceai2_release == '2.0'


def test_a_precomputed_answer_names_the_release_and_the_copy(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)

    [source] = _predict(release, table, '1-1250-T-G', fake_spliceai2_model.UnusedModel()).provenance

    assert 'SpliceAI2 2.0' in source.dataset_versions
    assert table.prefix in source.dataset_versions


def test_a_precomputed_answer_states_when_it_was_read_from_the_copy(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)
    before = datetime.datetime.now(datetime.UTC)

    [source] = _predict(release, table, '1-1250-T-G', fake_spliceai2_model.UnusedModel()).provenance

    assert source.HasField('retrieved_at')
    assert before <= source.retrieved_at.ToDatetime(datetime.UTC) <= datetime.datetime.now(datetime.UTC)


def test_a_deletion_with_a_row_is_answered_from_the_row(release: release_mod.Release, tmp_path: pathlib.Path) -> None:
    table = _table(
        tmp_path,
        indels={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1250, ref='TA', alt='T', strand='+', donor_gain=[(0.08, 40, 0.01, 0.09)]
                )
            ]
        },
    )

    [strand] = _predict(release, table, '1-1250-TA-T', fake_spliceai2_model.UnusedModel()).precomputed.strands

    assert (strand.strand, list(strand.genes)) == (1, [_TSTONE])
    assert list(strand.donor_gain) == [
        splice_pb2.SpliceAi2Site(delta_score=0.08, distance=40, reference_score=0.01, alternate_score=0.09)
    ]


def test_an_insertion_whose_row_has_every_effect_empty_lists_no_site_of_any_effect(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(
        tmp_path, indels={'chr1': [table_files.score(chrom='chr1', pos=1250, ref='T', alt='TGG', strand='+')]}
    )

    [strand] = _predict(release, table, '1-1250-T-TGG', fake_spliceai2_model.UnusedModel()).precomputed.strands

    assert [
        list(sites) for sites in (strand.donor_gain, strand.donor_loss, strand.acceptor_gain, strand.acceptor_loss)
    ] == [[], [], [], []]


def test_a_deletion_without_a_row_is_computed_though_it_lies_inside_a_gene_interval(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    # The row is of a shorter deletion at the position.
    table = _table(
        tmp_path,
        indels={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1250, ref='TA', alt='T', strand='+', donor_gain=[(0.08, 40, 0.01, 0.09)]
                )
            ]
        },
    )
    model = fake_spliceai2_model.FakeModel()

    answer = _predict(release, table, '1-1250-TAT-T', model)

    assert answer.WhichOneof('answer') == 'computed'
    [asked] = model.requests
    assert (asked.chromosome, asked.position, asked.reference_allele, asked.alternate_allele) == (
        'chr1',
        1250,
        'TAT',
        'T',
    )


def test_a_substitution_of_several_bases_is_computed(release: release_mod.Release, tmp_path: pathlib.Path) -> None:
    model = fake_spliceai2_model.FakeModel()

    answer = _predict(release, _table(tmp_path), '1-1250-TA-CG', model)

    assert answer.WhichOneof('answer') == 'computed'
    [asked] = model.requests
    assert (asked.position, asked.reference_allele, asked.alternate_allele) == (1250, 'TA', 'CG')


def test_a_substitution_on_a_chromosome_without_a_file_of_scores_is_computed_whatever_interval_holds_it(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    mitochondrial = table_files.gene('ENSG90000000003', 'chrM', 1, 60, '+', symbol='TSTMT', hgnc_id='HGNC:9000003')
    model = fake_spliceai2_model.FakeModel()

    answer = _predict(release, _table(tmp_path, genes=[mitochondrial]), 'MT-5-A-G', model)

    assert answer.WhichOneof('answer') == 'computed'
    [asked] = model.requests
    assert (asked.chromosome, asked.position) == ('chrM', 5)


# ---- the preconditions --------------------------------------------------------------------------


def test_a_reference_allele_that_the_genome_does_not_hold_is_refused_before_the_table_is_read(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    """Inside a gene interval a substitution without a row reads as below the cutoff, so a mistyped base must not."""
    failure = _refused(release, _table(tmp_path), '1-1250-C-G', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.INVALID_ARGUMENT
    assert authored_status.authored(failure)
    assert 'reference allele C at chr1:1250, where GRCh38 has T' in (failure.details() or '')


def test_a_reference_allele_that_runs_past_the_end_of_its_chromosome_is_refused(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    failure = _refused(release, _table(tmp_path), '1-3200-ACGT-A', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.INVALID_ARGUMENT
    assert 'chr1 has the positions 1 to 3,200' in (failure.details() or '')


@pytest.mark.parametrize(
    ('position', 'on_chrx'),
    [
        (10_001, 'chrX:10001'),
        (2_781_479, 'chrX:2781479'),
        (56_887_903, 'chrX:155701383'),
        (57_217_415, 'chrX:156030895'),
    ],
    ids=['first-of-the-first', 'last-of-the-first', 'first-of-the-second', 'last-of-the-second'],
)
def test_a_chry_position_inside_a_pseudoautosomal_region_is_not_served_and_the_chrx_position_is_stated(
    release: release_mod.Release, tmp_path: pathlib.Path, position: int, on_chrx: str
) -> None:
    failure = _refused(release, _table(tmp_path), f'Y-{position}-A-G', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.FAILED_PRECONDITION
    assert authored_status.authored(failure)
    assert f'chrY:{position} is the same base as {on_chrx}' in (failure.details() or '')


@pytest.mark.parametrize('position', [10_000, 2_781_480, 56_887_902, 57_217_416])
def test_a_chry_position_beside_a_pseudoautosomal_region_goes_on_to_the_reference_check(
    release: release_mod.Release, tmp_path: pathlib.Path, position: int
) -> None:
    # The test genome's chrY has 60 bases, so the reference check is what ends a call that got past the regions.
    failure = _refused(release, _table(tmp_path), f'Y-{position}-A-G', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.INVALID_ARGUMENT
    assert 'chrY has the positions 1 to 60' in (failure.details() or '')


# ---- the model service --------------------------------------------------------------------------


def test_a_substitution_outside_every_gene_interval_is_computed_on_the_strand_of_the_refseq_gene_there(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(
        {
            1: {
                'donor_gain': [
                    fake_spliceai2_model.site(0.25, 7, 0.5, 0.75),
                    fake_spliceai2_model.site(0.125, -300, 0.125, 0.25),
                    fake_spliceai2_model.site(0.0, 0, 0.0, 0.0),
                ]
            }
        },
    )

    answer = _predict(release, _table(tmp_path), '1-600-G-A', model)

    [asked] = model.requests
    assert list(asked.strands) == [1]
    [strand] = answer.computed.strands
    assert (strand.strand, list(strand.genes)) == (1, [_TSTFWD])
    # Every one of the model's three sites is stated, whatever its score.
    assert list(strand.donor_gain) == [
        splice_pb2.SpliceAi2Site(delta_score=0.25, distance=7, reference_score=0.5, alternate_score=0.75),
        splice_pb2.SpliceAi2Site(delta_score=0.12, distance=-300, reference_score=0.12, alternate_score=0.25),
        splice_pb2.SpliceAi2Site(delta_score=0.0, distance=0, reference_score=0.0, alternate_score=0.0),
    ]


def test_a_variant_in_a_minus_strand_refseq_gene_is_computed_on_the_minus_strand(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel()

    [strand] = _predict(release, _table(tmp_path), '1-2500-C-T', model).computed.strands

    assert [list(asked.strands) for asked in model.requests] == [[-1]]
    assert (strand.strand, list(strand.genes)) == (-1, [_TSTREV])


@pytest.mark.parametrize(
    ('variant', 'strands'),
    [
        ('1-300-G-A', [(1, []), (-1, [])]),
        ('1-301-C-A', [(1, [_TSTFWD])]),
        ('1-920-C-A', [(1, [_TSTFWD])]),
        ('1-921-G-A', [(1, []), (-1, [])]),
    ],
    ids=['before-the-gene', 'first-base', 'last-base', 'after-the-gene'],
)
def test_a_refseq_gene_names_its_strand_from_its_first_base_to_its_last(
    release: release_mod.Release,
    tmp_path: pathlib.Path,
    variant: str,
    strands: list[tuple[int, list[splice_pb2.SpliceAi2Gene]]],
) -> None:
    # TSTFWD lies on the plus strand over 301 to 920.
    answer = _predict(release, _table(tmp_path), variant, fake_spliceai2_model.FakeModel())

    assert [(strand.strand, list(strand.genes)) for strand in answer.computed.strands] == strands


def test_a_reference_allele_that_ends_at_the_last_base_of_its_chromosome_passes_the_reference_check(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    answer = _predict(release, _table(tmp_path), '1-3200-T-A', fake_spliceai2_model.FakeModel())

    assert answer.WhichOneof('answer') == 'computed'


def test_a_variant_in_no_gene_is_computed_on_both_strands(release: release_mod.Release, tmp_path: pathlib.Path) -> None:
    model = fake_spliceai2_model.FakeModel(
        {
            1: {'acceptor_loss': [fake_spliceai2_model.site(0.5, -100, 0.75, 0.25), *fake_spliceai2_model.FLAT[:2]]},
            -1: {'acceptor_loss': [fake_spliceai2_model.site(0.125, 200, 0.25, 0.125), *fake_spliceai2_model.FLAT[:2]]},
        }
    )

    plus, minus = _predict(release, _table(tmp_path), '1-2000-A-C', model).computed.strands

    assert [list(asked.strands) for asked in model.requests] == [[1, -1]]
    assert (plus.strand, list(plus.genes), plus.acceptor_loss[0].delta_score) == (1, [], 0.5)
    assert (minus.strand, list(minus.genes), minus.acceptor_loss[0].delta_score) == (-1, [], 0.12)


def test_a_gene_whose_only_placements_are_suppressed_or_replaced_names_no_strand(
    built: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    """At 600 the release then holds a suppressed `NM_900001.2` and, in its historical shard, a replaced `.1`."""

    def suppress_the_current_version(transcript: bundle_pb2.Transcript) -> None:
        if (transcript.accession, transcript.version) == ('NM_900001', 2):
            transcript.status = bundle_pb2.TRANSCRIPT_STATUS_SUPPRESSED

    release = reference_release.open_edited(built, suppress_the_current_version)
    model = fake_spliceai2_model.FakeModel()

    strands = _predict(release, _table(tmp_path), '1-600-G-A', model).computed.strands

    assert [(strand.strand, list(strand.genes)) for strand in strands] == [(1, []), (-1, [])]


@pytest.mark.parametrize(
    ('scored', 'stated'),
    [
        # 32-bit 0.045 times 100 is exactly 4.5 in 32 bits, and a half rounds to the even 4. In 64 bits it is above.
        (0.045, 0.04),
        (0.0451, 0.05),
        # 32-bit 0.055 is below 0.055, and times 100 is exactly 5.5 in 32 bits.
        (0.055, 0.06),
        (0.0549, 0.05),
        (0.125, 0.12),
    ],
)
def test_a_computed_score_is_stated_as_illuminas_file_would_round_the_32_bit_value(
    release: release_mod.Release, tmp_path: pathlib.Path, scored: float, stated: float
) -> None:
    model = fake_spliceai2_model.FakeModel(
        {
            1: {
                'donor_loss': [
                    fake_spliceai2_model.site(0.5, 90, 0.875, 0.375),
                    fake_spliceai2_model.site(scored, -2, 0.875, 0.625),
                    fake_spliceai2_model.FLAT[0],
                ]
            }
        },
    )

    [strand] = _predict(release, _table(tmp_path), '1-600-G-A', model).computed.strands

    assert strand.donor_loss[1].delta_score == stated


def test_the_scores_of_a_site_with_each_allele_are_rounded_as_its_delta_score_is(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    # 0.875 and 0.625 are exact in 32 bits, and each is a half of a hundredth: 87.5 rounds to the even 88, 62.5 to 62.
    model = fake_spliceai2_model.FakeModel(
        {1: {'donor_loss': [fake_spliceai2_model.site(0.25, -2, 0.875, 0.625), *fake_spliceai2_model.FLAT[:2]]}},
    )

    [strand] = _predict(release, _table(tmp_path), '1-600-G-A', model).computed.strands

    assert (strand.donor_loss[0].reference_score, strand.donor_loss[0].alternate_score) == (0.88, 0.62)


def test_a_computed_answer_states_the_release_of_the_model_that_ran(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(model_version='2.1')

    answer = _predict(release, _table(tmp_path), '1-600-G-A', model)

    assert answer.spliceai2_release == '2.1'


def test_a_computed_answer_names_the_model_its_checkpoints_and_the_release_of_the_genes(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model_source, gene_source = _predict(
        release, _table(tmp_path), '1-600-G-A', fake_spliceai2_model.FakeModel()
    ).provenance

    assert list(model_source.dataset_versions) == [
        'SpliceAI2 2.0',
        f'checkpoint sha256:{"1" * 64}',
        f'checkpoint sha256:{"2" * 64}',
        'reference reference/genome.fa',
    ]
    assert f'RefSeq {reference_release.HISTORICAL_RELEASE}+{reference_release.CURRENT_RELEASE}' in (
        gene_source.dataset_versions
    )


def test_every_source_of_a_computed_answer_states_a_time_of_the_call(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)
    before = datetime.datetime.now(datetime.UTC)

    sources = _predict(release, table, '1-600-G-A', fake_spliceai2_model.FakeModel()).provenance

    after = datetime.datetime.now(datetime.UTC)
    assert [source.HasField('retrieved_at') for source in sources] == [True, True]
    assert all(before <= source.retrieved_at.ToDatetime(datetime.UTC) <= after for source in sources)


def test_the_call_of_the_model_service_carries_the_time_it_may_take(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel()

    _predict(release, _table(tmp_path), '1-600-G-A', model)

    # What the steps before it left of the 65 s a computed answer has: a read of a genome and of two small files.
    [timeout] = model.timeouts
    assert 60.0 < timeout <= 65.0


def test_a_window_that_runs_off_the_chromosome_is_not_found_with_the_models_reason(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(
        fault=spliceai2_model.NoScoreError('the window around chr1:600 starts before the chromosome')
    )

    failure = _refused(release, _table(tmp_path), '1-600-G-A', model)

    assert failure.code() is grpc.StatusCode.NOT_FOUND
    assert authored_status.authored(failure)
    assert 'the window around chr1:600 starts before the chromosome' in (failure.details() or '')


def test_a_reference_allele_that_only_the_models_reference_lacks_is_a_position_that_is_not_served(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(
        fault=spliceai2_model.ReferenceMismatchError('the reference holds N at chr1:600')
    )

    failure = _refused(release, _table(tmp_path), '1-600-G-A', model)

    assert failure.code() is grpc.StatusCode.FAILED_PRECONDITION
    assert authored_status.authored(failure)
    assert 'the reference file the model reads does not hold it' in (failure.details() or '')


def test_a_model_service_that_does_not_serve_the_call_is_unavailable_and_named(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(fault=spliceai2_model.ModelUnavailableError('it did not answer within 45 s'))

    failure = _refused(release, _table(tmp_path), '1-600-G-A', model)

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    assert 'the SpliceAI2 model service did not serve the call: it did not answer within 45 s' in (
        failure.details() or ''
    )


def test_any_other_failure_of_the_model_service_is_a_fault_of_ours_with_no_text_for_the_caller(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    model = fake_spliceai2_model.FakeModel(fault=RuntimeError('the SpliceAI2 model service failed with INTERNAL'))

    failure = _refused(release, _table(tmp_path), '1-600-G-A', model)

    assert failure.code() is grpc.StatusCode.UNKNOWN
    assert not authored_status.authored(failure)


# ---- a file of the table that does not open ------------------------------------------------------

_ROW_AT_1250 = table_files.score(
    chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)]
)
# The two kinds of file a look-up opens: a chromosome's scores, and the gene intervals.
_OPENED_BY_A_LOOK_UP = [spliceai2_scores.SNVS.file_name('chr1'), spliceai2_scores.GENES_FILE_NAME]


@pytest.mark.parametrize('missing', _OPENED_BY_A_LOOK_UP)
def test_a_file_of_the_table_that_is_gone_fails_the_call_as_a_fault_and_never_as_a_missing_row(
    release: release_mod.Release, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, missing: str
) -> None:
    table = _table(tmp_path, snvs={'chr1': [_ROW_AT_1250]})
    (tmp_path / table.prefix / missing).unlink()
    caplog.set_level(logging.ERROR, logger=reference_load.__name__)

    failure = _refused(release, table, '1-1250-T-C', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not load a file of the SpliceAI2 score table' in details
    assert str(tmp_path) not in details
    assert missing not in details
    # The log is the one place that says which file.
    [record] = [r for r in caplog.records if r.name == reference_load.__name__]
    assert missing in record.getMessage()


@pytest.mark.parametrize('missing', _OPENED_BY_A_LOOK_UP)
def test_the_call_after_a_file_of_the_table_did_not_open_opens_it_again(
    release: release_mod.Release, tmp_path: pathlib.Path, missing: str
) -> None:
    table = _table(tmp_path, snvs={'chr1': [_ROW_AT_1250]})
    file = tmp_path / table.prefix / missing
    held = file.read_bytes()
    request = splice_pb2.PredictSpliceAi2Request(variant='1-1250-T-C')

    async def run() -> tuple[grpc.StatusCode, splice_pb2.PredictSpliceAi2Response]:
        async with _serving(reference_release.checked(release), table, fake_spliceai2_model.UnusedModel()) as stub:
            file.unlink()
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.PredictSpliceAi2(request)
            file.write_bytes(held)
            return failed.value.code(), await stub.PredictSpliceAi2(request)

    code, answer = asyncio.run(run())

    assert code is grpc.StatusCode.UNAVAILABLE
    assert [site.delta_score for site in answer.precomputed.strands[0].donor_loss] == [0.62]


def test_rows_that_cannot_be_read_from_an_opened_file_fail_the_call_as_a_fault_until_they_can(
    release: release_mod.Release, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    table = _table(tmp_path, snvs={'chr1': [_ROW_AT_1250]})
    file = tmp_path / table.prefix / spliceai2_scores.SNVS.file_name('chr1')
    held = file.read_bytes()
    request = splice_pb2.PredictSpliceAi2Request(variant='1-1250-T-C')
    caplog.set_level(logging.ERROR, logger=reference_load.__name__)

    async def run() -> tuple[grpc.aio.AioRpcError, splice_pb2.PredictSpliceAi2Response]:
        async with _serving(reference_release.checked(release), table, fake_spliceai2_model.UnusedModel()) as stub:
            # The first look-up opens the file, so the next one fails at the read of its rows.
            await stub.PredictSpliceAi2(request)
            file.unlink()
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.PredictSpliceAi2(request)
            file.write_bytes(held)
            return failed.value, await stub.PredictSpliceAi2(request)

    failure, answer = asyncio.run(run())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not read rows of the SpliceAI2 score table' in details
    assert str(tmp_path) not in details
    assert file.name not in details
    assert [site.delta_score for site in answer.precomputed.strands[0].donor_loss] == [0.62]
    # The log is the one place that says which file.
    [record] = [r for r in caplog.records if r.name == reference_load.__name__]
    assert spliceai2_scores.SNVS.file_name('chr1') in record.getMessage()


# A storage fault as a read of the bucket raises one: its text holds the object's path.
_STORAGE_FAULT = 'gs://tst-resources/reference/tst.bagz: connection reset'


def test_a_read_of_the_genome_that_fails_ends_the_call_as_a_fault_and_never_as_a_wrong_reference_allele(
    built: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path, snvs={'chr1': [_ROW_AT_1250]})
    unreadable = reference_release.open_with_faults(built, genome=OSError(_STORAGE_FAULT))

    failure = _refused(unreadable, table, '1-1250-T-C', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not read the genome of the pinned RefSeq GRCh38 release' in details
    assert 'tst-resources' not in details


def test_a_read_of_the_store_that_fails_ends_a_computed_call_as_a_fault_and_the_model_is_not_asked(
    built: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    unreadable = reference_release.open_with_faults(built, store=OSError(_STORAGE_FAULT))

    failure = _refused(unreadable, _table(tmp_path), '1-600-G-A', fake_spliceai2_model.UnusedModel())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not read the pinned RefSeq GRCh38 release' in details
    assert 'tst-resources' not in details


# ---- the store of the release -------------------------------------------------------------------


def test_a_variant_answered_from_the_table_opens_no_store_of_the_release(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(
        tmp_path,
        snvs={
            'chr1': [
                table_files.score(
                    chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)]
                )
            ]
        },
    )
    opens = reference_release.StoreOpens(release)
    checked = reference_release.checked(release, open_store=opens)

    async def run() -> splice_pb2.PredictSpliceAi2Response:
        async with _serving(checked, table, fake_spliceai2_model.UnusedModel()) as stub:
            return await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-1250-T-C'))

    assert asyncio.run(run()).WhichOneof('answer') == 'precomputed'
    assert opens.count == 0


def test_the_first_computed_variant_opens_the_store_and_the_second_reads_it(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)
    opens = reference_release.StoreOpens(release)
    checked = reference_release.checked(release, open_store=opens)

    async def run() -> tuple[int, int]:
        async with _serving(checked, table, fake_spliceai2_model.FakeModel()) as stub:
            await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-600-G-A'))
            after_the_first = opens.count
            await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-2000-A-C'))
            return after_the_first, opens.count

    assert asyncio.run(run()) == (1, 1)


def test_a_computed_variant_whose_store_does_not_open_is_unavailable_and_the_model_is_not_asked(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)
    opens = reference_release.StoreOpens(OSError('the bucket did not answer'))
    checked = reference_release.checked(release, open_store=opens)

    async def run() -> grpc.aio.AioRpcError:
        async with _serving(checked, table, fake_spliceai2_model.UnusedModel()) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as caught:
                await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-600-G-A'))
            return caught.value

    failure = asyncio.run(run())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    assert 'PredictSpliceAi2: the service could not load the pinned RefSeq GRCh38 release' in (failure.details() or '')


# ---- one computed answer at a time --------------------------------------------------------------


def test_a_second_computed_call_waits_for_the_first_and_is_then_answered(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)

    async def run() -> tuple[int, list[splice_pb2.PredictSpliceAi2Response]]:
        let_out = asyncio.Event()
        model = fake_spliceai2_model.FakeModel(release=let_out)
        arrivals = fake_spliceai2_model.Arrivals(spliceai2_model.OneAtATime(model, turn_wait_s=20.0))
        async with _serving(reference_release.checked(release), table, arrivals) as stub:
            first = asyncio.ensure_future(
                stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-600-G-A'))
            )
            await model.entered.wait()
            second = asyncio.ensure_future(
                stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-2000-A-C'))
            )
            # The second call has reached the model service's door; the first is still inside.
            await arrivals.arrival(2).wait()
            inside_while_the_first_is = len(model.requests)
            let_out.set()
            return inside_while_the_first_is, [await first, await second]

    inside_while_the_first_is, answers = asyncio.run(run())

    assert inside_while_the_first_is == 1
    assert [answer.WhichOneof('answer') for answer in answers] == ['computed', 'computed']


def test_a_computed_call_whose_turn_does_not_come_in_time_is_unavailable_and_nothing_is_computed_for_it(
    release: release_mod.Release, tmp_path: pathlib.Path
) -> None:
    table = _table(tmp_path)

    async def run() -> tuple[grpc.aio.AioRpcError, int]:
        let_out = asyncio.Event()
        model = fake_spliceai2_model.FakeModel(release=let_out)
        one_at_a_time = spliceai2_model.OneAtATime(model, turn_wait_s=0.05)
        async with _serving(reference_release.checked(release), table, one_at_a_time) as stub:
            first = asyncio.ensure_future(
                stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-600-G-A'))
            )
            await model.entered.wait()
            with pytest.raises(grpc.aio.AioRpcError) as caught:
                await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-2000-A-C'))
            computed = len(model.requests)
            let_out.set()
            await first
            return caught.value, computed

    failure, computed = asyncio.run(run())

    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    assert 'it serves one call at a time' in (failure.details() or '')
    assert computed == 1
