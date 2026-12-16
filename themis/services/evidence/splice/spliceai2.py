"""`Splice.PredictSpliceAi2` over its two sources: the table of precomputed scores, else the model service.

A call runs four steps in order (docs/design/evidence-interfaces.md, "Two tiers behind one method"):

1. The request's form, which the servicer has checked already.
2. Two preconditions. A chrY position inside a pseudoautosomal region is not served. The reference allele has to
   be what the genome of the pinned release holds at the position: in the table a missing row is an answer, so a
   variant that does not exist must not reach it.
3. The table. A substitution of one base inside an interval of the table's genes is answered from it, with or
   without a row. An insertion or a deletion is answered from its rows where it has any.
4. The model service, for every other variant, on the strands of the RefSeq genes at the position.

A variant is looked up as the request writes it. Nothing here normalises an allele.
"""

from __future__ import annotations

import asyncio
import datetime
import struct
import urllib.parse
from collections.abc import Mapping, Sequence

from weaver_data_provider.v1 import bundle_pb2

from themis.common import trailer
from themis.evidence.models import evidence_pb2
from themis.reference_data import spliceai2_scores
from themis.rpc import splice_pb2, spliceai2_model_pb2
from themis.services.evidence import errors, provenance, requests, serving
from themis.services.evidence import release as release_mod
from themis.services.evidence.splice import score_table, spliceai2_model

_RPC = 'PredictSpliceAi2'
_MODEL_SERVICE = 'the SpliceAI2 model service'

# How long after a call began its computed answer has to be there. Short of the handler's deadline, so a call the
# model service does not serve in time ends UNAVAILABLE, which its caller retries, and not DEADLINE_EXCEEDED, which
# it does not.
COMPUTED_WITHIN_S = serving.RPC_DEADLINE_S - 10.0
# How much of that time a call waits for its turn at the model service. It covers several scored calls ahead and
# not a start of the model service's instance ahead. What is left, 45 s after a full wait, covers a start for the
# call itself.
TURN_WAIT_S = 20.0

# The names a request can give a chromosome, as `requests.require_spliceai2_variant` forms them.
_CHROMOSOMES = (*(f'chr{number}' for number in range(1, 23)), 'chrX', 'chrY', 'chrM')
# GRCh38's two pseudoautosomal regions as (first base on chrY, last base on chrY, first base on chrX), from NCBI's
# GCF_000001405.40_GRCh38.p14_assembly_regions.txt.
_PSEUDOAUTOSOMAL = ((10_001, 2_781_479, 10_001), (56_887_903, 57_217_415, 155_701_383))
_STRANDS = {bundle_pb2.STRAND_PLUS: 1, bundle_pb2.STRAND_MINUS: -1}
# How many bases of an allele a message repeats.
_ECHOED_ALLELE = 40


def two_decimals(score: float) -> float:
    """A score of the model as Illumina's file would state it: the 32-bit value rounded to two decimals.

    Illumina's writer rounds a column of 32-bit floats with numpy, which multiplies by 100 and rounds half to even
    in 32 bits, and writes the shortest text of the result. A value just below a half in 64 bits can be exactly a
    half in 32, so rounding the 64-bit value gives another number for some scores.

    Returns:
        The 64-bit float nearest that two-decimal number.
    """
    (single,) = struct.unpack('f', struct.pack('f', score))
    # The product of two 32-bit values is exact in 64 bits, so packing it rounds once, as a 32-bit multiply does.
    (hundredfold,) = struct.unpack('f', struct.pack('f', single * 100.0))
    return round(hundredfold) / 100


