"""Start one execution of the sandbox job through the Cloud Run Admin API (sandbox-worker.md).

``gcloud run jobs execute`` cannot set per-container env, so the dispatcher POSTs the REST ``:run``
endpoint with ``containerOverrides``. The job is a single trusted worker container, and an execution
is handed the id of its session and that session's token. The container is targeted by ``name``,
which must match the job manifest's container name.

``JobRunner`` is the port; ``CloudRunJobRunner`` the adapter (dispatcher-SA access token). The
spawn-recording double the dispatcher's tests drive lives in the test scaffolding.

A spawn that the platform refuses for a moment raises ``SpawnUnavailableError``, which the caller answers
by asking again. Every other failure raises as it is.
"""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import http
from typing import override

import aiohttp
import google.auth.credentials
import google.auth.transport.requests

_WORKER_CONTAINER = 'worker'
_FIRST_SERVER_ERROR = 500


@dataclasses.dataclass(frozen=True)
class SpawnRequest:
    """The per-execution values the dispatcher injects into one sandbox spawn."""

    session_id: str
    # A secret: kept out of repr, and so out of logs and tracebacks.
    session_token: str = dataclasses.field(repr=False)


class SpawnUnavailableError(Exception):
    """The platform did not take a spawn, for a reason that the same request can outlast.

    Cloud Run answers so with 429 when a quota of the Admin API is spent and with a 5xx on a fault of
    its own. A request that is wrong in itself (4xx: the job is gone, the dispatcher's account lost its
    role) is not this error.
    """


class JobRunner(abc.ABC):
    """Spawn one sandbox Job execution with the per-execution env injected."""

    @abc.abstractmethod
    async def spawn(self, request: SpawnRequest) -> None:
        """Request one execution.

        Raises:
            SpawnUnavailableError: The platform refused the request for now. The same request may be
                taken a moment later.
            Exception: Any other failure, which a repeat of the request does not cure.
        """


class CloudRunJobRunner(JobRunner):
    """Runs the sandbox Job via the Cloud Run Admin API ``:run`` endpoint (dispatcher-SA bearer)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        project: str,
        region: str,
        job: str,
        credentials: google.auth.credentials.Credentials,
    ) -> None:
        self._session = session
        self._url = f'https://run.googleapis.com/v2/projects/{project}/locations/{region}/jobs/{job}:run'
        self._credentials = credentials

    @override
    async def spawn(self, request: SpawnRequest) -> None:
        token = await asyncio.to_thread(self._access_token)
        async with self._session.post(
            self._url, headers={'Authorization': f'Bearer {token}'}, json=_overrides_body(request)
        ) as response:
            if response.status == http.HTTPStatus.TOO_MANY_REQUESTS or response.status >= _FIRST_SERVER_ERROR:
                raise SpawnUnavailableError(f'Cloud Run answered the request for an execution with {response.status}')
            response.raise_for_status()

    def _access_token(self) -> str:
        if not self._credentials.valid:
            self._credentials.refresh(google.auth.transport.requests.Request())
        token = self._credentials.token
        if not token:
            raise RuntimeError('failed to mint a Cloud Run Admin API access token')
        return token


@dataclasses.dataclass(frozen=True)
class _ContainerOverride:
    name: str
    env: dict[str, str]


def _container_overrides(request: SpawnRequest) -> list[_ContainerOverride]:
    """The single worker container's per-execution env: the session's id and its token."""
    env = {
        'THEMIS_SESSION_ID': request.session_id,
        'THEMIS_SESSION_TOKEN': request.session_token,
    }
    return [_ContainerOverride(_WORKER_CONTAINER, env)]


def _overrides_body(request: SpawnRequest) -> dict[str, object]:
    """Serialize the container overrides into the Cloud Run ``:run`` request body."""
    return {
        'overrides': {
            'containerOverrides': [
                {'name': c.name, 'env': [{'name': k, 'value': v} for k, v in c.env.items()]}
                for c in _container_overrides(request)
            ],
            'taskCount': 1,
        }
    }
