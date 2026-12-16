"""The spans of the Cloud SQL backend: one for each transaction, which says how many statements it sent."""

from __future__ import annotations

import grpc
import pytest
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.rpc import session_store_pb2
from themis.services.session_store import cloudsql
from themis.services.session_store.tests import harness


def _transaction(recorded_spans: in_memory_span_exporter.InMemorySpanExporter) -> sdk_trace.ReadableSpan:
    """The one transaction span that was recorded."""
    (span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'cloudsql.transaction']
    return span


def _counted(span: sdk_trace.ReadableSpan) -> tuple[object, object]:
    """The operation that `span` names, and the statements that it counts."""
    assert span.attributes is not None
    return span.attributes['db.operation.name'], span.attributes[cloudsql.STATEMENTS_COUNT]


def test_the_span_of_a_read_counts_the_statements_that_the_read_sent(
    served_on_cloudsql: harness.Served,
    statements_sent: list[str],
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    harness.commit(served_on_cloudsql, harness.entry(2), epoch=harness.leased(served_on_cloudsql))
    statements_sent.clear()
    recorded_spans.clear()

    harness.transcript(served_on_cloudsql)

    assert statements_sent, 'the read sent no statement'
    assert _counted(_transaction(recorded_spans)) == ('read', len(statements_sent))


def test_the_span_of_a_write_that_is_refused_counts_the_statements_sent_until_then(
    served_on_cloudsql: harness.Served,
    statements_sent: list[str],
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    epoch = harness.leased(served_on_cloudsql)
    statements_sent.clear()
    recorded_spans.clear()

    # The session is at sequence number 1, which the service finds inside the transaction.
    with pytest.raises(grpc.RpcError) as refused:
        harness.commit(served_on_cloudsql, harness.entry(2, commit_seq=7), epoch=epoch, expected_next_seq=7)

    assert harness.code_of(refused.value) is grpc.StatusCode.FAILED_PRECONDITION
    assert statements_sent, 'the write sent no statement'
    assert _counted(_transaction(recorded_spans)) == ('write', len(statements_sent))


def test_the_list_of_the_waiting_sessions_is_a_span_that_counts_its_statement(
    served_on_cloudsql: harness.Served,
    statements_sent: list[str],
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    harness.append(served_on_cloudsql, 'r-1')
    statements_sent.clear()
    recorded_spans.clear()

    served_on_cloudsql.stub.ListWaitingSessions(session_store_pb2.ListWaitingSessionsRequest(), metadata=harness.SWEEP)

    assert statements_sent, 'the list sent no statement'
    assert _counted(_transaction(recorded_spans)) == ('read', len(statements_sent))
