"""The guest's hatch in front of the evidence service's `GeneDisease` servicer, over a test's backend.

A guest helper that calls `GeneDisease.DescribeGene` is driven here as a session drives it: its stub dials the real
hatch on a Unix socket, the hatch forwards with the session's claim, and the real servicer answers behind the auth
gate. What it answers is the backend a test hands in: the service's own fixture backend over the answers the test
seeds, or a backend of the test's that fails.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Iterator

import grpc
import grpc.aio

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth.tests import fixture_session
from themis.rpc import gene_disease_pb2_grpc
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.gene_disease import servicer as gene_disease_servicer
from themis.services.sandbox_worker import hatch
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc


@contextlib.contextmanager
def serving(gene_disease: gene_disease_backend.GeneDiseaseBackend) -> Iterator[str]:
    """Serve the rpc over the backend behind a started hatch; yield the hatch's socket, for ``POSTERN_HATCH``."""

    def register(server: grpc.aio.Server) -> None:
        gene_disease_pb2_grpc.add_GeneDiseaseServicer_to_server(gene_disease_servicer.Servicer(gene_disease), server)

    # The hatch's forward leg presents no ID token over a plain channel, so the gate presumes the sandbox job's.
    authorizer = dataclasses.replace(
        auth_fixture.authorizer(), verify_caller=auth_fixture.caller_presumed(auth_fixture.SANDBOX_JOB_EMAIL)
    )
    gate = interceptor_mod.AuthInterceptor(authorizer)
    with (
        in_process_grpc.serving_in_thread(register, server_interceptors=(gate,)) as target,
        grpc.insecure_channel(target) as evidence,
        grpc.insecure_channel('127.0.0.1:1') as unreachable,
    ):
        door = hatch.build_hatch(
            hello_channel=unreachable,
            evidence_channel=evidence,
            sample_metadata_channel=unreachable,
            session_token=fixture_session.GOOD_TOKEN,
        )
        door.start()
        try:
            yield door.socket_path
        finally:
            door.close()