class SpliceAi2:
    """SpliceAI2's scores for one variant, from the table or from the model service."""

    def __init__(
        self,
        release: release_mod.CheckedRelease,
        table: score_table.ScoreTable,
        model: spliceai2_model.SpliceAi2Model,
        *,
        computed_within_s: float,
    ) -> None:
        """Hold the two sources and the release the preconditions and the strands are read from.

        Args:
            release: The pinned GRCh38 release: its genome for the reference allele, and its store for the genes
                at a variant that has to be computed. The first such variant opens the store.
            table: The copy of the table of precomputed scores.
            model: The model service.
            computed_within_s: How long after a call began its computed answer has to be there. The model
                service's call gets what the steps before it have left of that time.

        Raises:
            ValueError: The release is not on GRCh38, or its genome does not name every chromosome a request can.
        """
        if release.genome_build != spliceai2_scores.ASSEMBLY:
            raise ValueError(f'SpliceAI2 scores are on {spliceai2_scores.ASSEMBLY}, not on {release.genome_build}')
        unnamed = [name for name in _CHROMOSOMES if name not in release.chromosomes]
        if unnamed:
            raise ValueError(
                f'the genome of the pinned release names no sequence as {", ".join(unnamed)}: its catalogue '
                'describes its chromosomes in another form than NCBI\'s "Homo sapiens chromosome 7, GRCh38.p14 '
                'Primary Assembly"'
            )
        self._release = release
        self._table = table
        self._model = model
        self._computed_within_s = computed_within_s

    async def predict(self, request: splice_pb2.PredictSpliceAi2Request) -> splice_pb2.PredictSpliceAi2Response:
        """The variant's scores: precomputed where the table holds it, else computed.

        Raises:
            errors.InvalidRequestError: The request is not a variant of the accepted form, or its reference allele
                is not what the genome holds at the position.
            errors.NotServedError: The position is on chrY inside a pseudoautosomal region, or the model service's
                reference holds no sequence there.
            errors.UnknownVariantError: The table lacks the variant and the model has no score for it.
            errors.UnavailableError: The model service could not take the call or finish it in time.
            errors.ReferenceDataUnavailableError: A read of reference data failed: of the genome, of the table,
                or of the store of the release, which a variant that has to be computed opens.
        """
        began = asyncio.get_running_loop().time()
        variant = requests.require_spliceai2_variant(_RPC, 'variant', request.variant)
        _require_outside_pseudoautosomal_chry(variant)
        accession = self._release.chromosomes[variant.chromosome]
        await asyncio.to_thread(self._require_reference_allele, variant, accession)
        precomputed = await self._precomputed(variant)
        if precomputed is not None:
            return splice_pb2.PredictSpliceAi2Response(
                precomputed=precomputed,
                spliceai2_release=self._table.manifest.release,
                provenance=[self._table_provenance(variant, provenance.utcnow())],
            )
        return await self._computed(variant, accession, began)

    def _require_reference_allele(self, variant: requests.SpliceAi2Variant, accession: str) -> None:
        """Hold the variant's reference allele to the genome's bases at its position. Blocking: reads the genome."""
        length = self._release.genome.length(accession)
        last = variant.pos - 1 + len(variant.ref)
        if variant.pos < 1 or last > length:
            raise errors.InvalidRequestError(
                f'{_RPC}: {variant.chromosome} has the positions 1 to {length:,} on {self._release.genome_build}, '
                f'and the reference allele of the variant covers {variant.pos} to {last}'
            )
        held = self._release.bases(accession, variant.pos - 1, last)
        if held != variant.ref:
            raise errors.InvalidRequestError(
                f'{_RPC}: the variant states the reference allele {_echoed(variant.ref)} at '
                f'{variant.chromosome}:{variant.pos}, where {self._release.genome_build} has {_echoed(held)}'
            )

    async def _precomputed(self, variant: requests.SpliceAi2Variant) -> splice_pb2.PrecomputedScores | None:
        """The answer the table gives for the variant, or None where the table does not hold it."""
        if len(variant.ref) == 1 and len(variant.alt) == 1:
            table = spliceai2_scores.SNVS
        elif len(variant.ref) != len(variant.alt):
            table = spliceai2_scores.INDELS
        else:
            return None
        # A chromosome without a file of the kind has no scores of the kind, whatever intervals lie on it.
        if variant.chromosome not in table.chromosomes:
            return None
        intervals = await self._table.genes_at(variant.chromosome, variant.pos)
        if table is spliceai2_scores.SNVS and not intervals:
            return None
        rows = {
            row.strand: row
            for row in await self._table.rows(table, variant.chromosome, variant.pos, variant.ref, variant.alt)
        }
        # Illumina scored every substitution inside an interval, so there a strand without a row has four scores
        # below the cutoff. Its set of insertions and deletions is not every one, so there only a row is a score.
        strands = {*rows, *(gene.strand for gene in intervals)} if table is spliceai2_scores.SNVS else set(rows)
        if not strands:
            return None
        return splice_pb2.PrecomputedScores(
            score_cutoff=self._table.manifest.score_cutoff,
            strands=[
                _precomputed_strand(strand, [gene for gene in intervals if gene.strand == strand], rows.get(strand))
                for strand in sorted(strands, reverse=True)
            ],
        )

    def _table_provenance(
        self, variant: requests.SpliceAi2Variant, read_at: datetime.datetime
    ) -> evidence_pb2.Provenance:
        """Where a precomputed answer is from, and when it was read: the pinned copy holds the same at any time."""
        manifest = self._table.manifest
        return evidence_pb2.Provenance(
            source="Illumina's precomputed SpliceAI2 scores",
            dataset_versions=(
                f'SpliceAI2 {manifest.release}',
                manifest.assembly,
                manifest.gene_set,
                f'HGNC {manifest.hgnc_release}',
                self._table.prefix,
            ),
            query=_written(variant),
            retrieved_at=provenance.timestamp(read_at),
        )

    async def _computed(
        self, variant: requests.SpliceAi2Variant, accession: str, began: float
    ) -> splice_pb2.PredictSpliceAi2Response:
        release = await self._release.opened()
        genes = await asyncio.to_thread(_refseq_genes, release, accession, variant.pos)
        gene_source = release.provenance(f'genes at {variant.chromosome}:{variant.pos}')
        gene_source.retrieved_at.CopyFrom(provenance.timestamp(provenance.utcnow()))
        # Both strands where no gene lies: the variant is scored wherever it is.
        strands = sorted(genes, reverse=True) or [1, -1]
        left_s = self._computed_within_s - (asyncio.get_running_loop().time() - began)
        if left_s <= 0:
            raise errors.UnavailableError(
                f'{_RPC}: no score was computed for {_echoed(_written(variant))}: the steps before the call of '
                f'{_MODEL_SERVICE} took the {self._computed_within_s:g} s a computed answer has'
            )
        try:
            scored = await self._model.score_variant(
                spliceai2_model_pb2.ScoreVariantRequest(
                    chromosome=variant.chromosome,
                    position=variant.pos,
                    reference_allele=variant.ref,
                    alternate_allele=variant.alt,
                    strands=strands,
                ),
                timeout_s=left_s,
            )
        except spliceai2_model.NoScoreError as error:
            raise errors.UnknownVariantError(
                f"{_RPC}: Illumina's precomputed scores do not hold {_echoed(_written(variant))}, and the model has "
                f'no score for it: {error}'
            ) from error
        except spliceai2_model.ReferenceMismatchError as error:
            raise errors.NotServedError(
                f"{_RPC}: Illumina's precomputed scores do not hold {_echoed(_written(variant))}, and the model "
                f'cannot score it. Its reference allele is what {self._release.genome_build} has there, and the '
                'reference file the model reads does not hold it: that file masks the sequence at some positions. '
                f'The model service said: {error}'
            ) from error
        except spliceai2_model.ModelUnavailableError as error:
            raise errors.UnavailableError(
                f'{_RPC}: no score was computed for {_echoed(_written(variant))}, because {_MODEL_SERVICE} did not '
                f'serve the call: {error}'
            ) from error
        return splice_pb2.PredictSpliceAi2Response(
            computed=splice_pb2.ComputedScores(
                strands=[
                    splice_pb2.ComputedStrand(
                        strand=scores.strand,
                        genes=genes.get(scores.strand, ()),
                        donor_gain=[_computed_site(site) for site in scores.donor_gain],
                        donor_loss=[_computed_site(site) for site in scores.donor_loss],
                        acceptor_gain=[_computed_site(site) for site in scores.acceptor_gain],
                        acceptor_loss=[_computed_site(site) for site in scores.acceptor_loss],
                    )
                    for scores in scored.strands
                ]
            ),
            spliceai2_release=scored.model_version,
            provenance=[
                _model_provenance(variant, strands, scored, provenance.utcnow()),
                gene_source,
            ],
        )


