"""How the gene_disease interface attaches to the evidence image's server."""

from __future__ import annotations

import grpc.aio

from themis.rpc import gene_disease_pb2_grpc
from themis.services.evidence import deps as deps_mod
from themis.services.evidence.gene_disease import config, servicer


async def register(
    server: grpc.aio.Server,
    deps: deps_mod.Deps,  # noqa: ARG001 — the signature every interface registers under
) -> None:
    """Install the `GeneDisease` servicer, over the env-selected backend, on `server`.

    Args:
        server: The image's server, not yet started — a gRPC server rejects a handler added after that.
        deps: The image's shared dependencies. This interface uses none: it answers from the reference
            tables it loads.
    """
    backend = await config.backend_from_env()
    gene_disease_pb2_grpc.add_GeneDiseaseServicer_to_server(servicer.Servicer(backend), server)
