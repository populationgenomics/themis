"""The worker's own session, as the auth service states it: whether it still resolves, and its data scope.

See sandbox-worker.md §"A session's files are read through the file channel". The worker resolves its session
token when an execution starts, to learn the Project and the data scope that decide what its guest can read of a
dataset, and again before each launch that serves the agent in an execution whose file map holds dataset files.
Both calls are made on a thread of their own, the start's and a launch's, so the client is a synchronous one, and
each caller states the deadline that fits it: the start can wait for an auth service that has to start first, and
a launch has the little a tool call leaves it. Each caller also states whether the call waits for a connection to
the auth service. The start's does, since its channel has made no call before. A launch's does not, and fails at
once when its channel cannot connect.

A failed call is the auth service's own answer only where the status carries the mark a servicer puts on details it
wrote (`themis.common.authored_status`). The platform in front of the service answers under the same codes, a caller
without the right to invoke it with PERMISSION_DENIED for one, and such a status carries no mark. So a marked
PERMISSION_DENIED is the service's verdict on the token, a marked INTERNAL is its report of a stored session record
it cannot read, and every other failure is the service out of reach, the platform's refusal, or a fault.
"""

from __future__ import annotations

import grpc

from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.rpc import auth_pb2, auth_pb2_grpc
from themis.services.sandbox_worker import connection_wait


class NoDataScopeError(Exception):
    """The resolved session states no data scope, as an auth service that predates scopes answers.

    A session that states the empty scope is another thing, and raises nothing.
    """


class MalformedSessionRecordError(Exception):
    """The auth service cannot read the session's stored record, which no later call finds healed."""


class SessionResolver:
    """Resolves one session token with the auth service."""

    def __init__(self, channel: grpc.Channel, session_token: str) -> None:
        """Bind the resolver to its session.

        Args:
            channel: A channel to the auth service, presenting the worker's own identity.
            session_token: The session the worker serves.
        """
        self._channel = channel
        self._stub = auth_pb2_grpc.AuthStub(channel)
        self._request = auth_pb2.ResolveTokenRequest(session_token=session_token)

    def resolve(self, *, timeout: float, wait_for_ready: bool) -> auth_pb2.SessionContext:
        """The session's binding as the auth service states it now. One attempt.

        Args:
            timeout: Seconds the call may take.
            wait_for_ready: Whether the call waits, within `timeout`, for a connection to the auth service.
                Without it the call fails at once with UNAVAILABLE when the channel's attempt to connect fails.
                With or without it, gRPC asks for the worker's ID token once the channel has a connection, and
                ends the call at once with UNAVAILABLE when the token cannot be fetched.

        Raises:
            session_mod.UnresolvedSessionError: The auth service refuses the token: it is unknown, expired or
                revoked, or its Project has left the ACL.
            MalformedSessionRecordError: The auth service reports that the session's stored scope or mask is
                malformed.
            connection_wait.ServiceNotReachedError: The call waited for a connection, and `timeout` passed
                without one.
            grpc.RpcError: Any other failure: the auth service is out of reach, out of time or at fault, or the
                platform in front of it refuses the worker's call.
        """
        try:
            if not wait_for_ready:
                return self._stub.ResolveSession(self._request, timeout=timeout)
            return connection_wait.call(
                self._stub.ResolveSession,
                self._request,
                channel=self._channel,
                service='the auth service',
                timeout=timeout,
            )
        except grpc.RpcError as error:
            if not isinstance(error, grpc.Call) or not authored_status.authored(error):
                raise
            if error.code() is grpc.StatusCode.PERMISSION_DENIED:
                raise session_mod.UnresolvedSessionError from error
            if error.code() is grpc.StatusCode.INTERNAL:
                raise MalformedSessionRecordError from error
            raise


def data_scope(session: auth_pb2.SessionContext) -> tuple[str, ...]:
    """The families of the data scope `session` states, in the scope's order: none for the empty scope.

    Raises:
        NoDataScopeError: It states no scope. A component that applies the scope does not go on without one
            (`schema/proto/themis/rpc/auth.proto`, `SessionContext`).
    """
    if not session.HasField('data_scope'):
        raise NoDataScopeError
    return tuple(session.data_scope.family_ids)
