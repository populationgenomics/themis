"""The tool calls that the harness forwards: the queue for the guests, the launch of each call, and its result.

`tool_calls.ToolCalls` is driven as the hatch's servicer drives it, one thread for each call, over guests that
the tests run by hand (`tool_call_fakes`).
"""

from __future__ import annotations

import base64
import dataclasses
import errno
import json
import logging
import pathlib
import queue
import threading
from collections.abc import Callable, Generator, Iterator, Mapping
from typing import override

import grpc
import postern
import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.harness.rpc import harness_host_pb2
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import (
    file_tools,
    guest_launch,
    launch_gate,
    session_scope,
    tool,
    tool_calls,
)
from themis.services.sandbox_worker.tests import dataset_fakes, tool_call_fakes

_SHIM = list(tool_call_fakes.SHIM)
_FILE_TOOL = list(tool_call_fakes.FILE_TOOL)
_NO_LONGER_RESOLVES = (
    "the Analysis's session no longer resolves, so no command runs and its Project's files are no longer readable"
)
# A timeout for a wait of the worker's that no test lets run out: the test bounds the wait's answer itself.
_NEVER_REACHED_S = 600.0
_AUDIT_LOGGER = 'themis.services.sandbox_worker.tool_calls'


def _no_launch(process: tool_call_fakes.Process) -> None:
    del process
    raise AssertionError('the scenario launches nothing in this guest')


def _tool_calls(
    requests: pathlib.Path,
    *,
    shell: tool_call_fakes.Starter | None = None,
    files: tool_call_fakes.Starter | None = None,
    gate: launch_gate.LaunchGate | None = None,
    slots: int = tool_calls.GUEST_SLOTS,
) -> tool_calls.ToolCalls:
    """The calls of one execution. A guest that is given no starter fails every launch."""
    guests = tool_call_fakes.guests(
        requests,
        shell=shell if shell is not None else tool_call_fakes.Starter(_no_launch),
        files=files if files is not None else tool_call_fakes.Starter(_no_launch),
        gate=gate,
    )
    return tool_calls.ToolCalls(guests, slots=slots)


def _shell(command: str, **more: object) -> dict[str, object]:
    return {'command': command, 'intent': 'run a command of the test', **more}


def _text(text: str, *, is_error: bool = False) -> harness_host_pb2.RunToolResponse:
    """The last message of a call whose result is the one text `text`."""
    return harness_host_pb2.RunToolResponse(
        result=harness_host_pb2.ToolResult(content=[harness_host_pb2.ToolContent(text=text)], is_error=is_error)
    )


def _error(text: str) -> harness_host_pb2.RunToolResponse:
    return _text(text, is_error=True)


class _Call:
    """One call of `ToolCalls.run`, read on a thread of its own, as the hatch reads it.

    Attributes:
        cancel: The request to cancel the call, which also tells when the call waits in the queue.
    """

    def __init__(
        self,
        calls: tool_calls.ToolCalls,
        name: str,
        arguments: Mapping[str, object],
        *,
        parent: otel_context.Context | None = None,
    ) -> None:
        self.cancel = tool_call_fakes.Cancel()
        self._messages: queue.Queue[harness_host_pb2.RunToolResponse | None] = queue.Queue()
        self._raised: Exception | None = None
        reply = calls.run(
            name, arguments, parent=parent if parent is not None else otel_context.Context(), cancel=self.cancel
        )
        self._thread = threading.Thread(target=self._read, args=(reply,), daemon=True)
        self._thread.start()

    def _read(self, reply: Iterator[harness_host_pb2.RunToolResponse]) -> None:
        try:
            for message in reply:
                self._messages.put(message)
        except Exception as error:  # noqa: BLE001 - `rest` raises it on the test's thread
            self._raised = error
        finally:
            self._messages.put(None)

    def next(self) -> harness_host_pb2.RunToolResponse:
        """The call's next message, while the call may still be running."""
        message = self._messages.get(timeout=tool_call_fakes.WAIT_S)
        if message is None:
            raise AssertionError('the call ended without a further message')
        return message

    def rest(self) -> list[harness_host_pb2.RunToolResponse]:
        """The messages not yet taken, once the call has ended.

        Raises:
            Exception: What the call raised.
        """
        self._thread.join(tool_call_fakes.WAIT_S)
        if self._thread.is_alive():
            raise AssertionError('the call did not end')
        if self._raised is not None:
            raise self._raised
        messages: list[harness_host_pb2.RunToolResponse] = []
        while (message := self._messages.get_nowait()) is not None:
            messages.append(message)
        return messages


class _CancelledInTheGate(launch_gate.LaunchGate):
    """A gate that passes, during whose check the call is cancelled."""

    def __init__(self, cancel: guest_launch.Cancel) -> None:
        self._cancel = cancel

    @override
    def check(self) -> None:
        self._cancel.set()


def test_a_call_that_was_cancelled_while_its_gate_was_checked_launches_nothing_and_gives_no_result(
    tmp_path: pathlib.Path,
) -> None:
    cancel = guest_launch.Cancel()
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, gate=_CancelledInTheGate(cancel))

    messages = list(calls.run('shell', _shell('ls'), parent=otel_context.Context(), cancel=cancel))

    assert messages == []
    assert shell.argvs == []
    assert calls.wait_closed(0)


class _Waiting:
    """One blocking wait of `ToolCalls`, made on a thread of its own with a timeout that no test lets run out.

    The wait rereads its condition when its timeout runs out, so a wait with a short timeout returns the right
    answer also where nothing woke it. With `_NEVER_REACHED_S`, only a wake-up gives the answer within `WAIT_S`.
    """

    def __init__(self, wait: Callable[[float], bool]) -> None:
        self._answers: queue.Queue[bool] = queue.Queue()
        begun = threading.Event()

        def run() -> None:
            begun.set()
            self._answers.put(wait(_NEVER_REACHED_S))

        threading.Thread(target=run, daemon=True).start()
        if not begun.wait(tool_call_fakes.WAIT_S):
            raise AssertionError('the thread of the wait never ran')

    def answer(self) -> bool:
        """What the wait returned.

        Raises:
            AssertionError: The wait did not return within `WAIT_S` seconds.
        """
        try:
            return self._answers.get(timeout=tool_call_fakes.WAIT_S)
        except queue.Empty:
            raise AssertionError('the wait did not return, so nothing woke it') from None


