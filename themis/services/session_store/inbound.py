"""Inbound messages: what the web tier stores for the agent, and what a harness says became of each.

`append` and `acknowledge` each run inside one write of the session's storage. Design:
docs/design/session-store.md, "Inbound messages".
"""

from __future__ import annotations

import dataclasses
import datetime

import grpc

from themis.rpc import session_store_pb2
from themis.services.session_store import errors, lease, storage
from themis.services.session_store import settings as settings_mod


def stored(row: storage.InboundRow) -> session_store_pb2.Inbound:
    """A stored inbound message as the contract carries one."""
    return session_store_pb2.Inbound(
        request_id=row.request_id, message=row.message, appended_at=lease.timestamp(row.appended_at)
    )


def append(tx: storage.Transaction, request: session_store_pb2.AppendInboundRequest, *, now: datetime.datetime) -> str:
    """Store an inbound message, unless one with its request id is stored.

    A new message sets the session's count of starts without progress back to zero.

    Returns:
        The session id of the Analysis, which the wake-up for the message carries.

    Raises:
        errors.RefusedError: ALREADY_EXISTS when the request id is stored with a different message.
    """
    session = tx.session()
    if session is None:
        raise AssertionError('an append runs in a write that creates the session row')
    existing = tx.inbound(request.request_id)
    if existing is None:
        tx.insert_inbound(request.request_id, request.message, now)
        tx.update_session(dataclasses.replace(session, starts_without_progress=0))
    elif existing.message != request.message:
        raise errors.RefusedError(
            grpc.StatusCode.ALREADY_EXISTS, 'the request id is stored with a different message in this session'
        )
    return tx.session_id()


def find(tx: storage.Snapshot, request: session_store_pb2.FindInboundRequest) -> session_store_pb2.FindInboundResponse:
    """The message stored with the request id, unread or acknowledged, and an empty reply when there is none."""
    row = tx.inbound(request.request_id)
    return session_store_pb2.FindInboundResponse(inbound=None if row is None else stored(row))


def read_unread(tx: storage.Snapshot, settings: settings_mod.Settings) -> session_store_pb2.ReadInboundResponse:
    """The session's unread inbound messages, the oldest that fit one reply."""
    room = storage.Room(rows=settings.page_rows, bytes=settings.reply_bytes, whole_first=True)
    page = tx.unread_inbound(room, without_submitted=False)
    return session_store_pb2.ReadInboundResponse(messages=[stored(row) for row in page.rows])


def acknowledge(
    tx: storage.Transaction, request: session_store_pb2.AckInboundRequest, *, epoch: int, now: datetime.datetime
) -> session_store_pb2.AckInboundResponse:
    """Record that an inbound message was delivered, or that it failed and why.

    An acknowledgement counts as progress of the session. A repeat with the same result changes nothing.

    Raises:
        errors.RefusedError: FAILED_PRECONDITION when `epoch` holds no lease on the session. NOT_FOUND
            when the session has no message with the request id. ALREADY_EXISTS when the message was
            acknowledged with the other result.
    """
    session = tx.session()
    if session is None or lease.held_by(session, epoch) is None:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'epoch {epoch} holds no lease on the session: it acknowledges no message',
        )
    message = tx.inbound(request.request_id)
    if message is None:
        raise errors.RefusedError(grpc.StatusCode.NOT_FOUND, 'the session has no inbound message with the request id')
    failed = request.WhichOneof('result') == 'failed'
    if message.acked_at is not None:
        if (message.failure is not None) != failed:
            raise errors.RefusedError(
                grpc.StatusCode.ALREADY_EXISTS, 'the message was acknowledged with the other result'
            )
        return session_store_pb2.AckInboundResponse()
    tx.acknowledge_inbound(request.request_id, now, request.failed.reason if failed else None)
    tx.update_session(dataclasses.replace(session, starts_without_progress=0))
    return session_store_pb2.AckInboundResponse()
