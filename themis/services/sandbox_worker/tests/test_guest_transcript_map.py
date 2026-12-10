"""The guest's transcript-map builder, driven through the real hatch to the release-backed evidence rpcs.

The release is `themis.testing.reference_release`'s; its docstring states the exons, CDS bounds and codons every
expected coordinate below follows from. TSTFWD (`NM_900001.2`, plus strand) has a 30-base 5' UTR and a 39-base 3'
UTR; TSTREV (`NM_900002.1`, minus strand) has a first exon wholly in its 5' UTR. TSTGAPF (`NM_900011.1`, plus) and
TSTGAPR (`NM_900012.1`, minus) align to the genome with gaps, laid out in `themis.testing.synthetic_sequences`. VEP's
consequences are what each test seeds, keyed by the genomic allele Locate sends (`fake_vep.FakeVep`).
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import override

import grpc
import httpx2
import protovalidate
import pytest

from themis.evidence.models import evidence_pb2
from themis.rpc import variant_pb2
from themis.services.evidence import release as release_mod
from themis.services.sandbox_worker.guest import transcript_map
from themis.services.sandbox_worker.tests import release_hatch
from themis.testing import fake_vep, reference_release
from themis.widgets.models import transcript_map_pb2

Record = transcript_map_pb2.TranscriptMap
_MISSENSE = evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT
_DOC = '11111111-1111-4111-8111-111111111111'


@pytest.fixture(scope='module')
def release(tmp_path_factory: pytest.TempPathFactory) -> release_mod.Release:
    """The synthetic release, cut once for the module: every test only reads it."""
    return reference_release.open_built(reference_release.build(tmp_path_factory.mktemp('release')))


def _hgvs(text: str) -> variant_pb2.VariantExpression:
    return variant_pb2.VariantExpression(hgvs=text)


def _build(
    release: release_mod.Release,
    vep: fake_vep.FakeVep,
    monkeypatch: pytest.MonkeyPatch,
    transcript: str,
    tracks: Sequence[transcript_map.Track],
) -> Record:
    with release_hatch.serving(release, vep) as socket:
        monkeypatch.setenv('POSTERN_HATCH', socket)
        return transcript_map.build(transcript, 'GRCh38', tracks)


def _placement_failures(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch, tracks: Sequence[transcript_map.Track]
) -> tuple[str, ...]:
    vep = fake_vep.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    with pytest.raises(transcript_map.PlacementError) as raised:
        _build(release, vep, monkeypatch, 'NM_900001.2', tracks)
    return raised.value.failures


def test_a_variant_is_drawn_at_the_span_and_consequence_locate_states(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    vep = fake_vep.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [
            transcript_map.VariantsTrack(
                'This case', [transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G'))], method="The proband's exome"
            )
        ],
    )

    assert list(payload.tracks) == [
        Record.Track(
            label='This case',
            variants=Record.Variants(
                items=[
                    Record.Variant(
                        label='p.(Lys5Glu)',
                        genomic=evidence_pb2.GenomicSpan(start=343, end=343),
                        consequence=_MISSENSE,
                    )
                ],
                spec=Record.CustomSpec(method="The proband's exome"),
            ),
        )
    ]


def test_a_variant_changing_no_residue_is_labelled_with_its_c_description(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    vep = fake_vep.FakeVep({'NC_000099.1:g.365G>A': ('intron_variant',)})
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [
            transcript_map.VariantsTrack(
                'Intronic', [transcript_map.Variant(_hgvs('NM_900001.2:c.30+5G>A'))], method='Named in the test'
            )
        ],
    )

    assert payload.tracks[0].variants.items[0].label == 'c.30+5G>A'


def test_a_variant_reaching_into_the_intron_is_labelled_with_its_c_description_not_p_unknown(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    # It overlaps codon 10, but weaver predicts no protein change for a deletion of the donor: `p.?`.
    vep = fake_vep.FakeVep({}, every=('splice_donor_variant',))
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [
            transcript_map.VariantsTrack(
                'Donor', [transcript_map.Variant(_hgvs('NM_900001.2:c.29_30+2del'))], method='Named in the test'
            )
        ],
    )

    assert payload.tracks[0].variants.items[0].label == 'c.30_30+3del'


def test_a_variant_named_against_another_sequence_is_placed_on_the_target(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The replaced version's 5' UTR is ten bases shorter, so its c.13 is the target's c.13 too, at g.343.
    vep = fake_vep.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [
            transcript_map.VariantsTrack(
                'Reported', [transcript_map.Variant(_hgvs('NM_900001.1:c.13A>G'))], method='Named in the test'
            )
        ],
    )

    assert payload.tracks[0].variants.items[0].genomic == evidence_pb2.GenomicSpan(start=343, end=343)


def test_a_given_label_and_citation_are_drawn_as_given(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    vep = fake_vep.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    citation = Record.Citation(doc_id=_DOC, quote='the proband carried the change')
    variant = transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G'), label='Proband 1', citation=citation)
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [transcript_map.VariantsTrack('Cases', [variant], method='Named in the test')],
    )

    [item] = payload.tracks[0].variants.items
    assert (item.label, item.citation) == ('Proband 1', citation)


def test_the_transcript_is_the_releases_exon_table_with_its_alignment_and_c1(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        'NM_900001.2',
        [transcript_map.VariantsTrack('None', [], method='Named in the test')],
    )

    assert payload.transcript == Record.Transcript(
        accession='NM_900001.2',
        gene_symbol='TSTFWD',
        protein='NP_900001.2',
        genome_build='GRCh38',
        chromosome_accession='NC_000099.1',
        strand=1,
        mane_select=True,
        coding_length=201,
        cds_start=31,
        exons=[
            Record.Exon(
                start=1,
                end=60,
                genomic=evidence_pb2.GenomicSpan(start=301, end=360),
                runs=[Record.Run(start=1, genomic_start=301, length=60)],
            ),
            Record.Exon(
                start=61,
                end=150,
                genomic=evidence_pb2.GenomicSpan(start=501, end=590),
                runs=[Record.Run(start=61, genomic_start=501, length=90)],
            ),
            Record.Exon(
                start=151,
                end=270,
                genomic=evidence_pb2.GenomicSpan(start=801, end=920),
                runs=[Record.Run(start=151, genomic_start=801, length=120)],
            ),
        ],
    )


def test_a_minus_strand_transcripts_exons_run_down_the_chromosome_a_wholly_utr_one_first(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        'NM_900002.1',
        [transcript_map.VariantsTrack('None', [], method='Named in the test')],
    )

    assert (payload.transcript.strand, payload.transcript.cds_start) == (-1, 61)
    assert list(payload.transcript.exons) == [
        Record.Exon(
            start=1,
            end=50,
            genomic=evidence_pb2.GenomicSpan(start=2901, end=2950),
            runs=[Record.Run(start=1, genomic_start=2901, length=50)],
        ),
        Record.Exon(
            start=51,
            end=150,
            genomic=evidence_pb2.GenomicSpan(start=2601, end=2700),
            runs=[Record.Run(start=51, genomic_start=2601, length=100)],
        ),
        Record.Exon(
            start=151,
            end=270,
            genomic=evidence_pb2.GenomicSpan(start=2301, end=2420),
            runs=[Record.Run(start=151, genomic_start=2301, length=120)],
        ),
    ]


def test_an_empty_track_is_kept_as_an_empty_lane_of_its_kind(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        'NM_900001.2',
        [transcript_map.ProteinRegionsTrack('Hotspots', [], method='Named in the test')],
    )

    assert list(payload.tracks) == [
        Record.Track(
            label='Hotspots', protein_regions=Record.ProteinRegions(spec=Record.CustomSpec(method='Named in the test'))
        )
    ]


@pytest.mark.parametrize(
    ('transcript', 'exons', 'span'),
    [
        ('NM_900001.2', transcript_map.Exons(1, 2), (301, 590)),
        ('NM_900002.1', transcript_map.Exons(2, 3), (2301, 2700)),  # minus strand: exon 3 lies lowest
        ('NM_900002.1', transcript_map.Exons(1, 1), (2901, 2950)),
    ],
    ids=['plus-strand', 'minus-strand', 'one-exon'],
)
def test_a_run_of_exons_spans_from_its_lowest_base_to_its_highest(
    transcript: str,
    exons: transcript_map.Exons,
    span: tuple[int, int],
    release: release_mod.Release,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region = transcript_map.GenomicRegion('Deleted', exons)
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        transcript,
        [transcript_map.GenomicRegionsTrack('Family 2', [region], method='Named in the test')],
    )

    [item] = payload.tracks[0].genomic_regions.items
    assert item.span == evidence_pb2.GenomicSpan(start=span[0], end=span[1])


@pytest.mark.parametrize(
    ('transcript', 'coding', 'span'),
    [
        ('NM_900001.2', transcript_map.CodingRange(1, 40), (331, 510)),  # c.31 opens exon 2 at g.501
        ('NM_900002.1', transcript_map.CodingRange(85, 95), (2416, 2606)),  # minus strand: c.1 is g.2690
    ],
    ids=['plus-strand', 'minus-strand'],
)
def test_a_coding_range_spans_the_genome_between_its_ends_intron_included(
    transcript: str,
    coding: transcript_map.CodingRange,
    span: tuple[int, int],
    release: release_mod.Release,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region = transcript_map.GenomicRegion('Deleted in family 3', coding)
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        transcript,
        [transcript_map.GenomicRegionsTrack('Deletions', [region], method='Named in the test')],
    )

    [item] = payload.tracks[0].genomic_regions.items
    assert item.span == evidence_pb2.GenomicSpan(start=span[0], end=span[1])


def test_a_coding_range_past_the_cds_fails_the_build(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    region = transcript_map.GenomicRegion('Deleted', transcript_map.CodingRange(190, 210))
    failures = _placement_failures(
        release, monkeypatch, [transcript_map.GenomicRegionsTrack('Deletions', [region], method='Named in the test')]
    )

    assert failures == ("track 'Deletions', region 1 'Deleted' (c.190-c.210): NM_900001.2 has coding bases c.1-c.201",)


def _gapped(exon: tuple[int, int], genomic: tuple[int, int], *runs: tuple[int, int, int]) -> Record.Exon:
    return Record.Exon(
        start=exon[0],
        end=exon[1],
        genomic=evidence_pb2.GenomicSpan(start=genomic[0], end=genomic[1]),
        runs=[Record.Run(start=start, genomic_start=low, length=length) for start, low, length in runs],
    )


@pytest.mark.parametrize(
    ('transcript', 'exons'),
    [
        (
            'NM_900011.1',
            [
                _gapped((1, 50), (1001, 1052), (1, 1001, 10), (11, 1015, 15), (28, 1030, 23)),
                _gapped((51, 130), (1101, 1183), (51, 1101, 40), (91, 1144, 40)),
            ],
        ),
        (
            'NM_900012.1',
            [
                _gapped((1, 50), (1701, 1752), (1, 1743, 10), (11, 1724, 15), (28, 1701, 23)),
                _gapped((51, 130), (1501, 1583), (51, 1544, 40), (91, 1501, 40)),
            ],
        ),
    ],
    ids=['plus-strand', 'minus-strand'],
)
def test_a_gapped_exon_carries_its_runs_utr_included(
    transcript: str, exons: list[Record.Exon], release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exon 1's genome-only gap lies in the 5' UTR and its transcript-only one in the CDS; exon 2's genome-only gap
    # lies in the CDS. Each run is (first n. base, lowest genomic base, length).
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        transcript,
        [transcript_map.VariantsTrack('None', [], method='Named in the test')],
    )

    assert (payload.transcript.cds_start, list(payload.transcript.exons)) == (21, exons)


@pytest.mark.parametrize(
    ('transcript', 'coding', 'span'),
    [
        ('NM_900011.1', transcript_map.CodingRange(3, 12), (1027, 1034)),  # across the transcript-only c.6-7
        ('NM_900011.1', transcript_map.CodingRange(60, 75), (1130, 1148)),  # across the genome-only g.1141-1143
        ('NM_900012.1', transcript_map.CodingRange(3, 12), (1719, 1726)),
        ('NM_900012.1', transcript_map.CodingRange(60, 75), (1536, 1554)),
    ],
    ids=['plus-strand-insertion', 'plus-strand-deletion', 'minus-strand-insertion', 'minus-strand-deletion'],
)
def test_a_coding_range_across_an_alignment_gap_spans_the_genome_between_its_ends(
    transcript: str,
    coding: transcript_map.CodingRange,
    span: tuple[int, int],
    release: release_mod.Release,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region = transcript_map.GenomicRegion('Deleted', coding)
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        transcript,
        [transcript_map.GenomicRegionsTrack('Deletions', [region], method='Named in the test')],
    )

    [item] = payload.tracks[0].genomic_regions.items
    assert item.span == evidence_pb2.GenomicSpan(start=span[0], end=span[1])


@pytest.mark.parametrize(
    ('coding', 'failure'),
    [
        (
            transcript_map.CodingRange(6, 20),
            (
                "track 'Deletions', region 1 'Deleted' (c.6-c.20): an end lies on a base of NM_900011.1 that the "
                'genome lacks'
            ),
        ),
        (
            transcript_map.CodingRange(1, 7),
            (
                "track 'Deletions', region 1 'Deleted' (c.1-c.7): an end lies on a base of NM_900011.1 that the "
                'genome lacks'
            ),
        ),
    ],
    ids=['first-end', 'last-end'],
)
def test_a_coding_range_ending_on_a_base_the_genome_lacks_fails_the_build(
    coding: transcript_map.CodingRange, failure: str, release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    # NM_900011.1's c.6 and c.7 are on the transcript alone.
    region = transcript_map.GenomicRegion('Deleted', coding)
    with pytest.raises(transcript_map.PlacementError) as raised:
        _build(
            release,
            fake_vep.FakeVep({}),
            monkeypatch,
            'NM_900011.1',
            [transcript_map.GenomicRegionsTrack('Deletions', [region], method='Named in the test')],
        )

    assert raised.value.failures == (failure,)


def test_a_protein_region_is_drawn_at_the_residues_given(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    citation = Record.Citation(doc_id=_DOC)
    region = transcript_map.ProteinRegion('Hotspot', 5, 9, citation=citation)
    payload = _build(
        release,
        fake_vep.FakeVep({}),
        monkeypatch,
        'NM_900001.2',
        [transcript_map.ProteinRegionsTrack('Hotspots', [region], method='Named in the test')],
    )

    assert list(payload.tracks[0].protein_regions.items) == [
        Record.ProteinRegion(label='Hotspot', span=evidence_pb2.ResidueSpan(start=5, end=9), citation=citation)
    ]


def test_an_unplaceable_variant_fails_the_build_naming_it_and_locates_reason(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = _placement_failures(
        release,
        monkeypatch,
        [
            transcript_map.VariantsTrack(
                'Reported',
                [
                    transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G')),
                    transcript_map.Variant(_hgvs('NP_900001.2:p.Glu6Asp')),  # GAG to GAT and to GAC both give Asp
                ],
                method='Named in the test',
            )
        ],
    )

    [failure] = failures
    assert failure.startswith("track 'Reported', variant 2 (NP_900001.2:p.Glu6Asp): ")
    assert 'no single genomic allele' in failure


def test_every_item_that_cannot_be_placed_is_named(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = _placement_failures(
        release,
        monkeypatch,
        [
            transcript_map.VariantsTrack(
                'Reported',
                [
                    transcript_map.Variant(_hgvs('NM_900001.2:c.13C>G')),  # c.13 is A
                    transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G')),
                    transcript_map.Variant(variant_pb2.VariantExpression()),
                ],
                method='Named in the test',
            ),
            transcript_map.GenomicRegionsTrack(
                'Deleted',
                [transcript_map.GenomicRegion('Family 2', transcript_map.Exons(2, 4))],
                method='Named in the test',
            ),
            transcript_map.ProteinRegionsTrack(
                'Hotspots', [transcript_map.ProteinRegion('Tail', 60, 67)], method='Named in the test'
            ),
        ],
    )

    assert len(failures) == 4
    assert failures[0].startswith("track 'Reported', variant 1 (NM_900001.2:c.13C>G): ")
    assert failures[1] == "track 'Reported', variant 3: the expression sets neither hgvs nor vrs_allele_json"
    assert failures[2] == "track 'Deleted', region 1 'Family 2' (exons 2-4): NM_900001.2 has exons 1-3"
    assert failures[3] == (
        "track 'Hotspots', region 1 'Tail' (residues 60-67): not a run of the 66 residues of NP_900001.2"
    )


def test_more_variants_than_one_locate_call_places_are_all_drawn_in_order(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One single-base deletion per coding base: 201 distinct expressions, one past Locate's cap.
    variants = [transcript_map.Variant(_hgvs(f'NM_900001.2:c.{base}del'), label=f'd{base}') for base in range(1, 202)]
    vep = fake_vep.FakeVep({}, every=('frameshift_variant',))
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [transcript_map.VariantsTrack('Every base', variants, method='Named in the test')],
    )

    labels = [item.label for item in payload.tracks[0].variants.items]
    assert labels == [f'd{base}' for base in range(1, 202)]


def test_the_payload_carries_the_release_and_the_vep_release_it_rests_on(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    vep = fake_vep.FakeVep({'NC_000099.1:g.343A>G': ('missense_variant',)})
    payload = _build(
        release,
        vep,
        monkeypatch,
        'NM_900001.2',
        [
            transcript_map.VariantsTrack(
                'This case', [transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G'))], method='Named in the test'
            )
        ],
    )

    versions = [tuple(source.dataset_versions) for source in payload.provenance]
    assert any('RefSeq SYN_1-historical+SYN_2' in v for v in versions)
    assert (f'VEP {fake_vep.RELEASE}', 'GRCh38') in versions


def test_a_payload_breaking_its_schemas_rules_is_refused(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(protovalidate.ValidationError, match='label'):
        _build(
            release,
            fake_vep.FakeVep({}),
            monkeypatch,
            'NM_900001.2',
            [transcript_map.VariantsTrack('', [], method='Named in the test')],
        )


def test_a_track_that_does_not_say_how_it_was_made_is_refused(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(protovalidate.ValidationError, match='method'):
        _build(
            release,
            fake_vep.FakeVep({}),
            monkeypatch,
            'NM_900001.2',
            [transcript_map.GenomicRegionsTrack('Deleted', [], method='')],
        )


def test_a_target_the_release_does_not_hold_fails_the_build_as_not_found(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(grpc.RpcError) as raised:
        _build(
            release,
            fake_vep.FakeVep({}),
            monkeypatch,
            'NM_900003.1',
            [transcript_map.VariantsTrack('x', [], method='Named in the test')],
        )

    assert raised.value.code() is grpc.StatusCode.NOT_FOUND  # pyright: ignore[reportAttributeAccessIssue]


class _VepThatDoesNotAnswer(fake_vep.FakeVep):
    """Holds every answer back until the test releases it."""

    def __init__(self) -> None:
        super().__init__({})
        self.released = threading.Event()

    @override
    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.released.wait(timeout=30)
        return super().answer(request)


def test_a_locate_call_that_does_not_answer_fails_the_build_once_the_timeout_has_passed(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    vep = _VepThatDoesNotAnswer()
    track = transcript_map.VariantsTrack(
        'This case', [transcript_map.Variant(_hgvs('NM_900001.2:c.13A>G'))], method='Named in the test'
    )
    with release_hatch.serving(release, vep) as socket:
        monkeypatch.setenv('POSTERN_HATCH', socket)
        try:
            with pytest.raises(grpc.RpcError) as raised:
                transcript_map.build('NM_900001.2', 'GRCh38', [track], timeout=2.0)
        finally:
            vep.released.set()

    assert raised.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED  # pyright: ignore[reportAttributeAccessIssue]


def test_a_timeout_that_is_not_positive_is_refused(
    release: release_mod.Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    with release_hatch.serving(release, fake_vep.FakeVep({})) as socket:
        monkeypatch.setenv('POSTERN_HATCH', socket)
        # No track names a variant, so the exon table's rpc is the only one issued.
        with pytest.raises(ValueError, match='timeout'):
            transcript_map.build('NM_900001.2', 'GRCh38', [], timeout=0.0)
