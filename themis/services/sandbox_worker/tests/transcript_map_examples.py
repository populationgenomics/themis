"""Write the widget browser's transcript-map examples by running the builder over the synthetic test release.

Every coordinate in an example is the builder's, read through the hatch from the release-backed rpcs
(`release_hatch`), so none is typed. VEP's consequences are seeded below, keyed by the genomic allele Locate sends,
since VEP cannot annotate the invented chromosome. Rerun after a change to the builder or the release, rather than
editing an example by hand::

    uv run python -m themis.services.sandbox_worker.tests.transcript_map_examples
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import pathlib
import tempfile
from collections.abc import Sequence

from google.protobuf import text_format

from themis.rpc import variant_pb2
from themis.services.evidence import release as release_mod
from themis.services.sandbox_worker.guest import channel, transcript_map
from themis.services.sandbox_worker.tests import release_hatch
from themis.testing import fake_vep, reference_release
from themis.widgets.models import transcript_map_pb2

_EXAMPLES = pathlib.Path(__file__).resolve().parents[4] / 'apps' / 'web' / 'src' / 'widgets' / 'examples'
_DIRECTORY = _EXAMPLES / 'transcript-map'
_HEADER = (
    '# proto-file: themis/widgets/models/transcript_map.proto\n'
    '# proto-message: themis.widgets.models.TranscriptMap\n'
    '#\n'
)
Citation = transcript_map_pb2.TranscriptMap.Citation
# The fixture corpus's papers, so a citation opens in the document pane.
_PAPER = '11111111-1111-4111-8111-111111111111'
_SCANNED = '22222222-2222-4222-8222-222222222222'
# Locate stamps VEP's provenance with the clock; the examples state this instead, so a rerun rewrites only what
# changed.
_RETRIEVED_AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
_TERMS = {
    'NC_000099.1:g.331A>G': ('start_lost',),
    'NC_000099.1:g.343A>G': ('missense_variant',),
    'NC_000099.1:g.345del': ('frameshift_variant',),
    'NC_000099.1:g.365G>A': ('intron_variant',),
    'NC_000099.1:g.570T>C': ('missense_variant',),
    'NC_000099.1:g.830G>A': ('synonymous_variant',),
    'NC_000099.1:g.870A>T': ('missense_variant',),
    'NC_000099.1:g.881A>C': ('stop_lost',),
    'NC_000099.1:g.2685del': ('frameshift_variant',),
}


@dataclasses.dataclass(frozen=True)
class _Example:
    name: str
    description: str
    transcript: str
    tracks: Sequence[transcript_map.Track]


def _hgvs(text: str) -> variant_pb2.VariantExpression:
    return variant_pb2.VariantExpression(hgvs=text)


def _variant(text: str, label: str | None = None, citation: Citation | None = None) -> transcript_map.Variant:
    return transcript_map.Variant(_hgvs(text), label=label, citation=citation)


_EXAMPLE_SET = (
    _Example(
        name='plain',
        description='The smallest map: one transcript, one track holding one missense variant.',
        transcript='NM_900001.2',
        tracks=[
            transcript_map.VariantsTrack(
                'This case',
                [_variant('NM_900001.2:c.13A>G')],
                method="The proband's exome, filtered to rare variants that change the protein",
            )
        ],
    ),
    _Example(
        name='every-track-kind',
        description=(
            'Two tracks of each kind the builder fills: variants of several consequences (one named against a\n'
            '# replaced transcript version, one intronic), genomic regions given as exon runs and as a deletion,\n'
            '# and protein regions.'
        ),
        transcript='NM_900001.2',
        tracks=[
            transcript_map.VariantsTrack(
                'This case',
                [_variant('NM_900001.2:c.15del')],
                method="The proband's exome, filtered to rare variants that change the protein",
            ),
            transcript_map.VariantsTrack(
                'Reported in literature',
                [
                    _variant('NM_900001.1:c.1A>G'),
                    _variant('NM_900001.2:c.30+5G>A'),
                    _variant('NM_900001.2:c.100T>C'),
                    _variant('NM_900001.2:c.150G>A'),
                    _variant('NM_900001.2:c.190A>T'),
                    _variant('NM_900001.2:c.201A>C'),
                ],
                method='Variants the cited papers report on this transcript',
            ),
            transcript_map.GenomicRegionsTrack(
                'Deleted in family 2',
                [transcript_map.GenomicRegion('Exons 2-3', transcript_map.Exons(2, 3))],
                method='The deletion the family 2 paper reports, named by exons',
            ),
            transcript_map.GenomicRegionsTrack(
                'Deleted in family 3',
                [transcript_map.GenomicRegion('c.25_40del', transcript_map.CodingRange(25, 40))],
                method='The deletion the family 3 report names in c. coordinates',
            ),
            transcript_map.ProteinRegionsTrack(
                'Hotspot',
                [transcript_map.ProteinRegion('Residues 30-40', 30, 40)],
                method='The residues a cited paper calls a mutational hotspot',
            ),
            transcript_map.ProteinRegionsTrack(
                'Disordered',
                [
                    transcript_map.ProteinRegion('N-terminal tail', 1, 12),
                    transcript_map.ProteinRegion('C-terminal tail', 58, 66),
                ],
                method='Stretches the AlphaFold model of the protein predicts as disordered',
            ),
        ],
    ),
    _Example(
        name='empty-track',
        description=(
            "A minus-strand transcript whose first exon lies wholly in the 5' UTR, with an empty track: a lane\n"
            '# stating that its label names nothing on this transcript.'
        ),
        transcript='NM_900002.1',
        tracks=[
            transcript_map.VariantsTrack(
                'This case',
                [_variant('NM_900002.1:c.6del')],
                method="The proband's exome, filtered to rare variants that change the protein",
            ),
            transcript_map.VariantsTrack(
                'Pathogenic in a database',
                [],
                method='ClinVar records classified pathogenic or likely pathogenic, from the ClinVar RPCs',
            ),
        ],
    ),
    _Example(
        name='with-citations',
        description=(
            'Variants and regions citing a paper: with a quote, naming the paper only, and citing nothing.\n'
            "# The papers are the fixture corpus's, so a citation opens in the document pane."
        ),
        transcript='NM_900001.2',
        tracks=[
            transcript_map.VariantsTrack(
                'Reported in literature',
                [
                    _variant(
                        'NM_900001.2:c.13A>G',
                        label='Proband 1',
                        citation=Citation(doc_id=_PAPER, quote='The tab strip lists this paper'),
                    ),
                    _variant('NM_900001.2:c.190A>T', citation=Citation(doc_id=_SCANNED)),
                    _variant('NM_900001.2:c.100T>C'),
                ],
                method='Variants the cited papers report on this transcript',
            ),
            transcript_map.GenomicRegionsTrack(
                'Deleted in family 2',
                [
                    transcript_map.GenomicRegion(
                        'Exons 2-3', transcript_map.Exons(2, 3), citation=Citation(doc_id=_SCANNED)
                    )
                ],
                method='The deletion the family 2 paper reports, named by exons',
            ),
            transcript_map.ProteinRegionsTrack(
                'Hotspot',
                [transcript_map.ProteinRegion('Residues 30-40', 30, 40, citation=Citation(doc_id=_PAPER))],
                method='The residues a cited paper calls a mutational hotspot',
            ),
        ],
    ),
)


def _payload(release: release_mod.Release, example: _Example) -> transcript_map_pb2.TranscriptMap:
    """The builder's payload for one example, its VEP provenance stamped `_RETRIEVED_AT`.

    `POSTERN_HATCH` names the hatch for the build alone and is restored after it.
    """
    before = os.environ.get('POSTERN_HATCH')
    with release_hatch.serving(release, fake_vep.FakeVep(_TERMS, on=example.transcript)) as socket:
        os.environ['POSTERN_HATCH'] = socket
        channel.to_hatch.cache_clear()
        try:
            payload = transcript_map.build(example.transcript, 'GRCh38', example.tracks)
        finally:
            if before is None:
                del os.environ['POSTERN_HATCH']
            else:
                os.environ['POSTERN_HATCH'] = before
            channel.to_hatch.cache_clear()
    for source in payload.provenance:
        if source.HasField('retrieved_at'):
            source.retrieved_at.FromDatetime(_RETRIEVED_AT)
    return payload


def main() -> None:
    _DIRECTORY.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as root:
        release = reference_release.open_built(reference_release.build(pathlib.Path(root)))
        for example in _EXAMPLE_SET:
            payload = _payload(release, example)
            text = f'{_HEADER}# {example.description}\n\n{text_format.MessageToString(payload)}'
            (_DIRECTORY / f'{example.name}.txtpb').write_text(text, 'utf-8')


if __name__ == '__main__':
    main()
