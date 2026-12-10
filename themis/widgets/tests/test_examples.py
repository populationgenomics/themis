"""The widget browser's examples (apps/web/src/widgets/examples) are standard textproto payloads an embed could hold.

The browser reads them with its own text-format parser. Parsing them here with protobuf's reference one holds each
file to the standard format: a file the browser reads and the reference refuses fails here. The two parsers are
compared on one example only: the reference printer wrote the FBN1 file from the web app's FBN1 fixture, and
apps/web/src/server/widget-examples.test.tsx checks that the browser reads it back as that fixture.

Each example is also validated in a lengthened form: every list that the example fills is repeated up to the
`max_items` its contract states. The copies differ where the contract holds a list to distinct elements: by their
`element_key`, as values of a list with `repeated.unique`, and for a list that a rule in CEL holds to distinct elements
by what `_SET_APART` names for it. A list that the example leaves empty stays empty, and so do a list without a
`max_items`, a list that `_AS_WRITTEN` names and a text at any length below its limit. The rules have to be evaluated
on that record too, and apps/web/src/server/widget-examples.test.tsx holds the browser's validator to the same.
"""

from __future__ import annotations

import pathlib
import re

import protovalidate
import pytest
from google.protobuf import descriptor_pool, message, message_factory, text_format

from themis.evidence.models import evidence_pb2
from themis.widgets import asset
from themis.widgets.models import (
    candidate_diagnoses_pb2,
    case_overview_pb2,
    checklist_pb2,
    svcv4_classification_pb2,
    transcript_map_pb2,
)
from themis.widgets.tests import list_limits

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_EXAMPLES = _REPO_ROOT / 'apps' / 'web' / 'src' / 'widgets' / 'examples'
_FILES = sorted(_EXAMPLES.glob('*/*.txtpb'))
_MESSAGE_HEADER = re.compile(r'^# proto-message: (\S+)$', re.MULTILINE)
_Candidates = candidate_diagnoses_pb2.CandidateDiagnoses


def _moved(diagnosis: message.Message, bases: int) -> None:
    """Moves each variant of `diagnosis` by `bases`, which makes it another variant."""
    assert isinstance(diagnosis, _Candidates.CandidateDiagnosis)
    for variant in diagnosis.variants:
        variant.pos += bases


# `entry.diagnoses.distinct_variants` refuses two diagnoses of an entry with the same variants.
_SET_APART = {'themis.widgets.models.CandidateDiagnoses.Entry.diagnoses': _moved}

_EXONS = 'themis.widgets.models.TranscriptMap.Transcript.exons'
_TRACKS = 'themis.widgets.models.TranscriptMap.tracks'
# The two lists of a transcript map that keep the length an example gives them, each for a reason of its own.
# `transcript_map.transcript.exons_tile` has each exon start where the one before it ends, so no copy of the first
# exon lengthens the list into a valid one, and test_transcript_map_rules.py holds that rule to a transcript of
# `max_items` exons. `transcript_map.residues_within_protein` walks every item of every track, and the validator
# stops it on a map whose tracks are at their limit, which a test below holds it to.
_AS_WRITTEN = frozenset({_EXONS, _TRACKS})


def _payload(path: pathlib.Path) -> message.Message:
    """The payload the example at `path` holds, as protobuf's reference parser reads it."""
    text = path.read_text('utf-8')
    header = _MESSAGE_HEADER.search(text)
    assert header is not None, f'{path.name} names no "# proto-message:"'
    desc = descriptor_pool.Default().FindMessageTypeByName(header.group(1))
    assert asset.is_payload_type(desc), f'{header.group(1)} is not a widget payload type'
    payload = message_factory.GetMessageClass(desc)()
    text_format.Parse(text, payload)
    return payload


def test_the_examples_are_found() -> None:
    assert _FILES


@pytest.mark.parametrize('path', _FILES, ids=lambda path: f'{path.parent.name}/{path.name}')
def test_an_example_is_a_payload_an_embed_could_hold(path: pathlib.Path) -> None:
    # `encode` refuses what an embed would not draw: a payload failing its rules.
    asset.decode(asset.encode(_payload(path)))


@pytest.mark.parametrize('path', _FILES, ids=lambda path: f'{path.parent.name}/{path.name}')
def test_an_example_with_its_lists_at_their_limits_still_passes_its_rules(path: pathlib.Path) -> None:
    # A rule the validator cannot evaluate on a payload this long raises here.
    lengthened = list_limits.at_list_limits(_payload(path), set_apart=_SET_APART, as_written=_AS_WRITTEN)
    asset.decode(asset.encode(lengthened))