@dataclasses.dataclass(frozen=True)
class _Gated:
    """A launch gate over an auth service whose answer the test sets."""

    auth: dataset_fakes.AuthService
    gate: launch_gate.LaunchGate


@pytest.fixture
def gated() -> Iterator[_Gated]:
    """A gate whose auth service resolves the session until the test says otherwise."""
    auth = dataset_fakes.AuthService(harness.family_session('f-7'))
    with dataset_fakes.serving_auth(auth) as channel:
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        yield _Gated(auth, launch_gate.LaunchGate(resolver))


def _answers_done(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_answers(process, 'done')


# --- the queue for the guests ---


def test_a_fifth_call_is_launched_only_when_one_of_four_launches_has_ended(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = tool_calls.ToolCalls(
        tool_call_fakes.guests(tmp_path, shell=shell, files=tool_call_fakes.Starter(_no_launch))
    )
    first_four = [_Call(calls, 'shell', _shell(command)) for command in ('one', 'two', 'three', 'four')]
    assert shell.has_started(4)
    fifth = _Call(calls, 'shell', _shell('five'))
    assert fifth.cancel.queued.wait(tool_call_fakes.WAIT_S)
    launched_while_the_fifth_waited = len(shell.argvs)

    tool_call_fakes.shim_answers(shell.launch(0), 'done')
    tool_call_fakes.shim_answers(shell.launch(4), 'done')

    assert launched_while_the_fifth_waited == 4
    assert shell.argvs[4] == [*_SHIM, '120', 'five']
    assert shell.most_at_once == 4
    for index in (1, 2, 3):
        tool_call_fakes.shim_answers(shell.launch(index), 'done')
    for call in (*first_four, fifth):
        call.rest()


def test_waiting_calls_are_launched_in_the_order_in_which_they_asked(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    running = shell.launch(0)
    second = _Call(calls, 'shell', _shell('second'))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)
    third = _Call(calls, 'shell', _shell('third'))
    assert third.cancel.queued.wait(tool_call_fakes.WAIT_S)

    tool_call_fakes.shim_answers(running, 'done')
    tool_call_fakes.shim_answers(shell.launch(1), 'done')
    tool_call_fakes.shim_answers(shell.launch(2), 'done')

    assert shell.argvs == [[*_SHIM, '120', 'first'], [*_SHIM, '120', 'second'], [*_SHIM, '120', 'third']]
    for call in (first, second, third):
        call.rest()


def test_a_call_that_waited_is_checked_at_the_gate_when_it_leaves_the_queue(
    tmp_path: pathlib.Path, gated: _Gated
) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, gate=gated.gate, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    running = shell.launch(0)
    second = _Call(calls, 'shell', _shell('second'))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)
    checks_while_the_second_waited = gated.auth.calls
    # The session stops resolving while the second call waits.
    gated.auth.answer = grpc.StatusCode.PERMISSION_DENIED

    tool_call_fakes.shim_answers(running, 'done')

    assert second.rest() == [_error(_NO_LONGER_RESOLVES)]
    assert checks_while_the_second_waited == 1
    assert gated.auth.calls == 2
    assert shell.argvs == [[*_SHIM, '120', 'first']]
    first.rest()


@pytest.mark.parametrize(
    ('answer', 'message'),
    [
        (grpc.StatusCode.PERMISSION_DENIED, _NO_LONGER_RESOLVES),
        (
            grpc.StatusCode.INTERNAL,
            "the platform cannot read the stored record of the Analysis's session, so no command runs; this is a "
            'fault in the record and not of the command, and running the command again does not help',
        ),
        (
            grpc.StatusCode.UNAVAILABLE,
            'the platform could not confirm that the session still resolves, so no command ran; this is an outage '
            'of the platform and not a fault of the command',
        ),
    ],
)
def test_a_gate_that_does_not_pass_gives_an_error_result_with_its_message_and_no_launch(
    tmp_path: pathlib.Path, gated: _Gated, answer: grpc.StatusCode, message: str
) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, gate=gated.gate)
    gated.auth.answer = answer

    messages = _Call(calls, 'shell', _shell('ls scratch')).rest()

    assert messages == [_error(message)]
    assert shell.argvs == []


def test_a_file_tool_whose_gate_does_not_pass_gives_an_error_result_with_the_gates_message(
    tmp_path: pathlib.Path, gated: _Gated
) -> None:
    files = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, files=files, gate=gated.gate)
    gated.auth.answer = grpc.StatusCode.PERMISSION_DENIED

    messages = _Call(calls, 'read', {'file_path': '/workspace/notes.md'}).rest()

    assert messages == [_error(_NO_LONGER_RESOLVES)]
    assert files.argvs == []


def test_a_call_whose_gate_did_not_pass_gives_its_place_back(tmp_path: pathlib.Path, gated: _Gated) -> None:
    shell = tool_call_fakes.Starter(_answers_done)
    calls = _tool_calls(tmp_path, shell=shell, gate=gated.gate, slots=1)
    gated.auth.answer = grpc.StatusCode.PERMISSION_DENIED
    _Call(calls, 'shell', _shell('refused')).rest()
    gated.auth.answer = harness.family_session('f-7')

    messages = _Call(calls, 'shell', _shell('admitted')).rest()

    assert messages == [_text('done')]


