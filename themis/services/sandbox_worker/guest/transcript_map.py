"""The transcript map widget's payload, with every coordinate filled from the evidence service.

Guest-side: shipped into the guest rootfs as ``themis.agent.transcript_map`` beside ``themis.agent.services``. A
``TranscriptMap`` (``/usr/local/share/themis/widgets/transcript_map.proto``) draws one transcript's exons and the
labelled tracks of variants and regions laid over it (docs/design/transcript-map-widget.md). ``build`` makes one from
what only the caller knows: the transcript, which tracks to draw in which order, what each holds as its sources name
it, the labels, how the caller made each track's data, and the citations. Every exon, span, residue and consequence
in the payload is read from two rpcs over the evidence service's pinned reference release: the exon table from
``Transcript.GetStructureFromRelease`` (one call), and each variant's genomic span and VEP consequence from
``Variant.Locate`` (one call per 200 distinct expressions). Both replies' provenance is copied into the payload.

A map never leaves out what it was asked to draw. When any item cannot be placed, ``build`` raises one
``PlacementError`` naming every such item and why, and returns nothing. No rpc states protein domains, so a domain
is a protein region, and its track's method names where its residues came from.

``build`` returns the payload and writes nothing; write it through the widgets helper::

    from themis.agent import transcript_map as tm, widgets
    from themis.rpc import variant_pb2
    from themis.widgets.models import transcript_map_pb2

    Citation = transcript_map_pb2.TranscriptMap.Citation
    case = variant_pb2.VariantExpression(hgvs='NM_900001.2:c.13A>G')
    payload = tm.build('NM_900001.2', 'GRCh38', [
        tm.VariantsTrack('This case', [tm.Variant(case)], method="the proband's exome"),
        tm.GenomicRegionsTrack(
            'Deleted in family 2', [tm.GenomicRegion('exons 2-3', tm.Exons(2, 3))], method='the paper, table 2'
        ),
        tm.ProteinRegionsTrack(
            'Hotspot',
            [tm.ProteinRegion('residues 5-9', 5, 9, citation=Citation(doc_id=...))],
            method='the residues the paper calls a hotspot',
        ),
    ])
    widgets.write('assets/tstfwd-map.binpb', payload)
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterable, Sequence

import protovalidate

from themis.evidence.models import evidence_pb2
from themis.rpc import transcript_pb2, variant_pb2
from themis.widgets.models import transcript_map_pb2

from . import retry, services

Record = transcript_map_pb2.TranscriptMap

# `Variant.Locate`'s cap on the items one call places.
LOCATE_BATCH = 200
# How weaver writes a protein change it cannot predict, such as one reaching from the CDS into an intron.
_UNPREDICTED = frozenset({'p.?', 'p.(?)'})


@dataclasses.dataclass(frozen=True)
class Variant:
    """One variant, as its source names it.

    Attributes:
        expression: Accession-qualified HGVS, or a VRS 2.0 allele as JSON, as ``Variant.Locate`` takes it.
        label: The name the reader sees for it; ``None`` draws the ``p.`` description ``Locate`` states on the target's
            protein where the variant changes a residue's codon, and its ``c.`` description on the target otherwise,
            each without its accession.
        citation: The paper, and the passage within it, the variant rests on.
    """

    expression: variant_pb2.VariantExpression
    label: str | None = None
    citation: Record.Citation | None = None


@dataclasses.dataclass(frozen=True)
class Exons:
    """A run of the target's exons, numbered from 1 in transcript order, both ends included."""

    first: int
    last: int


@dataclasses.dataclass(frozen=True)
class CodingRange:
    """A run of the target's coding bases, numbered as ``c.`` numbers them, both ends included.

    The stretch of genome it covers includes any intron between its ends, as a multi-exon deletion's does.
    """

    first: int
    last: int


@dataclasses.dataclass(frozen=True)
class GenomicRegion:
    """A labelled stretch of the genome, placed on the exon table without ``Variant.Locate``.

    Attributes:
        label: What the reader sees on the band.
        extent: A run of the target's exons, or a run of its coding bases (a deletion's, say).
        citation: The paper, and the passage within it, the region rests on.
    """

    label: str
    extent: Exons | CodingRange
    citation: Record.Citation | None = None


@dataclasses.dataclass(frozen=True)
class ProteinRegion:
    """A labelled run of residues on the target's protein, as the source numbers them, both ends included."""

    label: str
    start: int
    end: int
    citation: Record.Citation | None = None


