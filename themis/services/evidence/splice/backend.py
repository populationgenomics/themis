"""The splice interface's port and its live adapter: whether a site is lost, and what is left if it is."""

from __future__ import annotations

import abc
from typing import override

import httpx2

from themis.rpc import splice_pb2
from themis.services.evidence import provenance
from themis.services.evidence.splice import outcome as splice_outcome
from themis.services.evidence.splice import spliceai2 as spliceai2_mod
from themis.services.evidence.upstreams import transcript_sequence, transcript_structure


class SpliceBackend(abc.ABC):
    """The splice port: the seeded or fetched predictions, or `errors.UnknownVariantError`."""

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
            errors.ReferenceDataUnavailableError: A read of reference data failed: of the genome, of the
                precomputed scores, or of the store of the pinned release, which names the genes at a variant that
                has to be computed.
        """

    @abc.abstractmethod
    async def predict_skip_outcome(
        self, request: splice_pb2.PredictSkipOutcomeRequest
    ) -> splice_pb2.PredictSkipOutcomeResponse: ...


class LiveBackend(SpliceBackend):
    """The deployed backend, over SpliceAI2's two sources, VariantValidator and NCBI Nucleotide."""

    def __init__(self, http_client: httpx2.AsyncClient, spliceai2: spliceai2_mod.SpliceAi2) -> None:
        self._http_client = http_client
        self._spliceai2 = spliceai2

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


def _affected_exon(
    structure: transcript_structure.TranscriptStructureResult, request: splice_pb2.PredictSkipOutcomeRequest
) -> int:
    """The exon whose splice site is lost, resolving a c. position onto its exon."""
    if request.WhichOneof('affected') == 'exon':
        return request.exon
    return transcript_structure.position_in_transcript(structure, cds_position=request.cds_position).exon
