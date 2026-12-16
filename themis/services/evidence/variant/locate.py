"""`Variant.Locate` over the pinned RefSeq release: weaver places each variant, VEP states its consequence.

Each item is parsed by weaver (HGVS, or a VRS allele through `from_vrs`), checked against the sequence it names,
projected to one genomic allele, and from there onto the target transcript and its protein. Every coordinate in the
reply is read from weaver's structured variants (`Variant.to_dict`), never from the text of a description. The
genomic alleles go to VEP in one batched call, and each item's consequence is the most severe term VEP states on the
target. An item that fails any step is answered with the reason, and the rest are still placed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from collections.abc import Mapping

import httpx2
import weaver
from weaver_data_provider.v1 import bundle_pb2

from themis.evidence.models import evidence_pb2
from themis.reference import stores
from themis.rpc import variant_pb2
from themis.services.evidence import errors, hgvs, provenance
from themis.services.evidence import release as release_mod
from themis.services.evidence.upstreams import vep

_RPC = 'Locate'
# Protein edits whose residues are the first one changed alone: a frameshift and an extension.
_FIRST_RESIDUE_EDITS = frozenset({'Fs', 'Ext'})


@dataclasses.dataclass(frozen=True)
class _Annotation:
    """What VEP states for the placed items, read on the version of the target VEP's release holds."""

    version: str  # the target, or an older version whose CDS, on the same exons, is the target's
    terms: Mapping[str, tuple[str, ...]]  # each allele VEP stated terms for there
    rejected: Mapping[str, str]  # each allele VEP refused, to its reason
    unusable: str | None  # why no version VEP annotates stands for the target; every placed item fails with it
    # Where an older version's terms hold: the genomic extent from the first coding base to the last, within which
    # the two versions' exons agree. None when `version` is the target.
    stretch: tuple[int, int] | None


@dataclasses.dataclass(frozen=True)
class _Target:
    transcript: str
    protein: str
    chromosome: str
    coding_length: int  # CDS bases, the termination codon's included
    exons: tuple[tuple[int, int], ...]  # each exon's genomic span on `chromosome`, 1-based closed
    genome_only: tuple[tuple[int, int], ...]  # each run of exonic bases the target lacks, 1-based closed
    # The two genomic bases either side of each run of bases the target holds and the chromosome lacks.
    transcript_only: tuple[tuple[int, int], ...]


@dataclasses.dataclass(frozen=True)
class _Placed:
    """One item placed on the target: everything but its consequence."""

    allele: str  # the genomic allele, as weaver writes it: what VEP is asked about
    genomic: evidence_pb2.GenomicSpan
    residues: evidence_pb2.ResidueSpan | None
    hgvs_c: str
    hgvs_p: str
    on_termination_codon: bool  # whether the change reaches into the CDS's last three bases


