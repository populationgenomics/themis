"""The harness's hatch: the worker's own service for the harness, and the harness's storage calls forwarded.

See agent-harness.md §"The harness's hatch". The harness runs in a sandbox with no network and no credential, and
this gRPC server on a Unix socket is its one way to a Themis service. It admits the methods of a generated list
(`_generated_harness_hatch`) and nothing else. The list holds the three rpcs of ``HarnessHost``, which `HarnessHost`
answers in the worker, and the storage rpcs of the session store, which `SessionStoreForwarder` passes on.

A forwarded call carries the worker's own claim: the worker in its session, with the session token, and the epoch
of the lease that this execution holds. No request has a field for any of the three, so a harness cannot reach
another Analysis's storage or write under another worker's epoch. A failed call ends under the session store's
status. Its details and the mark of a servicer's own status (`themis.common.authored_status`) cross only together:
the storage package in the harness retries a status without the mark and gives up on one that carries it, and an
unmarked status's text can name the address the worker called.

The agent's hatch (`hatch`) is another server on another socket, bound into the agent's guests and never into the
harness's sandbox, and the two lists share no method.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import os
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import NoReturn, override

import grpc
from google.protobuf import message
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.proto.resource.v1 import resource_pb2
from opentelemetry.trace.propagation import tracecontext
from postern import grpc as postern_grpc

from themis.clients.auth import claim as claim_mod
from themis.common import authored_status
from themis.harness.rpc import harness_host_pb2, harness_host_pb2_grpc
from themis.rpc import sandbox_options_pb2, session_store_pb2, session_store_pb2_grpc
from themis.services.sandbox_worker import (
    _generated_harness_hatch,
    execution,
    guest_launch,
    lease,
    telemetry_relay,
    tool_calls,
)

HARNESS_METHODS = _generated_harness_hatch.HARNESS_METHODS
# The largest request the hatch takes, which is gRPC's default for a server: the hatch's server is built with no
# option of its own. The harness therefore fits an image before it stores one and keeps each commit under this.
REQUEST_LIMIT_BYTES = 4 * 1024 * 1024
# The largest reply the harness has to take, which its client states as its receive limit: gRPC bounds a reply at
# the receiver, and a tool result with an image, or a read of several records, is larger than the 4 MiB that a
# client takes by default. The session store takes no larger message either
# (`themis.services.session_store.settings.MAX_REQUEST_BYTES`).
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
# The options of the worker's channel to the session store, whose replies the worker passes on to the harness.
SESSION_STORE_CHANNEL_OPTIONS = (
    ('grpc.max_receive_message_length', MAX_MESSAGE_BYTES),
    ('grpc.max_send_message_length', REQUEST_LIMIT_BYTES),
)
# The most a forwarded call may take, whatever deadline the harness gave it. `time_remaining()` reports an absent
# deadline as the rest of an int64 of nanoseconds, so this is a cap and not a fallback.
_FORWARD_CEILING_S = 60.0
# How long the harness may make no call before the worker takes it for hung (`HarnessCalls`). A harness that serves
# asks for inbound messages every second, and the longest that one forwarded call can keep it from the next is the
# ceiling above. Five ceilings leave room for a harness that is slow and still at work.
SILENT_AFTER_S = 5 * _FORWARD_CEILING_S
# How long a run may go without an advance before the worker takes it for stalled (`HarnessCalls`). While no tool
# call and no model request is open, the longest wait of a run that still advances is a task's sleep that the
# harness waits out in its own process, which is five minutes (`TIMER_FLOOR_MS` in `apps/harness/src/run-loop.ts`).
# The pause before a model request is sent again is at most a minute. Three such sleeps leave room for a harness
# that is slow between its steps.
STALLED_AFTER_S = 3 * 5 * 60.0
# The hatch's serving threads. Every open tool call holds one for its whole length, the wait for a guest's place
# included, and the storage calls, `Idle` and the telemetry exports need threads beside them. The coordinating
# agent and eight sub-agents can each have several calls open.
HATCH_WORKERS = 128
_PROPAGATOR = tracecontext.TraceContextTextMapPropagator()
# How much of a call's id a log line holds.
_CALL_ID_LOGGED = 64

_logger = logging.getLogger(__name__)


def _forward[Request: message.Message, Response: message.Message](
    stub_method: grpc.UnaryUnaryMultiCallable[Request, Response],
    request: Request,
    metadata: claim_mod.Metadata,
    context: grpc.ServicerContext,
) -> Response:
    """Forward one call under the harness's own deadline, capped, and end a failed one under the upstream's code.

    Raises:
        grpc.RpcError: Always, for a failed upstream call.
    """
    try:
        return stub_method(request, metadata=metadata, timeout=min(context.time_remaining(), _FORWARD_CEILING_S))
    except grpc.RpcError as error:
        _restate(error, context)


def _restate(error: grpc.RpcError, context: grpc.ServicerContext) -> NoReturn:
    """End the harness's rpc under the failed call's code, with its details and its mark where it carries the mark.

    Raises:
        grpc.RpcError: Always: `error` itself when it carries no status, or what ``context.abort`` raises.
    """
    if not isinstance(error, grpc.Call):
        raise error
    code = error.code()
    if authored_status.authored(error):
        context.set_trailing_metadata(((authored_status.AUTHORED_METADATA, '1'),))
        context.abort(code, error.details() or code.name)
    context.abort(code, code.name)


def _not_forwarded(context: grpc.ServicerContext) -> NoReturn:
    """Refuse an rpc of the session store that the harness has no part in."""
    context.abort(grpc.StatusCode.PERMISSION_DENIED, "the harness's hatch does not forward this rpc")


class HarnessCalls:
    """What the harness was last seen to do, on one clock for its silence and one for the stall of its run.

    Silence is counted from the harness's last call on its hatch. A harness that serves asks for inbound messages
    every second (``POLL_INTERVAL_MS`` of its run loop), and its other storage calls and its tool calls arrive
    between those. Two things are left out. An export of telemetry counts as no call, because the harness exports on
    a timer that goes on beside a loop that hangs. And while the worker answers an ``Idle``, the harness waits for
    the answer and calls nothing, so that stretch is no silence.

    A loop that still asks for inbound messages can serve a run that moves no more, for example a run in a pause
    whose timer was lost. So the second clock counts from the run's last advance. A run advances when the session
    store takes a commit, for as long as a tool call or a model request is open, and at an ``Idle``. A read of
    storage is no advance, which keeps the loop's own polling out of it.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        """Count the silence and the stall from now, by `clock`, which gives seconds as `time.monotonic` does."""
        self._clock = clock
        self._lock = threading.Lock()
        self._last = clock()
        self._advanced = self._last
        self._answering = 0
        self._open = 0

    def arrived(self) -> None:
        """Note that a call of the harness arrived. Called on a thread of the hatch."""
        with self._lock:
            self._last = self._clock()

    def advanced(self) -> None:
        """Note that the session store took a commit of the harness. Called on a thread of the hatch."""
        with self._lock:
            self._advanced = self._clock()

    @contextlib.contextmanager
    def working(self) -> Iterator[None]:
        """The stretch in which a tool call or a model request is open. The stall is counted anew from its end."""
        with self._lock:
            self._open += 1
        try:
            yield
        finally:
            with self._lock:
                self._open -= 1
                self._advanced = self._clock()

    @contextlib.contextmanager
    def answering(self) -> Iterator[None]:
        """The stretch in which the worker answers an ``Idle``. Both clocks count anew from its end."""
        with self._lock:
            self._answering += 1
        try:
            yield
        finally:
            with self._lock:
                self._answering -= 1
                self._last = self._advanced = self._clock()

    def silent_for(self) -> float:
        """The seconds since the last call arrived, and 0 while the worker answers an ``Idle``."""
        with self._lock:
            return 0.0 if self._answering else self._clock() - self._last

    def stalled_for(self) -> float:
        """The seconds since the run last advanced, and 0 while a call is open or the worker answers an ``Idle``."""
        with self._lock:
            return 0.0 if self._answering or self._open else self._clock() - self._advanced


