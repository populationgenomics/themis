"""Resolve a request's session token to its Project + Analysis binding via the auth service.

An rpc whose answer depends on the caller's session — the Project's scope, a ClinVar mask, the
Analysis that spend is attributed to — resolves the ``x-themis-session-token`` metadata to a
``SessionContext`` through auth before it does the caller's work (sandbox-rpc-exposure.md).
``session_resolver`` builds the resolver over the generated auth stub (presenting the SA ID token
via ``themis.clients.id_token``, and carrying the caller's trace context: ``themis/telemetry/tracing.py``);
``require_session`` is the servicer guard that reads the metadata,
resolves it, and aborts the RPC on a missing or unresolvable token — it never returns ``None``, so
such an rpc cannot proceed without a binding. A server behind the auth interceptor needs no guard: the
interceptor resolves the claim's session into the call's ``AuthContext`` before any handler runs.
``failed_resolve_status`` is the one table of the auth service's failures a service passes on to its
own caller, read by the guard and by the interceptor.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable, Sequence

import grpc
import grpc.aio
from google.protobuf import json_format
from opentelemetry.instrumentation import grpc as grpc_instrumentation

from themis.clients import id_token
from themis.clients.auth import metadata as metadata_mod
from themis.common import authored_status
from themis.rpc import auth_pb2, auth_pb2_grpc

SESSION_TOKEN_METADATA = 'x-themis-session-token'  # noqa: S105 — a metadata key name, not a secret

SessionResolver = Callable[[str], Awaitable[auth_pb2.SessionContext]]

# A path-safe id: the pattern on `DataScope.family_ids` in workbench.proto, matched against the whole id
_FAMILY_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
# A GRCh38 chromosome name: the pattern on `ClinVarMask.Interval.chromosome` in workbench.proto, matched
# against the whole name
_CHROMOSOME = re.compile(r'chr([1-9]|1[0-9]|2[0-2]|X|Y|M)')
# The bound on each list of a ClinVar mask, as workbench.proto states it
_MASK_LIST_BOUND = 256


class UnresolvedSessionError(Exception):
    """The session token did not resolve to a binding (unknown, expired, or revoked)."""


def session_resolver(auth_url: str) -> SessionResolver:
    """Build a ``SessionResolver`` calling the auth service at ``auth_url``.

    The channel presents the runtime SA's ID token (audience = ``auth_url``), and opens a client span
    around each call whose context it propagates in the call's metadata. A
    ``PERMISSION_DENIED`` becomes ``UnresolvedSessionError``, whether or not it carries the mark the auth
    service puts on its own verdict (``authored_status``). The platform's refusal of the call to the auth
    service arrives under the same code without the mark, and is read as an unresolvable token too. Any
    other gRPC failure propagates.
    """
    channel = grpc.aio.secure_channel(
        grpc_target(auth_url),
        id_token.channel_credentials(auth_url),
        interceptors=grpc_instrumentation.aio_client_interceptors(),
    )
    return _session_resolver_over_stub(auth_pb2_grpc.AuthStub(channel))


def session_resolver_from_env() -> SessionResolver:
    """Build a ``SessionResolver`` from ``THEMIS_AUTH_URL`` (fail-loud if unset)."""
    auth_url = os.environ.get('THEMIS_AUTH_URL')
    if not auth_url:
        raise SystemExit('THEMIS_AUTH_URL is required to reach the auth service')
    return session_resolver(auth_url)


def fixture_session_resolver_from_json(raw: str | None, *, var_name: str) -> SessionResolver:
    """Build an offline ``SessionResolver`` from a JSON bearer→binding map.

    A service's offline/first-deploy authorizer: instead of reaching the auth service, resolve each
    token against an explicitly-seeded map. Shared by every data-plane service's ``__main__`` fixture
    branch so the JSON parsing and fail-loud validation live in one place.

    Args:
        raw: The JSON string — an object mapping each plaintext bearer to its binding, e.g.
            ``{"tok": {"analysis_id": "a1", "project": {"id": "p1"}, "data_scope": {}, "clinvar_mask": {}}}``,
            a ``SessionContext`` in its JSON form. A binding states its data scope and its ClinVar mask,
            as the auth service's answer does: ``"data_scope": {}`` is the empty scope and
            ``"clinvar_mask": {}`` the empty mask, and a binding without either key states none and is
            refused. ``None`` (an unset env var) is an operator error; pass ``"{}"`` for an explicit
            empty set.
        var_name: The source env var, named in the fail-loud error messages.

    Returns:
        A ``SessionResolver`` returning the seeded ``SessionContext`` for a known bearer and raising
        ``UnresolvedSessionError`` on one it does not hold — matching the http resolver's contract.
    """
    if raw is None:
        raise SystemExit(
            f'{var_name} is required for the fixture authorizer: a JSON object of bearer -> binding, '
            'or "{}" for an explicit empty set'
        )
    try:
        seeds = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SystemExit(f'{var_name} is not valid JSON: {e}') from e
    if not isinstance(seeds, dict):
        raise SystemExit(f'{var_name} must be a JSON object of bearer -> binding, got {type(seeds).__name__}')
    contexts = {token: _parse_binding(binding, var_name=var_name) for token, binding in seeds.items()}

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        try:
            return contexts[session_token]
        except KeyError:
            raise UnresolvedSessionError from None

    return session_resolver


def _parse_binding(binding: object, *, var_name: str) -> auth_pb2.SessionContext:
    """Parse and validate one fixture binding into a ``SessionContext`` (fail-loud)."""
    if not isinstance(binding, dict):
        raise SystemExit(f'{var_name} binding must be a JSON object')
    try:
        context = json_format.ParseDict(binding, auth_pb2.SessionContext())
    except json_format.ParseError as e:
        raise SystemExit(f'{var_name} binding is malformed: {e}') from e
    project = context.project
    if not context.analysis_id or not project.id:
        raise SystemExit(f'{var_name} binding must set analysis_id, and project with its id')
    if not context.HasField('data_scope'):
        raise SystemExit(
            f'{var_name} binding must state its data scope, as data_scope with its family_ids; '
            '"data_scope": {} states the empty scope'
        )
    if not context.HasField('clinvar_mask'):
        raise SystemExit(
            f'{var_name} binding must state its ClinVar mask, as clinvar_mask with its two lists; '
            '"clinvar_mask": {} states the empty mask'
        )
    try:
        validate_data_scope(context.data_scope.family_ids)
    except ValueError as e:
        raise SystemExit(f'{var_name} binding states no valid data scope: {e}') from e
    try:
        validate_clinvar_mask(context.clinvar_mask)
    except ValueError as e:
        raise SystemExit(f'{var_name} binding states no valid ClinVar mask: {e}') from e
    return context


def validate_clinvar_mask(mask: auth_pb2.ClinVarMask) -> None:
    """Refuse a ClinVar mask that no session may carry.

    The rules are the ones on a create request's mask (``ClinVarMask`` in ``workbench.proto``): each list
    holds at most 256 entries, and each entry lies on a chromosome that GRCh38 names (``chr1`` to
    ``chr22``, ``chrX``, ``chrY``, ``chrM``), starts at base 1 or later and does not end before its
    start. The mask with no entry is valid: under it the agent reads ClinVar in full.

    Args:
        mask: The mask ``SessionContext.clinvar_mask`` would carry.

    Raises:
        ValueError: A list is over its bound, or an entry breaks a rule. The message says which list and
            which rule, and quotes no entry.
    """
    for entries, kind in ((mask.small_variants, 'small-variant'), (mask.structural_variants, 'structural-variant')):
        if len(entries) > _MASK_LIST_BOUND:
            raise ValueError(f'the ClinVar mask lists more than {_MASK_LIST_BOUND} {kind} entries')
        for entry in entries:
            if not _CHROMOSOME.fullmatch(entry.chromosome):
                raise ValueError(f'the ClinVar mask holds a {kind} entry on a chromosome that GRCh38 does not name')
            if entry.start < 1:
                raise ValueError(f'the ClinVar mask holds a {kind} entry that starts before base 1')
            if entry.start > entry.end:
                raise ValueError(f'the ClinVar mask holds a {kind} entry whose start lies after its end')


def validate_data_scope(family_ids: Sequence[object]) -> None:
    """Refuse a list of family ids that no session's data scope may hold.

    The rules are the ones on a create request's data scope (``DataScope`` in ``workbench.proto``): each
    id path-safe, none listed twice. The empty list is a valid scope, under which the agent reads nothing
    from the sample registry. The id's grammar is an ASCII pattern, so every runtime that evaluates the
    request's rule reads it alike. The request's bound on how many ids a scope lists is left out, since it
    limits what a request may ask to have stored.

    Args:
        family_ids: The ids ``SessionContext.data_scope`` would list.

    Raises:
        ValueError: The list holds an id that is not a string of 1 to 64 characters of ``[A-Za-z0-9_-]``,
            or holds one id twice. The message quotes no id.
    """
    if not all(isinstance(family_id, str) and _FAMILY_ID.fullmatch(family_id) for family_id in family_ids):
        raise ValueError('the data scope holds an id that is not path-safe')
    if len(set(family_ids)) != len(family_ids):
        raise ValueError('the data scope lists a family twice')


async def require_session(
    context: grpc.aio.ServicerContext, session_resolver: SessionResolver
) -> auth_pb2.SessionContext:
    """Resolve the request's session token or abort the RPC.

    Reads the ``x-themis-session-token`` metadata and resolves it through ``session_resolver``.
    Aborts ``UNAUTHENTICATED`` on a missing token, ``PERMISSION_DENIED`` on one that does not
    resolve, ``UNAVAILABLE`` when the resolve ends ``UNAVAILABLE``, and ``INTERNAL`` when the auth
    service answers that the session's record is malformed (``failed_resolve_status``); any other
    failure to resolve propagates. Never returns ``None``: a servicer cannot proceed without a binding.

    Args:
        context: The gRPC servicer context for the current call.
        session_resolver: Maps the session token to its binding.

    Returns:
        The resolved ``SessionContext``.
    """
    token = _session_token(context)
    if token is None:
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, 'missing session token')
    try:
        return await session_resolver(token)
    except UnresolvedSessionError:
        await context.abort(grpc.StatusCode.PERMISSION_DENIED, 'session token could not be resolved')
    except grpc.aio.AioRpcError as e:
        status = failed_resolve_status(e)
        if status is None:
            raise
        await context.abort(*status)


def failed_resolve_status(error: grpc.aio.AioRpcError) -> tuple[grpc.StatusCode, str] | None:
    """The status a service ends its own call with when resolving the call's session failed.

    Two failures have a meaning here. ``UNAVAILABLE`` is the auth service out of reach, or refusing every
    call on a stale ACL. ``INTERNAL`` carrying the mark of ``authored_status`` is the auth service's own
    answer to a session record it cannot state. An ``INTERNAL`` without the mark is one that grpc or a
    proxy made, not the auth service, and says nothing about the record.

    Args:
        error: The failure ``ResolveSession`` ended with, other than the ``PERMISSION_DENIED`` of a token
            that does not resolve.

    Returns:
        The code and details for the service's caller, or ``None`` for any other failure, which the
        service re-raises.
    """
    if error.code() is grpc.StatusCode.UNAVAILABLE:
        return grpc.StatusCode.UNAVAILABLE, _with_details('the auth service is unavailable', error)
    if error.code() is grpc.StatusCode.INTERNAL and authored_status.authored(error):
        return grpc.StatusCode.INTERNAL, _with_details('the auth service could not resolve the session', error)
    return None


def _with_details(said: str, error: grpc.aio.AioRpcError) -> str:
    details = error.details()
    return f'{said}: {details}' if details else said


def _session_resolver_over_stub(stub: auth_pb2_grpc.AuthAsyncStub) -> SessionResolver:
    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        try:
            return await stub.ResolveSession(auth_pb2.ResolveTokenRequest(session_token=session_token))
        except grpc.aio.AioRpcError as e:
            # Read as an unresolvable token with or without the auth service's mark, so the platform's
            # refusal of the call, which carries none, reads the same; every other code is re-raised.
            if e.code() is grpc.StatusCode.PERMISSION_DENIED:
                raise UnresolvedSessionError from e
            raise

    return session_resolver


def _session_token(context: grpc.aio.ServicerContext) -> str | None:
    return metadata_mod.text_value(context, SESSION_TOKEN_METADATA)


def grpc_target(url: str) -> str:
    """Strip the scheme from a Cloud Run URL, yielding the ``host:port`` gRPC target (default 443)."""
    host = url.split('://', 1)[-1].rstrip('/')
    if ':' in host:
        return host
    return f'{host}:443'
