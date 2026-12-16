"""The harness's telemetry on its way out: each export request decoded, given the worker's resource, and sent on.

See agent-harness.md §Telemetry. The harness has no network, so its OpenTelemetry SDK sends each OTLP export
request to the worker through ``HarnessHost.ExportTelemetry``. The Telemetry API writes a request into the project
that the request's own resource names, so a request that was passed on as it arrived could be written into any
project that admits the job's account. `rewritten_traces` and `rewritten_metrics` therefore decode a request and
replace the resource of every entry with one that the worker built. What a harness puts into span attributes then
ends in the deployment's own project and nowhere else.

`Relay` takes the rewritten requests and exports them on a thread of its own, so the harness's call returns once
its request is accepted and a slow export holds no thread of the hatch. A request that cannot be queued, and an
export that fails, are logged and dropped: telemetry never fails the harness.
"""

from __future__ import annotations

import abc
import logging
import queue
import threading
from collections.abc import Mapping
from typing import override

import grpc
from google.protobuf import message
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc
from opentelemetry.proto.common.v1 import common_pb2
from opentelemetry.proto.resource.v1 import resource_pb2

# The name the harness's spans and metrics are listed under.
HARNESS_SERVICE_NAME = 'themis-harness'
# The largest export request the worker takes. The OpenTelemetry SDK exports spans in batches of 512 at most, and a
# span of Pi's carries ids, names and timings.
MAX_REQUEST_BYTES = 4 * 1024 * 1024
# How many requests wait for their export at most. Past that a request is dropped.
_QUEUED_REQUESTS = 16
# How long one export may take.
_EXPORT_TIMEOUT_S = 10.0

_logger = logging.getLogger(__name__)

Export = trace_service_pb2.ExportTraceServiceRequest | metrics_service_pb2.ExportMetricsServiceRequest


class UndecodableError(ValueError):
    """The bytes of an export request do not decode as the request they were sent as."""


class TooLargeError(ValueError):
    """An export request is larger than the worker exports."""


def resource(attributes: Mapping[str, str]) -> resource_pb2.Resource:
    """The OTLP resource with `attributes`, which the worker puts in the place of a request's own."""
    return resource_pb2.Resource(
        attributes=[
            common_pb2.KeyValue(key=key, value=common_pb2.AnyValue(string_value=value))
            for key, value in sorted(attributes.items())
        ]
    )


def _checked_size(serialized: bytes) -> None:
    if len(serialized) > MAX_REQUEST_BYTES:
        raise TooLargeError(
            f'an export request of {len(serialized):,} bytes is larger than the {MAX_REQUEST_BYTES:,} that the '
            'worker exports'
        )


def rewritten_traces(serialized: bytes, own: resource_pb2.Resource) -> trace_service_pb2.ExportTraceServiceRequest:
    """The trace export request in `serialized`, with `own` as the resource of every entry.

    Raises:
        TooLargeError: `serialized` is longer than `MAX_REQUEST_BYTES`.
        UndecodableError: `serialized` is no `ExportTraceServiceRequest`.
    """
    _checked_size(serialized)
    request = trace_service_pb2.ExportTraceServiceRequest()
    try:
        request.ParseFromString(serialized)
    except message.DecodeError as error:
        raise UndecodableError('the bytes are no ExportTraceServiceRequest') from error
    for entry in request.resource_spans:
        entry.resource.CopyFrom(own)
        # The schema that the harness's resource was written under says nothing of the worker's.
        entry.schema_url = ''
    return request


def rewritten_metrics(serialized: bytes, own: resource_pb2.Resource) -> metrics_service_pb2.ExportMetricsServiceRequest:
    """The metrics export request in `serialized`, with `own` as the resource of every entry.

    Raises:
        TooLargeError: `serialized` is longer than `MAX_REQUEST_BYTES`.
        UndecodableError: `serialized` is no `ExportMetricsServiceRequest`.
    """
    _checked_size(serialized)
    request = metrics_service_pb2.ExportMetricsServiceRequest()
    try:
        request.ParseFromString(serialized)
    except message.DecodeError as error:
        raise UndecodableError('the bytes are no ExportMetricsServiceRequest') from error
    for entry in request.resource_metrics:
        entry.resource.CopyFrom(own)
        entry.schema_url = ''
    return request


class Sink(abc.ABC):
    """Where rewritten export requests go: the telemetry endpoint of the job."""

    @abc.abstractmethod
    def export(self, request: Export) -> None:
        """Send one request. Blocking.

        Raises:
            Exception: The endpoint did not accept the request.
        """


class TelemetryApiSink(Sink):
    """The Telemetry API over a channel that carries the job account's credentials."""

    def __init__(self, channel: grpc.Channel) -> None:
        """Export over `channel`, which the caller closes."""
        self._traces = trace_service_pb2_grpc.TraceServiceStub(channel)
        self._metrics = metrics_service_pb2_grpc.MetricsServiceStub(channel)

    @override
    def export(self, request: Export) -> None:
        if isinstance(request, trace_service_pb2.ExportTraceServiceRequest):
            self._traces.Export(request, timeout=_EXPORT_TIMEOUT_S)
        else:
            self._metrics.Export(request, timeout=_EXPORT_TIMEOUT_S)


class Relay:
    """Exports the harness's requests in the order they were accepted, on one thread, from `start` until `close`."""

    def __init__(self, sink: Sink, *, queued: int = _QUEUED_REQUESTS) -> None:
        """Export to `sink`, with at most `queued` requests waiting."""
        self._sink = sink
        self._waiting: queue.Queue[Export | None] = queue.Queue(maxsize=queued)
        self._thread = threading.Thread(target=self._export, name='harness-telemetry', daemon=True)

    def start(self) -> None:
        """Begin to export."""
        self._thread.start()

    def accept(self, request: Export) -> bool:
        """Queue `request` for export.

        Returns:
            Whether it was queued. False where as many requests wait as the relay holds, and this one is dropped.
        """
        try:
            self._waiting.put_nowait(request)
        except queue.Full:
            _logger.warning("an export request of the harness's telemetry was dropped: too many wait for export")
            return False
        return True

    def close(self, timeout: float) -> None:
        """Export what is queued and stop, waiting at most `timeout` seconds. Blocking.

        Requests that are still queued after that are lost with the process.
        """
        try:
            self._waiting.put(None, timeout=timeout)
        except queue.Full:
            return
        self._thread.join(timeout)

    def _export(self) -> None:
        while (request := self._waiting.get()) is not None:
            try:
                self._sink.export(request)
            except Exception as error:  # noqa: BLE001 - a failed export never fails the harness
                # The error's text can name the endpoint and the project, so only its type is logged.
                _logger.warning("an export of the harness's telemetry failed (%s)", type(error).__name__)
