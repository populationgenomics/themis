"""Inbound messages over the rpc surface: appending, reading the unread ones, and acknowledging."""

from __future__ import annotations

import dataclasses
import datetime

import grpc
import pytest

from themis.common import authored_status
from themis.rpc import session_store_pb2
from themis.services.session_store import storage
from themis.services.session_store.tests import harness

_LEASE = harness.SETTINGS.lease_duration


def _read(served: harness.Served) -> list[session_store_pb2.Inbound]:
    response = served.stub.ReadInbound(session_store_pb2.ReadInboundRequest(), metadata=harness.worker())
    return list(response.messages)


def _find(served: harness.Served, request_id: str) -> session_store_pb2.FindInboundResponse:
    return served.stub.FindInbound(session_store_pb2.FindInboundRequest(request_id=request_id), metadata=harness.web())


def _fail(served: harness.Served, request_id: str, reason: str, *, epoch: int) -> None:
    request = session_store_pb2.AckInboundRequest(
        request_id=request_id, failed=session_store_pb2.AckInboundRequest.Failed(reason=reason)
    )
    served.stub.AckInbound(request, metadata=harness.worker(epoch))


def test_an_appended_message_is_read_as_unread_with_the_time_it_was_stored(served: harness.Served) -> None:
    served.clock.advance(datetime.timedelta(seconds=90))

    harness.append(served, 'r-19', harness.steer('Check the father too.'))

    stored = session_store_pb2.Inbound(request_id='r-19', message=harness.steer('Check the father too.'))
    stored.appended_at.FromDatetime(harness.START + datetime.timedelta(seconds=90))
    assert _read(served) == [stored]


@pytest.mark.parametrize(
    'message',
    [
        session_store_pb2.InboundMessage(
            kickoff=session_store_pb2.InboundMessage.Kickoff(text='Assess it.', model_id='model-a', effort='high')
        ),
        session_store_pb2.InboundMessage(
            kickoff=session_store_pb2.InboundMessage.Kickoff(text='Assess it.', model_id='model-a')
        ),
        session_store_pb2.InboundMessage(interrupt=session_store_pb2.InboundMessage.Interrupt()),
    ],
    ids=['a-kickoff-with-an-effort', 'a-kickoff-without-an-effort', 'an-interrupt'],
)
def test_a_message_of_each_kind_is_read_as_it_was_appended(
    served: harness.Served, message: session_store_pb2.InboundMessage
) -> None:
    harness.append(served, 'r-1', message)

    assert [stored.message for stored in _read(served)] == [message]


def test_the_first_message_of_an_analysis_creates_its_session(served: harness.Served) -> None:
    harness.append(served, 'r-1')

    assert harness.counters(served) == (2, 1)


def test_unread_messages_are_read_in_the_order_in_which_they_were_appended(served: harness.Served) -> None:
    for request_id in ('r-b', 'r-a', 'r-c'):
        harness.append(served, request_id)

    assert harness.unread(served) == ['r-b', 'r-a', 'r-c']


def test_a_second_append_with_the_same_request_id_and_message_stores_nothing(served: harness.Served) -> None:
    harness.append(served, 'r-19', harness.steer('Check the father too.'))
    served.clock.advance(datetime.timedelta(minutes=1))

    harness.append(served, 'r-19', harness.steer('Check the father too.'))

    (stored,) = _read(served)
    assert (stored.request_id, stored.appended_at.ToDatetime(tzinfo=datetime.UTC)) == ('r-19', harness.START)


def test_an_append_of_a_different_message_under_a_stored_request_id_already_exists(served: harness.Served) -> None:
    harness.append(served, 'r-19', harness.steer('Check the father too.'))

    with pytest.raises(grpc.RpcError) as refused:
        harness.append(served, 'r-19', harness.steer('Check the mother too.'))

    assert harness.code_of(refused.value) is grpc.StatusCode.ALREADY_EXISTS
    assert [stored.message for stored in _read(served)] == [harness.steer('Check the father too.')]