def test_the_rule_on_a_maps_residues_cannot_be_evaluated_on_a_map_with_its_tracks_at_their_limit() -> None:
    """Why `_AS_WRITTEN` names a map's tracks. Once this fails, the tracks are lengthened like every other list."""
    Map = transcript_map_pb2.TranscriptMap  # noqa: N806 - a message class
    one_variant = Map(
        transcript=Map.Transcript(
            accession='NM_999901.1',
            gene_symbol='TST1',
            protein='NP_999901.1',
            genome_build='GRCh38',
            chromosome_accession='NC_000099.1',
            strand=1,
            coding_length=300,
            cds_start=1,
            exons=[
                Map.Exon(
                    start=1,
                    end=300,
                    genomic=evidence_pb2.GenomicSpan(start=1001, end=1300),
                    runs=[Map.Run(start=1, genomic_start=1001, length=300)],
                )
            ],
        ),
        tracks=[
            Map.Track(
                label='Invented variants',
                variants=Map.Variants(
                    items=[
                        Map.Variant(
                            label='c.100C>T',
                            genomic=evidence_pb2.GenomicSpan(start=1100, end=1100),
                            consequence=evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT,
                        )
                    ],
                    spec=Map.CustomSpec(method='An invented account of the track.'),
                ),
            )
        ],
        provenance=[evidence_pb2.Provenance(source='An invented release')],
    )
    at_every_limit = list_limits.at_list_limits(one_variant, as_written={_EXONS})

    assert (len(at_every_limit.tracks), len(at_every_limit.tracks[19].variants.items)) == (20, 2000)
    with pytest.raises(
        protovalidate.EvaluationError,
        match=r'^error evaluating transcript_map\.residues_within_protein: Iteration budget exceeded$',
    ):
        asset.encode(at_every_limit)


def test_a_list_named_as_written_keeps_its_length_and_the_lists_beneath_it_are_filled() -> None:
    record = svcv4_classification_pb2.Svcv4Classification
    one_cell = record(codes=[record.Code(code='CLN_DNV', cells=[record.Cell(cell_id='CLN_DNV.specific.confirmed')])])
    filled = list_limits.at_list_limits(one_cell, as_written={'themis.widgets.models.Svcv4Classification.codes'})
    assert (len(filled.codes), len(filled.codes[0].cells)) == (1, 64)


def test_a_list_holding_an_element_is_filled_to_its_limit() -> None:
    one_item = checklist_pb2.Checklist(items=[checklist_pb2.Checklist.Item(id='ps3', label='x')])
    assert len(list_limits.at_list_limits(one_item).items) == 100


def test_the_copies_of_a_keyed_element_get_keys_of_their_own_in_the_first_one_s_shape() -> None:
    two_items = checklist_pb2.Checklist(
        items=[checklist_pb2.Checklist.Item(id='ps-8', label='x'), checklist_pb2.Checklist.Item(id='ps-9', label='y')]
    )
    ids = [item.id for item in list_limits.at_list_limits(two_items).items]
    assert ids[:5] == ['ps-8', 'ps-9', 'pt-0', 'pt-1', 'pt-2']
    assert len(set(ids)) == 100


def test_a_keyed_list_longer_than_the_keys_of_its_shape_is_refused() -> None:
    one_item = checklist_pb2.Checklist(items=[checklist_pb2.Checklist.Item(id='a', label='x')])
    with pytest.raises(ValueError, match="no value of the shape of 'z' is left"):
        list_limits.at_list_limits(one_item)


def test_the_copies_in_a_list_of_distinct_values_are_values_of_their_own_in_the_first_one_s_shape() -> None:
    one_term = case_overview_pb2.CaseOverview(phenotype_summary='x', highlighted_term_ids=['HP:0000098'])
    assert list(list_limits.at_list_limits(one_term).highlighted_term_ids) == [
        'HP:0000098',
        'HP:0000099',
        'HP:0000100',
        'HP:0000101',
        'HP:0000102',
        'HP:0000103',
        'HP:0000104',
        'HP:0000105',
    ]


def test_the_copies_in_a_list_that_a_rule_in_cel_holds_to_distinct_elements_differ_as_the_caller_says() -> None:
    one_diagnosis = _Candidates(
        ranked=[
            _Candidates.Entry(
                id='e1',
                diagnoses=[_Candidates.CandidateDiagnosis(id='d1', variants=[_Candidates.Variant(id='v1', pos=100)])],
            )
        ]
    )
    filled = list_limits.at_list_limits(
        one_diagnosis, set_apart={'themis.widgets.models.CandidateDiagnoses.Entry.diagnoses': _moved}
    )
    assert [diagnosis.variants[0].pos for diagnosis in filled.ranked[0].diagnoses] == [100, 101, 102]


def test_a_list_beneath_a_repeated_element_is_filled_to_its_limit() -> None:
    record = svcv4_classification_pb2.Svcv4Classification
    one_cell = record(codes=[record.Code(code='CLN_DNV', cells=[record.Cell(cell_id='CLN_DNV.specific.confirmed')])])
    filled = list_limits.at_list_limits(one_cell)
    assert (len(filled.codes), len(filled.codes[63].cells)) == (64, 64)


def test_an_empty_list_stays_empty() -> None:
    record = svcv4_classification_pb2.Svcv4Classification
    no_cells = record(codes=[record.Code(code='CLN_DNV')])
    assert len(list_limits.at_list_limits(no_cells).codes[0].cells) == 0
