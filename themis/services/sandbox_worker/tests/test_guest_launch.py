"""One launch that serves the agent: the request that cancels it, its deadline, its end, and its span.

The guest is a `launch_fakes.FakeProcess`, which prints what a test gives it and runs until it is killed where a
test says so. The gate is the real one, over an auth service that answers what a test tells it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import override

import grpc
import postern
import pytest
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import guest_launch, launch_gate, session_scope, tool_tracing
from themis.services.sandbox_worker.tests import dataset_fakes, launch_fakes

_WAIT_S = 10  # a kill that never came fails a test and never hangs the suite
_FAR_DEADLINE_S = 600
# A deadline that has passed as soon as the launch is made. The test then waits for the kill itself.
_PASSED_DEADLINE_S = 0.001
_ARGV = ['a-program', 'its-argument']
_SECRET = 'variant c.1A>G in the workspace'


def test_a_request_to_cancel_calls_each_watcher_once() -> None:
    cancel = guest_launch.Cancel()
    called: list[str] = []
    cancel.watch(lambda: called.append('first'))
    cancel.watch(lambda: called.append('second'))

    cancel.set()
    cancel.set()

    assert called == ['first', 'second']
    assert cancel.is_set


def test_a_request_that_was_not_made_calls_no_watcher() -> None:
    cancel = guest_launch.Cancel()
    called: list[str] = []
    cancel.watch(lambda: called.append('watcher'))

    assert called == []
    assert not cancel.is_set


def test_a_watcher_of_a_request_that_was_made_already_is_called_at_once() -> None:
    cancel = guest_launch.Cancel()
    cancel.set()
    called: list[str] = []

    cancel.watch(lambda: called.append('late'))

    assert called == ['late']


def test_a_watcher_that_stopped_watching_is_not_called() -> None:
    cancel = guest_launch.Cancel()
    called: list[str] = []

    def gone() -> None:
        called.append('gone')

    cancel.watch(gone)
    cancel.watch(lambda: called.append('stays'))
    cancel.unwatch(gone)

    cancel.set()

    assert called == ['stays']


def test_stopping_a_watcher_that_is_not_there_changes_nothing() -> None:
    cancel = guest_launch.Cancel()
    called: list[str] = []
    cancel.watch(lambda: called.append('stays'))

    cancel.unwatch(lambda: called.append('never watched'))
    cancel.set()

    assert called == ['stays']


def test_a_launchs_stdout_passes_through_as_it_was_written_and_its_stderr_is_kept() -> None:
    process = launch_fakes.FakeProcess(
        [('stdout', b'one\n'), ('stderr', b'[shell] started\n'), ('stdout', b'tw'), ('stdout', b'o\n')]
    )
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    printed = list(launch.stdout())
    ended = launch.end()

    assert printed == [b'one\n', b'tw', b'o\n']
    assert ended == guest_launch.Ended(returncode=0, stderr='[shell] started\n', timed_out=False, cancelled=False)


def test_a_launch_counts_the_bytes_of_both_streams_as_printed() -> None:
    process = launch_fakes.FakeProcess([('stdout', 'aé漢😀'.encode()), ('stderr', 'ü'.encode())])
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    list(launch.stdout())
    launch.end()

    assert launch.printed == 10 + 2


def test_the_stderr_that_is_kept_is_the_start_of_what_was_written_and_is_bounded() -> None:
    written = b'[shell] started\n' + b'e' * 1_000_000
    process = launch_fakes.FakeProcess([('stderr', written[:40_000]), ('stderr', written[40_000:])])
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    list(launch.stdout())
    ended = launch.end()

    assert written.decode().startswith(ended.stderr)
    assert 40_000 < len(ended.stderr) < 100_000


def test_stderr_that_is_not_utf8_is_kept_with_the_bytes_replaced() -> None:
    process = launch_fakes.FakeProcess([('stderr', b'a\xffb')])
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    list(launch.stdout())

    assert launch.end().stderr == 'a�b'


def test_a_launch_that_outlasts_its_deadline_is_killed_and_ends_as_timed_out() -> None:
    process = launch_fakes.FakeProcess([('stdout', b'progress\n')], returncode=None)
    launch = guest_launch.Launch(process, timeout=_PASSED_DEADLINE_S, cancel=guest_launch.Cancel())

    printed = list(launch.stdout())
    ended = launch.end()

    assert printed == [b'progress\n']
    assert process.kills == 1
    assert ended == guest_launch.Ended(returncode=launch_fakes.KILLED, stderr='', timed_out=True, cancelled=False)


def test_a_request_to_cancel_kills_the_launch_which_ends_as_cancelled() -> None:
    process = launch_fakes.FakeProcess([('stdout', b'progress\n')], returncode=None)
    cancel = guest_launch.Cancel()
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=cancel)
    stdout = launch.stdout()

    first = next(stdout)
    cancel.set()
    rest = list(stdout)
    ended = launch.end()

    assert (first, rest) == (b'progress\n', [])
    assert process.kills == 1
    assert ended == guest_launch.Ended(returncode=launch_fakes.KILLED, stderr='', timed_out=False, cancelled=True)


def test_a_launch_made_after_the_request_to_cancel_is_killed_at_once() -> None:
    process = launch_fakes.FakeProcess(returncode=None)
    cancel = guest_launch.Cancel()
    cancel.set()

    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=cancel)

    assert process.kills == 1
    assert launch.end().cancelled


def test_a_launch_that_had_exited_zero_when_its_deadline_came_is_not_timed_out() -> None:
    process = launch_fakes.FakeProcess([('stdout', b'done\n')], returncode=0)
    launch = guest_launch.Launch(process, timeout=_PASSED_DEADLINE_S, cancel=guest_launch.Cancel())
    assert process.killed.wait(_WAIT_S), 'the deadline did not come'

    ended = launch.end()

    assert ended == guest_launch.Ended(returncode=0, stderr='', timed_out=False, cancelled=False)


def test_a_launch_that_had_exited_zero_when_the_request_to_cancel_came_is_not_cancelled() -> None:
    process = launch_fakes.FakeProcess([('stdout', b'done\n')], returncode=0)
    cancel = guest_launch.Cancel()
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=cancel)
    cancel.set()

    ended = launch.end()

    assert process.kills == 1
    assert ended == guest_launch.Ended(returncode=0, stderr='', timed_out=False, cancelled=False)


def test_a_launch_killed_at_its_deadline_and_then_cancelled_ends_as_timed_out_alone() -> None:
    process = launch_fakes.FakeProcess(returncode=None)
    cancel = guest_launch.Cancel()
    launch = guest_launch.Launch(process, timeout=_PASSED_DEADLINE_S, cancel=cancel)
    assert process.killed.wait(_WAIT_S), 'the deadline did not come'
    cancel.set()

    ended = launch.end()

    assert (ended.timed_out, ended.cancelled) == (True, False)


def test_a_launch_that_its_reader_killed_is_neither_timed_out_nor_cancelled() -> None:
    process = launch_fakes.FakeProcess(returncode=None)
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    launch.kill()
    ended = launch.end()

    assert ended == guest_launch.Ended(returncode=launch_fakes.KILLED, stderr='', timed_out=False, cancelled=False)


def test_the_end_of_a_launch_gives_the_status_of_its_exit_and_closes_its_process() -> None:
    process = launch_fakes.FakeProcess(returncode=3)
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel())

    ended = launch.end()

    assert ended.returncode == 3
    assert process.closed


def test_a_request_to_cancel_that_comes_after_the_end_of_a_launch_kills_nothing() -> None:
    process = launch_fakes.FakeProcess(returncode=0)
    cancel = guest_launch.Cancel()
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=cancel)
    launch.end()

    cancel.set()

    assert process.kills == 0


def test_the_end_of_a_launch_disarms_its_deadline() -> None:
    before = set(threading.enumerate())
    launch = guest_launch.Launch(
        launch_fakes.FakeProcess(returncode=0), timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()
    )
    (deadline,) = [thread for thread in set(threading.enumerate()) - before if isinstance(thread, threading.Timer)]

    launch.end()

    # A timer that is still armed keeps its thread until the deadline, far past this wait.
    deadline.join(_WAIT_S)
    assert not deadline.is_alive()


class _Reaped(launch_fakes.FakeProcess):
    """A process whose exit status something else took, as postern says of one that was reaped elsewhere."""

    @override
    def wait(self, timeout: float | None = None) -> int:
        del timeout
        raise ChildProcessError('reaped by something else in this process')

    @override
    def close(self) -> None:
        self.closed = True


def test_a_launch_whose_exit_cannot_be_waited_for_is_closed_all_the_same() -> None:
    process = _Reaped()
    cancel = guest_launch.Cancel()
    launch = guest_launch.Launch(process, timeout=_FAR_DEADLINE_S, cancel=cancel)

    with pytest.raises(ChildProcessError):
        launch.end()
    cancel.set()

    assert process.closed
    assert process.kills == 0


@pytest.mark.parametrize(
    ('ended', 'result'),
    [
        (
            guest_launch.Ended(returncode=3, stderr='oops', timed_out=False, cancelled=False),
            postern.ProcResult(3, 'printed', 'oops', timed_out=False, truncated=False),
        ),
        # postern reports a launch that it killed at the deadline with the status 124.
        (
            guest_launch.Ended(returncode=launch_fakes.KILLED, stderr='oops', timed_out=True, cancelled=False),
            postern.ProcResult(124, 'printed', 'oops', timed_out=True, truncated=False),
        ),
    ],
    ids=['exited', 'timed out'],
)
def test_an_ended_launch_reads_as_postern_reports_a_launch_it_read_whole(
    ended: guest_launch.Ended, result: postern.ProcResult
) -> None:
    assert ended.as_result('printed') == result


def test_an_ended_launch_whose_stdout_was_cut_reads_as_truncated() -> None:
    ended = guest_launch.Ended(returncode=0, stderr='', timed_out=False, cancelled=False)

    assert ended.as_result('prin', truncated=True) == postern.ProcResult(0, 'prin', '', truncated=True)


@pytest.fixture
def auth() -> dataset_fakes.AuthService:
    return dataset_fakes.AuthService(harness.family_session('f-7'))


@pytest.fixture
def gate(auth: dataset_fakes.AuthService) -> Iterator[launch_gate.LaunchGate]:
    """The gate of an execution whose guest can read files, over an auth service that resolves the session."""
    with dataset_fakes.serving_auth(auth) as channel:
        yield launch_gate.LaunchGate(session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN))


def _named(recorded: in_memory_span_exporter.InMemorySpanExporter, name: str) -> sdk_trace.ReadableSpan:
    (span,) = (span for span in recorded.get_finished_spans() if span.name == name)
    return span


def _shown(recorded: in_memory_span_exporter.InMemorySpanExporter) -> str:
    """Everything a reader of the trace is shown of the spans that ended."""
    return repr(
        [
            (span.name, dict(span.attributes or {}), span.status.description, span.events)
            for span in recorded.get_finished_spans()
        ]
    )


def test_a_launch_is_a_span_with_its_exit_status_and_the_size_of_what_it_printed(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    process = launch_fakes.FakeProcess([('stdout', f'{_SECRET}\n'.encode()), ('stderr', b'[shell] started\n')])
    starter = launch_fakes.FakeStarter(process)
    guest = guest_launch.Guest(starter, gate=None)

    with guest.launched([*_ARGV, _SECRET], timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        printed = list(running.stdout())
        ended = running.end()

    assert printed == [f'{_SECRET}\n'.encode()]
    assert ended == guest_launch.Ended(returncode=0, stderr='[shell] started\n', timed_out=False, cancelled=False)
    assert starter.started == [[*_ARGV, _SECRET]]
    assert process.kills == 0
    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox.launch'
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.attributes == {'process.exit.code': 0, 'themis.sandbox.launch.output.size': 32 + 16}
    assert _SECRET not in _shown(recorded_spans)


def test_the_launchs_span_is_the_span_in_progress_where_the_launch_starts_and_a_child_of_the_one_around_it(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    starter = launch_fakes.FakeStarter(launch_fakes.FakeProcess())
    guest = guest_launch.Guest(starter, gate=None)

    with (
        tool_tracing.step('sandbox.around'),
        guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running,
    ):
        inside = trace.get_current_span().get_span_context()
        running.end()

    launch, around = _named(recorded_spans, 'sandbox.launch'), _named(recorded_spans, 'sandbox.around')
    assert launch.context is not None
    assert around.context is not None
    assert [started.span_id for started in starter.spans] == [launch.context.span_id]
    assert inside.span_id == launch.context.span_id
    assert launch.parent is not None
    assert launch.parent.span_id == around.context.span_id


def test_the_gate_is_checked_before_the_launch_starts(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    gate: launch_gate.LaunchGate,
    auth: dataset_fakes.AuthService,
) -> None:
    starter = launch_fakes.FakeStarter(launch_fakes.FakeProcess())
    guest = guest_launch.Guest(starter, gate=gate)

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        running.end()

    assert auth.calls == 1
    assert starter.started == [_ARGV]
    check, launch = _named(recorded_spans, 'sandbox.launch_gate'), _named(recorded_spans, 'sandbox.launch')
    assert check.end_time is not None
    assert launch.start_time is not None
    assert check.end_time <= launch.start_time


def test_a_gate_that_does_not_pass_starts_no_launch(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    gate: launch_gate.LaunchGate,
    auth: dataset_fakes.AuthService,
) -> None:
    auth.answer = grpc.StatusCode.PERMISSION_DENIED
    starter = launch_fakes.FakeStarter()
    guest = guest_launch.Guest(starter, gate=gate)

    with (
        pytest.raises(launch_gate.SessionNoLongerResolvesError),
        guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()),
    ):
        pytest.fail('the block of a launch that the gate refused was entered')

    assert starter.started == []
    assert [span.name for span in recorded_spans.get_finished_spans()] == ['sandbox.launch_gate']


def test_a_launch_that_was_cancelled_before_it_started_starts_nothing() -> None:
    starter = launch_fakes.FakeStarter()
    guest = guest_launch.Guest(starter, gate=None)
    cancel = guest_launch.Cancel()
    cancel.set()

    with (
        pytest.raises(guest_launch.NotLaunchedError),
        guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=cancel),
    ):
        pytest.fail('the block of a launch that was cancelled before its start was entered')

    assert starter.started == []


def test_a_guest_without_a_gate_asks_nobody_before_a_launch(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, auth: dataset_fakes.AuthService
) -> None:
    guest = guest_launch.Guest(launch_fakes.FakeStarter(launch_fakes.FakeProcess()), gate=None)

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        running.end()

    assert auth.calls == 0
    assert [span.name for span in recorded_spans.get_finished_spans()] == ['sandbox.launch']


def test_a_launch_killed_at_its_deadline_marks_its_span_timed_out(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    process = launch_fakes.FakeProcess([('stdout', b'progress\n')], returncode=None)
    guest = guest_launch.Guest(launch_fakes.FakeStarter(process), gate=None)

    with guest.launched(_ARGV, timeout=_PASSED_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        list(running.stdout())
        ended = running.end()

    assert ended.timed_out
    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'process.exit.code': launch_fakes.KILLED,
        'themis.sandbox.launch.output.size': 9,
        'error.type': 'timed_out',
    }


def test_a_launch_killed_on_a_request_to_cancel_marks_its_span_cancelled(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    guest = guest_launch.Guest(launch_fakes.FakeStarter(launch_fakes.FakeProcess(returncode=None)), gate=None)
    cancel = guest_launch.Cancel()

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=cancel) as running:
        cancel.set()
        ended = running.end()

    assert ended.cancelled
    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'process.exit.code': launch_fakes.KILLED,
        'themis.sandbox.launch.output.size': 0,
        'error.type': 'cancelled',
    }


def test_a_launch_whose_reader_stopped_at_its_bound_marks_its_span_as_truncated_output(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    process = launch_fakes.FakeProcess([('stdout', b'x' * 9)], returncode=None)
    guest = guest_launch.Guest(launch_fakes.FakeStarter(process), gate=None)

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        first = next(running.stdout())
        running.kill()
        ended = running.end(truncated=True)

    assert first == b'x' * 9
    assert (ended.timed_out, ended.cancelled) == (False, False)
    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'process.exit.code': launch_fakes.KILLED,
        'themis.sandbox.launch.output.size': 9,
        'error.type': 'output_truncated',
    }


def test_a_launch_that_exits_non_zero_marks_its_span_and_shows_nothing_of_its_stderr(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # bubblewrap names the host path that it could not bind.
    refusal = b"bwrap: Can't find source path /srv/host/hatch/files.sock"
    guest = guest_launch.Guest(
        launch_fakes.FakeStarter(launch_fakes.FakeProcess([('stderr', refusal)], returncode=1)), gate=None
    )

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        list(running.stdout())
        running.end()

    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'process.exit.code': 1,
        'themis.sandbox.launch.output.size': 56,
        'error.type': 'nonzero_exit',
    }
    assert '/srv/host' not in _shown(recorded_spans)


def test_a_launch_that_could_not_be_started_marks_its_span_with_the_type_of_the_error(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    error = postern.IsolationError(f'cannot start the launch program: {_SECRET}')
    guest = guest_launch.Guest(launch_fakes.FakeStarter(error=error), gate=None)

    with (
        pytest.raises(postern.IsolationError),
        guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()),
    ):
        pytest.fail('the block of a launch that did not start was entered')

    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox.launch'
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'error.type': 'postern._sandbox.IsolationError'}
    assert _SECRET not in _shown(recorded_spans)


def test_a_block_left_by_an_exception_kills_the_launch_and_waits_for_its_exit(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    process = launch_fakes.FakeProcess([('stdout', b'progress\n')], returncode=None)
    guest = guest_launch.Guest(launch_fakes.FakeStarter(process), gate=None)

    with (
        pytest.raises(RuntimeError, match='the reader failed'),
        guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()),
    ):
        raise RuntimeError('the reader failed')

    assert process.kills == 1
    # The fake refuses a close that comes before the wait for its exit.
    assert process.closed
    (span,) = recorded_spans.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {
        'process.exit.code': launch_fakes.KILLED,
        'themis.sandbox.launch.output.size': 0,
        'error.type': 'builtins.RuntimeError',
    }


def test_a_block_left_without_ending_its_launch_kills_it() -> None:
    process = launch_fakes.FakeProcess(returncode=None)
    guest = guest_launch.Guest(launch_fakes.FakeStarter(process), gate=None)

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()):
        pass

    assert process.kills == 1
    assert process.closed


def test_a_second_end_of_a_launch_gives_the_answer_of_the_first() -> None:
    process = launch_fakes.FakeProcess([('stderr', b'said once')], returncode=2)
    guest = guest_launch.Guest(launch_fakes.FakeStarter(process), gate=None)

    with guest.launched(_ARGV, timeout=_FAR_DEADLINE_S, cancel=guest_launch.Cancel()) as running:
        list(running.stdout())
        first = running.end()
        second = running.end(truncated=True)

    assert second is first
    assert first.returncode == 2