def test_the_wait_in_the_queue_is_no_part_of_a_calls_time_limit(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    recording = tool_call_fakes.Guest(shell, None)
    guests = dataclasses.replace(
        tool_call_fakes.guests(tmp_path, shell=shell, files=tool_call_fakes.Starter(_no_launch)), shell=recording
    )
    calls = tool_calls.ToolCalls(guests, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    running = shell.launch(0)
    second = _Call(calls, 'shell', _shell('second', timeout_s=300))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)

    tool_call_fakes.shim_answers(running, 'done')
    tool_call_fakes.shim_answers(shell.launch(1), 'done')

    # The shim gets the command's 300 s, and the launch's deadline, armed at the launch, the kill margin more.
    assert shell.argvs[1] == [*_SHIM, '300', 'second']
    assert recording.timeouts == [130, 310]
    first.rest()
    second.rest()


# --- a shell call ---


def test_a_shell_call_gives_the_commands_output_while_it_runs_and_then_the_result(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    call = _Call(calls, 'shell', _shell('python3 join.py'))
    process = shell.launch(0)
    tool_call_fakes.shim_started(process)

    process.write(tool_call_fakes.piece_line(b'read 2 rows\n'))
    first = call.next()
    skipped = tool.Skipped(bytes=4096, newlines=12, ends_with_newline=True)
    process.write(tool_call_fakes.piece_line(b'joined 1 row\n', skipped=skipped))
    second = call.next()
    process.write(tool_call_fakes.reply_line('read 2 rows\njoined 1 row\n'))
    process.exit(0)

    assert first == harness_host_pb2.RunToolResponse(output=harness_host_pb2.ToolOutput(data=b'read 2 rows\n'))
    assert second == harness_host_pb2.RunToolResponse(
        output=harness_host_pb2.ToolOutput(
            data=b'joined 1 row\n',
            skipped=harness_host_pb2.ToolOutput.Skipped(bytes=4096, newlines=12, ends_with_newline=True),
        )
    )
    assert call.rest() == [_text('read 2 rows\njoined 1 row\n')]


def test_a_piece_without_skipped_output_carries_none(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, 'ok', pieces=[b'ok\n']))
    calls = _tool_calls(tmp_path, shell=shell)

    output, _ = _Call(calls, 'shell', _shell('echo ok')).rest()

    assert not output.output.HasField('skipped')


@pytest.mark.parametrize(
    ('status', 'output', 'is_error'),
    [
        (0, 'notes.md\n', False),
        (2, "ls: cannot access 'absent': No such file or directory\n[exit] 2", True),
        # The shim ended the command at its time limit and says so in the text.
        (124, 'step 1 of 9\n[shell] command killed after 120 s\n[exit] 124', True),
    ],
)
def test_a_commands_exit_status_decides_whether_its_text_is_an_error_result(
    tmp_path: pathlib.Path, status: int, output: str, *, is_error: bool
) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, output, status=status))
    calls = _tool_calls(tmp_path, shell=shell)

    messages = _Call(calls, 'shell', _shell('ls')).rest()

    assert messages == [_text(output, is_error=is_error)]


def test_a_launch_killed_at_its_deadline_after_the_shim_started_is_an_error_result_that_says_so(
    tmp_path: pathlib.Path,
) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    early = tool_call_fakes.Guest(shell, None, deadline_s=0.05)
    guests = dataclasses.replace(
        tool_call_fakes.guests(tmp_path, shell=shell, files=tool_call_fakes.Starter(_no_launch)), shell=early
    )
    calls = tool_calls.ToolCalls(guests)

    messages = _Call(calls, 'shell', _shell('sleep 1000', timeout_s=120)).rest()

    # The message states the deadline that the call's launch has in the worker, the time limit and the kill margin.
    assert messages == [_error('shell: the guest was killed after 130 s')]
    assert shell.launch(0).killed.is_set()


def test_a_launch_killed_at_its_deadline_before_the_shim_started_is_an_error_result_that_nothing_ran(
    tmp_path: pathlib.Path,
) -> None:
    shell = tool_call_fakes.Starter()
    early = tool_call_fakes.Guest(shell, None, deadline_s=0.05)
    guests = dataclasses.replace(
        tool_call_fakes.guests(tmp_path, shell=shell, files=tool_call_fakes.Starter(_no_launch)), shell=early
    )
    calls = tool_calls.ToolCalls(guests)

    messages = _Call(calls, 'shell', _shell('sleep 1000')).rest()

    assert messages == [
        _error(
            'shell: the launch for this call was stopped at its time limit before the tool had started, so nothing '
            'ran. This is a fault of the platform and not of the call.'
        )
    ]


def test_a_call_whose_launch_reached_its_deadline_gives_its_place_back(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    early = tool_call_fakes.Guest(shell, None, deadline_s=0.05)
    guests = dataclasses.replace(
        tool_call_fakes.guests(tmp_path, shell=shell, files=tool_call_fakes.Starter(_no_launch)), shell=early
    )
    calls = tool_calls.ToolCalls(guests, slots=1)
    _Call(calls, 'shell', _shell('first')).rest()

    _Call(calls, 'shell', _shell('second')).rest()

    # The one place was free again, so the second call was launched too.
    assert shell.argvs == [[*_SHIM, '120', 'first'], [*_SHIM, '120', 'second']]


@pytest.mark.parametrize(
    ('arguments', 'message'),
    [
        ({'command': 'ls'}, 'shell: intent is required and is a string'),
        (
            {'command': 'ls', 'intent': 'list', 'cwd': 'scratch'},
            'shell: unknown argument(s) cwd; shell takes command, intent, timeout_s',
        ),
        (
            {'command': 'ls', 'intent': 'list', 'timeout_s': 1801},
            'shell: timeout_s is a whole number of seconds from 1 to 1800',
        ),
    ],
)
def test_arguments_that_shell_does_not_take_give_an_error_result_and_no_launch(
    tmp_path: pathlib.Path, arguments: dict[str, object], message: str
) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)

    messages = _Call(calls, 'shell', arguments).rest()

    assert messages == [_error(message)]
    assert shell.argvs == []


# --- cancellation, and the end of the execution ---


def test_a_call_cancelled_while_it_waits_leaves_the_queue_and_is_never_launched(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    running = shell.launch(0)
    second = _Call(calls, 'shell', _shell('second'))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)

    second.cancel.set()

    assert second.rest() == []
    tool_call_fakes.shim_answers(running, 'done')
    first.rest()
    third = _Call(calls, 'shell', _shell('third'))
    tool_call_fakes.shim_answers(shell.launch(1), 'done')
    assert third.rest() == [_text('done')]
    assert shell.argvs == [[*_SHIM, '120', 'first'], [*_SHIM, '120', 'third']]


