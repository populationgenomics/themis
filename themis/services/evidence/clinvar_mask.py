"""The session's ClinVar mask, as the evidence servicers apply it.

A session can carry a ClinVar mask: GRCh38 positions at which the evidence services hide what ClinVar
records (sandbox-rpc-exposure.md, "What a masked answer hides"). This module is the one place the mask
is read from a call's session (`of_call`) and the one overlap test (`Interval.overlaps`), and it lists
every rpc of the image that admits the agent under one of two headings: `APPLIES`, whose servicers call
`of_call`, and `NOT_COVERED`, each with the reason the mask leaves it alone.

An answer about one allele is decided in its servicer, from the position the answer states. The two
answers that list ClinVar records are filtered in the ClinVar backend, which the servicer hands the
mask.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

import grpc
from google.protobuf import struct_pb2

from themis.clients.auth import context as auth_context
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod

# The rpcs whose servicer reads the call's mask, by the method's full name in its contract.
APPLIES: frozenset[str] = frozenset(
    {
        'themis.rpc.clinvar.ClinVar.DescribeVariant',
        'themis.rpc.clinvar.ClinVar.SearchCodingSpan',
        'themis.rpc.variant.Variant.Normalize',
        'themis.rpc.vep.Vep.Annotate',
    }
)

# The rpcs that answer every session alike, each with why the mask does not cover it.
NOT_COVERED: Mapping[str, str] = {
    'themis.rpc.cspec.Cspec.ListSpecifications': 'curation specifications are about genes, not one variant',
    'themis.rpc.gene_disease.GeneDisease.DescribeGene': 'gene-disease records are about genes, not one variant',
    'themis.rpc.gnomad.Gnomad.DescribeVariant': 'the query selects no ClinVar field',
    'themis.rpc.literature.Literature.FetchPubmedArticles': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.ListLitVarEntities': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.MaybeIngestPapers': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.PollFullTexts': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.ReadMarkdown': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.SearchEuropePmc': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.SearchLitVar': 'the literature is outside the mask',
    'themis.rpc.literature.Literature.Validate': 'the literature is outside the mask',
    'themis.rpc.mavedb.MaveDb.DescribeVariant': "its adapter leaves ClinVar's data out of every answer",
    'themis.rpc.splice.Splice.PredictDeltas': 'a splice prediction holds nothing of ClinVar',
    'themis.rpc.splice.Splice.PredictSkipOutcome': 'a splice prediction holds nothing of ClinVar',
    'themis.rpc.splice.Splice.PredictSpliceAi2': 'a splice prediction holds nothing of ClinVar',
    'themis.rpc.transcript.Transcript.AssessExonRelevance': (
        'its ClinVar content is a gene-wide count of pathogenic records, which one position moves by a few at most'
    ),
    'themis.rpc.transcript.Transcript.GetStructure': 'an exon table holds nothing of ClinVar',
    'themis.rpc.transcript.Transcript.GetStructureFromRelease': 'an exon table holds nothing of ClinVar',
    'themis.rpc.variant.Variant.Locate': (
        "a placement on the pinned release and VEP's consequence terms hold nothing of ClinVar"
    ),
}

# The key of a VEP annotation that holds its block of colocated variants: ClinVar's significance and
# accessions for the position, beside identifiers of other sources. A masked answer drops it whole.
VEP_COLOCATED_VARIANTS = 'colocated_variants'


@dataclasses.dataclass(frozen=True)
class Interval:
    """A stretch of one GRCh38 chromosome, counted from 1 with both ends included.

    Built by `interval`, which puts the chromosome's name in the one form two intervals are compared in.
    """

    chromosome: str
    start: int
    end: int

    def overlaps(self, other: Interval) -> bool:
        """Whether the two lie on the same chromosome and share at least one base."""
        return self.chromosome == other.chromosome and self.start <= other.end and other.start <= self.end


def interval(chromosome: str, first: int, last: int) -> Interval:
    """The stretch between two stated bases of a chromosome, both included.

    Args:
        chromosome: The name as its source writes it: the mask's `chr7`, `chrX` and `chrM`, or the `7`,
            `X` and `MT` of ClinVar, VEP and a `chrom-pos-ref-alt` id.
        first: One end.
        last: The other end. A source that writes an insertion between two bases gives the two as
            its start and end, and VEP gives the later one first; either way the insertion is read as
            covering both.
    """
    return Interval(_bare(chromosome), min(first, last), max(first, last))


def _bare(chromosome: str) -> str:
    name = chromosome.removeprefix('chr')
    return 'M' if name == 'MT' else name


@dataclasses.dataclass(frozen=True)
class Mask:
    """The two lists of a session's ClinVar mask.

    A small-variant entry hides sequence alleles and no structural record; a structural-variant entry
    hides structural records and no sequence allele.
    """

    small_variants: tuple[Interval, ...]
    structural_variants: tuple[Interval, ...]

    @property
    def is_empty(self) -> bool:
        return not self.small_variants and not self.structural_variants

    def hides_sequence_allele(self, at: Interval) -> bool:
        """Whether an allele whose exact change is stated, lying at `at`, overlaps a small-variant entry."""
        return any(entry.overlaps(at) for entry in self.small_variants)

    def hides_structural_record(self, at: Interval) -> bool:
        """Whether a record of any other kind, whose widest stated interval is `at`, overlaps a structural entry."""
        return any(entry.overlaps(at) for entry in self.structural_variants)


EMPTY = Mask(small_variants=(), structural_variants=())


def of_call() -> Mask:
    """The mask the call being served is answered under.

    A call that carries no session is the developer identity's, which acts for no Analysis, and is
    answered under the empty mask.

    Raises:
        interceptor_mod.StatusError: INTERNAL when the call's session states no mask, which is not the
            empty one, or states one that breaks the rules of the auth contract.
        LookupError: Called outside a call the auth interceptor gated.
    """
    session = auth_context.current().session
    if session is None:
        return EMPTY
    if not session.HasField('clinvar_mask'):
        raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, 'the session states no ClinVar mask')
    stated = session.clinvar_mask
    try:
        session_mod.validate_clinvar_mask(stated)
    except ValueError as e:
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INTERNAL, f'the session states a ClinVar mask the auth service may not state: {e}'
        ) from e
    return Mask(
        small_variants=tuple(interval(entry.chromosome, entry.start, entry.end) for entry in stated.small_variants),
        structural_variants=tuple(
            interval(entry.chromosome, entry.start, entry.end) for entry in stated.structural_variants
        ),
    )


def drop_field(payload: struct_pb2.Struct, *path: str) -> None:
    """Remove the field at `path` from an upstream's payload, where the payload holds one.

    Args:
        payload: The payload, edited in place.
        path: The keys from the payload's top level down to the field. A payload that lacks one of
            them holds no such field, and is left as it is.

    Raises:
        ValueError: A key on the way to the field holds something other than an object, so the
            payload is not of the shape the path was written for and the field could sit elsewhere
            in it.
    """
    *parents, key = path
    node = payload
    for depth, parent in enumerate(parents):
        # Tested before it is read: indexing a Struct's map inserts the key.
        if parent not in node.fields:
            return
        if node.fields[parent].WhichOneof('kind') != 'struct_value':
            raise ValueError(f'the payload holds no object at {".".join(path[: depth + 1])}; cannot clear {key}')
        node = node.fields[parent].struct_value
    if key in node.fields:
        del node.fields[key]