def _refseq_genes(release: release_mod.Release, accession: str, pos: int) -> dict[int, list[splice_pb2.SpliceAi2Gene]]:
    """The genes whose current transcripts span `pos`, introns included, by strand. Blocking: reads the store.

    A version the release holds as replaced or suppressed places no gene: a historical shard keeps where
    retired versions lay.
    """
    found: dict[int, dict[tuple[str, str, str], None]] = {}
    for bundle in release.overlapping(accession, pos - 1):
        gene = (bundle.gene.symbol, bundle.gene.hgnc_id, bundle.gene.ensembl_gene_id.partition('.')[0])
        for transcript in bundle.transcripts:
            if transcript.status != bundle_pb2.TRANSCRIPT_STATUS_CURRENT:
                continue
            for alignment in transcript.alignments:
                if (
                    alignment.chromosome == accession
                    and min(exon.genome_start for exon in alignment.exons) <= pos - 1
                    and max(exon.genome_end_inclusive for exon in alignment.exons) >= pos - 1
                ):
                    found.setdefault(_STRANDS[alignment.strand], {})[gene] = None
    return {
        strand: [
            splice_pb2.SpliceAi2Gene(symbol=symbol, hgnc_id=hgnc_id, ensembl_gene_id=ensembl_gene_id)
            for symbol, hgnc_id, ensembl_gene_id in sorted(genes)
        ]
        for strand, genes in found.items()
    }


