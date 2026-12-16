"""The auth gRPC servicer: implements the ``Auth`` service from the proto contract.

Subclasses the generated ``themis.rpc.auth_pb2_grpc.AuthServicer`` (the forced interface). Both rpcs
answer from the holder's current copy of the ACL. ``GetAccess`` sits behind the auth interceptor
and raises its statuses for the gate to send; ``ResolveSession`` is the rpc the gate itself resolves
sessions through, so the interceptor passes it through ungated and it aborts the call itself.
"""

from __future__ import annotations

import logging
from typing import override

import grpc
import grpc.aio

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.rpc import auth_pb2, auth_pb2_grpc
from themis.services.auth import acl_holder
from themis.services.auth import backend as auth_backend

_logger = logging.getLogger(__name__)


class ProjectGoneError(auth_backend.UnresolvedError):
    """The token resolves, but its Project is no longer in the ACL."""


class Servicer(auth_pb2_grpc.AuthServicer):
    def __init__(self, backend: auth_backend.AuthBackend, acl: acl_holder.AclHolder, *, operator: str) -> None:
        """Answer from ``backend``'s token store and ``acl``'s current copy of the ACL.

        Args:
            backend: The token store ``ResolveSession`` looks tokens up in.
            acl: The holder of the ACL both rpcs answer from.
            operator: The email of the deployment's operator account, which ``GetAccess`` admits to every
                Project in the ACL.
        """
        self._backend = backend
        self._acl = acl
        self._operator = operator

    async def session_context(self, session_token: str) -> auth_pb2.SessionContext:
        """The Analysis a token is bound to, and the grant for its Project as the ACL states it now.

        The context also states the Analysis's data scope, which may list no family, and its ClinVar mask,
        which may hold no entry.

        Raises:
            acl_holder.StaleAclError: The ACL's last good copy is past the staleness limit.
            backend.UnresolvedError: The token grants nothing, or (as ``ProjectGoneError``) its Project is
                no longer in the ACL.
            backend.MalformedSessionError: The token store binds the token to a record that states no valid
                session. Logged here, since the caller is told only the status.
        """
        snapshot = await self._acl.current()
        try:
            stored = await self._backend.resolve(session_token)
        except auth_backend.MalformedSessionError as e:
            _logger.error('a session did not resolve: %s', e)
            raise
        grant = snapshot.grant(stored.project_id)
        if grant is None:
            raise ProjectGoneError
        context = auth_pb2.SessionContext(analysis_id=stored.analysis_id, project=grant)
        # SetInParent states the scope where it lists no family: extending by nothing leaves the field unset
        context.data_scope.SetInParent()
        context.data_scope.family_ids.extend(stored.scope_family_ids)
        # CopyFrom states the mask also where it holds no entry
        context.clinvar_mask.CopyFrom(stored.clinvar_mask)
        return context

    @override
    async def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.SessionContext:
        try:
            return await self.session_context(request.session_token)
        except acl_holder.StaleAclError as e:
            await context.abort(grpc.StatusCode.UNAVAILABLE, str(e))
        # The three below are marked as this servicer's own. The platform refuses a caller without the invoker
        # grant as PERMISSION_DENIED too, and grpc or a proxy can make an INTERNAL, so the mark is how a caller
        # tells this servicer's verdict on the session from a fault on the way to it.
        except ProjectGoneError:
            await authored_status.abort(
                context, grpc.StatusCode.PERMISSION_DENIED, "the session's Project is not in the ACL"
            )
        except auth_backend.UnresolvedError:
            await authored_status.abort(
                context, grpc.StatusCode.PERMISSION_DENIED, 'session token could not be resolved'
            )
        except auth_backend.MalformedSessionError as e:
            await authored_status.abort(context, grpc.StatusCode.INTERNAL, str(e))

    @override
    async def GetAccess(
        self, request: auth_pb2.GetAccessRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.GetAccessResponse:
        del context
        if not request.email:
            raise interceptor_mod.StatusError(grpc.StatusCode.INVALID_ARGUMENT, 'GetAccess names no email')
        try:
            snapshot = await self._acl.current()
        except acl_holder.StaleAclError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.UNAVAILABLE, str(e)) from e
        return snapshot.access(request.email, operator=self._operator)


def in_process_session_resolver(servicer: Servicer) -> session_mod.SessionResolver:
    """The session resolver the auth service's own gate uses: ``servicer``'s resolution, with no network hop.

    A token that does not resolve is ``UnresolvedSessionError``, as from the auth service over the wire;
    a stale ACL is the ``UNAVAILABLE`` status the gate ends the call with, and a malformed session record
    the ``INTERNAL`` one, each with the details ``ResolveSession`` gives.
    """

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        try:
            return await servicer.session_context(session_token)
        except acl_holder.StaleAclError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.UNAVAILABLE, str(e)) from e
        except auth_backend.UnresolvedError as e:
            raise session_mod.UnresolvedSessionError from e
        except auth_backend.MalformedSessionError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, str(e)) from e

    return session_resolver