def test_a_call_cancelled_while_it_runs_has_its_launch_killed_and_gives_no_result(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    calls = _tool_calls(tmp_path, shell=shell)
    call = _Call(calls, 'shell', _shell('sleep 1000'))
    process = shell.launch(0)

    call.cancel.set()

    assert process.killed.wait(tool_call_fakes.WAIT_S)
    assert call.rest() == []
    assert process.closed


def test_the_place_of_a_cancelled_call_is_free_only_once_its_launch_has_exited(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    process = shell.launch(0)
    process.hold_exit()
    second = _Call(calls, 'shell', _shell('second'))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)

    first.cancel.set()
    assert process.killed.wait(tool_call_fakes.WAIT_S)
    # A bounded wait for a launch that must not come while the killed guest is still exiting.
    launched_before_the_exit = shell.has_started(2, within=0.2)
    process.exit(tool_call_fakes.KILLED)

    tool_call_fakes.shim_answers(shell.launch(1), 'done')
    assert not launched_before_the_exit
    assert shell.most_at_once == 1
    assert first.rest() == []
    assert second.rest() == [_text('done')]


def _prints_one_piece_and_runs_on(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_started(process)
    process.write(tool_call_fakes.piece_line(b'row 1 of 9\n'))


def _passed_on(
    reply: Iterator[harness_host_pb2.RunToolResponse],
) -> Generator[harness_host_pb2.RunToolResponse]:
    """A call's reply as the hatch's servicer passes it on, which closes the reply when it is closed itself."""
    yield from reply


def test_closing_the_reply_after_a_piece_of_output_kills_the_launch_and_gives_its_place_back(
    tmp_path: pathlib.Path,
) -> None:
    shell = tool_call_fakes.Starter(_prints_one_piece_and_runs_on)
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    reply = _passed_on(
        calls.run('shell', _shell('python3 long.py'), parent=otel_context.Context(), cancel=tool_call_fakes.Cancel())
    )
    first = next(reply)

    # What grpc does with the reply of a call whose harness has gone.
    reply.close()

    assert first == harness_host_pb2.RunToolResponse(output=harness_host_pb2.ToolOutput(data=b'row 1 of 9\n'))
    process = shell.launch(0)
    assert process.killed.is_set()
    # The stand-in refuses a release that comes before its exit.
    assert process.closed
    assert calls.wait_closed(0) is True
    further = _Call(calls, 'shell', _shell('further'))
    second = shell.launch(1)
    second.write(tool_call_fakes.reply_line('done'))
    second.exit(0)
    assert further.rest()[-1] == _text('done')


def test_shut_cuts_a_running_call_off_and_kills_its_launch(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter(tool_call_fakes.shim_started)
    calls = _tool_calls(tmp_path, shell=shell)
    call = _Call(calls, 'shell', _shell('sleep 1000'))
    process = shell.launch(0)

    calls.shut()

    with pytest.raises(tool_calls.ExecutionEndingError):
        call.rest()
    assert process.killed.is_set()


def test_shut_cuts_a_waiting_call_off_without_a_launch(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    first = _Call(calls, 'shell', _shell('first'))
    running = shell.launch(0)
    # The one place stays taken while the calls are cancelled, so the waiting call finds none.
    running.hold_exit()
    second = _Call(calls, 'shell', _shell('second'))
    assert second.cancel.queued.wait(tool_call_fakes.WAIT_S)

    calls.shut()

    with pytest.raises(tool_calls.ExecutionEndingError):
        second.rest()
    running.exit(tool_call_fakes.KILLED)
    with pytest.raises(tool_calls.ExecutionEndingError):
        first.rest()
    assert shell.argvs == [[*_SHIM, '120', 'first']]


def test_a_call_that_was_cancelled_before_it_asked_gets_no_place_although_one_is_free() -> None:
    slots = tool_calls.GuestSlots(1)
    cancel = guest_launch.Cancel()
    cancel.set()

    assert slots.acquire(cancel) is False


def test_a_call_after_shut_is_refused_without_a_launch(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    calls.shut()

    with pytest.raises(tool_calls.ExecutionEndingError):
        _Call(calls, 'shell', _shell('ls')).rest()

    assert shell.argvs == []


def test_wait_closed_tells_that_a_launch_has_not_exited_within_the_timeout(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    call = _Call(calls, 'shell', _shell('sleep 1000'))
    process = shell.launch(0)
    process.hold_exit()
    calls.shut()
    assert process.killed.wait(tool_call_fakes.WAIT_S)

    closed = calls.wait_closed(0.05)

    assert closed is False
    process.exit(tool_call_fakes.KILLED)
    with pytest.raises(tool_calls.ExecutionEndingError):
        call.rest()


def test_wait_closed_returns_once_the_launches_of_the_open_calls_have_exited(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    call = _Call(calls, 'shell', _shell('sleep 1000'))
    process = shell.launch(0)
    process.hold_exit()
    calls.shut()
    assert process.killed.wait(tool_call_fakes.WAIT_S)
    waiting = _Waiting(calls.wait_closed)

    process.exit(tool_call_fakes.KILLED)

    assert waiting.answer() is True
    assert process.closed
    with pytest.raises(tool_calls.ExecutionEndingError):
        call.rest()


# --- the exchange that ends a run ---


def test_begin_idle_does_not_close_the_door_while_a_call_is_open(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    open_call = _Call(calls, 'shell', _shell('first'))
    process = shell.launch(0)

    closed = calls.begin_idle(0.05)

    assert closed is False
    # Nothing changed: a call that arrives now is still run.
    second = _Call(calls, 'shell', _shell('second'))
    tool_call_fakes.shim_answers(shell.launch(1), 'done')
    assert second.rest() == [_text('done')]
    tool_call_fakes.shim_answers(process, 'done')
    open_call.rest()


def test_begin_idle_closes_the_door_once_the_open_call_has_ended(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    open_call = _Call(calls, 'shell', _shell('first'))
    process = shell.launch(0)
    waiting = _Waiting(calls.begin_idle)

    tool_call_fakes.shim_answers(process, 'done')

    assert waiting.answer() is True
    open_call.rest()
    with pytest.raises(tool_calls.RunEndingError):
        _Call(calls, 'shell', _shell('second')).rest()
    assert len(shell.argvs) == 1


def test_a_call_during_the_exchange_that_ends_a_run_is_refused_without_a_launch(tmp_path: pathlib.Path) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)
    assert calls.begin_idle(tool_call_fakes.WAIT_S) is True

    with pytest.raises(tool_calls.RunEndingError):
        _Call(calls, 'shell', _shell('ls')).rest()

    assert shell.argvs == []


def test_a_call_after_end_idle_is_run_again(tmp_path: pathlib.Path) -> None:
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(_answers_done))
    assert calls.begin_idle(tool_call_fakes.WAIT_S) is True

    calls.end_idle()

    assert _Call(calls, 'shell', _shell('ls')).rest() == [_text('done')]


def test_begin_idle_after_shut_does_not_close_the_door(tmp_path: pathlib.Path) -> None:
    calls = _tool_calls(tmp_path)
    calls.shut()

    assert calls.begin_idle(tool_call_fakes.WAIT_S) is False


# --- the file tools ---


@pytest.mark.parametrize('name', ['read', 'write', 'edit', 'glob', 'grep'])
def test_a_file_tool_is_launched_in_the_file_guest_with_its_call_in_a_request_file(
    tmp_path: pathlib.Path, name: str
) -> None:
    files = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, files=files)
    call = _Call(calls, name, {'pattern': 'variant', 'path': '/workspace/notes'})
    process = files.launch(0)
    (argv,) = files.argvs
    request_file = pathlib.PurePosixPath(argv[-1])

    request = json.loads((tmp_path / request_file.name).read_text('utf-8'))
    tool_call_fakes.file_tool_answers(process, {'content': 'notes/a.md'})

    assert argv[:-1] == _FILE_TOOL
    assert str(request_file.parent) == '/run/themis/file-tool-requests'
    assert request == {'tool': name, 'input': {'pattern': 'variant', 'path': '/workspace/notes'}}
    assert call.rest() == [_text('notes/a.md')]


def test_the_request_file_of_a_file_tools_call_is_removed_when_the_call_has_ended(tmp_path: pathlib.Path) -> None:
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, {'content': 'ok'}))
    calls = _tool_calls(tmp_path, files=files)

    _Call(calls, 'write', {'file_path': '/workspace/notes.md', 'content': 'a note'}).rest()

    assert list(tmp_path.iterdir()) == []


def test_an_error_that_a_file_tool_raised_is_an_error_result_with_its_text(tmp_path: pathlib.Path) -> None:
    files = tool_call_fakes.Starter(
        lambda process: tool_call_fakes.file_tool_answers(process, {'error': 'File not found: /workspace/absent.md'})
    )
    calls = _tool_calls(tmp_path, files=files)

    messages = _Call(calls, 'read', {'file_path': '/workspace/absent.md'}).rest()

    assert messages == [_error('File not found: /workspace/absent.md')]


def _base64_block(kind: str, media_type: str, data: bytes) -> dict[str, object]:
    """A content block as the SDK's ``read`` returns an image or a document."""
    source = {'type': 'base64', 'media_type': media_type, 'data': base64.b64encode(data).decode('ascii')}
    return {'type': kind, 'source': source}


def test_a_pdf_that_read_returns_becomes_an_error_result_that_says_what_the_tool_returns(
    tmp_path: pathlib.Path,
) -> None:
    reply = {'content': [_base64_block('document', 'application/pdf', b'%PDF-1.7 synthetic')]}
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, reply))
    calls = _tool_calls(tmp_path, files=files)

    messages = _Call(calls, 'read', {'file_path': '/workspace/paper.pdf'}).rest()

    assert messages == [
        _error(
            'read: the file is a document (application/pdf), and this tool returns text and images only, so it '
            'cannot return the file'
        )
    ]


def test_an_image_that_read_returns_is_an_image_block_with_its_bytes_and_its_media_type(
    tmp_path: pathlib.Path,
) -> None:
    reply = {'content': [_base64_block('image', 'image/png', b'\x89PNG synthetic pixels')]}
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, reply))
    calls = _tool_calls(tmp_path, files=files)

    messages = _Call(calls, 'read', {'file_path': '/workspace/figure.png'}).rest()

    image = harness_host_pb2.ToolImage(data=b'\x89PNG synthetic pixels', mime_type='image/png')
    assert messages == [
        harness_host_pb2.RunToolResponse(
            result=harness_host_pb2.ToolResult(content=[harness_host_pb2.ToolContent(image=image)], is_error=False)
        )
    ]