def test_an_append_for_an_analysis_without_a_row_is_not_found_with_the_services_mark(served: harness.Served) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        harness.append(served, 'r-19', token=harness.ERASED_TOKEN)

    assert harness.code_of(refused.value) is grpc.StatusCode.NOT_FOUND
    assert isinstance(refused.value, grpc.Call)
    assert authored_status.authored(refused.value)
    assert served.wake_ups.enqueued == []


def test_an_append_enqueues_a_wake_up_for_the_session_at_once(served: harness.Served) -> None:
    harness.append(served, 'r-19')

    assert served.wake_ups.enqueued == [(harness.SESSION_ID, None)]


def test_a_repeated_append_enqueues_a_wake_up_again(served: harness.Served) -> None:
    harness.append(served, 'r-19')

    harness.append(served, 'r-19')

    assert served.wake_ups.enqueued == [(harness.SESSION_ID, None), (harness.SESSION_ID, None)]


def test_an_append_whose_wake_up_is_not_enqueued_fails_as_unavailable_with_the_services_mark(
    served: harness.Served,
) -> None:
    served.wake_ups.failing = True

    with pytest.raises(grpc.RpcError) as failed:
        harness.append(served, 'r-19')

    assert harness.code_of(failed.value) is grpc.StatusCode.UNAVAILABLE
    assert isinstance(failed.value, grpc.Call)
    assert authored_status.authored(failed.value)


def test_a_message_whose_wake_up_was_not_enqueued_is_stored(served: harness.Served) -> None:
    served.wake_ups.failing = True
    with pytest.raises(grpc.RpcError):
        harness.append(served, 'r-19')

    assert harness.unread(served) == ['r-19']


def test_a_retry_after_a_failed_enqueue_enqueues_the_wake_up_and_stores_nothing_twice(served: harness.Served) -> None:
    served.wake_ups.failing = True
    with pytest.raises(grpc.RpcError):
        harness.append(served, 'r-19')
    served.wake_ups.failing = False

    harness.append(served, 'r-19')

    assert served.wake_ups.enqueued == [(harness.SESSION_ID, None)]
    assert harness.unread(served) == ['r-19']


def test_an_unread_message_is_found_by_its_request_id_as_it_was_appended(served: harness.Served) -> None:
    served.clock.advance(datetime.timedelta(seconds=90))
    interrupt = session_store_pb2.InboundMessage(interrupt=session_store_pb2.InboundMessage.Interrupt())
    harness.append(served, 'r-19', interrupt)
    harness.append(served, 'r-20', harness.steer('Check the father too.'))

    stored = session_store_pb2.Inbound(request_id='r-19', message=interrupt)
    stored.appended_at.FromDatetime(harness.START + datetime.timedelta(seconds=90))
    assert _find(served, 'r-19') == session_store_pb2.FindInboundResponse(inbound=stored)


