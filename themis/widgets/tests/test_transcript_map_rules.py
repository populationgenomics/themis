"""The transcript map's payload rules refuse what the web client cannot draw, as far as protovalidate can state it.

The rules check the exons' order on the transcript. The exons' order along the chromosome and the order of each
exon's runs are not in the rules: the builder writes them and the client checks them.
"""

from __future__ import annotations

import protovalidate
import pytest

from buf.validate import validate_pb2
from themis.evidence.models import evidence_pb2
from themis.widgets.models import transcript_map_pb2

Record = transcript_map_pb2.TranscriptMap


def _exon(start: int, end: int, genomic_start: int) -> Record.Exon:
    """An exon of n.`start`-`end`, aligned without a gap from `genomic_start` on the plus strand."""
    length = end - start + 1
    return Record.Exon(
        start=start,
        end=end,
        genomic=evidence_pb2.GenomicSpan(start=genomic_start, end=genomic_start + length - 1),
        runs=[Record.Run(start=start, genomic_start=genomic_start, length=length)],
    )


def _payload(
    exons: list[Record.Exon],
    *,
    cds_start: int,
    coding_length: int,
    residues_end: int = 10,
    method: str = 'Named in the test',
    label: str = 'Reported',
) -> Record:
    """A plus-strand transcript with one track holding one protein-level variant."""
    return Record(
        transcript=Record.Transcript(
            accession='NM_000001.1',
            gene_symbol='TST1',
            protein='NP_000001.1',
            genome_build='GRCh38',
            chromosome_accession='NC_000017.11',
            strand=1,
            coding_length=coding_length,
            cds_start=cds_start,
            exons=exons,
        ),
        tracks=[
            Record.Track(
                label=label,
                variants=Record.Variants(
                    items=[
                        Record.Variant(
                            label='p.Arg5Ter',
                            residues=evidence_pb2.ResidueSpan(start=5, end=residues_end),
                            consequence=evidence_pb2.MOLECULAR_CONSEQUENCE_STOP_GAINED,
                        )
                    ],
                    spec=Record.CustomSpec(method=method),
                ),
            )
        ],
        provenance=[evidence_pb2.Provenance(source='test')],
    )


def _violations(payload: Record) -> set[str]:
    try:
        protovalidate.validate(payload)
    except protovalidate.ValidationError as error:
        return {violation.proto.rule_id for violation in error.violations}
    return set()


def test_a_transcript_whose_first_exon_is_wholly_utr_is_drawable() -> None:
    payload = _payload([_exon(1, 50, 1000), _exon(51, 90, 2000), _exon(91, 140, 3000)], cds_start=51, coding_length=90)

    assert _violations(payload) == set()


def test_a_transcript_of_as_many_exons_as_a_payload_may_list_is_drawable() -> None:
    options = Record.Transcript.DESCRIPTOR.fields_by_name['exons'].GetOptions()
    # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
    most = options.Extensions[validate_pb2.field].repeated.max_items  # pyright: ignore[reportArgumentType]
    exons = [_exon(1 + 10 * index, 10 + 10 * index, 1000 + 100 * index) for index in range(most)]

    # A rule the validator cannot evaluate for a list this long raises `EvaluationError` here.
    assert _violations(_payload(exons, cds_start=1, coding_length=90)) == set()


def test_exons_that_leave_part_of_the_transcript_uncovered_are_refused() -> None:
    payload = _payload([_exon(1, 50, 1000), _exon(61, 150, 2000)], cds_start=61, coding_length=90)

    assert 'transcript_map.transcript.exons_tile' in _violations(payload)


def test_an_exon_starting_before_the_one_before_it_ends_is_refused() -> None:
    payload = _payload([_exon(1, 50, 1000), _exon(41, 130, 2000)], cds_start=41, coding_length=90)

    assert 'transcript_map.transcript.exons_tile' in _violations(payload)


def test_exons_listed_out_of_transcript_order_are_refused() -> None:
    payload = _payload([_exon(51, 140, 2000), _exon(1, 50, 1000)], cds_start=51, coding_length=90)

    assert 'transcript_map.transcript.exons_tile' in _violations(payload)


def test_exons_that_do_not_start_at_the_transcripts_first_base_are_refused() -> None:
    payload = _payload([_exon(11, 100, 1000)], cds_start=11, coding_length=90)

    assert 'transcript_map.transcript.exons_tile' in _violations(payload)


def test_an_exon_ending_before_it_starts_is_refused() -> None:
    exon = _exon(10, 90, 1000)
    exon.end = 5

    assert 'transcript_map.exon.ordered' in _violations(_payload([exon], cds_start=1, coding_length=3))


def test_two_exons_starting_at_the_same_base_are_refused() -> None:
    payload = _payload([_exon(1, 90, 1000), _exon(1, 90, 2000)], cds_start=1, coding_length=90)

    assert 'transcript_map.transcript.exons_tile' in _violations(payload)


def test_a_cds_running_past_the_last_exon_is_refused() -> None:
    payload = _payload([_exon(1, 50, 1000), _exon(51, 100, 2000)], cds_start=21, coding_length=90)

    assert 'transcript_map.transcript.cds_within_exons' in _violations(payload)


def test_a_run_outside_its_exon_is_refused() -> None:
    exon = _exon(1, 90, 1000)
    exon.runs[0].genomic_start = 1001

    assert 'transcript_map.exon.runs_within_exon' in _violations(_payload([exon], cds_start=1, coding_length=90))


def test_a_custom_track_that_does_not_say_how_it_was_made_is_refused() -> None:
    payload = _payload([_exon(1, 90, 1000)], cds_start=1, coding_length=90, method='')

    assert 'string.min_len' in _violations(payload)


def test_a_method_of_only_whitespace_is_refused() -> None:
    payload = _payload([_exon(1, 90, 1000)], cds_start=1, coding_length=90, method='   ')

    assert 'string.pattern' in _violations(payload)


def test_a_track_label_of_only_whitespace_is_refused() -> None:
    payload = _payload([_exon(1, 90, 1000)], cds_start=1, coding_length=90, label=' \t')

    assert 'string.pattern' in _violations(payload)


def test_a_custom_track_with_no_spec_is_refused() -> None:
    payload = _payload([_exon(1, 90, 1000)], cds_start=1, coding_length=90)
    payload.tracks[0].variants.ClearField('spec')

    assert 'required' in _violations(payload)


@pytest.mark.parametrize(('residues_end', 'refused'), [(30, False), (31, True)])
def test_a_residue_past_the_protein_is_refused(residues_end: int, refused: bool) -> None:
    payload = _payload([_exon(1, 90, 1000)], cds_start=1, coding_length=90, residues_end=residues_end)

    assert ('transcript_map.residues_within_protein' in _violations(payload)) is refused
