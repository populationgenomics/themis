"""The gene_disease gRPC servicer: implements the `GeneDisease` service from the proto contract."""

from __future__ import annotations

from typing import override

import grpc

from themis.rpc import gene_disease_pb2, gene_disease_pb2_grpc
from themis.services.evidence import requests, serving
from themis.services.evidence.gene_disease import backend as gene_disease_backend


class Servicer(gene_disease_pb2_grpc.GeneDiseaseServicer, serving.EvidenceServicer):
    def __init__(self, backend: gene_disease_backend.GeneDiseaseBackend) -> None:
        self._backend = backend

    @override
    async def DescribeGene(
        self, request: gene_disease_pb2.DescribeGeneRequest, context: grpc.aio.ServicerContext
    ) -> gene_disease_pb2.DescribeGeneResponse:
        return await self._response_or_abort(context, 'DescribeGene', self._describe_gene(request))

    async def _describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        """DescribeGene on the accepted request: the gene by HGNC id."""
        requests.require_hgnc_id('DescribeGene', request.hgnc_id)
        return await self._backend.describe_gene(request)