def test_a_message_that_was_acknowledged_as_delivered_is_still_found(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.append(served, 'r-2', harness.steer('Check the father too.'))
    harness.acknowledge(served, 'r-2', epoch=epoch)

    found = _find(served, 'r-2')

    assert harness.unread(served) == ['kickoff-1']
    assert found.inbound.message == harness.steer('Check the father too.')


def test_a_message_that_was_acknowledged_as_failed_is_still_found(served: harness.Served) -> None:
    epoch = harness.leased(served)
    _fail(served, 'kickoff-1', 'the catalogue has no model-a', epoch=epoch)

    assert _find(served, 'kickoff-1').inbound.request_id == 'kickoff-1'


def test_no_message_is_found_under_a_request_id_that_the_session_does_not_hold(served: harness.Served) -> None:
    harness.append(served, 'r-19')

    assert _find(served, 'r-20') == session_store_pb2.FindInboundResponse()


def test_no_message_is_found_for_an_analysis_without_a_session_row(served: harness.Served) -> None:
    assert _find(served, 'r-19') == session_store_pb2.FindInboundResponse()


def test_a_message_of_another_session_is_not_found(served: harness.Served) -> None:
    harness.append(served, 'r-19', token=harness.OTHER_TOKEN)

    assert _find(served, 'r-19') == session_store_pb2.FindInboundResponse()


def test_an_acknowledged_message_is_no_longer_unread(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.append(served, 'r-2')

    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    assert harness.unread(served) == ['r-2']


def test_a_message_acknowledged_as_failed_is_no_longer_unread(served: harness.Served) -> None:
    epoch = harness.leased(served)

    _fail(served, 'kickoff-1', 'the catalogue has no model-a', epoch=epoch)

    assert harness.unread(served) == []


def test_a_repeated_acknowledgement_with_the_same_result_succeeds(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    assert harness.unread(served) == []


def test_an_acknowledgement_with_the_other_result_already_exists_and_keeps_the_first_result(
    served: harness.Served,
) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    with pytest.raises(grpc.RpcError) as refused:
        _fail(served, 'kickoff-1', 'the catalogue has no model-a', epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.ALREADY_EXISTS
    assert list(harness.transcript(served).failed_inbound) == []


def test_an_acknowledgement_with_the_other_result_under_a_released_lease_is_refused_for_the_lease(
    served: harness.Served,
) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)

    with pytest.raises(grpc.RpcError) as refused:
        _fail(served, 'kickoff-1', 'the catalogue has no model-a', epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_an_acknowledgement_for_an_analysis_without_a_session_row_is_refused_for_the_lease(
    served: harness.Served,
) -> None:
    with pytest.raises(grpc.RpcError) as refused:
        harness.acknowledge(served, 'kickoff-1', epoch=1)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION


def test_an_acknowledgement_of_a_request_id_that_the_session_does_not_hold_is_not_found(served: harness.Served) -> None:
    epoch = harness.leased(served)

    with pytest.raises(grpc.RpcError) as refused:
        harness.acknowledge(served, 'r-unknown', epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.NOT_FOUND


def test_an_acknowledgement_under_the_epoch_of_a_replaced_worker_leaves_the_message_unread(
    served: harness.Served,
) -> None:
    stale = harness.leased(served, 'exec-1')
    served.clock.advance(_LEASE)
    harness.take(served, 'exec-2')

    with pytest.raises(grpc.RpcError) as refused:
        harness.acknowledge(served, 'kickoff-1', epoch=stale)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.unread(served) == ['kickoff-1']


def test_an_acknowledgement_under_a_released_lease_is_refused(served: harness.Served) -> None:
    epoch = harness.leased(served)
    harness.acknowledge(served, 'kickoff-1', epoch=epoch)
    harness.release(served, epoch=epoch)
    harness.append(served, 'r-2')

    with pytest.raises(grpc.RpcError) as refused:
        harness.acknowledge(served, 'r-2', epoch=epoch)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert harness.unread(served) == ['r-2']


def test_an_acknowledgement_under_an_expired_lease_that_nobody_took_over_is_stored(served: harness.Served) -> None:
    epoch = harness.leased(served)
    served.clock.advance(_LEASE)

    harness.acknowledge(served, 'kickoff-1', epoch=epoch)

    assert harness.unread(served) == []


def test_the_oldest_unread_messages_are_read_when_all_exceed_the_bound_of_a_reply(store: storage.Storage) -> None:
    # Each text is 40 bytes, so a reply of 100 holds two.
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id, harness.steer('x' * 40))

        assert harness.unread(served) == ['r-1', 'r-2']


def test_the_rest_of_the_unread_messages_follow_once_the_oldest_are_acknowledged(store: storage.Storage) -> None:
    settings = dataclasses.replace(harness.SETTINGS, reply_bytes=100)
    with harness.serving(store, settings) as served:
        for request_id in ('r-1', 'r-2', 'r-3'):
            harness.append(served, request_id, harness.steer('x' * 40))
        epoch = harness.take(served).granted.epoch
        harness.acknowledge(served, 'r-1', epoch=epoch)
        harness.acknowledge(served, 'r-2', epoch=epoch)

        assert harness.unread(served) == ['r-3']