async def unresponsive(
    calls: HarnessCalls, *, silent_after: float, stalled_after: float, pause: Callable[[float], Awaitable[None]]
) -> execution.HarnessSilentError | execution.RunStalledError:
    """Return once the harness has been silent, or its run has not advanced, for the bound of either.

    Args:
        calls: What the harness was last seen to do.
        silent_after: The seconds without a call on the hatch to wait for.
        stalled_after: The seconds without an advance of the run to wait for.
        pause: Waits the given seconds, as `asyncio.sleep` does.

    Returns:
        Which of the two it was, as the cause that ends the execution. It states how long the stretch has lasted.
    """
    while True:
        silence, stall = calls.silent_for(), calls.stalled_for()
        if silence >= silent_after:
            return execution.HarnessSilentError(silence)
        if stall >= stalled_after:
            return execution.RunStalledError(stall)
        await pause(min(silent_after - silence, stalled_after - stall))


class SessionStoreForwarder(session_store_pb2_grpc.SessionStoreServicer):
    """Forwards the harness's storage calls to the session store, as the worker in its session at its lease's epoch.

    It forwards the rpcs that the hatch's list admits. Every other rpc of the session store is refused here, the
    lease rpcs among them: the worker makes its lease calls itself, and the list refuses each of the others before
    it reaches this class.
    """

    def __init__(self, channel: grpc.Channel, *, session_token: str, lease_epoch: int, calls: HarnessCalls) -> None:
        """Forward over `channel`, which presents the worker's identity and takes replies of `MAX_MESSAGE_BYTES`.

        Each call that is forwarded is noted on `calls`, and each commit that the session store took as an advance.
        """
        self._stub = session_store_pb2_grpc.SessionStoreStub(channel)
        self._metadata = claim_mod.metadata_for(
            sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token, lease_epoch=lease_epoch
        )
        self._calls = calls

    def _pass_on[Request: message.Message, Response: message.Message](
        self,
        stub_method: grpc.UnaryUnaryMultiCallable[Request, Response],
        request: Request,
        context: grpc.ServicerContext,
    ) -> Response:
        self._calls.arrived()
        return _forward(stub_method, request, self._metadata, context)

    @override
    def ReadCounters(
        self, request: session_store_pb2.ReadCountersRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadCountersResponse:
        return self._pass_on(self._stub.ReadCounters, request, context)

    @override
    def ReadRecord(
        self, request: session_store_pb2.ReadRecordRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadRecordResponse:
        return self._pass_on(self._stub.ReadRecord, request, context)

    @override
    def ScanConversations(
        self, request: session_store_pb2.ScanConversationsRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return self._pass_on(self._stub.ScanConversations, request, context)

    @override
    def ScanEntries(
        self, request: session_store_pb2.ScanEntriesRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ScanEntriesResponse:
        return self._pass_on(self._stub.ScanEntries, request, context)

    @override
    def ScanTasks(
        self, request: session_store_pb2.ScanTasksRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return self._pass_on(self._stub.ScanTasks, request, context)

    @override
    def ScanSubmissions(
        self, request: session_store_pb2.ScanSubmissionsRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return self._pass_on(self._stub.ScanSubmissions, request, context)

    @override
    def FindDocument(
        self, request: session_store_pb2.FindDocumentRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.FindDocumentResponse:
        return self._pass_on(self._stub.FindDocument, request, context)

    @override
    def ReadDocument(
        self, request: session_store_pb2.ReadDocumentRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadDocumentResponse:
        return self._pass_on(self._stub.ReadDocument, request, context)

    @override
    def ScanDocuments(
        self, request: session_store_pb2.ScanDocumentsRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RecordPage:
        return self._pass_on(self._stub.ScanDocuments, request, context)

    @override
    def ReadCommitState(
        self, request: session_store_pb2.ReadCommitStateRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadCommitStateResponse:
        return self._pass_on(self._stub.ReadCommitState, request, context)

    @override
    def Commit(
        self, request: session_store_pb2.CommitRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.CommitResponse:
        response = self._pass_on(self._stub.Commit, request, context)
        self._calls.advanced()
        return response

    @override
    def ReadInbound(
        self, request: session_store_pb2.ReadInboundRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadInboundResponse:
        return self._pass_on(self._stub.ReadInbound, request, context)

    @override
    def AckInbound(
        self, request: session_store_pb2.AckInboundRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.AckInboundResponse:
        return self._pass_on(self._stub.AckInbound, request, context)

    @override
    def TakeLease(
        self, request: session_store_pb2.TakeLeaseRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.TakeLeaseResponse:
        _not_forwarded(context)

    @override
    def RenewLease(
        self, request: session_store_pb2.RenewLeaseRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RenewLeaseResponse:
        _not_forwarded(context)

    @override
    def ReleaseLease(
        self, request: session_store_pb2.ReleaseLeaseRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReleaseLeaseResponse:
        _not_forwarded(context)

    @override
    def RecordStartFailure(
        self, request: session_store_pb2.RecordStartFailureRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.RecordStartFailureResponse:
        _not_forwarded(context)

    @override
    def AppendInbound(
        self, request: session_store_pb2.AppendInboundRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.AppendInboundResponse:
        _not_forwarded(context)

    @override
    def FindInbound(
        self, request: session_store_pb2.FindInboundRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.FindInboundResponse:
        _not_forwarded(context)

    @override
    def ReadTranscript(
        self, request: session_store_pb2.ReadTranscriptRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ReadTranscriptResponse:
        _not_forwarded(context)

    @override
    def DecideWake(
        self, request: session_store_pb2.DecideWakeRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.DecideWakeResponse:
        _not_forwarded(context)

    @override
    def ListWaitingSessions(
        self, request: session_store_pb2.ListWaitingSessionsRequest, context: grpc.ServicerContext
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        _not_forwarded(context)


class HarnessHost(harness_host_pb2_grpc.HarnessHostServicer):
    """The worker's own service on the harness's hatch: tool calls, the end of a run, and telemetry.

    Attributes:
        calls: Where the calls of the harness on its hatch are noted.
    """

    def __init__(
        self,
        *,
        tools: tool_calls.ToolCalls,
        idle: Callable[[datetime.datetime | None], bool],
        telemetry: telemetry_relay.Relay,
        trace_resource: resource_pb2.Resource,
        metric_resource: resource_pb2.Resource,
        session: otel_context.Context,
        calls: HarnessCalls,
    ) -> None:
        """Serve one execution's harness.

        Args:
            tools: Runs the tool calls.
            idle: The exchange that ends a run (`execution.RunEnd.idle`): given the harness's earliest timer, it
                pushes the workspace and asks for the lease's release. It returns whether the lease is released.
                It raises `lease.LeaseLostError` where the worker no longer holds the lease,
                `execution.ExecutionEndingError` where the execution ends on another cause,
                `execution.CallsOpenError` where a tool call was open, and
                `lease.StoreUnreachableError` where the session store gave no answer.
            telemetry: Takes the harness's export requests once they carry the worker's resource.
            trace_resource: The resource that replaces a trace export's own.
            metric_resource: The resource that replaces a metrics export's own.
            session: The context that holds the session's span, under which a tool call's span is recorded when
                the harness sent no context of its own for the call.
            calls: Where each tool call and each ``Idle`` is noted, and no export of telemetry. A tool call is
                noted as open for its whole length.
        """
        self.calls = calls
        self._tools = tools
        self._idle = idle
        self._telemetry = telemetry
        self._trace_resource = trace_resource
        self._metric_resource = metric_resource
        self._session = session

    @override
    def RunTool(
        self, request: harness_host_pb2.RunToolRequest, context: grpc.ServicerContext
    ) -> Iterator[harness_host_pb2.RunToolResponse]:
        self.calls.arrived()
        if request.tool not in tool_calls.TOOLS:
            context.abort(grpc.StatusCode.NOT_FOUND, 'the worker runs no tool of that name')
        try:
            arguments = json.loads(request.arguments)
        except ValueError:
            arguments = None
        if not isinstance(arguments, dict):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'arguments is not the JSON text of an object')
        # The model's id for the call, which ties the worker's log to the harness's record of it.
        _logger.info('RunTool %s for call %r', request.tool, request.call_id[:_CALL_ID_LOGGED])
        cancel = guest_launch.Cancel()
        if not context.add_callback(cancel.set):
            return  # the harness's rpc has ended already, so no callback will run
        try:
            with self.calls.working():
                yield from self._tools.run(request.tool, arguments, parent=self._parent(request), cancel=cancel)
        except tool_calls.ExecutionEndingError:
            if context.is_active():
                context.abort(grpc.StatusCode.UNAVAILABLE, 'the execution is ending, so the call was not completed')
        except tool_calls.RunEndingError:
            context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                'the harness reported that nothing is left to run, and the worker is ending the run: no tool runs '
                'until Idle has answered',
            )

    def _parent(self, request: harness_host_pb2.RunToolRequest) -> otel_context.Context:
        """The context a call's span belongs under: the harness's span for the call, or else the session's."""
        sent = _PROPAGATOR.extract(dict(request.trace_context), otel_context.Context())
        return sent if trace.get_current_span(sent).get_span_context().is_valid else self._session

    @override
    def Idle(
        self, request: harness_host_pb2.IdleRequest, context: grpc.ServicerContext
    ) -> harness_host_pb2.IdleResponse:
        timer: datetime.datetime | None = None
        if request.HasField('earliest_timer_at'):
            try:
                timer = request.earliest_timer_at.ToDatetime(tzinfo=datetime.UTC)
            except (ValueError, OverflowError):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'earliest_timer_at is outside the years 1 to 9999')
        try:
            with self.calls.answering():
                released = self._idle(timer)
        except lease.LeaseLostError:
            context.abort(
                grpc.StatusCode.FAILED_PRECONDITION, 'the worker no longer holds the lease: another worker has taken it'
            )
        except execution.CallsOpenError:
            # Another status than the lost lease's, on which the harness exits.
            context.abort(grpc.StatusCode.ABORTED, 'a tool call is still open, so the run is not over')
        except (execution.ExecutionEndingError, lease.StoreUnreachableError):
            context.abort(grpc.StatusCode.UNAVAILABLE, 'the execution is ending without a release of the lease')
        answer = (
            harness_host_pb2.IdleResponse.ANSWER_STOP if released else harness_host_pb2.IdleResponse.ANSWER_CONTINUE
        )
        return harness_host_pb2.IdleResponse(answer=answer)

    @override
    def ExportTelemetry(
        self, request: harness_host_pb2.ExportTelemetryRequest, context: grpc.ServicerContext
    ) -> harness_host_pb2.ExportTelemetryResponse:
        kind = request.WhichOneof('request')
        try:
            if kind == 'traces':
                rewritten = telemetry_relay.rewritten_traces(request.traces, self._trace_resource)
            elif kind == 'metrics':
                rewritten = telemetry_relay.rewritten_metrics(request.metrics, self._metric_resource)
            else:
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'the request holds neither traces nor metrics')
        except telemetry_relay.TooLargeError as error:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, str(error))
        except telemetry_relay.UndecodableError as error:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        self._telemetry.accept(rewritten)
        return harness_host_pb2.ExportTelemetryResponse()


def build_hatch(
    *,
    session_store_channel: grpc.Channel,
    session_token: str,
    lease_epoch: int,
    host: HarnessHost,
    socket_path: str | os.PathLike[str],
) -> postern_grpc.GrpcHatch:
    """The harness's hatch: the allowlisted storage rpcs forwarded, and `host` answering ``HarnessHost``.

    Args:
        session_store_channel: A channel to the session store that presents the worker's identity, built with
            `SESSION_STORE_CHANNEL_OPTIONS`.
        session_token: The worker's session, which scopes every forwarded call.
        lease_epoch: The epoch of the lease this execution holds, which every forwarded call states.
        host: The worker's own service. The forwarded calls are noted where it notes its own (`host.calls`).
        socket_path: Where the host-side socket is bound, in a directory that only the harness's sandbox binds.
    """
    hatch = postern_grpc.GrpcHatch(allowlist=HARNESS_METHODS, socket_path=socket_path, max_workers=HATCH_WORKERS)
    hatch.add_servicer(
        session_store_pb2_grpc.add_SessionStoreServicer_to_server,
        SessionStoreForwarder(
            session_store_channel, session_token=session_token, lease_epoch=lease_epoch, calls=host.calls
        ),
    )
    hatch.add_servicer(harness_host_pb2_grpc.add_HarnessHostServicer_to_server, host)
    return hatch