def test_an_image_larger_than_a_result_carries_becomes_an_error_result(tmp_path: pathlib.Path) -> None:
    oversized = b'p' * (tool_calls.RESULT_IMAGE_LIMIT_BYTES + 1)
    reply = {'content': [_base64_block('image', 'image/png', oversized)]}
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, reply))
    calls = _tool_calls(tmp_path, files=files)

    messages = _Call(calls, 'read', {'file_path': '/workspace/scan.png'}).rest()

    assert messages == [
        _error('read: the image is 4,194,305 bytes, more than the 4,194,304 bytes that a result carries')
    ]


def test_an_image_of_the_most_bytes_that_a_result_carries_passes(tmp_path: pathlib.Path) -> None:
    largest = b'p' * tool_calls.RESULT_IMAGE_LIMIT_BYTES
    reply = {'content': [_base64_block('image', 'image/png', largest)]}
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, reply))
    calls = _tool_calls(tmp_path, files=files)

    (message,) = _Call(calls, 'read', {'file_path': '/workspace/scan.png'}).rest()

    assert not message.result.is_error
    assert len(message.result.content[0].image.data) == 4 * 1024 * 1024


def _file_guests(
    requests: pathlib.Path, files: tool_call_fakes.Starter, guest: tool_call_fakes.Guest
) -> tool_calls.Guests:
    """Guests whose file tools are launched through `guest`, which runs its launches in `files`."""
    plain = tool_call_fakes.guests(requests, shell=tool_call_fakes.Starter(_no_launch), files=files)
    return dataclasses.replace(plain, files=guest)


