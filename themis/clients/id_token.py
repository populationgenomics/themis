"""The runtime SA's ID token, as gRPC channel credentials and as an HTTP ``Authorization`` value.

Every internal (service-to-service) gRPC call authenticates as the caller's Cloud Run service
account: TLS to the callee plus the SA's Google-signed ID token (audience = the callee URL) as
per-call credentials. Cloud Run validates the audience, so a call without a matching ID token
is rejected. A callee outside Themis that takes the same kind of token over plain HTTPS gets it
as the value of an ``Authorization`` header. Either way the token is minted from the metadata
server and refreshed on expiry by google-auth. Shared across every caller.
"""

from __future__ import annotations

from collections.abc import Callable

import grpc
from google.auth import compute_engine
from google.auth.transport import grpc as google_auth_grpc
from google.auth.transport import requests as google_auth_requests


def _credentials(request: google_auth_requests.Request, audience: str) -> compute_engine.IDTokenCredentials:
    return compute_engine.IDTokenCredentials(request, target_audience=audience, use_metadata_identity_endpoint=True)


def channel_credentials(audience: str) -> grpc.ChannelCredentials:
    """Composite channel credentials (TLS + SA ID token) for a channel to ``audience``.

    Args:
        audience: The callee's base URL; Cloud Run requires the ID token's audience to match.

    Returns:
        Channel credentials to pass to ``grpc.aio.secure_channel``.
    """
    request = google_auth_requests.Request()
    plugin = google_auth_grpc.AuthMetadataPlugin(_credentials(request, audience), request)
    return grpc.composite_channel_credentials(
        grpc.ssl_channel_credentials(),
        grpc.metadata_call_credentials(plugin),
    )


def http_authorization(audience: str) -> Callable[[], str]:
    """The SA's ID token for ``audience``, as the ``Authorization`` value of an HTTPS request.

    The token is minted and kept fresh as the channel credentials' is: google-auth reuses it until it
    nears expiry and then mints another.

    Args:
        audience: The audience the callee expects of the token.

    Returns:
        A callable that answers ``Bearer <token>``. It blocks while a token is minted, so a caller on
        an event loop runs it on a thread.
    """
    request = google_auth_requests.Request()
    credentials = _credentials(request, audience)

    def authorization() -> str:
        headers: dict[str, str] = {}
        # What the gRPC plugin calls for each rpc: refresh if the token is missing or about to expire.
        credentials.before_request(request, 'POST', audience, headers)
        return headers['authorization']

    return authorization
