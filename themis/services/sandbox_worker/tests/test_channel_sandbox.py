"""The sandbox of the agent's commands: each launch carries the token of the span it started under.

postern's part of a launch is done on this machine (`local_launch.LocalSandbox`): a launch's listener is on this
machine's loopback, its hand-over goes to the launches of a file channel as the file channel's process gives it to
them (`launch_serving.Launches`), and a launch's program is a function of the test that reads from the launch's
port. So the token and the span that is recorded from it are the worker's and the process's own code, in one
process, and the tests run wherever the suite does. That postern opens the port in a real guest and hands it to
the real process is `test_session_integration.py`'s to show.
"""

from __future__ import annotations

import contextlib
import dataclasses
import http.client
import pathlib
from collections.abc import Callable, Iterator

import postern
import pytest
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward

from themis.services.sandbox_worker import (
    channel_sandbox,
    file_channel,
    file_request_spans,
    guest_launch,
    launch_serving,
    tool_tracing,
)
from themis.services.sandbox_worker.guest import sql
from themis.services.sandbox_worker.tests import local_launch, served_files

_WAIT_S = 10  # a launch that was not served, or a span that was not recorded, fails a test and never hangs the suite
_NAME = '/data/f-7/s-712/s-712.cram'
_DATA = bytes(range(256)) * 64

Program = Callable[[list[str], int], postern.ProcResult]


@dataclasses.dataclass(frozen=True)
class _Handler:
    """What stands in for the file channel's process: the launches of a channel, and their spans' ends."""

    launches: launch_serving.Launches
    spans_ended: local_launch.SpansEnded


@pytest.fixture
def handler() -> Iterator[_Handler]:
    with served_files.channel_over({_NAME: _DATA}) as (channel, _):
        launches, spans_ended = local_launch.launches_of(channel)
        try:
            yield _Handler(launches, spans_ended)
        finally:
            launches.close()


def _read(port: int, requests: int) -> None:
    """Read ten bytes of the file `requests` times, on one connection to `port`."""
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=_WAIT_S)) as connection:
        for _ in range(requests):
            connection.request('GET', _NAME, headers={'Range': 'bytes=0-9'})
            response = connection.getresponse()
            assert (response.status, response.read()) == (206, _DATA[:10])


def _reads(requests: int) -> Program:
    """A launch's program that makes `requests` reads and exits 0."""

    def program(argv: list[str], port: int) -> postern.ProcResult:
        del argv
        _read(port, requests)
        return postern.ProcResult(returncode=0, stdout='read', stderr='')

    return program


def _launch(sandbox: channel_sandbox.ChannelSandbox, argv: list[str]) -> guest_launch.Ended:
    """One launch through `sandbox` as the worker makes one for a tool call, read to its end."""
    guest = guest_launch.Guest(sandbox, gate=None)
    with guest.launched(argv, timeout=_WAIT_S, cancel=guest_launch.Cancel()) as running:
        for _ in running.stdout():
            pass
        return running.end()


def _named(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, name: str
) -> tuple[sdk_trace.ReadableSpan, ...]:
    return tuple(span for span in recorded_spans.get_finished_spans() if span.name == name)


def _counted(span: sdk_trace.ReadableSpan) -> tuple[object, object]:
    """The requests and the bytes that `span` says its launch was served."""
    attributes = span.attributes or {}
    return attributes[file_request_spans.FILE_REQUESTS_COUNT], attributes[file_request_spans.FILE_REQUESTS_SIZE]


def _file_request_keys(span: sdk_trace.ReadableSpan) -> list[str]:
    return [key for key in span.attributes or {} if key.startswith('themis.sandbox.file_requests.')]


def test_the_forward_is_of_the_port_the_guest_reads_at_and_postern_takes_it(tmp_path: pathlib.Path) -> None:
    target = channel_sandbox.port_forward(tmp_path / 'control.sock')
    assert target == forward.PortForward(file_channel.GUEST_PORT, tmp_path / 'control.sock')
    # The guest's helper states the port for itself, since no guest module imports the worker's.
    assert sql.FILES_PORT == file_channel.GUEST_PORT
    # A sandbox refuses a forward it cannot use when it is built.
    postern.Sandbox(postern.SandboxProfile(workspace=tmp_path / 'workspace'), forwards=[target]).close()


