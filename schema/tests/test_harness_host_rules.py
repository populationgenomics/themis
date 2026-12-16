"""The rules on the messages of the worker's service for the harness, as protovalidate reads them in Python."""

from __future__ import annotations

import protovalidate
import pytest
from google.protobuf import message as message_mod

from themis.harness.rpc import harness_host_pb2

_PNG = harness_host_pb2.ToolImage(data=b'\x89PNG', mime_type='image/png')


def _violated_rules(message: message_mod.Message) -> list[str]:
    return [violation.proto.rule_id for violation in protovalidate.collect_violations(message)]


def test_a_tool_call_with_its_name_id_and_arguments_breaks_no_rule() -> None:
    request = harness_host_pb2.RunToolRequest(tool='shell', call_id='c-17', arguments='{"command":"ls"}')
    assert _violated_rules(request) == []


@pytest.mark.parametrize(
    'request_',
    [
        harness_host_pb2.RunToolRequest(tool='', call_id='c-17', arguments='{}'),
        harness_host_pb2.RunToolRequest(tool='shell', call_id='', arguments='{}'),
        harness_host_pb2.RunToolRequest(tool='shell', call_id='c-17', arguments=''),
    ],
    ids=['no-tool', 'no-call-id', 'no-arguments'],
)
def test_a_tool_call_that_leaves_a_part_out_is_rejected(request_: harness_host_pb2.RunToolRequest) -> None:
    assert _violated_rules(request_) == ['string.min_len']


@pytest.mark.parametrize(
    'event',
    [
        harness_host_pb2.RunToolResponse(output=harness_host_pb2.ToolOutput(data=b'scored 100 of 400\n')),
        harness_host_pb2.RunToolResponse(
            output=harness_host_pb2.ToolOutput(
                data=b'last line\n',
                skipped=harness_host_pb2.ToolOutput.Skipped(bytes=4096, newlines=120, ends_with_newline=True),
            )
        ),
        harness_host_pb2.RunToolResponse(
            result=harness_host_pb2.ToolResult(
                content=[harness_host_pb2.ToolContent(text='done'), harness_host_pb2.ToolContent(image=_PNG)]
            )
        ),
        harness_host_pb2.RunToolResponse(result=harness_host_pb2.ToolResult(is_error=True)),
    ],
    ids=['output', 'output-after-a-gap', 'a-result-of-text-and-an-image', 'an-error-without-content'],
)
def test_an_output_piece_or_a_result_breaks_no_rule(event: harness_host_pb2.RunToolResponse) -> None:
    assert _violated_rules(event) == []


def test_a_stream_message_that_is_neither_output_nor_a_result_is_rejected() -> None:
    assert _violated_rules(harness_host_pb2.RunToolResponse()) == ['required']


def test_a_content_block_that_is_neither_text_nor_an_image_is_rejected() -> None:
    result = harness_host_pb2.ToolResult(content=[harness_host_pb2.ToolContent()])
    assert _violated_rules(harness_host_pb2.RunToolResponse(result=result)) == ['required']


def test_a_diagnostic_without_a_severity_is_rejected() -> None:
    diagnostic = harness_host_pb2.ToolDiagnostic(message='kept the first and last 25 kB of the text')
    result = harness_host_pb2.ToolResult(diagnostics=[diagnostic])
    assert _violated_rules(harness_host_pb2.RunToolResponse(result=result)) == ['enum.not_in']


def test_an_export_that_states_neither_traces_nor_metrics_is_rejected() -> None:
    assert _violated_rules(harness_host_pb2.ExportTelemetryRequest()) == ['required']


def test_an_export_of_no_bytes_is_rejected() -> None:
    assert _violated_rules(harness_host_pb2.ExportTelemetryRequest(metrics=b'')) == ['bytes.min_len']
