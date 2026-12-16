"""The dispatcher's two calls to the session store: the wake decision for one session, and the sweep's list.

`SessionStore` is the port and `GrpcSessionStore` the adapter over the generated stub. The dispatcher calls
as itself (`CALLER_DISPATCHER`): its account is verified from the ID token that the channel carries, and for
the wake decision its claim names the session by the session's token. The list names no session and carries
no claim. Contract: `schema/proto/themis/rpc/session_store.proto`.

The wake decision is asked once. An answer of "start" is counted by the session store, so a second attempt
after a lost answer would be told that a start is pending and would start nothing. The list changes
nothing, and the channel repeats it when the transport reports the service unavailable: the dispatcher's
connection sits idle between two sweeps, and the first call on one that has gone stale fails that way.

Every failure of a call is one error. The session store's gate ends a call PERMISSION_DENIED both for a
token that resolves to no Analysis and for a caller it does not admit, and Cloud Run answers a caller
without the invoker grant under the same code, so the dispatcher cannot tell a session that is gone from a
fault of the deployment and treats neither as settled.
"""

from __future__ import annotations

import abc
import datetime
import json
from typing import override

import grpc
import grpc.aio

from themis.clients import id_token
from themis.clients.auth import claim as claim_mod
from themis.clients.auth import session as session_mod
from themis.rpc import sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc

Decision = session_store_pb2.DecideWakeResponse.Decision

# How long one call may take. A session store that scaled to zero has to start an instance first.
CALL_TIMEOUT = datetime.timedelta(seconds=20)


# The channel repeats the list on an UNAVAILABLE, within the call's deadline. DecideWake is left out.
CHANNEL_OPTIONS = (
    (
        'grpc.service_config',
        json.dumps(
            {
                'methodConfig': [
                    {
                        'name': [{'service': 'themis.rpc.session_store.SessionStore', 'method': 'ListWaitingSessions'}],
                        'retryPolicy': {
                            'maxAttempts': 3,
                            'initialBackoff': '0.2s',
                            'maxBackoff': '2s',
                            'backoffMultiplier': 2,
                            'retryableStatusCodes': ['UNAVAILABLE'],
                        },
                    }
                ]
            }
        ),
    ),
    ('grpc.enable_retries', 1),
)


class SessionStoreError(Exception):
    """A call to the session store ended without an answer."""


class SessionStore(abc.ABC):
    """The session store, as the dispatcher calls it."""

    @abc.abstractmethod
    async def decide_wake(self, session_token: str) -> session_store_pb2.DecideWakeResponse.Decision:
        """Ask whether the session of `session_token` needs a worker.

        Raises:
            SessionStoreError: The call failed.
        """

    @abc.abstractmethod
    async def list_waiting_sessions(
        self, *, after_session_id: str | None
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        """One page of the sessions that have work and no live lease, in ascending order of session id.

        Args:
            after_session_id: The last session id of the page before, or `None` for the first page.

        Raises:
            SessionStoreError: The call failed.
        """


class GrpcSessionStore(SessionStore):
    """The session store over a `grpc.aio` channel whose calls carry the dispatcher's identity."""

    def __init__(self, channel: grpc.aio.Channel, *, call_timeout: datetime.timedelta = CALL_TIMEOUT) -> None:
        """Call the session store over `channel`.

        Args:
            channel: A channel whose calls carry the dispatcher's identity.
            call_timeout: How long one call may take, the list's repeats included.
        """
        self._stub = session_store_pb2_grpc.SessionStoreStub(channel)
        self._call_timeout = call_timeout

    @override
    async def decide_wake(self, session_token: str) -> session_store_pb2.DecideWakeResponse.Decision:
        metadata = claim_mod.pairs(claim_mod.metadata_for(sandbox_options_pb2.CALLING_AS_SELF, session_token))
        try:
            response = await self._stub.DecideWake(
                session_store_pb2.DecideWakeRequest(), metadata=metadata, timeout=self._call_timeout.total_seconds()
            )
        except grpc.aio.AioRpcError as e:
            raise SessionStoreError(_failure('DecideWake', e)) from e
        return response.decision

    @override
    async def list_waiting_sessions(
        self, *, after_session_id: str | None
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        request = session_store_pb2.ListWaitingSessionsRequest(after_session_id=after_session_id)
        try:
            return await self._stub.ListWaitingSessions(request, timeout=self._call_timeout.total_seconds())
        except grpc.aio.AioRpcError as e:
            raise SessionStoreError(_failure('ListWaitingSessions', e)) from e


def _failure(rpc: str, error: grpc.aio.AioRpcError) -> str:
    return f'{rpc} ended {error.code().name}: {error.details()}'


def channel(url: str) -> grpc.aio.Channel:
    """A channel to the session store at `url`, which presents the runtime account's ID token for that URL.

    Args:
        url: The session store's `https://` URL. It is also the audience of the ID token, which the
            session store checks against its own URL.

    Raises:
        ValueError: `url` is not an `https://` URL. The claim carries a session token, which never
            travels over a plain channel.
    """
    if not url.startswith('https://'):
        raise ValueError(f'the session store is reached at its https:// URL, got {url!r}')
    return grpc.aio.secure_channel(
        session_mod.grpc_target(url), id_token.channel_credentials(url), options=CHANNEL_OPTIONS
    )