@dataclasses.dataclass(frozen=True)
class VariantsTrack:
    """A lane of variants; ``method`` says how the caller made them (see ``build``)."""

    label: str
    variants: Sequence[Variant]
    method: str = dataclasses.field(kw_only=True)


@dataclasses.dataclass(frozen=True)
class GenomicRegionsTrack:
    """A lane of stretches of the genome; ``method`` says how the caller made them (see ``build``)."""

    label: str
    regions: Sequence[GenomicRegion]
    method: str = dataclasses.field(kw_only=True)


@dataclasses.dataclass(frozen=True)
class ProteinRegionsTrack:
    """A lane of runs of residues; ``method`` says how the caller made them (see ``build``)."""

    label: str
    regions: Sequence[ProteinRegion]
    method: str = dataclasses.field(kw_only=True)


Track = VariantsTrack | GenomicRegionsTrack | ProteinRegionsTrack


class PlacementError(ValueError):
    """Items ``build`` could not place on the map: every one, each named with its track, position and reason."""

    def __init__(self, failures: Sequence[str]) -> None:
        self.failures = tuple(failures)
        listed = '\n'.join(f'  - {failure}' for failure in self.failures)
        super().__init__(f'{len(self.failures)} item(s) could not be placed, so no map was built:\n{listed}')


def build(
    transcript: str,
    genome_build: str,
    tracks: Sequence[Track],
    *,
    timeout: float = retry.DEFAULT_TIMEOUT_S,
    cache_dir: str | os.PathLike[str] | None = None,
) -> Record:
    """The map of ``transcript`` with ``tracks`` laid over it, every coordinate read from the evidence service.

    Args:
        transcript: The versioned RefSeq ``NM_`` every item is placed on. ``Variant.Locate`` places variants only on
            a version current in the release; a map with no variant item can be of any version the release holds.
        genome_build: ``"GRCh38"``; the build every genomic span is on.
        tracks: The lanes, in the order they are drawn. An empty track is drawn as an empty lane. Each track's
            ``method`` says how the caller made its data, such as "variants the paper's table 2 reports"; the reader
            sees it in the figure's key, marked as the agent's. It says how, not why (the prose says why), in at
            most 1,000 characters.
        timeout: Passed to ``retry.call`` for both rpcs: the seconds each call gets, retries included.
        cache_dir: Passed to ``retry.call`` for both rpcs.

    Returns:
        The payload, checked against its schema's rules.

    Raises:
        ValueError: If ``timeout`` is not positive.
        PlacementError: If any item cannot be placed: ``Variant.Locate`` fails it (its reason is given), an exon run
            is not on the target, a coding range is not on its CDS or ends on a base the genome lacks, or a residue
            run is not on its protein.
        grpc.RpcError: If either rpc fails as a whole, e.g. ``NOT_FOUND`` for a target the release does not hold.
        protovalidate.ValidationError: If the payload breaks a rule of its schema, such as an empty label or method.
        RuntimeError: If ``Variant.Locate``'s reply does not answer its request item for item, or places the items
            on another transcript or chromosome than the exon table states.
    """
    structure = retry.call(
        services.transcript().GetStructureFromRelease,
        transcript_pb2.GetStructureRequest(transcript=transcript, genome_build=genome_build),
        timeout=timeout,
        cache_dir=cache_dir,
    )
    located, provenance = _locate(structure, _expressions(tracks), timeout, cache_dir)
    failures: list[str] = []
    built = [_track(track, structure, located, failures) for track in tracks]
    if failures:
        raise PlacementError(failures)
    payload = Record(
        transcript=_transcript(structure),
        tracks=built,
        provenance=_distinct([*structure.provenance, *provenance]),
    )
    protovalidate.validate(payload)
    return payload


def _key(expression: variant_pb2.VariantExpression) -> bytes:
    return expression.SerializeToString(deterministic=True)


def _expressions(tracks: Iterable[Track]) -> list[variant_pb2.VariantExpression]:
    """Every distinct expression the tracks name, in first-named order; an empty one is left to its item to fail."""
    seen: dict[bytes, variant_pb2.VariantExpression] = {}
    for track in tracks:
        match track:
            case VariantsTrack():
                named = [variant.expression for variant in track.variants]
            case GenomicRegionsTrack() | ProteinRegionsTrack():
                named = []
        for expression in named:
            if expression.WhichOneof('expression') is not None:
                seen.setdefault(_key(expression), expression)
    return list(seen.values())