def _replies_with_17_bytes_and_runs_on(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.file_tool_started(process)
    process.write(b'r' * 17)


def test_a_file_tools_reply_over_the_bound_has_its_launch_killed_and_is_an_error_result(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_tools, 'MAX_REPLY_BYTES', 16)
    files = tool_call_fakes.Starter(_replies_with_17_bytes_and_runs_on)
    calls = _tool_calls(tmp_path, files=files)

    messages = _Call(calls, 'read', {'file_path': '/workspace/long.txt'}).rest()

    assert messages == [_error('read: the guest replied with more than 16 bytes')]
    assert files.launch(0).killed.is_set()


def test_a_file_tools_reply_of_the_bounds_size_is_read_whole(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_tools, 'MAX_REPLY_BYTES', 16)

    def replies_with_16_bytes(process: tool_call_fakes.Process) -> None:
        tool_call_fakes.file_tool_started(process)
        process.write(b'{"content":"ok"}')
        process.exit(0)

    calls = _tool_calls(tmp_path, files=tool_call_fakes.Starter(replies_with_16_bytes))

    messages = _Call(calls, 'read', {'file_path': '/workspace/short.txt'}).rest()

    assert messages == [_text('ok')]


def test_a_file_tools_call_cancelled_while_it_runs_has_its_launch_killed_and_gives_no_result(
    tmp_path: pathlib.Path,
) -> None:
    files = tool_call_fakes.Starter(tool_call_fakes.file_tool_started)
    calls = _tool_calls(tmp_path, files=files)
    call = _Call(calls, 'grep', {'pattern': 'variant', 'path': '/workspace'})
    process = files.launch(0)

    call.cancel.set()

    assert process.killed.wait(tool_call_fakes.WAIT_S)
    assert call.rest() == []
    assert process.closed


def test_shut_cuts_a_running_file_tools_call_off_and_kills_its_launch(tmp_path: pathlib.Path) -> None:
    files = tool_call_fakes.Starter(tool_call_fakes.file_tool_started)
    calls = _tool_calls(tmp_path, files=files)
    call = _Call(calls, 'grep', {'pattern': 'variant', 'path': '/workspace'})
    process = files.launch(0)

    calls.shut()

    with pytest.raises(tool_calls.ExecutionEndingError):
        call.rest()
    assert process.killed.is_set()


def test_a_file_tools_launch_is_given_a_deadline_of_120_seconds(tmp_path: pathlib.Path) -> None:
    files = tool_call_fakes.Starter(lambda process: tool_call_fakes.file_tool_answers(process, {'content': 'a.md'}))
    recording = tool_call_fakes.Guest(files, None)
    calls = tool_calls.ToolCalls(_file_guests(tmp_path, files, recording))

    _Call(calls, 'glob', {'pattern': '*.md'}).rest()

    assert recording.timeouts == [120]


def test_a_file_tools_launch_killed_at_its_deadline_is_an_error_result_that_states_the_deadline(
    tmp_path: pathlib.Path,
) -> None:
    files = tool_call_fakes.Starter(tool_call_fakes.file_tool_started)
    early = tool_call_fakes.Guest(files, None, deadline_s=0.05)
    calls = tool_calls.ToolCalls(_file_guests(tmp_path, files, early))

    messages = _Call(calls, 'grep', {'pattern': 'variant', 'path': '/workspace'}).rest()

    assert messages == [_error('grep: the guest was killed after 120 s')]
    assert files.launch(0).killed.is_set()


# --- the bound on a result's text ---


@pytest.mark.parametrize(
    ('middle', 'kept_of_the_middle_on_each_side', 'line'),
    [
        # 150,000 characters went in, and 100,000 less the 30 of the line were kept.
        (149_992, 49_981, '\n[50,030 characters left out]\n'),
        # One character over the bound: the 26 of the line take the place of 27 characters.
        (99_993, 49_983, '\n[27 characters left out]\n'),
    ],
)
def test_a_text_over_the_bound_keeps_its_head_and_its_tail_around_the_count_of_what_was_left_out(
    middle: int, kept_of_the_middle_on_each_side: int, line: str
) -> None:
    text = 'HEAD' + 'm' * middle + 'TAIL'

    result = tool_calls.bounded('read', file_tools.Outcome((text,), is_error=False))

    (block,) = result.content
    kept = 'm' * kept_of_the_middle_on_each_side
    assert block.text == 'HEAD' + kept + line + kept + 'TAIL'
    assert len(block.text) == 100_000


def test_a_result_whose_text_was_cut_carries_a_remark_that_says_so() -> None:
    result = tool_calls.bounded('read', file_tools.Outcome(('m' * 150_000,), is_error=False))

    (remark,) = result.diagnostics
    assert remark.severity == harness_host_pb2.ToolDiagnostic.SEVERITY_WARN
    assert remark.code == 'truncated'
    assert '50,030 characters were left out' in remark.message


def test_a_text_of_the_bounds_length_is_passed_whole_and_without_a_remark() -> None:
    result = tool_calls.bounded('read', file_tools.Outcome(('m' * 100_000,), is_error=False))

    assert result == harness_host_pb2.ToolResult(
        content=[harness_host_pb2.ToolContent(text='m' * 100_000)], is_error=False
    )


def test_the_texts_of_one_result_share_the_bound_in_their_order() -> None:
    result = tool_calls.bounded('read', file_tools.Outcome(('a' * 60_000, 'b' * 60_000), is_error=False))

    first, second = result.content
    assert first.text == 'a' * 60_000
    assert second.text == 'b' * 19_985 + '\n[20,030 characters left out]\n' + 'b' * 19_985
    assert len(first.text) + len(second.text) == 100_000


def test_a_text_that_follows_one_of_the_bounds_length_adds_nothing_past_the_bound() -> None:
    result = tool_calls.bounded('read', file_tools.Outcome(('a' * 100_000, 'b' * 10), is_error=False))

    assert list(result.content) == [harness_host_pb2.ToolContent(text='a' * 100_000)]
    (remark,) = result.diagnostics
    assert remark.code == 'truncated'
    assert remark.message.startswith('10 characters were left out')


def test_an_image_beside_a_text_takes_none_of_the_texts_bound() -> None:
    image = file_tools.Image(b'\x89PNG synthetic pixels', 'image/png')

    result = tool_calls.bounded('read', file_tools.Outcome((image, 'm' * 100_000), is_error=False))

    assert result.content[1].text == 'm' * 100_000
    assert not result.diagnostics


def test_a_cut_result_keeps_that_it_is_an_error() -> None:
    result = tool_calls.bounded('shell', file_tools.Outcome(('m' * 150_000,), is_error=True))

    assert result.is_error


def test_the_text_of_a_call_is_bounded_before_it_is_given(tmp_path: pathlib.Path) -> None:
    files = tool_call_fakes.Starter(
        lambda process: tool_call_fakes.file_tool_answers(process, {'content': 'm' * 150_000})
    )
    calls = _tool_calls(tmp_path, files=files)

    (message,) = _Call(calls, 'read', {'file_path': '/workspace/long.txt'}).rest()

    assert len(message.result.content[0].text) == 100_000
    assert [remark.code for remark in message.result.diagnostics] == ['truncated']


# --- a launch that gave no reply ---


def _refused_as_too_long(process: tool_call_fakes.Process) -> None:
    del process
    raise postern.IsolationError('posix_spawn of /srv/worker/launch failed') from OSError(
        errno.E2BIG, 'Argument list too long'
    )


def _raising(error: Exception) -> tool_call_fakes.Script:
    def script(process: tool_call_fakes.Process) -> None:
        del process
        raise error

    return script


@pytest.mark.parametrize(
    ('error', 'message'),
    [
        (
            postern.IsolationError('could not hold the init of pid 4711 under /srv/worker'),
            'shell: the sandbox could not start this call. This is a fault of the platform and not of the call.',
        ),
        (
            ConnectionError('no listener at /srv/worker/control.sock'),
            'shell: the sandbox could not start this call. This is a fault of the platform and not of the call.',
        ),
        (
            RuntimeError('a bug in the worker at /srv/worker/launch.py'),
            'shell: the launch for this call failed in the worker, so what the tool did is not known: it may have '
            'changed a file or changed nothing. This is a fault of the platform and not of the call.',
        ),
    ],
)
def test_a_shell_launch_that_raises_in_the_worker_is_an_error_result_without_the_errors_own_text(
    tmp_path: pathlib.Path, error: Exception, message: str
) -> None:
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(_raising(error)))

    messages = _Call(calls, 'shell', _shell('ls')).rest()

    assert messages == [_error(message)]


