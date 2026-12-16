"""The wake-up queue on Cloud Tasks: a task that asks the dispatcher to run the wake decision for one session.

A task posts a `WakeUp` message, in the binary encoding, to the dispatcher's wake route, under an identity
token of the queue's invoker account. Tasks have no name. Cloud Tasks refuses a name again for up to a day
after its task ran, so a named task per session would drop the second message of the day, and an unnamed
duplicate costs the dispatcher one more decision (docs/design/session-store.md, "The queue").

Importing this module pulls the Cloud Tasks client, so it is imported only when the `live` backend is
selected.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
from typing import override

from google.api_core import exceptions as api_exceptions
from google.cloud import tasks_v2
from google.protobuf import timestamp_pb2

from themis.rpc import session_store_pb2
from themis.services.session_store import settings, storage

_logger = logging.getLogger(__name__)

# The dispatcher's route for wake-ups, and the media type of a task's body.
WAKE_PATH = '/wake'
WAKE_UP_MEDIA_TYPE = 'application/x-protobuf'


@dataclasses.dataclass(frozen=True)
class WakeTarget:
    """The queue a wake-up goes on and the identity it carries to the dispatcher.

    Attributes:
        queue_path: The queue's resource name, `projects/{project}/locations/{location}/queues/{name}`.
        dispatcher_url: The dispatcher's base URL, which is the prefix of the wake route and the audience
            of the task's identity token.
        invoker_service_account_email: The service account Cloud Tasks mints the task's identity token
            as, which holds `run.invoker` on the dispatcher.
    """

    queue_path: str
    dispatcher_url: str
    invoker_service_account_email: str


def wake_task(target: WakeTarget, session_id: str, *, at: datetime.datetime | None) -> tasks_v2.Task:
    """The unnamed task that carries a wake-up for `session_id`, delivered at `at` or at once."""
    base_url = target.dispatcher_url.rstrip('/')  # a trailing slash would make the path `//wake`
    schedule_time = None
    if at is not None:
        schedule_time = timestamp_pb2.Timestamp()
        schedule_time.FromDatetime(at)
    return tasks_v2.Task(
        schedule_time=schedule_time,
        http_request=tasks_v2.HttpRequest(
            url=f'{base_url}{WAKE_PATH}',
            http_method=tasks_v2.HttpMethod.POST,
            headers={'Content-Type': WAKE_UP_MEDIA_TYPE},
            body=session_store_pb2.WakeUp(session_id=session_id).SerializeToString(),
            oidc_token=tasks_v2.OidcToken(
                service_account_email=target.invoker_service_account_email, audience=base_url
            ),
        ),
    )


class CloudTasksWakeUps(storage.WakeUpQueue):
    """A Cloud Tasks client bound to the wake-up queue and the dispatcher."""

    def __init__(self, client: tasks_v2.CloudTasksClient, target: WakeTarget) -> None:
        self._client = client
        self._target = target

    @override
    async def enqueue(self, session_id: str, *, at: datetime.datetime | None) -> None:
        task = wake_task(self._target, session_id, at=at)
        try:
            # The client blocks on the create, so it runs off the event loop.
            created = await asyncio.to_thread(
                self._client.create_task,
                parent=self._target.queue_path,
                task=task,
                timeout=settings.ENQUEUE_TIMEOUT.total_seconds(),
            )
        except api_exceptions.GoogleAPIError as e:
            raise storage.WakeUpNotEnqueuedError(f'Cloud Tasks did not take a wake-up: {type(e).__name__}') from e
        _logger.info('enqueued wake-up %s', created.name)