def test_a_launch_is_given_the_token_of_the_span_in_progress_where_it_starts(
    handler: _Handler, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    del recorded_spans  # installs the tracer provider, without which a span has no context to name
    local = local_launch.LocalSandbox(handler.launches, _reads(0))
    sandbox = channel_sandbox.ChannelSandbox(local)

    with tool_tracing.step('sandbox.launch') as launch:
        result = sandbox.run(['a-program', 'its-argument'], timeout=_WAIT_S)

    assert (result.returncode, result.stdout) == (0, 'read')
    assert local.launches == [['a-program', 'its-argument']]
    (token,) = local.tokens
    context = launch.get_span_context()
    stated = (context.trace_id, context.span_id, context.trace_flags)
    assert token == b'themis-launch-1 00-%032x-%016x-%02x' % stated


def test_a_launch_with_no_span_in_progress_is_given_the_untraced_token(handler: _Handler) -> None:
    local = local_launch.LocalSandbox(handler.launches, _reads(0))

    channel_sandbox.ChannelSandbox(local).run(['a-program'], timeout=_WAIT_S)

    assert local.tokens == [b'themis-launch-1 untraced']


def test_a_started_launch_is_given_the_token_of_the_span_in_progress_where_it_starts(
    handler: _Handler, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    del recorded_spans  # installs the tracer provider, without which a span has no context to name
    local = local_launch.LocalSandbox(handler.launches, _reads(0))
    sandbox = channel_sandbox.ChannelSandbox(local)

    with tool_tracing.step('sandbox.launch') as launch:
        process = sandbox.start(['a-program', 'its-argument'])
    status = process.wait()
    process.close()

    assert status == 0
    assert local.launches == [['a-program', 'its-argument']]
    (token,) = local.tokens
    context = launch.get_span_context()
    stated = (context.trace_id, context.span_id, context.trace_flags)
    assert token == b'themis-launch-1 00-%032x-%016x-%02x' % stated


def test_a_started_launch_with_no_span_in_progress_is_given_the_untraced_token(handler: _Handler) -> None:
    local = local_launch.LocalSandbox(handler.launches, _reads(0))

    process = channel_sandbox.ChannelSandbox(local).start(['a-program'])
    process.wait()
    process.close()

    assert local.tokens == [b'themis-launch-1 untraced']


def test_what_a_launch_was_served_is_a_span_under_the_launchs_own_which_carries_none_of_it(
    handler: _Handler, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    local = local_launch.LocalSandbox(handler.launches, _reads(3))

    _launch(channel_sandbox.ChannelSandbox(local), ['a-program'])
    handler.spans_ended.wait(_WAIT_S)

    (launch,) = _named(recorded_spans, 'sandbox.launch')
    (served,) = _named(recorded_spans, 'sandbox.file_requests')
    assert launch.context is not None
    assert served.context is not None
    assert served.parent is not None
    assert (served.parent.trace_id, served.parent.span_id) == (launch.context.trace_id, launch.context.span_id)
    # The parent is a span of another process to the handler, which is what the token says of it.
    assert served.parent.is_remote
    assert served.context.trace_id == launch.context.trace_id
    assert _counted(served) == (3, 30)
    assert _file_request_keys(launch) == []


@pytest.mark.parametrize(
    'outcome',
    [
        postern.ProcResult(returncode=0, stdout='ok', stderr=''),
        postern.ProcResult(returncode=137, stdout='', stderr='Killed\n'),
    ],
    ids=['a launch that replied', 'a launch that died'],
)
def test_each_launchs_span_has_a_child_of_what_that_launch_alone_was_served_however_it_ended(
    handler: _Handler,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    outcome: postern.ProcResult,
) -> None:
    # However the launch ended: a command that died after its reads is the one whose reads are asked about.
    reads = iter((3, 1))

    def program(argv: list[str], port: int) -> postern.ProcResult:
        del argv
        _read(port, next(reads))
        return outcome

    sandbox = channel_sandbox.ChannelSandbox(local_launch.LocalSandbox(handler.launches, program))

    for _ in range(2):
        assert _launch(sandbox, ['a-program']).returncode == outcome.returncode
        handler.spans_ended.wait(_WAIT_S)

    launches = sorted(_named(recorded_spans, 'sandbox.launch'), key=lambda span: span.start_time or 0)
    served = {
        span.parent.span_id: _counted(span)
        for span in _named(recorded_spans, 'sandbox.file_requests')
        if span.parent is not None
    }
    # The counts are of one launch alone: the next one starts from nothing.
    assert [served[span.context.span_id] for span in launches if span.context is not None] == [(3, 30), (1, 10)]


def _read_and_fail(running: guest_launch.Running) -> None:
    """Read a launch to its end as a reader that fails then.

    Raises:
        RuntimeError: Always, once the launch's stdout has ended.
    """
    for _ in running.stdout():
        pass
    raise RuntimeError('the reader failed')


def test_a_launch_whose_reader_failed_still_has_what_it_was_served_under_its_span(
    handler: _Handler, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    local = local_launch.LocalSandbox(handler.launches, _reads(3))
    guest = guest_launch.Guest(channel_sandbox.ChannelSandbox(local), gate=None)

    with (
        pytest.raises(RuntimeError, match='the reader failed'),
        guest.launched(['a-program'], timeout=_WAIT_S, cancel=guest_launch.Cancel()) as running,
    ):
        _read_and_fail(running)
    handler.spans_ended.wait(_WAIT_S)

    (launch,) = _named(recorded_spans, 'sandbox.launch')
    (served,) = _named(recorded_spans, 'sandbox.file_requests')
    assert launch.context is not None
    assert served.parent is not None
    assert served.parent.span_id == launch.context.span_id
    assert _counted(served) == (3, 30)


def test_a_launch_that_handed_nothing_over_leaves_no_span_of_file_requests(
    handler: _Handler, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    def never_set_up(argv: list[str], port: int) -> postern.ProcResult:
        del argv, port
        return postern.ProcResult(returncode=1, stdout='', stderr='bwrap: setting up uid map: Permission denied')

    # A guest that bubblewrap could not set up: postern hands nothing over, and the launch still runs to its end.
    local = local_launch.LocalSandbox(handler.launches, never_set_up)
    local.hands_over = False

    ended = _launch(channel_sandbox.ChannelSandbox(local), ['a-program'])
    # Closed, so every launch that was handed over has ended and its span is recorded: there was none.
    handler.launches.close()

    # The launch's own end is what tells how it ended, as for a launch without the port.
    assert ended.returncode == 1
    (launch,) = _named(recorded_spans, 'sandbox.launch')
    assert launch.status.status_code is trace.StatusCode.ERROR
    assert _file_request_keys(launch) == []
    assert _named(recorded_spans, 'sandbox.file_requests') == ()


def test_the_sandbox_gives_the_workspace_of_what_it_launches_through_and_closes_it(
    handler: _Handler, tmp_path: pathlib.Path
) -> None:
    local = local_launch.LocalSandbox(handler.launches, _reads(0), workspace=tmp_path)
    sandbox = channel_sandbox.ChannelSandbox(local)

    assert sandbox.workspace == tmp_path
    sandbox.close()

    assert local.closed
