"""The harness's telemetry on its way out: the worker's resource on each request, and the export on its own thread."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from typing import override

import pytest
from google.protobuf import message
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from opentelemetry.proto.common.v1 import common_pb2
from opentelemetry.proto.metrics.v1 import metrics_pb2
from opentelemetry.proto.resource.v1 import resource_pb2
from opentelemetry.proto.trace.v1 import trace_pb2

from themis.services.sandbox_worker import telemetry_relay

# How long a wait for the relay's thread lasts before it fails the test.
_WAIT_S = 10.0
_SCHEMA = 'https://opentelemetry.io/schemas/1.30.0'
_OWN = telemetry_relay.resource({'gcp.project_id': 'the-deployments-project', 'service.name': 'themis-harness'})
# What a harness with a fault states: another project, an attribute that the worker's resource does not have, and
# a count of dropped attributes.
_ANOTHER = resource_pb2.Resource(
    attributes=telemetry_relay.resource(
        {'gcp.project_id': 'another-project', 'host.name': 'a-host-of-its-own', 'service.name': 'a-name-of-its-own'}
    ).attributes,
    dropped_attributes_count=3,
)
_A_THIRD = telemetry_relay.resource({'gcp.project_id': 'a-third-project'})


def _spans(name: str) -> trace_pb2.ScopeSpans:
    """The spans of one scope, which states a schema of its own."""
    span = trace_pb2.Span(name=name, trace_id=b'\x01' * 16, span_id=b'\x02' * 8)
    return trace_pb2.ScopeSpans(scope=common_pb2.InstrumentationScope(name='pi'), spans=[span], schema_url=_SCHEMA)


def _metrics(name: str) -> metrics_pb2.ScopeMetrics:
    """The metrics of one scope, which states a schema of its own."""
    point = metrics_pb2.NumberDataPoint(as_int=41, time_unix_nano=1_900_000_000_000_000_000)
    metric = metrics_pb2.Metric(name=name, sum=metrics_pb2.Sum(data_points=[point]))
    return metrics_pb2.ScopeMetrics(
        scope=common_pb2.InstrumentationScope(name='pi-ai'), metrics=[metric], schema_url=_SCHEMA
    )


def _traced(name: str) -> trace_service_pb2.ExportTraceServiceRequest:
    """A trace export request with one span of the name `name`, under the worker's resource."""
    entry = trace_pb2.ResourceSpans(resource=_OWN, scope_spans=[_spans(name)])
    return trace_service_pb2.ExportTraceServiceRequest(resource_spans=[entry])


def test_a_resource_holds_its_attributes_as_strings_in_the_order_of_their_names() -> None:
    built = telemetry_relay.resource({'service.name': 'themis-harness', 'gcp.project_id': 'the-deployments-project'})

    assert built == resource_pb2.Resource(
        attributes=[
            common_pb2.KeyValue(
                key='gcp.project_id', value=common_pb2.AnyValue(string_value='the-deployments-project')
            ),
            common_pb2.KeyValue(key='service.name', value=common_pb2.AnyValue(string_value='themis-harness')),
        ]
    )


def test_every_entry_of_a_trace_request_gets_the_workers_resource_and_no_schema_of_the_harnesss() -> None:
    sent = trace_service_pb2.ExportTraceServiceRequest(
        resource_spans=[
            trace_pb2.ResourceSpans(resource=_ANOTHER, scope_spans=[_spans('model request')], schema_url=_SCHEMA),
            trace_pb2.ResourceSpans(resource=_A_THIRD, scope_spans=[_spans('tool call')], schema_url=_SCHEMA),
        ]
    )

    rewritten = telemetry_relay.rewritten_traces(sent.SerializeToString(), _OWN)

    # The spans, and the schema that each scope states for them, are as the harness sent them.
    assert rewritten == trace_service_pb2.ExportTraceServiceRequest(
        resource_spans=[
            trace_pb2.ResourceSpans(resource=_OWN, scope_spans=[_spans('model request')], schema_url=''),
            trace_pb2.ResourceSpans(resource=_OWN, scope_spans=[_spans('tool call')], schema_url=''),
        ]
    )


def test_every_entry_of_a_metrics_request_gets_the_workers_resource_and_no_schema_of_the_harnesss() -> None:
    sent = metrics_service_pb2.ExportMetricsServiceRequest(
        resource_metrics=[
            metrics_pb2.ResourceMetrics(resource=_ANOTHER, scope_metrics=[_metrics('tokens')], schema_url=_SCHEMA),
            metrics_pb2.ResourceMetrics(resource=_A_THIRD, scope_metrics=[_metrics('requests')], schema_url=_SCHEMA),
        ]
    )

    rewritten = telemetry_relay.rewritten_metrics(sent.SerializeToString(), _OWN)

    assert rewritten == metrics_service_pb2.ExportMetricsServiceRequest(
        resource_metrics=[
            metrics_pb2.ResourceMetrics(resource=_OWN, scope_metrics=[_metrics('tokens')], schema_url=''),
            metrics_pb2.ResourceMetrics(resource=_OWN, scope_metrics=[_metrics('requests')], schema_url=''),
        ]
    )