def _locate(
    structure: transcript_pb2.GetStructureResponse,
    expressions: Sequence[variant_pb2.VariantExpression],
    timeout: float,
    cache_dir: str | os.PathLike[str] | None,
) -> tuple[dict[bytes, variant_pb2.LocatedVariant], list[evidence_pb2.Provenance]]:
    """Each expression's answer, by its key, from as few ``Locate`` calls as the cap allows; and their provenance.

    Raises:
        RuntimeError: If a reply does not answer its request item for item, or places items on another transcript
            or chromosome than the exon table states: the map would draw their spans against the wrong exons.
    """
    located: dict[bytes, variant_pb2.LocatedVariant] = {}
    provenance: list[evidence_pb2.Provenance] = []
    if not expressions:
        return located, provenance
    stub = services.variant()
    for start in range(0, len(expressions), LOCATE_BATCH):
        batch = expressions[start : start + LOCATE_BATCH]
        response = retry.call(
            stub.Locate,
            variant_pb2.LocateRequest(
                transcript=structure.transcript, genome_build=structure.genome_build, variants=batch
            ),
            timeout=timeout,
            cache_dir=cache_dir,
        )
        if len(response.variants) != len(batch):
            raise RuntimeError(f'Locate answered {len(response.variants)} of {len(batch)} items')
        placed_on = (response.transcript, response.chromosome_accession)
        if placed_on != (structure.transcript, structure.chromosome_accession):
            raise RuntimeError(
                f'Locate placed on {placed_on}; the exon table is {structure.transcript} on '
                f'{structure.chromosome_accession}'
            )
        located.update((_key(e), answer) for e, answer in zip(batch, response.variants, strict=True))
        provenance.extend(response.provenance)
    return located, provenance


def _named(expression: variant_pb2.VariantExpression) -> str:
    match expression.WhichOneof('expression'):
        case 'hgvs':
            return expression.hgvs
        case 'vrs_allele_json':
            return f'VRS {expression.vrs_allele_json}'
        case _:
            return 'an empty expression'


def _location(
    expression: variant_pb2.VariantExpression,
    located: dict[bytes, variant_pb2.LocatedVariant],
    where: str,
    failures: list[str],
) -> variant_pb2.Location | None:
    """Where ``Locate`` placed ``expression``, or ``None`` with its failure recorded against ``where``."""
    if expression.WhichOneof('expression') is None:
        failures.append(f'{where}: the expression sets neither hgvs nor vrs_allele_json')
        return None
    answer = located[_key(expression)]
    if answer.WhichOneof('result') != 'location':
        failures.append(f'{where} ({_named(expression)}): {answer.failure}')
        return None
    return answer.location


def _track(
    track: Track,
    structure: transcript_pb2.GetStructureResponse,
    located: dict[bytes, variant_pb2.LocatedVariant],
    failures: list[str],
) -> Record.Track:
    built = Record.Track(label=track.label)
    match track:
        case VariantsTrack():
            built.variants.spec.method = track.method
            for number, variant in enumerate(track.variants, start=1):
                where = f'track {track.label!r}, variant {number}'
                location = _location(variant.expression, located, where, failures)
                if location is not None:
                    built.variants.items.append(_variant(variant, location, structure))
        case GenomicRegionsTrack():
            built.genomic_regions.spec.method = track.method
            for number, region in enumerate(track.regions, start=1):
                where = f'track {track.label!r}, region {number} {region.label!r}'
                span = _genomic_extent(region.extent, structure, where, failures)
                if span is not None:
                    item = built.genomic_regions.items.add(label=region.label, span=span)
                    if region.citation is not None:
                        item.citation.CopyFrom(region.citation)
        case ProteinRegionsTrack():
            built.protein_regions.spec.method = track.method
            residues = structure.coding_length // 3 - 1  # the termination codon encodes none
            for number, region in enumerate(track.regions, start=1):
                if not 1 <= region.start <= region.end <= residues:
                    failures.append(
                        f'track {track.label!r}, region {number} {region.label!r} (residues {region.start}-'
                        f'{region.end}): not a run of the {residues} residues of {structure.protein}'
                    )
                    continue
                item = built.protein_regions.items.add(
                    label=region.label, span=evidence_pb2.ResidueSpan(start=region.start, end=region.end)
                )
                if region.citation is not None:
                    item.citation.CopyFrom(region.citation)
    return built


