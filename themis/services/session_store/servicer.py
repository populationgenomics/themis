"""The SessionStore servicer: each rpc scoped to the caller's Analysis, checked, and run as one transaction.

Subclasses the generated `themis.rpc.session_store_pb2_grpc.SessionStoreServicer`. Contract:
`schema/proto/themis/rpc/session_store.proto`; design: `docs/design/session-store.md`.

No request names an Analysis. The servicer reads it from the session that the auth interceptor resolved
from the caller's claim (`context.current()`), and it reads the epoch of a writer-side call from the same
claim. Each rpc then runs one rule of the modules beside this one inside one transaction of the storage.
The time a rule judges by is read from the service's clock inside that transaction, once a write holds
the lock on the session's row.

A status that the contract lists for an rpc is ended with the mark of the servicer's own text
(`themis/common/authored_status.py`). A failure of the storage ends a call UNAVAILABLE without the mark,
which the writer retries; its cause goes to the log and not to the caller.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Awaitable, Callable
from typing import override

import grpc
import grpc.aio
from google.protobuf import message as message_mod

from themis.clients.auth import context as context_mod
from themis.clients.auth import interceptor as interceptor_mod
from themis.common import authored_status
from themis.rpc import session_store_pb2, session_store_pb2_grpc
from themis.services.session_store import commits, errors, inbound, lease, records, requests, storage, transcript, wake
from themis.services.session_store import settings as settings_mod

_logger = logging.getLogger(__name__)

Clock = Callable[[], datetime.datetime]


def utc_now() -> datetime.datetime:
    """The time of the process's clock, which the deployed service judges leases and timers by."""
    return datetime.datetime.now(datetime.UTC)


def _analysis_id() -> str:
    """The Analysis the call is scoped to.

    Raises:
        errors.RefusedError: INVALID_ARGUMENT when the call's claim names no session.
    """
    session = context_mod.current().session
    if session is None:
        raise errors.RefusedError(
            grpc.StatusCode.INVALID_ARGUMENT,
            'the call carries no session: the claim names the session of the Analysis that the rpc acts on',
        )
    return session.analysis_id


def _lease_epoch() -> int:
    """The epoch of the writer lease that the caller's claim states.

    Raises:
        errors.RefusedError: INTERNAL when the claim states none, a fault of the caller.
    """
    epoch = context_mod.current().lease_epoch
    if epoch is None:
        raise errors.RefusedError(grpc.StatusCode.INTERNAL, 'the claim of a writer-side call carries no lease epoch')
    return epoch


