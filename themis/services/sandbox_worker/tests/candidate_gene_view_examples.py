"""Write the gene views of the widget browser's Candidates examples, as the candidate-diagnoses helper builds them.

A gene view is a transcript map among the facts about a diagnosis's gene. Each one here is built as
`candidate_diagnoses.fill` builds it: from the diagnosis's variants and their annotations as the example states them,
and from an exon table that `Transcript.GetStructureFromRelease` answers through the hatch (`evidence_hatch`). So no
coordinate of a map is typed. The exon tables are invented and stated below.

An example states where a gene view goes with two comment lines inside the gene's facts, `begin_line` and `end_line`
of the entry and the diagnosis, and `main` writes the map between them. Where the helper also writes a line of the
gene's gaps for the map, the example has to hold that line. Rerun after a change to the builder, the helper or an
example's variants, rather than editing a map by hand::

    uv run python -m themis.services.sandbox_worker.tests.candidate_gene_view_examples
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
from collections.abc import Sequence

from google.protobuf import text_format

from themis.evidence.models import evidence_pb2
from themis.rpc import transcript_pb2
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.transcript import backend as transcript_backend
from themis.services.sandbox_worker.guest import candidate_diagnoses, channel
from themis.services.sandbox_worker.tests import evidence_hatch
from themis.widgets.models import candidate_diagnoses_pb2, transcript_map_pb2

Record = candidate_diagnoses_pb2.CandidateDiagnoses

DIRECTORY = (
    pathlib.Path(__file__).resolve().parents[4]
    / 'apps'
    / 'web'
    / 'src'
    / 'widgets'
    / 'examples'
    / 'candidate-diagnoses'
)
_GENOME_BUILD = 'GRCh38'
# The source and the five kinds of version that the rpc states of the pinned release, with invented values.
_RELEASE = evidence_pb2.Provenance(
    source='hgvs-weaver-data RefSeq store',
    dataset_versions=[
        'RefSeq TST_2026-01',
        'reference-stores/tst/TST_2026-01_GRCh38/0000000000000001',
        'reference-genomes/tst/TST_GRCh38/0000000000000002',
        'hgvs-weaver 0.0.1',
        'hgvs-weaver-data 0.0.2',
    ],
)


def exon_table(
    transcript: str,
    *,
    gene: str,
    protein: str,
    chromosome: str,
    strand: int,
    exons: Sequence[tuple[int, int]],
    utr5: int,
    utr3: int,
) -> transcript_pb2.GetStructureResponse:
    """An invented exon table, as the release-backed rpc answers one.

    Args:
        transcript: The accession.
        gene: The gene's symbol.
        protein: The accession of the protein.
        chromosome: The accession of the sequence that the exons are on.
        strand: 1 or -1.
        exons: The first and the last genomic base of each exon, in transcript order.
        utr5: The bases of the transcript before its CDS.
        utr3: The bases of the transcript after its CDS.
    """
    table = transcript_pb2.GetStructureResponse(
        transcript=transcript,
        gene=gene,
        protein=protein,
        genome_build=_GENOME_BUILD,
        chromosome_accession=chromosome,
        strand=strand,
        mane_select=True,
        provenance=[_RELEASE],
    )
    transcribed = 0
    for number, (first, last) in enumerate(exons, start=1):
        length = last - first + 1
        table.exons.add(
            number=number,
            genomic_start=first,
            genomic_end=last,
            transcript_start=transcribed + 1,
            transcript_end=transcribed + length,
            length=length,
            blocks=[transcript_pb2.AlignedBlock(transcript_start=transcribed + 1, genomic_start=first, length=length)],
        )
        transcribed += length
    table.transcript_length = transcribed
    table.cds_transcript_start = utr5 + 1
    table.cds_transcript_end = transcribed - utr3
    table.coding_length = transcribed - utr5 - utr3
    return table


def _evenly(first: int, *, exons: int, length: int, every: int, strand: int) -> list[tuple[int, int]]:
    """The spans of `exons` exons of `length` bases, one every `every` bases from `first`, in transcript order.

    On the plus strand `first` is the first base of exon 1, and on the minus strand its last, which is the
    transcript's first.
    """
    if strand == 1:
        return [(first + number * every, first + number * every + length - 1) for number in range(exons)]
    return [(first - number * every - length + 1, first - number * every) for number in range(exons)]


@dataclasses.dataclass(frozen=True)
class GeneView:
    """One gene view of one example.

    Attributes:
        example: The example's file name, without its extension.
        entry: The id of the entry.
        diagnosis: The id of the diagnosis in the entry, whose gene's facts hold the view.
        table: The exon table of the transcript that the diagnosis's variants are annotated on.
    """

    example: str
    entry: str
    diagnosis: str
    table: transcript_pb2.GetStructureResponse


GENE_VIEWS = (
    # One variant.
    GeneView(
        'trio-de-novo',
        'e1',
        'd1',
        exon_table(
            'NM_999931.1',
            gene='TST31',
            protein='NP_999931.1',
            chromosome='NC_000005.10',
            strand=1,
            exons=_evenly(49998721, exons=7, length=180, every=600, strand=1),
            utr5=90,
            utr3=150,
        ),
    ),
    # Three variants, two of them one base apart.
    GeneView(
        'three-variants',
        'e1',
        'd1',
        exon_table(
            'NM_999971.1',
            gene='TST71',
            protein='NP_999971.1',
            chromosome='NC_000007.14',
            strand=1,
            exons=[(2000141, 2000500), (2002001, 2002240), (2004301, 2004720), (2006001, 2006420)],
            utr5=60,
            utr3=180,
        ),
    ),
    # Twelve variants of twelve consequences, and a deletion that no map draws.
    GeneView(
        'gene-view',
        'e1',
        'd1',
        exon_table(
            'NM_999921.1',
            gene='TST21',
            protein='NP_999921.1',
            chromosome='NC_000005.10',
            strand=1,
            exons=_evenly(71000001, exons=12, length=150, every=1000, strand=1),
            utr5=60,
            utr3=90,
        ),
    ),
    # A transcript of 363 exons on the minus strand, with a deletion in an intron and a missense change.
    GeneView(
        'gene-view',
        'e2',
        'd1',
        exon_table(
            'NM_999922.1',
            gene='TST22',
            protein='NP_999922.1',
            chromosome='NC_000003.12',
            strand=-1,
            exons=_evenly(90400000, exons=363, length=120, every=1000, strand=-1),
            utr5=200,
            utr3=160,
        ),
    ),
)


def begin_line(view: GeneView) -> str:
    """The comment line of an example after which the gene view of `view` is written, without its indent."""
    return f'# The gene view of {view.entry}/{view.diagnosis}, written by candidate_gene_view_examples.py:'


def end_line(view: GeneView) -> str:
    """The comment line of an example before which the gene view of `view` ends, without its indent."""
    return f'# The end of the gene view of {view.entry}/{view.diagnosis}.'


def _payload(example: Record, view: GeneView) -> transcript_map_pb2.TranscriptMap:
    """The helper's map for one gene view of `example`.

    `POSTERN_HATCH` names the hatch for the build alone and is restored after it.

    Raises:
        ValueError: The example holds no such diagnosis, the helper built no map, with its line saying why, or its
            line on what the map lacks is not the line that the example holds.
    """
    found = [
        diagnosis
        for entry in example.ranked
        if entry.id == view.entry
        for diagnosis in entry.diagnoses
        if diagnosis.id == view.diagnosis
    ]
    if len(found) != 1:
        raise ValueError(f'{view.example}.txtpb holds {len(found)} diagnoses {view.entry}/{view.diagnosis}')
    [diagnosis] = found
    gene = candidate_diagnoses._Gene(diagnosis.hgnc_id, int(diagnosis.hgnc_id.removeprefix('HGNC:')))
    tables = {f'{view.table.transcript}:{view.table.genome_build}': view.table}
    before = os.environ.get('POSTERN_HATCH')
    with evidence_hatch.serving(
        gene_disease_backend.FixtureBackend({}), transcript_backend.FixtureBackend({}, tables, {})
    ) as socket:
        os.environ['POSTERN_HATCH'] = socket
        channel.to_hatch.cache_clear()
        try:
            lookups = candidate_diagnoses._Lookups(
                candidate_diagnoses.TRANSCRIPT_MAP_LOOKUPS_BUDGET_S, 'the lookups of an example', None
            )
            part = candidate_diagnoses._transcript_map(diagnosis, gene, lookups)
        finally:
            if before is None:
                del os.environ['POSTERN_HATCH']
            else:
                os.environ['POSTERN_HATCH'] = before
            channel.to_hatch.cache_clear()
    if part.held is None:
        raise ValueError(f'{view.example}, {view.entry}/{view.diagnosis}: {part.gap}')
    stated = [gap.reason for gap in diagnosis.gene_facts.gaps if gap.block == Record.Gap.BLOCK_TRANSCRIPT_MAP]
    if stated != ([] if part.gap is None else [part.gap]):
        raise ValueError(
            f'{view.example}, {view.entry}/{view.diagnosis}: the example holds the lines {stated} for the map, and '
            f'the helper writes {part.gap!r}'
        )
    return part.held.transcript_map


def _text(payload: transcript_map_pb2.TranscriptMap, indent: str) -> list[str]:
    """The lines of `payload` as an example holds it, under `indent`: each exon on one line."""
    without_exons = transcript_map_pb2.TranscriptMap()
    without_exons.CopyFrom(payload)
    without_exons.transcript.ClearField('exons')
    of_transcript = text_format.MessageToString(without_exons.transcript, indent=4).rstrip('\n').split('\n')
    exons = [
        f'    exons {{ {text_format.MessageToString(exon, as_one_line=True)} }}' for exon in payload.transcript.exons
    ]
    without_exons.ClearField('transcript')
    rest = text_format.MessageToString(without_exons, indent=2).rstrip('\n').split('\n')
    lines = ['transcript_map {', '  transcript {', *of_transcript, *exons, '  }', *rest, '}']
    return [f'{indent}{line}' for line in lines]


def _written(example: str, view: GeneView, payload: transcript_map_pb2.TranscriptMap) -> str:
    """`example`'s text with `payload` as the gene view between the two comment lines of `view`.

    Raises:
        ValueError: The example does not hold the two lines, in order and once each.
    """
    lines = example.split('\n')
    bare = [line.strip() for line in lines]
    begin, end = begin_line(view), end_line(view)
    if bare.count(begin) != 1 or bare.count(end) != 1 or bare.index(begin) > bare.index(end):
        raise ValueError(
            f'{view.example}.txtpb does not hold the two comment lines of the gene view of '
            f'{view.entry}/{view.diagnosis}'
        )
    at = bare.index(begin)
    indent = lines[at][: len(lines[at]) - len(lines[at].lstrip())]
    return '\n'.join([*lines[: at + 1], *_text(payload, indent), *lines[bare.index(end) :]])


def written() -> dict[str, str]:
    """Each example that has a gene view, by its file name, as `main` writes it."""
    texts: dict[str, str] = {}
    for view in GENE_VIEWS:
        name = f'{view.example}.txtpb'
        text = texts[name] if name in texts else (DIRECTORY / name).read_text('utf-8')
        payload = _payload(text_format.Parse(text, Record()), view)
        texts[name] = _written(text, view, payload)
    return texts


def main() -> None:
    for name, text in written().items():
        (DIRECTORY / name).write_text(text, 'utf-8')


if __name__ == '__main__':
    main()
