"""The vep gRPC servicer: implements the `Vep` service from the proto contract.

`Annotate` applies the call's ClinVar mask (`clinvar_mask`) itself, after the backend has answered:
VEP's payload states where it placed the input, so the servicer decides once from that and removes
the block of colocated variants, the one part of the answer that repeats ClinVar.
"""

from __future__ import annotations

from typing import override

import grpc
from google.protobuf import struct_pb2

from themis.rpc import vep_pb2, vep_pb2_grpc
from themis.services.evidence import clinvar_mask, hgvs, serving
from themis.services.evidence.upstreams import vep
from themis.services.evidence.vep import backend as vep_backend

# The assembly the mask's positions are on. A payload placed on another one cannot be compared.
_GRCH38 = 'GRCh38'

# The keys of a VEP annotation that state where VEP placed the input.
_PLACEMENT_KEYS = ('assembly_name', 'seq_region_name', 'start', 'end')


class Servicer(vep_pb2_grpc.VepServicer, serving.EvidenceServicer):
    def __init__(self, backend: vep_backend.VepBackend) -> None:
        self._backend = backend

    @override
    async def Annotate(
        self, request: vep_pb2.AnnotateRequest, context: grpc.aio.ServicerContext
    ) -> vep_pb2.AnnotateResponse:
        return await self._response_or_abort(context, 'Annotate', self._annotate(request))

    async def _annotate(self, request: vep_pb2.AnnotateRequest) -> vep_pb2.AnnotateResponse:
        """Annotate on the accepted request: copied, so a field added to the proto is never dropped here.

        The predictor names are held to the set the adapter knows a wire form for. Ensembl ignores a
        flag it does not recognise, so an unlisted one would answer 200 with the score absent — a
        response no caller can tell from the variant genuinely having none.
        """
        mask = clinvar_mask.of_call()
        accepted = vep_pb2.AnnotateRequest()
        accepted.CopyFrom(request)
        accepted.variant = hgvs.accepted_hgvs('Annotate', request.variant)
        vep.accepted_predictors('Annotate', request.predictors)
        return _under(mask, await self._backend.annotate(accepted))


def _under(mask: clinvar_mask.Mask, response: vep_pb2.AnnotateResponse) -> vep_pb2.AnnotateResponse:
    """The answer as a call under `mask` gets it.

    Decided from where VEP's payload places the input on GRCh38. Where that overlaps a small-variant
    entry, the block of colocated variants is removed. The typed fields repeat nothing of the block.
    A payload from which no start and end can be read on GRCh38 cannot be held against the entries,
    and loses the block too under a mask that has one. A mask without a small-variant entry hides no
    allele and changes nothing.
    """
    if not mask.small_variants:
        return response
    placed = _placed_at(response.raw)
    if placed is not None and not mask.hides_sequence_allele(placed):
        return response
    # Copied: the fixture backend hands out its seeded message itself.
    masked = vep_pb2.AnnotateResponse()
    masked.CopyFrom(response)
    clinvar_mask.drop_field(masked.raw, clinvar_mask.VEP_COLOCATED_VARIANTS)
    return masked


def _placed_at(annotation: struct_pb2.Struct) -> clinvar_mask.Interval | None:
    """VEP's own start and end for the input, or `None` where the payload states none on GRCh38.

    VEP writes an insertion with its start one base after its end; `clinvar_mask.interval` reads that
    as the two bases the insertion lies between.
    """
    fields = annotation.fields
    # Tested before any is read: indexing a Struct's map inserts the key.
    if any(key not in fields for key in _PLACEMENT_KEYS) or fields['assembly_name'].string_value != _GRCH38:
        return None
    chromosome, start, end = fields['seq_region_name'].string_value, fields['start'], fields['end']
    if not chromosome or not start.HasField('number_value') or not end.HasField('number_value'):
        return None
    return clinvar_mask.interval(chromosome, int(start.number_value), int(end.number_value))
