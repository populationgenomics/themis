"""The splice interface's port and its live adapter: whether a site is lost, and what is left if it is."""

from __future__ import annotations

import abc
import datetime
from typing import override

import httpx2

from themis.evidence.models import evidence_pb2
from themis.rpc import splice_pb2
from themis.services.evidence import provenance
from themis.services.evidence.splice import outcome as splice_outcome
from themis.services.evidence.splice import spliceai2 as spliceai2_mod
from themis.services.evidence.upstreams import spliceai, transcript_sequence, transcript_structure

# PredictDeltas carries no genome build: the Broad SpliceAI/Pangolin assay is GRCh38-only.
_GRCH38 = 'GRCh38'


class SpliceBackend(abc.ABC):
    """The splice port: the seeded or fetched predictions, or `errors.UnknownVariantError`."""

    @abc.abstractmethod
    async def predict_deltas(self, request: splice_pb2.PredictDeltasRequest) -> splice_pb2.PredictDeltasResponse: ...

    @abc.abstractmethod
    async def predict_spliceai2(
        self, request: splice_pb2.PredictSpliceAi2Request
    ) -> splice_pb2.PredictSpliceAi2Response:
        """SpliceAI2's scores for one variant, precomputed or computed.

        Raises:
            errors.InvalidRequestError: The variant's reference allele is not what the genome holds there.
            errors.NotServedError: The position is one SpliceAI2 is not served for.
            errors.UnknownVariantError: No score exists for the variant.
            errors.UnavailableError: A score has to be computed, and the model's service did not serve the call.
        """

    @abc.abstractmethod
    async def predict_skip_outcome(
        self, request: splice_pb2.PredictSkipOutcomeRequest
    ) -> splice_pb2.PredictSkipOutcomeResponse: ...


class LiveBackend(SpliceBackend):
    """The deployed backend, over the Broad splice services, SpliceAI2's two sources and NCBI Nucleotide."""

    def __init__(self, http_client: httpx2.AsyncClient, spliceai2: spliceai2_mod.SpliceAi2) -> None:
        self._http_client = http_client
        self._spliceai2 = spliceai2

    @override
    async def predict_deltas(self, request: splice_pb2.PredictDeltasRequest) -> splice_pb2.PredictDeltasResponse:
        at = provenance.utcnow()
        result = await spliceai.fetch_splice(request.variant, _GRCH38, http_client=self._http_client)
        response = splice_pb2.PredictDeltasResponse(
            raw=provenance.struct(result.raw), provenance=_splice_provenance(result, at)
        )
        if result.spliceai_gain is not None:
            response.spliceai_gain = result.spliceai_gain
        if result.spliceai_loss is not None:
            response.spliceai_loss = result.spliceai_loss
        if result.pangolin_gain is not None:
            response.pangolin_gain = result.pangolin_gain
        if result.pangolin_loss is not None:
            response.pangolin_loss = result.pangolin_loss
        return response

    @override
    async def predict_spliceai2(
        self, request: splice_pb2.PredictSpliceAi2Request
    ) -> splice_pb2.PredictSpliceAi2Response:
        return await self._spliceai2.predict(request)

    @override
    async def predict_skip_outcome(
        self, request: splice_pb2.PredictSkipOutcomeRequest
    ) -> splice_pb2.PredictSkipOutcomeResponse:
        at = provenance.utcnow()
        structure = await transcript_structure.fetch_transcript_structure(
            request.transcript, request.genome_build, http_client=self._http_client
        )
        sequence = await transcript_sequence.fetch_transcript_sequence(
            request.transcript, http_client=self._http_client
        )
        affected = _affected_exon(structure, request)
        return splice_pb2.PredictSkipOutcomeResponse(
            transcript=structure.transcript,
            affected_exon=affected,
            gene=structure.gene,
            genome_build=request.genome_build,
            skips=splice_outcome.predict_skips(structure, sequence, affected_exon=affected),
            raw=provenance.struct(
                {
                    'transcript_structure': structure.raw,
                    # The bases themselves are not echoed: 12 kb of sequence adds nothing the typed
                    # outcome does not already carry.
                    'transcript_sequence': {
                        'accession': sequence.accession,
                        'description': sequence.description,
                        'length': len(sequence.sequence),
                    },
                }
            ),
            provenance=[provenance.provenance(structure, at), provenance.provenance(sequence, at)],
        )


def _splice_provenance(result: spliceai.SpliceResult, at: datetime.datetime) -> list[evidence_pb2.Provenance]:
    """Split the adapter's one combined `SpliceAI-url | Pangolin-url` query into two Provenance."""
    spliceai_query, _, pangolin_query = result.query.partition(' | ')
    stamp = provenance.provenance(result, at).retrieved_at
    return [
        evidence_pb2.Provenance(
            source='Broad SpliceAI',
            dataset_versions=result.dataset_versions,
            query=spliceai_query,
            retrieved_at=stamp,
        ),
        evidence_pb2.Provenance(
            source='Broad Pangolin',
            dataset_versions=result.dataset_versions,
            query=pangolin_query or result.query,
            retrieved_at=stamp,
        ),
    ]


def _affected_exon(
    structure: transcript_structure.TranscriptStructureResult, request: splice_pb2.PredictSkipOutcomeRequest
) -> int:
    """The exon whose splice site is lost, resolving a c. position onto its exon."""
    if request.WhichOneof('affected') == 'exon':
        return request.exon
    return transcript_structure.position_in_transcript(structure, cds_position=request.cds_position).exon
