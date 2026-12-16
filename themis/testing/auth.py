"""The offline authorization fixture every gated-servicer test drives through (rpc-authorization.md).

One project, the ``Caller`` enum's accounts in it, a session resolver that resolves one token, a caller
verifier that verifies one bearer per account, and the claims each principal presents — held once so a
test of the interceptor and a test of a servicer behind it agree on who the callers are.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import override

import grpc.aio

from themis.clients.auth import caller as caller_mod
from themis.clients.auth import claim as claim_mod
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import rules
from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, sandbox_options_pb2

Metadata = claim_mod.Metadata

PROJECT = 'x'
WEB_EMAIL = rules.account_email('themis-web', PROJECT)
CLU_EMAIL = rules.account_email('themis-clu', PROJECT)
SANDBOX_JOB_EMAIL = rules.account_email('themis-sandbox-job', PROJECT)
DISPATCHER_EMAIL = rules.account_email('themis-dispatcher', PROJECT)

SESSION = auth_pb2.SessionContext(
    analysis_id='ana',
    project=auth_pb2.ProjectGrant(id='proj'),
    data_scope=auth_pb2.DataScope(),
    clinvar_mask=auth_pb2.ClinVarMask(),
)

_GOOD = 'good'
_BAD = 'bad'
_OUTAGE = 'outage'  # a token whose resolution fails for a reason other than "does not resolve"

WEB: Metadata = (('authorization', 'Bearer web'),)
CLU: Metadata = (('authorization', 'Bearer clu'),)
SANDBOX_JOB: Metadata = (('authorization', 'Bearer sandbox-job'),)
DISPATCHER: Metadata = (('authorization', 'Bearer dispatcher'),)


def claim(calling_as: sandbox_options_pb2.CallingAs, session_token: str, *, lease_epoch: int | None = None) -> Metadata:
    """The claim metadata alone, for a hand-built call: ``calling_as`` with ``session_token``.

    ``lease_epoch`` is the epoch of the writer lease that a sandbox worker states to the session store; a
    claim states none when it is ``None``.
    """
    encoded = auth_pb2.CallerClaim(
        calling_as=calling_as, session_token=session_token, lease_epoch=lease_epoch
    ).SerializeToString()
    return ((claim_mod.CLAIM_METADATA, encoded),)


# The agent as the hatch presents it: the sandbox job's account, claiming the agent's session.
AGENT: Metadata = (*SANDBOX_JOB, *claim(sandbox_options_pb2.CALLING_AS_AGENT_SESSION, _GOOD))
AGENT_BAD_SESSION: Metadata = (*SANDBOX_JOB, *claim(sandbox_options_pb2.CALLING_AS_AGENT_SESSION, _BAD))
AGENT_OUTAGE: Metadata = (*SANDBOX_JOB, *claim(sandbox_options_pb2.CALLING_AS_AGENT_SESSION, _OUTAGE))
# The worker calling as itself within the session — its mirror's traffic to sheaf.
WORKER: Metadata = (*SANDBOX_JOB, *claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, _GOOD))
# A caller calling as itself that presents a session anyway: resolved for attribution, admitting nothing.
CLU_WITH_SESSION: Metadata = (*CLU, *claim(sandbox_options_pb2.CALLING_AS_SELF, _GOOD))
# The web tier naming the Analysis it acts on through a session it derives, as it calls the sheaf service.
WEB_WITH_SESSION: Metadata = (*WEB, *claim(sandbox_options_pb2.CALLING_AS_SELF, _GOOD))

# The dispatcher naming the Analysis whose wake decision it asks the session store for, as the web tier names one.
DISPATCHER_WITH_SESSION: Metadata = (*DISPATCHER, *claim(sandbox_options_pb2.CALLING_AS_SELF, _GOOD))

_CALLERS = {'web': WEB_EMAIL, 'clu': CLU_EMAIL, 'sandbox-job': SANDBOX_JOB_EMAIL, 'dispatcher': DISPATCHER_EMAIL}


def resolving_to(session: auth_pb2.SessionContext) -> session_mod.SessionResolver:
    """A resolver whose good token resolves to ``session``.

    It fails outright on the outage token, and raises ``UnresolvedSessionError`` for anything else.
    """

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        if session_token == _GOOD:
            return session
        if session_token == _OUTAGE:
            raise RuntimeError('auth service unreachable')
        raise session_mod.UnresolvedSessionError

    return session_resolver


def caller_presumed(email: str) -> caller_mod.CallerVerifier:
    """A verifier reporting every call as ``email``'s, whatever the call carries.

    For a harness whose client cannot present an ID token — a synchronous client over a loopback
    channel, which sends a bearer over TLS only. Stands in for Cloud Run having admitted the caller
    as ``email``; it verifies nothing, so it belongs to no test of the gate itself.
    """

    async def verify_caller(context: grpc.aio.ServicerContext) -> str:
        del context
        return email

    return verify_caller


def authorizer(session: auth_pb2.SessionContext = SESSION) -> interceptor_mod.Authorizer:
    """An ``Authorizer`` over the fixture resolvers and project ``x``, whose good token resolves to ``session``."""
    return interceptor_mod.Authorizer(
        session_resolver=resolving_to(session),
        verify_caller=caller_mod.fixture_caller_verifier_from_json(json.dumps(_CALLERS), var_name='test'),
        project=PROJECT,
    )


def server_interceptors(session: auth_pb2.SessionContext = SESSION) -> tuple[grpc.aio.ServerInterceptor, ...]:
    """The auth interceptor over :func:`authorizer`, for an in-process server."""
    return (interceptor_mod.AuthInterceptor(authorizer(session)),)


def _prepended(metadata: Metadata, client_call_details: grpc.aio.ClientCallDetails) -> grpc.aio.ClientCallDetails:
    # The stub types Metadata iteration as keys; at runtime it yields (key, value) pairs.
    existing = tuple(client_call_details.metadata or ())
    merged = grpc.aio.Metadata(*metadata, *existing)  # pyright: ignore[reportArgumentType]
    return client_call_details._replace(metadata=merged)  # type: ignore[attr-defined]


class InjectMetadata(grpc.aio.UnaryUnaryClientInterceptor):
    """Prepend fixed metadata to every unary call — the credential a gated call would otherwise carry."""

    def __init__(self, metadata: Metadata) -> None:
        self._metadata = metadata

    @override
    async def intercept_unary_unary(
        self,
        continuation: Callable[[grpc.aio.ClientCallDetails, object], Awaitable[object]],
        client_call_details: grpc.aio.ClientCallDetails,
        request: object,
    ) -> object:
        return await continuation(_prepended(self._metadata, client_call_details), request)


class InjectStreamMetadata(grpc.aio.UnaryStreamClientInterceptor):
    """``InjectMetadata`` for server-streaming calls.

    A separate class, since a grpc.aio channel files each interceptor under the first call shape it implements.
    """

    def __init__(self, metadata: Metadata) -> None:
        self._metadata = metadata

    @override
    async def intercept_unary_stream[Request, Response](
        self,
        continuation: Callable[
            [grpc.aio.ClientCallDetails, Request], Awaitable[grpc.aio.UnaryStreamCall[Request, Response]]
        ],
        client_call_details: grpc.aio.ClientCallDetails,
        request: Request,
    ) -> grpc.aio.UnaryStreamCall[Request, Response]:
        return await continuation(_prepended(self._metadata, client_call_details), request)