def test_a_file_tools_launch_that_raises_in_the_worker_is_an_error_result_without_the_errors_own_text(
    tmp_path: pathlib.Path,
) -> None:
    error = postern.IsolationError('could not open the port under /srv/worker')
    calls = _tool_calls(tmp_path, files=tool_call_fakes.Starter(_raising(error)))

    messages = _Call(calls, 'read', {'file_path': '/workspace/notes.md'}).rest()

    assert messages == [
        _error('read: the sandbox could not start this call. This is a fault of the platform and not of the call.')
    ]
    assert list(tmp_path.iterdir()) == []


def test_a_command_too_long_to_launch_is_an_error_result_that_tells_the_model_so(tmp_path: pathlib.Path) -> None:
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(_refused_as_too_long))

    messages = _Call(calls, 'shell', _shell('echo ' + 'x' * 2_995)).rest()

    assert messages == [
        _error(
            'shell: the command is too long to pass to the sandbox (3,000 characters); shorten it, or write it to '
            'a script file and run that'
        )
    ]


def _bind_not_made(process: tool_call_fakes.Process) -> None:
    process.write(b"bwrap: Can't find source path /srv/worker/requests: No such file\n", stream=tool_call_fakes.STDERR)
    process.exit(1)


def _killed_for_memory(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_started(process)
    process.exit(137)


def _exits_without_a_reply(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_started(process)
    process.exit(0)


def _prints_what_the_shim_does_not(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_started(process)
    process.write(b'not a line of the shim\n')
    process.exit(0)


def _keeps_running_after_what_the_shim_does_not_print(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.shim_started(process)
    process.write(b'not a line of the shim\n')


_SHELL_LAUNCHES_WITHOUT_A_REPLY = [
    pytest.param(
        _bind_not_made,
        'shell: the sandbox for this call could not be set up, so nothing ran. This is a fault of the platform and '
        'not of the call.',
        id='never started',
    ),
    pytest.param(
        _killed_for_memory,
        'shell: the tool started in the sandbox and ended with status 137 before it answered, so what it did is '
        'not known: it may have changed a file or changed nothing. This is a fault of the platform and not of the '
        'call.',
        id='died',
    ),
    pytest.param(_exits_without_a_reply, 'shell: the guest printed no reply', id='no reply'),
    pytest.param(_prints_what_the_shim_does_not, 'shell: the guest printed a malformed reply', id='malformed'),
    pytest.param(
        _keeps_running_after_what_the_shim_does_not_print,
        'shell: the guest printed a malformed reply',
        id='malformed, and killed for it',
    ),
]


@pytest.mark.parametrize(('script', 'message'), _SHELL_LAUNCHES_WITHOUT_A_REPLY)
def test_a_shell_launch_that_ended_without_the_shims_reply_is_an_error_result_that_says_how(
    tmp_path: pathlib.Path, script: tool_call_fakes.Script, message: str
) -> None:
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(script))

    messages = _Call(calls, 'shell', _shell('python3 score.py')).rest()

    assert messages == [_error(message)]


def _file_tool_never_started(process: tool_call_fakes.Process) -> None:
    process.write(b'/run/themis/file-tool-requests/r.json: not a request\n', stream=tool_call_fakes.STDERR)
    process.exit(1)


def _file_tool_killed_for_memory(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.file_tool_started(process)
    process.exit(137)


def _file_tool_exits_without_a_reply(process: tool_call_fakes.Process) -> None:
    tool_call_fakes.file_tool_started(process)
    process.exit(0)


_FILE_TOOL_LAUNCHES_WITHOUT_A_REPLY = [
    pytest.param(
        _file_tool_never_started,
        'read: the launch for this call ended with status 1 before the tool started, so nothing ran. This is a '
        'fault of the platform and not of the call.',
        id='never started',
    ),
    pytest.param(
        _file_tool_killed_for_memory,
        'read: the tool started in the sandbox and ended with status 137 before it answered, so what it did is '
        'not known: it may have changed a file or changed nothing. This is a fault of the platform and not of the '
        'call.',
        id='died',
    ),
    pytest.param(_file_tool_exits_without_a_reply, 'read: the guest printed no reply', id='no reply'),
]


@pytest.mark.parametrize(('script', 'message'), _FILE_TOOL_LAUNCHES_WITHOUT_A_REPLY)
def test_a_file_tools_launch_that_ended_without_a_reply_is_an_error_result_that_says_how(
    tmp_path: pathlib.Path, script: tool_call_fakes.Script, message: str
) -> None:
    calls = _tool_calls(tmp_path, files=tool_call_fakes.Starter(script))

    messages = _Call(calls, 'read', {'file_path': '/workspace/notes.md'}).rest()

    assert messages == [_error(message)]


@pytest.mark.parametrize(
    'script',
    [
        _raising(postern.IsolationError('could not start')),
        _bind_not_made,
        _killed_for_memory,
        _exits_without_a_reply,
        _prints_what_the_shim_does_not,
    ],
)
def test_a_shell_call_whose_launch_failed_gives_its_place_back(
    tmp_path: pathlib.Path, script: tool_call_fakes.Script
) -> None:
    shell = tool_call_fakes.Starter(script)
    calls = _tool_calls(tmp_path, shell=shell, slots=1)
    _Call(calls, 'shell', _shell('first')).rest()

    _Call(calls, 'shell', _shell('second')).rest()

    # The one place was free again, so the second call was launched too.
    assert shell.argvs == [[*_SHIM, '120', 'first'], [*_SHIM, '120', 'second']]


@pytest.mark.parametrize(
    'script',
    [
        _raising(ConnectionError('no listener')),
        _file_tool_never_started,
        _file_tool_killed_for_memory,
        _file_tool_exits_without_a_reply,
    ],
)
def test_a_file_tools_call_whose_launch_failed_gives_its_place_back(
    tmp_path: pathlib.Path, script: tool_call_fakes.Script
) -> None:
    files = tool_call_fakes.Starter(script)
    calls = _tool_calls(tmp_path, files=files, slots=1)
    _Call(calls, 'read', {'file_path': '/workspace/first.md'}).rest()

    _Call(calls, 'read', {'file_path': '/workspace/second.md'}).rest()

    # The one place was free again, so the second call was launched too.
    assert len(files.argvs) == 2


# --- the audit log ---


def _audit_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == _AUDIT_LOGGER]


def test_a_shell_call_is_logged_with_its_intent_and_the_commands_exit_status(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, 'text', status=3))
    calls = _tool_calls(tmp_path, shell=shell)

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        _Call(calls, 'shell', {'command': 'ls absent', 'intent': 'list the notes'}).rest()

    assert _audit_lines(caplog) == ['shell [list the notes] exit=3']


def test_a_command_that_the_shim_killed_at_its_time_limit_has_a_line_that_states_the_limit(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = tool_call_fakes.Starter(
        lambda process: tool_call_fakes.shim_answers(process, 'text', status=124, killed=True)
    )
    calls = _tool_calls(tmp_path, shell=shell)

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        _Call(calls, 'shell', {'command': 'samtools bedcov', 'intent': 'count the reads', 'timeout_s': 900}).rest()

    limit_fired, exited = _audit_lines(caplog)
    assert limit_fired.startswith('shell [count the reads] ')
    assert '900' in limit_fired
    assert exited == 'shell [count the reads] exit=124'


def test_a_command_that_exits_with_the_status_of_a_kill_itself_has_the_line_of_its_exit_alone(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, 'text', status=124))
    calls = _tool_calls(tmp_path, shell=shell)

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        _Call(calls, 'shell', {'command': 'timeout 5 ls', 'intent': 'list the notes', 'timeout_s': 900}).rest()

    assert _audit_lines(caplog) == ['shell [list the notes] exit=124']


def test_a_shell_call_that_was_cancelled_while_it_ran_is_logged_with_its_intent(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = tool_call_fakes.Starter()
    calls = _tool_calls(tmp_path, shell=shell)

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        call = _Call(calls, 'shell', {'command': 'python3 join.py', 'intent': 'join the tables'})
        tool_call_fakes.shim_started(shell.launch(0))
        call.cancel.set()
        call.rest()

    assert _audit_lines(caplog) == ['shell [join the tables] cancelled']


def test_an_intent_of_several_lines_is_logged_on_one(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, 'text'))
    calls = _tool_calls(tmp_path, shell=shell)

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        _Call(calls, 'shell', {'command': 'ls', 'intent': 'list\nERROR:worker:forged'}).rest()

    assert _audit_lines(caplog) == ['shell [list ERROR:worker:forged] exit=0']


@pytest.mark.parametrize(
    ('script', 'line'),
    [
        pytest.param(
            _killed_for_memory, 'shell [score the variants] no reply: launch exit=137 timed_out=False', id='died'
        ),
        pytest.param(
            _exits_without_a_reply,
            'shell [score the variants] no reply: launch exit=0 timed_out=False',
            id='no reply',
        ),
        pytest.param(
            _prints_what_the_shim_does_not,
            'shell [score the variants] no reply: the launch printed what the shim does not write',
            id='malformed',
        ),
    ],
)
def test_a_shell_launch_without_a_reply_is_logged_with_its_intent_and_how_the_launch_ended(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, script: tool_call_fakes.Script, line: str
) -> None:
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(script))

    with caplog.at_level(logging.INFO, logger=_AUDIT_LOGGER):
        _Call(calls, 'shell', {'command': 'python3 score.py', 'intent': 'score the variants'}).rest()

    assert line in _audit_lines(caplog)


# --- the spans of a call ---


def test_a_call_is_a_span_under_the_given_parent_and_its_launch_is_a_span_under_the_calls(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    harness_span = trace.get_tracer('the-harness').start_span('the harness span for the call')
    calls = _tool_calls(tmp_path, shell=tool_call_fakes.Starter(_answers_done))

    _Call(calls, 'shell', _shell('ls'), parent=trace.set_span_in_context(harness_span)).rest()

    spans = {span.name: span for span in recorded_spans.get_finished_spans()}
    call_span, launch_span = spans['execute_tool shell'], spans['sandbox.launch']
    assert call_span.parent is not None
    assert call_span.parent.span_id == harness_span.get_span_context().span_id
    assert call_span.attributes is not None
    assert call_span.attributes['gen_ai.tool.name'] == 'shell'
    assert launch_span.parent is not None
    assert call_span.context is not None
    assert launch_span.parent.span_id == call_span.context.span_id


@pytest.mark.parametrize(('status', 'marked'), [(0, None), (2, True)])
def test_the_span_of_a_call_says_whether_its_result_is_an_error_and_is_not_failed_by_one(
    tmp_path: pathlib.Path,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    status: int,
    *,
    marked: bool | None,
) -> None:
    shell = tool_call_fakes.Starter(lambda process: tool_call_fakes.shim_answers(process, 'text', status=status))
    calls = _tool_calls(tmp_path, shell=shell)

    _Call(calls, 'shell', _shell('ls')).rest()

    (call_span,) = [span for span in recorded_spans.get_finished_spans() if span.name == 'execute_tool shell']
    assert call_span.attributes is not None
    assert call_span.attributes.get('themis.tool.result.is_error') is marked
    assert call_span.status.status_code is trace.StatusCode.UNSET


def test_the_span_of_a_call_without_a_launch_says_that_its_result_is_an_error(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    calls = _tool_calls(tmp_path)

    _Call(calls, 'shell', {'command': 'ls'}).rest()

    (call_span,) = recorded_spans.get_finished_spans()
    assert call_span.name == 'execute_tool shell'
    assert call_span.attributes is not None
    assert call_span.attributes['themis.tool.result.is_error'] is True
