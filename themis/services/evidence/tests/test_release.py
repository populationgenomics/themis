"""The release reader's rules, on records shaped as the store holds them.

Transcript coordinates are 0-based half-open and genome coordinates 0-based closed. `blocks` reads a cigar for
GetStructureFromRelease, `CodingPlacement` and Locate's gaps alike, so its cases are driven here once rather than
through each; the synthetic release holds one gapped transcript per strand, not every shape of cigar. The placements
on patches and several chromosomes are records it does not hold.
"""

from __future__ import annotations

import pytest
from weaver_data_provider.v1 import bundle_pb2, genome_pb2

from themis.rpc import transcript_pb2
from themis.services.evidence import errors
from themis.services.evidence import release as release_mod
from themis.testing import reference_release


def _block(transcript_start: int, genomic_start: int, length: int) -> transcript_pb2.AlignedBlock:
    return transcript_pb2.AlignedBlock(transcript_start=transcript_start, genomic_start=genomic_start, length=length)


def test_a_plus_strand_transcript_only_base_splits_the_exon_into_two_runs_that_meet_on_the_genome() -> None:
    # n.1-90 on g.101-189: n.41 is a base the genome lacks.
    exon = bundle_pb2.Exon(
        transcript_start=0, transcript_end=90, genome_start=100, genome_end_inclusive=188, cigar='40=1I49='
    )

    assert release_mod.blocks(exon, bundle_pb2.STRAND_PLUS, 'here') == [_block(1, 101, 40), _block(42, 141, 49)]


def test_a_plus_strand_genome_only_base_leaves_a_genomic_gap_between_runs() -> None:
    # n.1-90 on g.101-191: g.141-142 are bases the transcript lacks.
    exon = bundle_pb2.Exon(
        transcript_start=0, transcript_end=90, genome_start=100, genome_end_inclusive=191, cigar='40=2D50='
    )

    assert release_mod.blocks(exon, bundle_pb2.STRAND_PLUS, 'here') == [_block(1, 101, 40), _block(41, 143, 50)]


def test_a_minus_strand_cigar_consumes_the_genome_downward_from_the_exons_highest_base() -> None:
    # n.1-90 on g.189 down to g.101: the first 40 transcript bases are g.150-189, then n.41 is transcript-only.
    exon = bundle_pb2.Exon(
        transcript_start=0, transcript_end=90, genome_start=100, genome_end_inclusive=188, cigar='40=1I49='
    )

    assert release_mod.blocks(exon, bundle_pb2.STRAND_MINUS, 'here') == [_block(1, 150, 40), _block(42, 101, 49)]


def test_a_substitution_stays_inside_its_run() -> None:
    exon = bundle_pb2.Exon(
        transcript_start=10, transcript_end=40, genome_start=500, genome_end_inclusive=529, cigar='12=1X17='
    )

    assert release_mod.blocks(exon, bundle_pb2.STRAND_MINUS, 'here') == [_block(11, 501, 30)]


def test_a_cigar_that_does_not_cover_its_exon_is_refused() -> None:
    exon = bundle_pb2.Exon(
        transcript_start=0, transcript_end=90, genome_start=100, genome_end_inclusive=189, cigar='89='
    )

    with pytest.raises(ValueError, match=r'NM_1\.1 exon 2: cigar 89= does not consume'):
        release_mod.blocks(exon, bundle_pb2.STRAND_PLUS, 'NM_1.1 exon 2')


def test_c1_beside_the_transcripts_own_start_is_not_placed_as_c1_beside_an_intron() -> None:
    # Both put c.1 on g.303 and the CDS on g.303-351, two bases into an exon starting g.301. In the first that exon
    # starts the transcript; in the second an intron lies before it, so c.1 is splice region there alone.
    at_start = bundle_pb2.Alignment(
        chromosome='NC_1.1',
        strand=bundle_pb2.STRAND_PLUS,
        exons=[
            bundle_pb2.Exon(
                transcript_start=0, transcript_end=60, genome_start=300, genome_end_inclusive=359, cigar='60='
            )
        ],
    )
    after_intron = bundle_pb2.Alignment(
        chromosome='NC_1.1',
        strand=bundle_pb2.STRAND_PLUS,
        exons=[
            bundle_pb2.Exon(
                transcript_start=0, transcript_end=10, genome_start=100, genome_end_inclusive=109, cigar='10='
            ),
            bundle_pb2.Exon(
                transcript_start=10, transcript_end=70, genome_start=300, genome_end_inclusive=359, cigar='60='
            ),
        ],
    )

    first = release_mod.coding_placement_of(
        at_start, bundle_pb2.Cds(start_index=2, end_index_inclusive=50), b'ATG', 'here'
    )
    second = release_mod.coding_placement_of(
        after_intron, bundle_pb2.Cds(start_index=12, end_index_inclusive=60), b'ATG', 'here'
    )

    assert first.exons == second.exons == (((303, 49),),)
    assert first != second


