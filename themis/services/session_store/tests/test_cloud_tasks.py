"""The task a wake-up becomes, and what the queue does when Cloud Tasks refuses it.

No Cloud Tasks call: the client is a fake, so what is under test is the task's shape and the failure the
service sees.
"""

from __future__ import annotations

import asyncio
import datetime
import typing

import grpc
import pytest
from google.api_core import exceptions as api_exceptions
from google.cloud import tasks_v2

from themis.rpc import session_store_pb2
from themis.services.session_store import cloud_tasks, fixture, settings, storage
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store.tests import harness

_QUEUE = 'projects/example-project/locations/australia-southeast1/queues/themis-wake'
_DISPATCHER = 'https://themis-dispatcher-abc123-ts.a.run.app'
_INVOKER = 'themis-wake-invoker@example-project.iam.gserviceaccount.com'
_TARGET = cloud_tasks.WakeTarget(queue_path=_QUEUE, dispatcher_url=_DISPATCHER, invoker_service_account_email=_INVOKER)


class _FakeClient:
    """A `CloudTasksClient` stand-in that records each create, or raises what a test gives it."""

    def __init__(self, *, raises: Exception | None = None) -> None:
        self.created: list[tuple[str, tasks_v2.Task, float]] = []
        self._raises = raises

    def create_task(self, *, parent: str, task: tasks_v2.Task, timeout: float) -> tasks_v2.Task:
        if self._raises is not None:
            raise self._raises
        self.created.append((parent, task, timeout))
        return task


def _queue(client: _FakeClient) -> cloud_tasks.CloudTasksWakeUps:
    return cloud_tasks.CloudTasksWakeUps(typing.cast('tasks_v2.CloudTasksClient', client), _TARGET)


def test_a_wake_up_posts_the_session_id_to_the_dispatchers_wake_route() -> None:
    request = cloud_tasks.wake_task(_TARGET, 'sesn-41', at=None).http_request

    assert request.url == f'{_DISPATCHER}/wake'
    assert request.http_method == tasks_v2.HttpMethod.POST
    assert request.headers['Content-Type'] == 'application/x-protobuf'
    assert session_store_pb2.WakeUp.FromString(request.body) == session_store_pb2.WakeUp(session_id='sesn-41')


def test_a_wake_up_carries_the_invokers_identity_token_for_the_dispatchers_url() -> None:
    # Cloud Run checks the audience against the service URL and not against the path of the request.
    token = cloud_tasks.wake_task(_TARGET, 'sesn-41', at=None).http_request.oidc_token

    assert (token.service_account_email, token.audience) == (_INVOKER, _DISPATCHER)


def test_a_dispatcher_url_with_a_trailing_slash_still_addresses_the_wake_route() -> None:
    target = cloud_tasks.WakeTarget(
        queue_path=_QUEUE, dispatcher_url=f'{_DISPATCHER}/', invoker_service_account_email=_INVOKER
    )

    request = cloud_tasks.wake_task(target, 'sesn-41', at=None).http_request

    assert (request.url, request.oidc_token.audience) == (f'{_DISPATCHER}/wake', _DISPATCHER)


def test_a_wake_up_has_no_name() -> None:
    # Cloud Tasks refuses a name again for up to a day after its task ran.
    assert cloud_tasks.wake_task(_TARGET, 'sesn-41', at=None).name == ''


def test_a_wake_up_to_deliver_at_a_time_is_scheduled_for_that_time() -> None:
    at = datetime.datetime(2026, 12, 11, 14, 30, tzinfo=datetime.UTC)

    task = cloud_tasks.wake_task(_TARGET, 'sesn-41', at=at)

    assert tasks_v2.Task.pb(task).schedule_time.ToDatetime(tzinfo=datetime.UTC) == at


def test_a_wake_up_to_deliver_at_once_has_no_schedule_time() -> None:
    assert not tasks_v2.Task.pb(cloud_tasks.wake_task(_TARGET, 'sesn-41', at=None)).HasField('schedule_time')


def test_an_enqueue_creates_the_task_on_the_queue_within_the_enqueue_timeout() -> None:
    client = _FakeClient()

    asyncio.run(_queue(client).enqueue('sesn-41', at=None))

    ((parent, task, timeout),) = client.created
    assert (parent, timeout) == (_QUEUE, settings.ENQUEUE_TIMEOUT.total_seconds())
    assert session_store_pb2.WakeUp.FromString(task.http_request.body).session_id == 'sesn-41'


@pytest.mark.parametrize(
    'error',
    [
        api_exceptions.PermissionDenied('no cloudtasks.enqueuer'),
        api_exceptions.NotFound('no such queue'),
        api_exceptions.ServiceUnavailable('cloud tasks is down'),
        api_exceptions.DeadlineExceeded('the create took too long'),
    ],
)
def test_a_create_that_cloud_tasks_refuses_is_a_wake_up_that_was_not_enqueued(error: Exception) -> None:
    with pytest.raises(storage.WakeUpNotEnqueuedError):
        asyncio.run(_queue(_FakeClient(raises=error)).enqueue('sesn-41', at=None))


def test_an_append_whose_task_cloud_tasks_refuses_is_unavailable_with_the_message_stored() -> None:
    wake_ups = _queue(_FakeClient(raises=api_exceptions.ServiceUnavailable('cloud tasks is down')))
    store = fixture.FixtureStorage(harness.ANALYSES)
    servicer = servicer_mod.Servicer(store, wake_ups, clock=harness.Clock(), settings=harness.SETTINGS)

    with harness.serving_servicer(servicer) as stub:
        with pytest.raises(grpc.RpcError) as failed:
            stub.AppendInbound(
                session_store_pb2.AppendInboundRequest(request_id='r-19', message=harness.steer()),
                metadata=harness.web(),
            )
        unread = stub.ReadInbound(session_store_pb2.ReadInboundRequest(), metadata=harness.worker())

    assert harness.code_of(failed.value) is grpc.StatusCode.UNAVAILABLE
    assert [message.request_id for message in unread.messages] == ['r-19']
