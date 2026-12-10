"""What the file channel served one launch reaches a span under the names the trace is read by."""

from __future__ import annotations

import dataclasses

from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import file_channel, file_request_spans


def test_what_the_file_channel_served_a_launch_is_recorded_under_the_names_the_trace_reads(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    served = file_channel.Counts(
        requests=2267,
        not_found=24,
        refused=3,
        failed=1,
        reader_left=812,
        stalled=2,
        send_failed=4,
        size=48_000_000,
        pieces=2410,
        duration=12.5,
        storage_duration=9.25,
        storage_longest=0.75,
        send_duration=1.5,
        send_longest=0.125,
    )

    with trace.get_tracer(__name__).start_as_current_span(file_request_spans.SPAN_NAME) as span:
        file_request_spans.record(span, served)

    (finished,) = recorded_spans.get_finished_spans()
    assert finished.name == 'sandbox.file_requests'
    recorded = finished.attributes or {}
    assert recorded == {
        'themis.sandbox.file_requests.count': 2267,
        'themis.sandbox.file_requests.not_found.count': 24,
        'themis.sandbox.file_requests.refused.count': 3,
        'themis.sandbox.file_requests.failed.count': 1,
        'themis.sandbox.file_requests.size': 48_000_000,
        'themis.sandbox.file_requests.duration': 12.5,
        'themis.sandbox.file_requests.pieces.count': 2410,
        'themis.sandbox.file_requests.storage.duration': 9.25,
        'themis.sandbox.file_requests.storage.longest.duration': 0.75,
        'themis.sandbox.file_requests.send.duration': 1.5,
        'themis.sandbox.file_requests.send.longest.duration': 0.125,
        'themis.sandbox.file_requests.reader_left.count': 812,
        'themis.sandbox.file_requests.stalled.count': 2,
        'themis.sandbox.file_requests.send_failed.count': 4,
    }
    # One attribute for each field: a field of `Counts` that is not recorded fails here.
    assert len(recorded) == len(dataclasses.fields(file_channel.Counts))