def _variant(
    variant: Variant, location: variant_pb2.Location, structure: transcript_pb2.GetStructureResponse
) -> Record.Variant:
    protein = location.hgvs_p.removeprefix(f'{structure.protein}:')
    if variant.label is not None:
        label = variant.label
    elif location.HasField('residues') and protein not in _UNPREDICTED:
        label = protein
    else:  # no codon changes, or weaver predicts no protein change for one reaching outside the CDS
        label = location.hgvs_c.removeprefix(f'{structure.transcript}:')
    built = Record.Variant(label=label, genomic=location.genomic, consequence=location.consequence)
    if variant.citation is not None:
        built.citation.CopyFrom(variant.citation)
    return built


def _genomic_of(structure: transcript_pb2.GetStructureResponse, transcript_position: int) -> int | None:
    """The genomic base an n. position aligns to, or ``None`` where the genome lacks it (a gap in the alignment)."""
    for exon in structure.exons:
        for block in exon.blocks:
            offset = transcript_position - block.transcript_start
            if 0 <= offset < block.length:
                return block.genomic_start + (offset if structure.strand == 1 else block.length - 1 - offset)
    return None


def _genomic_extent(
    extent: Exons | CodingRange,
    structure: transcript_pb2.GetStructureResponse,
    where: str,
    failures: list[str],
) -> evidence_pb2.GenomicSpan | None:
    if isinstance(extent, CodingRange):
        if not 1 <= extent.first <= extent.last <= structure.coding_length:
            failures.append(
                f'{where} (c.{extent.first}-c.{extent.last}): {structure.transcript} has coding bases '
                f'c.1-c.{structure.coding_length}'
            )
            return None
        ends = [_genomic_of(structure, structure.cds_transcript_start + c - 1) for c in (extent.first, extent.last)]
        if None in ends:
            failures.append(
                f'{where} (c.{extent.first}-c.{extent.last}): an end lies on a base of {structure.transcript} that '
                f'the genome lacks'
            )
            return None
        placed = [end for end in ends if end is not None]
        return evidence_pb2.GenomicSpan(start=min(placed), end=max(placed))
    count = len(structure.exons)
    if not 1 <= extent.first <= extent.last <= count:
        failures.append(f'{where} (exons {extent.first}-{extent.last}): {structure.transcript} has exons 1-{count}')
        return None
    run = structure.exons[extent.first - 1 : extent.last]
    return evidence_pb2.GenomicSpan(
        start=min(exon.genomic_start for exon in run), end=max(exon.genomic_end for exon in run)
    )


def _transcript(structure: transcript_pb2.GetStructureResponse) -> Record.Transcript:
    return Record.Transcript(
        accession=structure.transcript,
        gene_symbol=structure.gene,
        protein=structure.protein,
        genome_build=structure.genome_build,
        chromosome_accession=structure.chromosome_accession,
        strand=structure.strand,
        mane_select=structure.mane_select,
        mane_plus_clinical=structure.mane_plus_clinical,
        coding_length=structure.coding_length,
        cds_start=structure.cds_transcript_start,
        exons=[_exon(exon, structure) for exon in structure.exons],
    )


def _exon(exon: transcript_pb2.Exon, structure: transcript_pb2.GetStructureResponse) -> Record.Exon:
    """One exon, with its n. span, its genomic span and its alignment as the exon table states them.

    Raises:
        RuntimeError: If the exon table states no alignment for the exon.
    """
    if not exon.blocks:
        raise RuntimeError(f'the exon table states no alignment for {structure.transcript} exon {exon.number}')
    return Record.Exon(
        start=exon.transcript_start,
        end=exon.transcript_end,
        genomic=evidence_pb2.GenomicSpan(start=exon.genomic_start, end=exon.genomic_end),
        runs=[
            Record.Run(start=block.transcript_start, genomic_start=block.genomic_start, length=block.length)
            for block in exon.blocks
        ],
    )


def _distinct(provenance: Iterable[evidence_pb2.Provenance]) -> list[evidence_pb2.Provenance]:
    """Each provenance once, in first-stated order: the release both rpcs state merges; each Locate VEP call stays."""
    seen: dict[bytes, evidence_pb2.Provenance] = {}
    for each in provenance:
        seen.setdefault(each.SerializeToString(deterministic=True), each)
    return list(seen.values())