_REWRITES = [telemetry_relay.rewritten_traces, telemetry_relay.rewritten_metrics]


@pytest.mark.parametrize('rewritten', _REWRITES)
def test_a_request_over_the_size_bound_is_refused_as_too_large(
    rewritten: Callable[[bytes, resource_pb2.Resource], message.Message],
) -> None:
    oversized = b'\x00' * (telemetry_relay.MAX_REQUEST_BYTES + 1)

    with pytest.raises(telemetry_relay.TooLargeError):
        rewritten(oversized, _OWN)


@pytest.mark.parametrize('rewritten', _REWRITES)
def test_bytes_that_are_no_export_request_are_refused_as_undecodable(
    rewritten: Callable[[bytes, resource_pb2.Resource], message.Message],
) -> None:
    # A length-delimited field that says it holds five bytes, with three behind it.
    cut_short = b'\x0a\x05abc'

    with pytest.raises(telemetry_relay.UndecodableError):
        rewritten(cut_short, _OWN)


class _Sink(telemetry_relay.Sink):
    """A sink that keeps what it is given, and that a test can hold inside an export or make fail.

    Attributes:
        exported: The requests of the exports that came through, in order.
        entered: Released once for every export that began.
        held: While clear, an export that began does not return.
        failing: The error that the next export raises, once.
    """

    def __init__(self) -> None:
        self.exported: queue.Queue[telemetry_relay.Export] = queue.Queue()
        self.entered = threading.Semaphore(0)
        self.held = threading.Event()
        self.held.set()
        self.failing: Exception | None = None

    @override
    def export(self, request: telemetry_relay.Export) -> None:
        self.entered.release()
        if not self.held.wait(_WAIT_S):
            raise AssertionError('an export was held, and the test never let it go')
        if self.failing is not None:
            error, self.failing = self.failing, None
            raise error
        self.exported.put(request)


def _drained(sink: _Sink) -> list[telemetry_relay.Export]:
    """What the sink was given so far, without a wait."""
    requests: list[telemetry_relay.Export] = []
    while not sink.exported.empty():
        requests.append(sink.exported.get_nowait())
    return requests


def test_accepted_requests_reach_the_sink_in_the_order_they_were_accepted() -> None:
    sink = _Sink()
    relay = telemetry_relay.Relay(sink)
    relay.start()

    accepted = [relay.accept(_traced('first')), relay.accept(_traced('second')), relay.accept(_traced('third'))]

    reached = [
        sink.exported.get(timeout=_WAIT_S),
        sink.exported.get(timeout=_WAIT_S),
        sink.exported.get(timeout=_WAIT_S),
    ]
    assert accepted == [True, True, True]
    assert reached == [_traced('first'), _traced('second'), _traced('third')]
    relay.close(_WAIT_S)


def test_a_request_that_finds_the_queue_full_is_dropped_and_reported_as_not_accepted() -> None:
    sink = _Sink()
    sink.held.clear()
    relay = telemetry_relay.Relay(sink, queued=1)
    relay.start()
    relay.accept(_traced('in the export'))
    assert sink.entered.acquire(timeout=_WAIT_S)
    relay.accept(_traced('waiting'))

    accepted = relay.accept(_traced('one too many'))

    sink.held.set()
    relay.close(_WAIT_S)
    assert accepted is False
    assert _drained(sink) == [_traced('in the export'), _traced('waiting')]


def test_an_export_that_fails_is_logged_without_the_errors_text_and_the_next_one_goes_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = _Sink()
    sink.failing = RuntimeError('the endpoint at 10.4.0.7 refused project the-deployments-project')
    relay = telemetry_relay.Relay(sink)
    relay.start()

    with caplog.at_level(logging.WARNING):
        relay.accept(_traced('refused'))
        relay.accept(_traced('after the failure'))
        reached = sink.exported.get(timeout=_WAIT_S)

    assert reached == _traced('after the failure')
    assert 'RuntimeError' in caplog.text
    assert '10.4.0.7' not in caplog.text
    relay.close(_WAIT_S)


def test_close_returns_once_what_was_queued_has_been_exported() -> None:
    sink = _Sink()
    sink.held.clear()
    relay = telemetry_relay.Relay(sink)
    relay.start()
    relay.accept(_traced('in the export'))
    assert sink.entered.acquire(timeout=_WAIT_S)
    relay.accept(_traced('queued'))
    closing = threading.Thread(target=relay.close, args=(_WAIT_S,), daemon=True)
    closing.start()

    sink.held.set()
    closing.join(_WAIT_S)

    assert not closing.is_alive()
    assert _drained(sink) == [_traced('in the export'), _traced('queued')]


def test_close_gives_up_on_an_export_that_does_not_return_within_its_timeout() -> None:
    sink = _Sink()
    sink.held.clear()
    relay = telemetry_relay.Relay(sink)
    relay.start()
    relay.accept(_traced('never returns'))
    assert sink.entered.acquire(timeout=_WAIT_S)
    closing = threading.Thread(target=relay.close, args=(0.05,), daemon=True)
    closing.start()

    closing.join(_WAIT_S)

    assert not closing.is_alive()
    sink.held.set()
