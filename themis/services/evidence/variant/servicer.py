"""The variant gRPC servicer: implements the `Variant` service from the proto contract.

`Normalize` applies the call's ClinVar mask (`clinvar_mask`) itself, after the backend has answered:
the answer states its allele's GRCh38 position, so the servicer decides once from that and clears what
the answer repeats of ClinVar.
"""

from __future__ import annotations

import re
from typing import override

import grpc

from themis.rpc import variant_pb2, variant_pb2_grpc
from themis.services.evidence import clinvar_mask, errors, hgvs, requests, serving
from themis.services.evidence.variant import backend as variant_backend

# Where the answer's raw payloads hold what they repeat of ClinVar: the registry's title for the
# allele, which is ClinVar's preferred name, the two ClinVar lists of the registry's crosswalk, and
# VEP's block of colocated variants. The crosswalk's dbSNP entry is not ClinVar's and is not listed.
_CLINVAR_IN_RAW = (
    ('allele_registry', 'communityStandardTitle'),
    ('allele_registry', 'externalRecords', 'ClinVarVariations'),
    ('allele_registry', 'externalRecords', 'ClinVarAlleles'),
    ('vep', clinvar_mask.VEP_COLOCATED_VARIANTS),
)

_POSITIONAL_ID = re.compile(r'(?P<chromosome>[^-]+)-(?P<position>\d+)-(?P<reference>[^-]+)-[^-]+')

# The most variants one Locate call places: weaver places them one after another, inside the rpc's deadline.
_MAX_LOCATED = 200


class Servicer(variant_pb2_grpc.VariantServicer, serving.EvidenceServicer):
    def __init__(self, backend: variant_backend.VariantBackend) -> None:
        self._backend = backend

    @override
    async def Normalize(
        self, request: variant_pb2.NormalizeRequest, context: grpc.aio.ServicerContext
    ) -> variant_pb2.NormalizeResponse:
        return await self._response_or_abort(context, 'Normalize', self._normalize(request))

    @override
    async def Locate(
        self, request: variant_pb2.LocateRequest, context: grpc.aio.ServicerContext
    ) -> variant_pb2.LocateResponse:
        return await self._response_or_abort(context, 'Locate', self._locate(request))

    async def _normalize(self, request: variant_pb2.NormalizeRequest) -> variant_pb2.NormalizeResponse:
        """Normalize on the accepted request: copied, so a field added to the proto is never dropped here."""
        mask = clinvar_mask.of_call()
        accepted = variant_pb2.NormalizeRequest()
        accepted.CopyFrom(request)
        accepted.variant = hgvs.accepted_transcript_hgvs('Normalize', request.variant)
        requests.require_genome_build('Normalize', request.genome_build)
        return _under(mask, await self._backend.normalize(accepted))

    async def _locate(self, request: variant_pb2.LocateRequest) -> variant_pb2.LocateResponse:
        """Locate on the accepted request: the target and build checked, and every item carrying one expression."""
        requests.require_transcript('Locate', request.transcript)
        requests.require_genome_build('Locate', request.genome_build)
        if not request.variants:
            raise errors.InvalidRequestError('Locate takes at least one variant')
        if len(request.variants) > _MAX_LOCATED:
            raise errors.InvalidRequestError(
                f'Locate places at most {_MAX_LOCATED} variants per call, within its deadline; got '
                f'{len(request.variants)}, so split them over several calls'
            )
        for index, item in enumerate(request.variants):
            if item.WhichOneof('expression') is None:
                raise errors.InvalidRequestError(
                    f'Locate variant {index} carries neither an hgvs expression nor a vrs_allele_json'
                )
        return await self._backend.locate(request)


def _under(mask: clinvar_mask.Mask, response: variant_pb2.NormalizeResponse) -> variant_pb2.NormalizeResponse:
    """The answer as a call under `mask` gets it.

    Decided from the answer's own GRCh38 id. Where the allele overlaps a small-variant entry, the
    answer reads as that of an allele ClinVar has not recorded: no ClinVar variation, no ClinVar
    allele, no title and no colocated variants. An answer whose GRCh38 id is absent or is not
    `chrom-pos-ref-alt` cannot be held against the entries, and reads the same way under a mask
    that has one. A mask without a small-variant entry hides no allele and changes nothing.

    Raises:
        ValueError: A raw payload is not of the shape its ClinVar parts are cleared from.
    """
    if not mask.small_variants:
        return response
    placed = _vcf_interval(response.gnomad_v4_id)
    if placed is not None and not mask.hides_sequence_allele(placed):
        return response
    # Copied: the fixture backend hands out its seeded message itself.
    masked = variant_pb2.NormalizeResponse()
    masked.CopyFrom(response)
    masked.ClearField('clinvar_variations')
    masked.ClearField('clinvar_alleles')
    for path in _CLINVAR_IN_RAW:
        clinvar_mask.drop_field(masked.raw, *path)
    return masked


def _vcf_interval(positional_id: str) -> clinvar_mask.Interval | None:
    """The bases a `chrom-pos-ref-alt` id covers, or `None` for a string that is no such id.

    The id is in VCF form, so the bases run from its position to the last base of its reference allele.
    """
    parsed = _POSITIONAL_ID.fullmatch(positional_id)
    if parsed is None:
        return None
    start = int(parsed['position'])
    return clinvar_mask.interval(parsed['chromosome'], start, start + len(parsed['reference']) - 1)
