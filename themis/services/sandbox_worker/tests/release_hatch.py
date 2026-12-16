"""The guest's hatch in front of the evidence service's release-backed rpcs, over the synthetic test release.

A guest helper that calls `Transcript.GetStructureFromRelease` and `Variant.Locate` is driven here as a session drives
it: its stubs dial the real hatch on a Unix socket, the hatch forwards with the session's claim, and the real
servicers answer behind the auth gate from `themis.testing.reference_release`'s release. VEP cannot annotate the
invented chromosome, so Locate's consequences come from a `fake_vep.FakeVep` at the HTTP boundary, which states what a
test seeds.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import Iterator

import grpc
import grpc.aio
import httpx2

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth.tests import fixture_session
from themis.rpc import transcript_pb2_grpc, variant_pb2_grpc
from themis.services.evidence import release as release_mod
from themis.services.evidence.transcript import backend as transcript_backend
from themis.services.evidence.transcript import servicer as transcript_servicer
from themis.services.evidence.variant import backend as variant_backend
from themis.services.evidence.variant import servicer as variant_servicer
from themis.services.sandbox_worker import hatch
from themis.testing import auth as auth_fixture
from themis.testing import fake_vep, in_process_grpc, reference_release


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'an evidence rpc reached the network: {request.url}')


@contextlib.contextmanager
def serving(release: release_mod.Release, vep: fake_vep.FakeVep) -> Iterator[str]:
    """Serve the two rpcs over ``release`` behind a started hatch; yield the hatch's socket, for ``POSTERN_HATCH``.

    Transcript calls reach no network; Locate's calls to VEP reach ``vep``.
    """
    clients: list[httpx2.AsyncClient] = []

    def register(server: grpc.aio.Server) -> None:
        offline = httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network))
        to_vep = httpx2.AsyncClient(transport=httpx2.MockTransport(vep.answer))
        clients.extend((offline, to_vep))
        transcript_pb2_grpc.add_TranscriptServicer_to_server(
            transcript_servicer.Servicer(transcript_backend.LiveBackend(offline, reference_release.checked(release))),
            server,
        )
        variant_pb2_grpc.add_VariantServicer_to_server(
            variant_servicer.Servicer(variant_backend.LiveBackend(to_vep, reference_release.checked(release))),
            server,
        )

    # The hatch's forward leg presents no ID token over a plain channel, so the gate presumes the sandbox job's.
    authorizer = dataclasses.replace(
        auth_fixture.authorizer(), verify_caller=auth_fixture.caller_presumed(auth_fixture.SANDBOX_JOB_EMAIL)
    )
    gate = interceptor_mod.AuthInterceptor(authorizer)
    try:
        with (
            in_process_grpc.serving_in_thread(register, server_interceptors=(gate,)) as target,
            grpc.insecure_channel(target) as evidence,
            grpc.insecure_channel('127.0.0.1:1') as hello,
            grpc.insecure_channel('127.0.0.1:1') as sample_metadata,
        ):
            door = hatch.build_hatch(
                hello_channel=hello,
                evidence_channel=evidence,
                sample_metadata_channel=sample_metadata,
                session_token=fixture_session.GOOD_TOKEN,
            )
            door.start()
            try:
                yield door.socket_path
            finally:
                door.close()
    finally:
        # Made on the server's own loop, which has stopped; a mock transport holds nothing bound to it.
        for client in clients:
            asyncio.run(client.aclose())
