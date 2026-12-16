"""`Transcript.GetStructureFromRelease` over a synthetic release cut by hgvs-weaver-data's builder.

The release is `themis.testing.reference_release`'s: TSTFWD (`NM_900001.2`, plus strand, MANE Select, with the
replaced `NM_900001.1` in a historical shard), TSTREV (`NM_900002.1`, minus strand, its first exon wholly 5' UTR), and
TSTGAPF and TSTGAPR (`NM_900011.1` and `NM_900012.1`, aligned with gaps). Every expected coordinate below follows from
the exon and CDS bounds that module's docstring states.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from collections.abc import AsyncIterator

import grpc
import grpc.aio
import httpx2
import pytest
from google.protobuf import json_format
from weaver_data_provider.v1 import bundle_pb2

from themis.rpc import transcript_pb2, transcript_pb2_grpc
from themis.services.evidence import release as release_mod
from themis.services.evidence.tests import authz
from themis.services.evidence.transcript import backend as transcript_backend
from themis.services.evidence.transcript import servicer as servicer_mod
from themis.testing import reference_release


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'GetStructureFromRelease reached the network: {request.url}')


@contextlib.asynccontextmanager
async def _serving(release: release_mod.Release) -> AsyncIterator[transcript_pb2_grpc.TranscriptAsyncStub]:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network)) as http_client:
        backend = transcript_backend.LiveBackend(http_client, reference_release.checked(release))

        def register(server: grpc.aio.Server) -> None:
            transcript_pb2_grpc.add_TranscriptServicer_to_server(servicer_mod.Servicer(backend), server)

        async with authz.gated(register) as channel:
            yield transcript_pb2_grpc.TranscriptStub(channel)


@pytest.fixture(scope='module')
def built(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """The synthetic release, cut once for the module: every test only reads it."""
    return reference_release.build(tmp_path_factory.mktemp('release'))


@pytest.fixture(scope='module')
def release(built: pathlib.Path) -> release_mod.Release:
    return reference_release.open_built(built)


def _gap_exon_2(record: bundle_pb2.Transcript) -> None:
    """Realign each transcript's exon 2 around a balanced gap: genome bases the transcript lacks, then the reverse.

    NM_900001.2 (plus strand): n.61-100 lie on g.501-540, g.541-542 are bases the transcript lacks, n.101-102 bases the
    genome lacks, and n.103-150 lie on g.543-590. NM_900002.1 (minus strand): n.51-90 lie on g.2700 down to g.2661,
    g.2660-2659 are bases the transcript lacks, n.91-92 bases the genome lacks, and n.93-150 lie on g.2658 down to
    g.2601.
    """
    cigars = {('NM_900001', 2): (60, '40=2D2I48='), ('NM_900002', 1): (50, '40=2D2I58=')}
    gap = cigars.get((record.accession, record.version))
    if gap is not None:
        [exon] = [e for e in record.alignments[0].exons if e.transcript_start == gap[0]]
        exon.cigar = gap[1]


@pytest.fixture(scope='module')
def gapped(built: pathlib.Path) -> release_mod.Release:
    return reference_release.open_edited(built, _gap_exon_2)


def _structure(
    release: release_mod.Release, request: transcript_pb2.GetStructureRequest
) -> transcript_pb2.GetStructureResponse:
    async def run() -> transcript_pb2.GetStructureResponse:
        async with _serving(release) as stub:
            return await stub.GetStructureFromRelease(request)

    return asyncio.run(run())


def _refused(release: release_mod.Release, request: transcript_pb2.GetStructureRequest) -> grpc.aio.AioRpcError:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _structure(release, request)
    return caught.value


def _exon(
    number: int,
    genomic: tuple[int, int],
    transcript: tuple[int, int],
    cds: tuple[int, int] | None,
    coding_length: int,
    block_genomic_start: int,
) -> transcript_pb2.Exon:
    """An exon aligned without indels: one block, from its first n. base, of its whole length."""
    exon = transcript_pb2.Exon(
        number=number,
        genomic_start=genomic[0],
        genomic_end=genomic[1],
        transcript_start=transcript[0],
        transcript_end=transcript[1],
        length=transcript[1] - transcript[0] + 1,
        coding_length=coding_length,
        frame_shift_if_skipped=coding_length % 3,
    )
    exon.blocks.add(transcript_start=transcript[0], genomic_start=block_genomic_start, length=exon.length)
    if cds is not None:
        exon.cds_start, exon.cds_end = cds
    return exon


def test_a_plus_strand_transcripts_table_is_the_releases_exons_in_all_three_coordinates(
    release: release_mod.Release,
) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38'))

    assert list(table.exons) == [
        _exon(1, (301, 360), (1, 60), (1, 30), 30, 301),
        _exon(2, (501, 590), (61, 150), (31, 120), 90, 501),
        _exon(3, (801, 920), (151, 270), (121, 201), 81, 801),
    ]
    assert (table.gene, table.chromosome_accession, table.strand) == ('TSTFWD', 'NC_000099.1', 1)
    assert (table.transcript_length, table.cds_transcript_start, table.cds_transcript_end) == (270, 31, 231)
    assert table.coding_length == 201


def test_the_protein_is_the_one_the_bundle_says_the_transcript_encodes(release: release_mod.Release) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900002.1', genome_build='GRCh38'))

    assert table.protein == 'NP_900002.1'


def test_a_minus_strand_transcripts_wholly_utr_exon_has_no_coding_span(release: release_mod.Release) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900002.1', genome_build='GRCh38'))

    assert list(table.exons) == [
        _exon(1, (2901, 2950), (1, 50), None, 0, 2901),
        _exon(2, (2601, 2700), (51, 150), (1, 90), 90, 2601),
        _exon(3, (2301, 2420), (151, 270), (91, 183), 93, 2301),
    ]
    assert table.strand == -1


def test_the_mane_flags_are_the_bundles_tags(release: release_mod.Release) -> None:
    mane = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38'))
    other = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900002.1', genome_build='GRCh38'))

    assert (mane.mane_select, mane.mane_plus_clinical) == (True, False)
    assert (other.mane_select, other.mane_plus_clinical) == (False, False)


def test_a_version_the_release_has_replaced_is_answered_from_its_historical_shard(release: release_mod.Release) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.1', genome_build='GRCh38'))

    assert table.exons[0] == _exon(1, (311, 360), (1, 50), (1, 30), 30, 311)
    assert (table.cds_transcript_start, table.cds_transcript_end) == (21, 221)
    # A replaced version carries no tag: MANE names what the publisher recommends today.
    assert not table.mane_select


def test_a_queried_genomic_position_in_an_intron_is_located_there(release: release_mod.Release) -> None:
    table = _structure(
        release,
        transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38', genomic_position=365),
    )

    assert table.position == transcript_pb2.TranscriptPosition(intron=1, nt_from_intron_start=5, nt_to_intron_end=136)


@pytest.mark.parametrize(
    ('transcript', 'genomic_position', 'located'),
    [
        # g.545 is n.105 (the run from g.543 starts at n.103), and c.1 is n.31.
        (
            'NM_900001.2',
            545,
            transcript_pb2.TranscriptPosition(exon=2, nt_from_exon_start=45, nt_to_exon_end=46, cds_position=75),
        ),
        # g.2650 is n.101 (the run down from g.2658 starts at n.93), and c.1 is n.61.
        (
            'NM_900002.1',
            2650,
            transcript_pb2.TranscriptPosition(exon=2, nt_from_exon_start=51, nt_to_exon_end=50, cds_position=41),
        ),
    ],
    ids=['plus-strand', 'minus-strand'],
)
def test_a_queried_genomic_position_past_a_gap_in_its_exons_alignment_is_located_through_the_runs(
    transcript: str, genomic_position: int, located: transcript_pb2.TranscriptPosition, gapped: release_mod.Release
) -> None:
    table = _structure(
        gapped,
        transcript_pb2.GetStructureRequest(
            transcript=transcript, genome_build='GRCh38', genomic_position=genomic_position
        ),
    )

    assert table.position == located


def test_a_queried_genomic_position_outside_a_minus_strand_transcript_names_its_whole_span(
    release: release_mod.Release,
) -> None:
    # NM_900002.1's exons lie at g.2901-2950, g.2601-2700 and g.2301-2420, listed highest first.
    failure = _refused(
        release,
        transcript_pb2.GetStructureRequest(transcript='NM_900002.1', genome_build='GRCh38', genomic_position=3000),
    )

    assert failure.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert '(2301-2950)' in (failure.details() or '')


def test_a_queried_genomic_position_on_a_base_the_transcript_lacks_fails_its_precondition(
    gapped: release_mod.Release,
) -> None:
    failure = _refused(
        gapped,
        transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38', genomic_position=541),
    )

    assert failure.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert 'genome base the transcript lacks' in (failure.details() or '')


def test_a_queried_cds_position_is_located_in_its_exon(release: release_mod.Release) -> None:
    table = _structure(
        release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38', cds_position=13)
    )

    assert table.position == transcript_pb2.TranscriptPosition(
        exon=1, nt_from_exon_start=43, nt_to_exon_end=18, cds_position=13
    )


def test_raw_is_the_bundles_transcript_record_with_its_alignment(release: release_mod.Release) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38'))

    raw = json_format.MessageToDict(table.raw)
    assert (raw['accession'], raw['version']) == ('NM_900001', 2)
    [alignment] = raw['alignments']
    assert [exon['cigar'] for exon in alignment['exons']] == ['60=', '90=', '120=']


def test_provenance_names_the_releases_the_store_stacks(release: release_mod.Release) -> None:
    table = _structure(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38'))

    [source] = table.provenance
    assert 'RefSeq SYN_1-historical+SYN_2' in source.dataset_versions
    assert source.query == 'NM_900001.2'
    assert not source.HasField('retrieved_at')


def test_an_accession_the_release_does_not_hold_is_not_found(release: release_mod.Release) -> None:
    failure = _refused(release, transcript_pb2.GetStructureRequest(transcript='NM_900003.1', genome_build='GRCh38'))

    assert failure.code() == grpc.StatusCode.NOT_FOUND
    assert 'NM_900003.1' in (failure.details() or '')


def test_a_version_absent_from_every_shard_names_the_versions_held(release: release_mod.Release) -> None:
    failure = _refused(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.3', genome_build='GRCh38'))

    assert failure.code() == grpc.StatusCode.NOT_FOUND
    assert 'NM_900001.1, NM_900001.2' in (failure.details() or '')


def test_a_build_whose_release_is_not_open_fails_its_precondition(release: release_mod.Release) -> None:
    failure = _refused(release, transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh37'))

    assert failure.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert 'GRCh37' in (failure.details() or '')


@pytest.mark.parametrize('transcript', ['NM_900001', 'ENST00000000001.1', 'NR_900001.1'])
def test_a_transcript_with_no_versioned_coding_record_is_an_invalid_argument(
    transcript: str, release: release_mod.Release
) -> None:
    failure = _refused(release, transcript_pb2.GetStructureRequest(transcript=transcript, genome_build='GRCh38'))

    assert failure.code() == grpc.StatusCode.INVALID_ARGUMENT