def _gaps(
    alignment: bundle_pb2.Alignment, where: str
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """Where an alignment's exons hold bases on one sequence alone: `_Target.genome_only` and `.transcript_only`.

    Transcript-only bases at an exon's edge, such as a poly-A tail the genome lacks, sit beside the one genomic base
    the run before or after them ends on.
    """
    plus = alignment.strand == bundle_pb2.STRAND_PLUS
    genome_only: list[tuple[int, int]] = []
    transcript_only: list[tuple[int, int]] = []
    for exon in alignment.exons:
        runs = release_mod.blocks(exon, alignment.strand, where)
        for before, after in itertools.pairwise(runs):
            if after.transcript_start > before.transcript_start + before.length:
                low, high = sorted((before, after), key=lambda run: run.genomic_start)
                transcript_only.append((low.genomic_start + low.length - 1, high.genomic_start))
        first, last = runs[0], runs[-1]
        if first.transcript_start > exon.transcript_start + 1:
            five_prime = first.genomic_start if plus else first.genomic_start + first.length - 1
            transcript_only.append((five_prime, five_prime))
        if last.transcript_start + last.length - 1 < exon.transcript_end:
            three_prime = last.genomic_start + last.length - 1 if plus else last.genomic_start
            transcript_only.append((three_prime, three_prime))
        covered = exon.genome_start + 1
        for run in sorted(runs, key=lambda run: run.genomic_start):
            if run.genomic_start > covered:
                genome_only.append((covered, run.genomic_start - 1))
            covered = run.genomic_start + run.length
        if covered <= exon.genome_end_inclusive + 1:
            genome_only.append((covered, exon.genome_end_inclusive + 1))
    return tuple(genome_only), tuple(transcript_only)


def _target(release: release_mod.Release, transcript: str) -> _Target:
    """The target as the release holds it, refused unless it is the current version, placed on a chromosome.

    Raises:
        errors.UnknownVariantError: If the release holds no such version.
        errors.NotServedError: If the release holds it but has replaced or suppressed it, places it on no one
            chromosome, or states no protein or no closed CDS for it.
    """
    _, record = release.transcript(transcript)
    latest = release.latest_unsuppressed(record.accession)
    if record.status != bundle_pb2.TRANSCRIPT_STATUS_CURRENT:
        status = bundle_pb2.TranscriptStatus.Name(record.status).removeprefix('TRANSCRIPT_STATUS_').lower()
        later = f'; the latest unsuppressed version it holds is {latest}' if latest not in (None, transcript) else ''
        raise errors.NotServedError(
            f'{_RPC} places variants on a current transcript version, since VEP annotates only those; '
            f'the release holds {transcript} as {status}{later}'
        )
    if latest != transcript:
        raise errors.NotServedError(
            f'{_RPC} places variants on a current transcript version, since VEP annotates only those; '
            f'the release holds {transcript} as current beside a later {latest}'
        )
    alignment = release.placement(transcript, record)
    if not record.protein_accession:
        raise errors.NotServedError(f'the release states no protein for {transcript}, so no residue can be named')
    cds = release_mod.closed_cds(transcript, record)
    genome_only, transcript_only = _gaps(alignment, transcript)
    return _Target(
        transcript=transcript,
        protein=f'{record.protein_accession}.{record.protein_version}',
        chromosome=alignment.chromosome,
        coding_length=cds.end_index_inclusive - cds.start_index + 1,
        exons=tuple((e.genome_start + 1, e.genome_end_inclusive + 1) for e in alignment.exons),
        genome_only=genome_only,
        transcript_only=transcript_only,
    )


def _at_a_gap(span: tuple[int, int] | None, target: _Target) -> str | None:
    """Why a genomic span touches or abuts a gap in the target's alignment, or None where it does neither.

    weaver projects a change there between c. and g. as a different change: it folds the bases one sequence holds
    alone into the change, drops an end that lies on them, or normalises the change across them. So a change on
    either side of a gap is refused rather than placed wrongly.
    """
    if span is None:
        return None
    for low, high in target.genome_only:
        if low - 1 <= span[1] and span[0] <= high + 1:
            return f'g.{low}-{high}, which the chromosome holds and {target.transcript} lacks'
    for low, high in target.transcript_only:
        if low <= span[1] and span[0] <= high:
            return f'bases {target.transcript} holds beside g.{low}-{high}, which the chromosome lacks'
    return None


def _parsed(item: variant_pb2.VariantExpression, mapper: weaver.VariantMapper) -> weaver.Variant:
    """The variant an item names, read by weaver. Raises `weaver.HGVSError` where it does not read.

    ClinVar's decorations (`NM_1.2(GENE):c.3G>C (p.Ala1Gly)`) are dropped first. An expression the stripper does not
    recognise goes to weaver as given, so the failure is weaver's account of what does not read.
    """
    if item.WhichOneof('expression') == 'hgvs':
        try:
            expression = hgvs.accepted_hgvs(_RPC, item.hgvs)
        except errors.InvalidRequestError:
            expression = item.hgvs
        return weaver.parse(expression)
    return mapper.from_vrs(item.vrs_allele_json)


def _span(variant: weaver.Variant) -> tuple[int, int] | None:
    """The first and last positions weaver states for a plain variant, or None where it states none."""
    position = variant.to_dict()['posedit']['pos']
    if position is None:
        return None
    start = position['start']['base']
    end = position['end']['base'] if position['end'] is not None else start
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    return start, end


def _endpoints(coding: weaver.Variant) -> list[Mapping[str, object]]:
    position = coding.to_dict()['posedit']['pos']
    return [position['start']] if position['end'] is None else [position['start'], position['end']]


def _hides_an_intron(coding: weaver.Variant, span: tuple[int, int], target: _Target) -> bool:
    """Whether a c. range with no intronic offset reaches across an exon junction.

    weaver projects such a range to the genomic interval between its ends, intron included, which is a different
    allele from the one the c. description makes; so is a genomic change across a junction read back as one.
    """
    if any(endpoint['offset'] for endpoint in _endpoints(coding)):
        return False
    touched = [exon for exon in target.exons if exon[0] <= span[1] and span[0] <= exon[1]]
    return len(touched) > 1


def _genomic(variant: weaver.Variant, target: _Target, release: release_mod.Release) -> weaver.Variant | str:
    """The one genomic allele a variant is, on the target's chromosome, or why it is none."""
    mapper = release.opened.mapper
    match variant.coordinate_type:
        case 'g':
            return variant
        case 'c':
            return mapper.c_to_g(variant, target.chromosome)
        case 'n':
            return mapper.n_to_g(variant, target.chromosome)
        case 'p':
            provider = release.opened.provider
            if provider.get_refget_accession(variant.ac) != provider.get_refget_accession(target.protein):
                return f'{variant.ac} is not the protein {target.transcript} encodes ({target.protein})'
            coding, unique = mapper.p_to_c(variant, target.transcript)
            if not unique:
                return (
                    f'{variant.format()} is a protein change more than one nucleotide change produces, '
                    'so it names no single genomic allele'
                )
            return mapper.c_to_g(coding, target.chromosome)
        case other:
            return f'{_RPC} places g., c., n. and p. expressions, not {other}'


def _named_residues(protein: weaver.Variant) -> tuple[int, int] | None:
    """The residues a protein description names, first to last; None for one naming none (p.?, p.0)."""
    spans = [_span(member) for member in protein.members] if protein.members is not None else [_span(protein)]
    named = [span for span in spans if span is not None]
    if not named:
        return None
    return min(start for start, _ in named), max(end for _, end in named)


def _cds_base(position: Mapping[str, object], coding_length: int, *, first: bool) -> int:
    """The CDS base, counted from c.1, a c. endpoint bounds a change at.

    The first base at or after a start endpoint, or the last at or before an end one; outside 1..coding_length
    when the endpoint lies outside the CDS. `_place` has refused a position without an exact base by then (its
    genomic span), so one reaching here is a fault.
    """
    base, offset, anchor = position['base'], position['offset'], position['anchor']
    if not isinstance(base, int) or not (offset is None or isinstance(offset, int)):
        raise ValueError(f'weaver stated a c. position without an exact base: {position!r}')
    numbered = coding_length + base if anchor == 'CdsEnd' else base
    if not offset:
        return numbered
    # An intronic endpoint bounds the change at the exonic base on the side the change lies.
    if first:
        return numbered + 1 if offset > 0 else numbered
    return numbered if offset > 0 else numbered - 1


def _residues(coding: weaver.Variant, protein: weaver.Variant, coding_length: int) -> tuple[int, int] | None:
    """The residues `Location.residues` names for a change, read from its c. and p. descriptions.

    Inside the CDS, the residues the protein description names, or the first changed one alone for a frameshift
    or an extension. A deletion or substitution reaching outside it names the residues whose codons it overlaps;
    an insertion reaching outside it changes no codon. None when it changes none.
    """
    ends = _endpoints(coding)
    start = _cds_base(ends[0], coding_length, first=True)
    end = _cds_base(ends[-1], coding_length, first=False)
    inside = start >= 1 and end <= coding_length and all(e['offset'] is None for e in ends)
    if not inside and coding.to_dict()['posedit']['edit']['type'] == 'Ins':
        return None
    named = _named_residues(protein) if inside else None
    if named is not None:
        edit = protein.to_dict()['posedit']['edit'] if protein.members is None else None
        if edit is not None and edit['type'] in _FIRST_RESIDUE_EDITS:
            return named[0], named[0]
        return named
    first, last = max(start, 1), min(end, coding_length)
    if first > last:
        return None
    return (first + 2) // 3, (last + 2) // 3


def _projected(
    variant: weaver.Variant, target: _Target, release: release_mod.Release
) -> tuple[weaver.Variant, weaver.Variant, weaver.Variant] | str:
    """A variant as its genomic allele, its c. change on the target and its p. change, or why it is none."""
    mapper = release.opened.mapper
    try:
        if not variant.validate(release.opened.provider):
            return stores.disagreement(variant, mapper)
        genomic = _genomic(variant, target, release)
        if isinstance(genomic, str):
            return genomic
        if genomic.ac != target.chromosome:
            return f'it lies on {genomic.ac}, not on {target.chromosome}, which {target.transcript} is placed on'
        normalised = mapper.normalize_variant(genomic)
        for form in (genomic, normalised):
            gap = _at_a_gap(_span(form), target)
            if gap is not None:
                return f'{form.format()} touches {gap}, a gap in the alignment that {_RPC} does not place changes at'
        coding = mapper.normalize_variant(mapper.g_to_c(normalised, target.transcript))
        # Read back from the normalised c. form, so the genomic span and hgvs_c name the same bases where a
        # repeat lets the change shift, which it does in opposite directions on a minus-strand target.
        return mapper.c_to_g(coding, target.chromosome), coding, mapper.c_to_p(coding, target.protein)
    except weaver.HGVSError as error:
        return f'cannot be placed on {target.transcript}: {type(error).__name__}: {error}'


def _place(item: variant_pb2.VariantExpression, target: _Target, release: release_mod.Release) -> _Placed | str:
    """One item placed on the target, or why it could not be. Blocking: reads the store and the genome."""
    try:
        variant = _parsed(item, release.opened.mapper)
    except weaver.HGVSError as error:
        return f'does not parse: {type(error).__name__}: {error}'
    if variant.members is not None:
        return f'{variant.format()} is an allele in cis, several changes; {_RPC} places one change per item'
    if release.opened.provider.get_refget_accession(variant.ac) is None:
        return f'the release does not hold {variant.ac}'
    projected = _projected(variant, target, release)
    if isinstance(projected, str):
        return projected
    genomic, coding, protein = projected
    span = _span(genomic)
    if span is None:
        return f'{genomic.format()} states no exact genomic position'
    gap = _at_a_gap(span, target)
    if gap is not None:
        return f'{coding.format()} touches {gap}, a gap in the alignment that {_RPC} does not place changes at'
    if _hides_an_intron(coding, span, target):
        return (
            f'{coding.format()} reaches across an exon junction of {target.transcript}; on the genome that is '
            f'{genomic.format()}, the intron included, a different change'
        )
    residues = _residues(coding, protein, target.coding_length)
    ends = _endpoints(coding)
    first = _cds_base(ends[0], target.coding_length, first=True)
    last = _cds_base(ends[-1], target.coding_length, first=False)
    return _Placed(
        allele=genomic.format(),
        genomic=evidence_pb2.GenomicSpan(start=span[0], end=span[1]),
        residues=None if residues is None else evidence_pb2.ResidueSpan(start=residues[0], end=residues[1]),
        hgvs_c=coding.format(),
        hgvs_p=protein.format(),
        on_termination_codon=first <= target.coding_length and last >= target.coding_length - 2,
    )


def _placements(
    request: variant_pb2.LocateRequest, release: release_mod.Release
) -> tuple[_Target, list[_Placed | str]]:
    target = _target(release, request.transcript)
    return target, [_place(item, target, release) for item in request.variants]


def _annotation(stated: vep.TranscriptConsequences, target: _Target, release: release_mod.Release) -> _Annotation:
    """The version of the target whose terms the reply reads. Blocking: reads the store.

    VEP's release can hold an older version than the reference release's current one. Where the two versions'
    `release_mod.CodingPlacement` is the same, their exons and introns agree from the first coding base to the last,
    so the older version's terms stand for a variant there; outside it the UTR exons may differ, and they do not.
    Nor do they for a change to the termination codon, which VEP reads together with the 3' UTR after it.
    """
    versions = stated.by_version
    if target.transcript in versions or not versions:
        return _Annotation(target.transcript, versions.get(target.transcript, {}), stated.rejected, None, None)
    if len(versions) > 1:
        named = ', '.join(sorted(versions))
        unusable = f'VEP annotates {named} rather than {target.transcript}, so no one version stands for it'
        return _Annotation(target.transcript, {}, stated.rejected, unusable, None)
    [other] = versions
    try:
        theirs = release.coding_placement(other)
        ours = release.coding_placement(target.transcript)
    except (errors.UnknownVariantError, errors.NotServedError) as error:
        unusable = (
            f'VEP annotates {other} rather than {target.transcript}, and the release cannot compare them: {error}'
        )
        return _Annotation(target.transcript, {}, stated.rejected, unusable, None)
    if theirs != ours:
        unusable = (
            f'VEP annotates {other} rather than {target.transcript}, and their coding sequences or the exons '
            'carrying them differ'
        )
        return _Annotation(target.transcript, {}, stated.rejected, unusable, None)
    first, last = ours.exons[0][0], ours.exons[-1][-1]
    stretch = (first[0], last[0] + last[1] - 1)
    return _Annotation(other, versions[other], stated.rejected, None, stretch)


def _located(placement: _Placed | str, annotation: _Annotation | None) -> variant_pb2.LocatedVariant:
    if isinstance(placement, str):
        return variant_pb2.LocatedVariant(failure=placement)
    if annotation is None:
        raise ValueError('a placed variant reached the reply without VEP having been asked about it')
    rejected = annotation.rejected.get(placement.allele)
    if rejected is not None:
        return variant_pb2.LocatedVariant(failure=f'VEP rejected {placement.allele}: {rejected}')
    if annotation.unusable is not None:
        return variant_pb2.LocatedVariant(failure=annotation.unusable)
    if annotation.stretch is not None and not (
        annotation.stretch[0] <= placement.genomic.start and placement.genomic.end <= annotation.stretch[1]
    ):
        return variant_pb2.LocatedVariant(
            failure=(
                f'VEP annotates {annotation.version} rather than the target, and {placement.allele} lies outside the '
                "coding stretch, where the two versions' exons can differ"
            )
        )
    if annotation.stretch is not None and placement.on_termination_codon:
        return variant_pb2.LocatedVariant(
            failure=(
                f'VEP annotates {annotation.version} rather than the target, and {placement.allele} changes the '
                "termination codon, whose reading takes in the 3' UTR after it, where the two versions can differ"
            )
        )
    stated = annotation.terms.get(placement.allele)
    if not stated:
        return variant_pb2.LocatedVariant(
            failure=f'VEP states no consequence for {placement.allele} on {annotation.version}'
        )
    location = variant_pb2.Location(
        genomic=placement.genomic,
        hgvs_c=placement.hgvs_c,
        hgvs_p=placement.hgvs_p,
        consequence=vep.most_severe_molecular_consequence(stated),
    )
    if placement.residues is not None:
        location.residues.CopyFrom(placement.residues)
    return variant_pb2.LocatedVariant(location=location)


async def locate(
    request: variant_pb2.LocateRequest, release: release_mod.Release, http_client: httpx2.AsyncClient
) -> variant_pb2.LocateResponse:
    """Place every item of an accepted request on its target, and state each one's consequence there.

    The caller has held the request to the release's build (`release.CheckedRelease.require_build`).

    Raises:
        errors.NotServedError: If the target is not a current version on a chromosome with a protein and a closed
            CDS.
        errors.UnknownVariantError: If the release does not hold the target.
    """
    at = provenance.utcnow()
    target, placements = await asyncio.to_thread(_placements, request, release)
    placed = [p for p in placements if isinstance(p, _Placed)]
    sources = [release.provenance(request.transcript)]
    annotation: _Annotation | None = None
    if placed:
        alleles = list(dict.fromkeys(p.allele for p in placed))
        stated = await vep.fetch_transcript_consequences(
            alleles, target.transcript, request.genome_build, http_client=http_client
        )
        annotation = await asyncio.to_thread(_annotation, stated, target, release)
        source = provenance.provenance(stated, at)
        if annotation.version != target.transcript:
            source.query += (
                f"; VEP annotates {annotation.version}, whose CDS and its placement are {target.transcript}'s"
            )
        sources.append(source)
    return variant_pb2.LocateResponse(
        transcript=request.transcript,
        protein=target.protein,
        genome_build=request.genome_build,
        chromosome_accession=target.chromosome,
        variants=[_located(p, annotation) for p in placements],
        provenance=sources,
    )