def _require_outside_pseudoautosomal_chry(variant: requests.SpliceAi2Variant) -> None:
    if variant.chromosome != 'chrY':
        return
    for first, last, first_on_chrx in _PSEUDOAUTOSOMAL:
        if first <= variant.pos <= last:
            raise errors.NotServedError(
                f'{_RPC} serves no chrY position inside a pseudoautosomal region, whose sequence is that of chrX: '
                f'chrY:{variant.pos} is the same base as chrX:{variant.pos - first + first_on_chrx}, and the '
                'variant is scored there'
            )


def _precomputed_strand(
    strand: int, genes: Sequence[score_table.GeneInterval], row: score_table.ScoreRow | None
) -> splice_pb2.PrecomputedStrand:
    effects: Mapping[str, tuple[score_table.Site, ...]] = (
        dict.fromkeys(spliceai2_scores.EFFECTS, ()) if row is None else row.effects
    )
    named = {
        (gene.symbol or '', gene.hgnc_id or '', gene.gene_id): None
        for gene in sorted(genes, key=lambda gene: (gene.symbol or '', gene.gene_id))
    }
    return splice_pb2.PrecomputedStrand(
        strand=strand,
        genes=[
            splice_pb2.SpliceAi2Gene(symbol=symbol, hgnc_id=hgnc_id, ensembl_gene_id=gene_id)
            for symbol, hgnc_id, gene_id in named
        ],
        donor_gain=[_precomputed_site(site) for site in effects['donor_gain']],
        donor_loss=[_precomputed_site(site) for site in effects['donor_loss']],
        acceptor_gain=[_precomputed_site(site) for site in effects['acceptor_gain']],
        acceptor_loss=[_precomputed_site(site) for site in effects['acceptor_loss']],
    )


def _precomputed_site(site: score_table.Site) -> splice_pb2.SpliceAi2Site:
    return splice_pb2.SpliceAi2Site(
        delta_score=site.delta_score,
        distance=site.dist,
        reference_score=site.ref_score,
        alternate_score=site.alt_score,
    )


def _computed_site(site: spliceai2_model_pb2.Site) -> splice_pb2.SpliceAi2Site:
    return splice_pb2.SpliceAi2Site(
        delta_score=two_decimals(site.delta_score),
        distance=site.distance,
        reference_score=two_decimals(site.reference_score),
        alternate_score=two_decimals(site.alternate_score),
    )


def _model_provenance(
    variant: requests.SpliceAi2Variant,
    strands: Sequence[int],
    scored: spliceai2_model_pb2.ScoreVariantResponse,
    at: datetime.datetime,
) -> evidence_pb2.Provenance:
    return evidence_pb2.Provenance(
        source='SpliceAI2 model service',
        dataset_versions=(
            f'SpliceAI2 {scored.model_version}',
            *(f'checkpoint sha256:{digest}' for digest in scored.checkpoint_sha256),
            # Without the bucket, as the release's provenance names its store and genome.
            f'reference {urllib.parse.urlsplit(scored.reference_fasta_uri).path.lstrip("/")}',
        ),
        query=f'{_written(variant)} on the strands {", ".join(f"{strand:+d}" for strand in strands)}',
        retrieved_at=provenance.timestamp(at),
    )


def _written(variant: requests.SpliceAi2Variant) -> str:
    return f'{variant.chromosome}-{variant.pos}-{variant.ref}-{variant.alt}'


def _echoed(text: str) -> str:
    return trailer.clipped(text, _ECHOED_ALLELE)