@pytest.fixture(scope='module')
def release(tmp_path_factory: pytest.TempPathFactory) -> release_mod.Release:
    """The synthetic release, cut once for the module: every test only reads it."""
    return reference_release.open_built(reference_release.build(tmp_path_factory.mktemp('release')))


def _placed_on(*chromosomes: str) -> bundle_pb2.Transcript:
    return bundle_pb2.Transcript(accession='NM_1', version=1, alignments=[{'chromosome': c} for c in chromosomes])


def test_a_transcript_on_a_chromosome_and_a_patch_is_placed_on_the_chromosome(release: release_mod.Release) -> None:
    placed = release.placement('NM_1.1', _placed_on('NW_025791820.1', 'NC_000001.11'))

    assert placed.chromosome == 'NC_000001.11'


def test_a_transcript_placed_nowhere_is_not_served(release: release_mod.Release) -> None:
    with pytest.raises(errors.NotServedError, match=r'places NM_1\.1 nowhere on GRCh38'):
        release.placement('NM_1.1', _placed_on())


def test_a_transcript_on_patches_only_is_not_served(release: release_mod.Release) -> None:
    with pytest.raises(errors.NotServedError, match=r'on NW_025791820\.1 only, no chromosome'):
        release.placement('NM_1.1', _placed_on('NW_025791820.1'))


def test_a_transcript_on_two_chromosomes_is_not_served_rather_than_placed_on_the_first(
    release: release_mod.Release,
) -> None:
    with pytest.raises(errors.NotServedError, match=r'on NC_000023\.11 and NC_000024\.10, so no one chromosome'):
        release.placement('NM_1.1', _placed_on('NC_000023.11', 'NC_000024.10'))


def _catalogue(*described: tuple[str, str]) -> genome_pb2.SequenceCatalogue:
    return genome_pb2.SequenceCatalogue(
        sequences=[genome_pb2.SequenceEntry(name=name, description=description) for name, description in described]
    )


def test_a_chromosome_is_named_from_the_description_ncbis_file_gives_it() -> None:
    """The descriptions are the titles NCBI gives these sequences of GRCh38.p14."""
    catalogue = _catalogue(
        ('NC_000001.11', 'Homo sapiens chromosome 1, GRCh38.p14 Primary Assembly'),
        ('NC_000023.11', 'Homo sapiens chromosome X, GRCh38.p14 Primary Assembly'),
        ('NC_000024.10', 'Homo sapiens chromosome Y, GRCh38.p14 Primary Assembly'),
        ('NC_012920.1', 'Homo sapiens mitochondrion, complete genome'),
    )

    assert release_mod.chromosome_accessions(catalogue) == {
        'chr1': 'NC_000001.11',
        'chrX': 'NC_000023.11',
        'chrY': 'NC_000024.10',
        'chrM': 'NC_012920.1',
    }


@pytest.mark.parametrize(
    ('name', 'description'),
    [
        (
            'NT_187361.1',
            'Homo sapiens chromosome 1 unlocalized genomic scaffold, GRCh38.p14 Primary Assembly '
            'HSCHR1_CTG1_UNLOCALIZED',
        ),
        (
            'NT_187515.1',
            'Homo sapiens chromosome 1 genomic scaffold, GRCh38.p14 alternate locus group ALT_REF_LOCI_1 HSCHR1_1_CTG3',
        ),
        (
            'NW_012132914.1',
            'Homo sapiens chromosome 1 genomic patch of type FIX, GRCh38.p14 PATCHES HG1342_HG2282_PATCH',
        ),
        ('NT_113901.1', 'Homo sapiens unplaced genomic scaffold, GRCh38.p14 Primary Assembly HSCHRUN_RANDOM_CTG1'),
    ],
    ids=['unlocalized-scaffold', 'alternate-locus', 'patch', 'unplaced-scaffold'],
)
def test_a_sequence_that_is_part_of_a_chromosome_or_placed_on_none_is_given_no_name(
    name: str, description: str
) -> None:
    catalogue = _catalogue(
        ('NC_000001.11', 'Homo sapiens chromosome 1, GRCh38.p14 Primary Assembly'), (name, description)
    )

    assert release_mod.chromosome_accessions(catalogue) == {'chr1': 'NC_000001.11'}


def test_two_sequences_described_as_one_chromosome_are_refused() -> None:
    catalogue = _catalogue(
        ('NC_000001.11', 'Homo sapiens chromosome 1, GRCh38.p14 Primary Assembly'),
        ('NC_000001.10', 'Homo sapiens chromosome 1, GRCh37.p13 Primary Assembly'),
    )

    with pytest.raises(ValueError, match=r'describes both NC_000001\.11 and NC_000001\.10 as chr1'):
        release_mod.chromosome_accessions(catalogue)