class Servicer(session_store_pb2_grpc.SessionStoreServicer):
    """Serves `SessionStore` over a storage and a wake-up queue."""

    def __init__(
        self, store: storage.Storage, wake_ups: storage.WakeUpQueue, *, clock: Clock, settings: settings_mod.Settings
    ) -> None:
        """Serve over `store`.

        Args:
            store: The sessions.
            wake_ups: Where a wake-up for the dispatcher is enqueued.
            clock: The time, with a time zone, that leases, timers and the start allowance are judged by.
            settings: The durations and bounds of the rules.
        """
        self._store = store
        self._wake_ups = wake_ups
        self._clock = clock
        self._settings = settings

    async def _answer[Response](
        self,
        context: grpc.aio.ServicerContext,
        request: message_mod.Message,
        respond: Callable[[], Awaitable[Response]],
    ) -> Response:
        """Check the request and answer it, ending the call with the status of a refusal."""
        try:
            requests.require_valid(request)
            return await respond()
        except errors.RefusedError as refusal:
            await authored_status.abort(context, refusal.code, refusal.details)
        except storage.StorageFailedError as e:
            _logger.exception('the session storage failed')
            raise interceptor_mod.StatusError(grpc.StatusCode.UNAVAILABLE, 'the session storage did not answer') from e

    def _read[Result](self, work: Callable[[storage.Snapshot], Result]) -> Awaitable[Result]:
        return self._store.read(_analysis_id(), work)

    def _write[Result](self, work: Callable[[storage.Transaction], Result]) -> Awaitable[Result]:
        return self._store.write(_analysis_id(), work, create_session=False)

    @override
    async def TakeLease(
        self, request: session_store_pb2.TakeLeaseRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.TakeLeaseResponse:
        return await self._answer(
            context,
            request,
            lambda: self._write(lambda tx: lease.take(tx, request, now=self._clock(), settings=self._settings)),
        )

    @override
    async def RenewLease(
        self, request: session_store_pb2.RenewLeaseRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RenewLeaseResponse:
        async def respond() -> session_store_pb2.RenewLeaseResponse:
            analysis_id, epoch = _analysis_id(), _lease_epoch()
            return await self._store.write(
                analysis_id,
                lambda tx: lease.renew(tx, epoch=epoch, now=self._clock(), settings=self._settings),
                create_session=False,
            )

        return await self._answer(context, request, respond)

    @override
    async def ReleaseLease(
        self, request: session_store_pb2.ReleaseLeaseRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReleaseLeaseResponse:
        async def respond() -> session_store_pb2.ReleaseLeaseResponse:
            analysis_id, epoch = _analysis_id(), _lease_epoch()
            released = await self._store.write(
                analysis_id,
                lambda tx: lease.release(tx, request, epoch=epoch, settings=self._settings),
                create_session=False,
            )
            if released.wake_up is not None:
                session_id, at = released.wake_up
                try:
                    await self._wake_ups.enqueue(session_id, at=at)
                except storage.WakeUpNotEnqueuedError:
                    # The lease is released whatever became of the wake-up, and the sweep finds the timer due.
                    _logger.warning("the wake-up for a released session's timer was not enqueued", exc_info=True)
            return released.response

        return await self._answer(context, request, respond)

    @override
    async def RecordStartFailure(
        self, request: session_store_pb2.RecordStartFailureRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RecordStartFailureResponse:
        return await self._answer(
            context,
            request,
            lambda: self._write(
                lambda tx: lease.record_start_failure(tx, request, now=self._clock(), settings=self._settings)
            ),
        )

    @override
    async def ReadCounters(
        self, request: session_store_pb2.ReadCountersRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadCountersResponse:
        return await self._answer(context, request, lambda: self._read(records.read_counters))

    @override
    async def ReadRecord(
        self, request: session_store_pb2.ReadRecordRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadRecordResponse:
        return await self._answer(context, request, lambda: self._read(lambda tx: records.read_record(tx, request)))

    @override
    async def ScanConversations(
        self, request: session_store_pb2.ScanConversationsRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.scan_conversations(tx, request, self._settings))
        )

    @override
    async def ScanEntries(
        self, request: session_store_pb2.ScanEntriesRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ScanEntriesResponse:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.scan_entries(tx, request, self._settings))
        )

    @override
    async def ScanTasks(
        self, request: session_store_pb2.ScanTasksRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.scan_tasks(tx, request, self._settings))
        )

    @override
    async def ScanSubmissions(
        self, request: session_store_pb2.ScanSubmissionsRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.scan_submissions(tx, request, self._settings))
        )

    @override
    async def FindDocument(
        self, request: session_store_pb2.FindDocumentRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.FindDocumentResponse:
        return await self._answer(context, request, lambda: self._read(lambda tx: records.find_document(tx, request)))

    @override
    async def ReadDocument(
        self, request: session_store_pb2.ReadDocumentRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadDocumentResponse:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.read_document(tx, request, self._settings))
        )

    @override
    async def ScanDocuments(
        self, request: session_store_pb2.ScanDocumentsRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.scan_documents(tx, request, self._settings))
        )

    @override
    async def ReadCommitState(
        self, request: session_store_pb2.ReadCommitStateRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadCommitStateResponse:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: records.read_commit_state(tx, request))
        )

    @override
    async def Commit(
        self, request: session_store_pb2.CommitRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.CommitResponse:
        async def respond() -> session_store_pb2.CommitResponse:
            analysis_id, epoch = _analysis_id(), _lease_epoch()
            commits.require_sequence_numbers_in_range(request)
            return await self._store.write(
                analysis_id, lambda tx: commits.commit(tx, request, epoch=epoch), create_session=False
            )

        return await self._answer(context, request, respond)

    @override
    async def ReadInbound(
        self, request: session_store_pb2.ReadInboundRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadInboundResponse:
        return await self._answer(
            context, request, lambda: self._read(lambda tx: inbound.read_unread(tx, self._settings))
        )

    @override
    async def AckInbound(
        self, request: session_store_pb2.AckInboundRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.AckInboundResponse:
        async def respond() -> session_store_pb2.AckInboundResponse:
            analysis_id, epoch = _analysis_id(), _lease_epoch()
            return await self._store.write(
                analysis_id,
                lambda tx: inbound.acknowledge(tx, request, epoch=epoch, now=self._clock()),
                create_session=False,
            )

        return await self._answer(context, request, respond)

    @override
    async def AppendInbound(
        self, request: session_store_pb2.AppendInboundRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.AppendInboundResponse:
        async def respond() -> session_store_pb2.AppendInboundResponse:
            try:
                session_id = await self._store.write(
                    _analysis_id(), lambda tx: inbound.append(tx, request, now=self._clock()), create_session=True
                )
            except storage.NoSuchAnalysisError as e:
                raise errors.RefusedError(
                    grpc.StatusCode.NOT_FOUND, 'the Analysis of the session has no row: the message is not stored'
                ) from e
            # After the message is committed, so that no wake-up is delivered ahead of its message.
            try:
                await self._wake_ups.enqueue(session_id, at=None)
            except storage.WakeUpNotEnqueuedError as e:
                _logger.warning('the wake-up for a stored inbound message was not enqueued', exc_info=True)
                raise errors.RefusedError(
                    grpc.StatusCode.UNAVAILABLE,
                    'the message is stored and its wake-up could not be enqueued: repeat the call with the same '
                    'request id',
                ) from e
            return session_store_pb2.AppendInboundResponse()

        return await self._answer(context, request, respond)

    @override
    async def FindInbound(
        self, request: session_store_pb2.FindInboundRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.FindInboundResponse:
        return await self._answer(context, request, lambda: self._read(lambda tx: inbound.find(tx, request)))

    @override
    async def ReadTranscript(
        self, request: session_store_pb2.ReadTranscriptRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ReadTranscriptResponse:
        return await self._answer(
            context,
            request,
            lambda: self._read(lambda tx: transcript.read(tx, request, now=self._clock(), settings=self._settings)),
        )

    @override
    async def DecideWake(
        self, request: session_store_pb2.DecideWakeRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.DecideWakeResponse:
        return await self._answer(
            context,
            request,
            lambda: self._write(lambda tx: wake.decide(tx, now=self._clock(), settings=self._settings)),
        )

    @override
    async def ListWaitingSessions(
        self, request: session_store_pb2.ListWaitingSessionsRequest, context: grpc.aio.ServicerContext
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        return await self._answer(
            context,
            request,
            lambda: wake.list_waiting(self._store, request, now=self._clock(), settings=self._settings),
        )
