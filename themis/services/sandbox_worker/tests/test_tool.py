"""The ``shell`` tool in the worker: the arguments of a call, the reading of the shim's stdout, and its reply.

Nothing is launched here. The shim's stdout is written out as the shim writes it, and a launch is a
`postern.ProcResult` that a test states. `test_shell_shim.py` runs the real shim through the same code.
"""

from __future__ import annotations

import errno
import logging
import os

import jsonschema
import postern
import pytest
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import launch_failure, tool, tool_tracing
from themis.services.sandbox_worker.tests import fakes

_STARTED = '[shell] started\n'
# The base64 of `one\n` and of `two\n`.
_ONE = b'{"data": "b25lCg=="}\n'
_TWO = b'{"data": "dHdvCg=="}\n'
# What a call's arguments hold where a test states them: the values that JSON carries.
type _Argument = str | float | bool | list[str] | None
_REPLY = b'{"exit": 3, "output": "one\\ntwo\\n[exit] 3", "timings": {"startup_s": 0.25, "run_s": 1.5}}\n'


def test_a_call_without_a_time_limit_gets_the_default() -> None:
    call = tool.arguments({'command': 'ls scratch', 'intent': 'listing the scratch directory'})

    assert call == tool.Arguments(command='ls scratch', intent='listing the scratch directory', timeout_s=120)


@pytest.mark.parametrize('timeout_s', [1, 600, 1800])
def test_a_call_gets_the_time_limit_it_asks_for(timeout_s: int) -> None:
    call = tool.arguments({'command': 'ls', 'intent': 'listing', 'timeout_s': timeout_s})

    assert call.timeout_s == timeout_s


def test_the_deadline_of_a_calls_launch_is_the_kill_margin_after_its_time_limit() -> None:
    call = tool.arguments({'command': 'ls', 'intent': 'listing', 'timeout_s': 600})

    assert call.launch_timeout == 610


@pytest.mark.parametrize(
    ('given', 'told'),
    [
        ({}, 'command is required'),
        ({'intent': 'listing'}, 'command is required'),
        ({'command': 'ls'}, 'intent is required'),
        ({'command': 7, 'intent': 'listing'}, 'command is required and is a string'),
        ({'command': None, 'intent': 'listing'}, 'command is required and is a string'),
        ({'command': ['ls', 'scratch'], 'intent': 'listing'}, 'command is required and is a string'),
        ({'command': 'ls', 'intent': 7}, 'intent is required and is a string'),
        ({'command': 'ls', 'intent': None}, 'intent is required and is a string'),
        ({'command': 'ls', 'intent': 'listing', 'timeout': 60}, r'unknown argument\(s\) timeout;'),
        ({'command': 'ls', 'intent': 'listing', 'b': 1, 'a': 2}, r'unknown argument\(s\) a, b;'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 0}, 'from 1 to 1800'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': -5}, 'from 1 to 1800'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1801}, 'from 1 to 1800'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1.5}, 'a whole number of seconds'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': '60'}, 'a whole number of seconds'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': True}, 'a whole number of seconds'),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': None}, 'a whole number of seconds'),
        ({'command': 'echo a\0b', 'intent': 'printing'}, 'NUL character'),
    ],
)
def test_arguments_that_the_tool_does_not_take_are_refused_in_words_for_the_model(
    given: dict[str, _Argument], told: str
) -> None:
    with pytest.raises(tool.ArgumentsError, match=told) as refused:
        tool.arguments(given)

    assert str(refused.value).startswith('shell: ')


def _checked(given: dict[str, _Argument]) -> bool:
    """Whether `tool.arguments` takes `given`."""
    try:
        tool.arguments(given)
    except tool.ArgumentsError:
        return False
    return True


@pytest.mark.parametrize(
    ('given', 'accepted'),
    [
        ({'command': 'ls', 'intent': 'listing'}, True),
        ({'command': '', 'intent': ''}, True),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1}, True),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1800}, True),
        ({}, False),
        ({'intent': 'listing'}, False),
        ({'command': 'ls'}, False),
        ({'command': 7, 'intent': 'listing'}, False),
        ({'command': None, 'intent': 'listing'}, False),
        ({'command': 'ls', 'intent': ['listing']}, False),
        ({'command': 'ls', 'intent': 'listing', 'cwd': 'scratch'}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 0}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1801}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 1.5}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': '60'}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': True}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': None}, False),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 60.0}, True),
        ({'command': 'ls', 'intent': 'listing', 'timeout_s': 60.5}, False),
    ],
)
def test_the_declared_schema_and_the_check_of_a_calls_arguments_agree(
    given: dict[str, _Argument], accepted: bool
) -> None:
    """The model is given the schema, and the worker checks a call by `arguments`.

    A command with a NUL character is left out: the schema takes every string, and `arguments` refuses that one.
    """
    assert jsonschema.Draft202012Validator(tool.INPUT_SCHEMA).is_valid(given) is accepted
    assert _checked(given) is accepted


def test_the_declared_schema_is_a_schema() -> None:
    jsonschema.Draft202012Validator.check_schema(tool.INPUT_SCHEMA)


def test_the_description_tells_the_model_the_two_time_limits_the_code_sets() -> None:
    assert f'{tool.DEFAULT_TIMEOUT_S} seconds' in tool.DESCRIPTION
    assert f'up to {tool.MAX_TIMEOUT_S}' in tool.DESCRIPTION


def test_a_launchs_command_line_is_the_shim_the_time_limit_and_the_command_as_one_argument() -> None:
    call = tool.Arguments(command='echo "it\'s"; ls', intent='printing', timeout_s=600)

    assert tool.argv(('python3', '-I', '/guest/shell.py'), call) == [
        'python3',
        '-I',
        '/guest/shell.py',
        '600',
        'echo "it\'s"; ls',
    ]


def test_the_reader_gives_each_piece_of_output_and_then_has_the_reply() -> None:
    reader = tool.StreamReader()

    pieces = list(reader.feed(_ONE + _TWO + _REPLY))

    assert pieces == [tool.Piece(b'one\n', None), tool.Piece(b'two\n', None)]
    assert reader.reply() == (tool.Reply(3, 'one\ntwo\n[exit] 3', killed=False), {'startup_s': 0.25, 'run_s': 1.5})
    assert not reader.malformed


def test_a_piece_that_arrives_in_two_chunks_is_given_when_its_line_is_complete() -> None:
    reader = tool.StreamReader()

    before = list(reader.feed(_ONE[:9]))
    after = list(reader.feed(_ONE[9:] + _TWO[:5]))
    last = list(reader.feed(_TWO[5:]))

    assert (before, after, last) == ([], [tool.Piece(b'one\n', None)], [tool.Piece(b'two\n', None)])


def test_a_reply_that_arrives_in_two_chunks_is_the_reply() -> None:
    reader = tool.StreamReader()

    list(reader.feed(_REPLY[:20]))
    unfinished = reader.reply()
    list(reader.feed(_REPLY[20:]))

    assert unfinished is None
    assert reader.reply() == (tool.Reply(3, 'one\ntwo\n[exit] 3', killed=False), {'startup_s': 0.25, 'run_s': 1.5})


def test_a_piece_states_what_was_left_out_before_it() -> None:
    reader = tool.StreamReader()
    line = b'{"data": "dHdvCg==", "skipped": {"bytes": 70000, "newlines": 12, "ends_with_newline": true}}\n'

    (piece,) = reader.feed(line)

    assert piece == tool.Piece(b'two\n', tool.Skipped(bytes=70000, newlines=12, ends_with_newline=True))


def test_a_piece_without_data_states_what_was_left_out_at_the_end() -> None:
    reader = tool.StreamReader()
    line = b'{"data": "", "skipped": {"bytes": 5, "newlines": 0, "ends_with_newline": false}}\n'

    (piece,) = reader.feed(line)

    assert piece == tool.Piece(b'', tool.Skipped(bytes=5, newlines=0, ends_with_newline=False))


def test_a_count_of_the_most_that_the_harness_carries_is_read() -> None:
    reader = tool.StreamReader()
    # 2**64 - 1, the largest `uint64`.
    line = b'{"data": "", "skipped": {"bytes": 18446744073709551615, "newlines": 0, "ends_with_newline": false}}\n'

    (piece,) = reader.feed(line)

    assert piece.skipped == tool.Skipped(bytes=18446744073709551615, newlines=0, ends_with_newline=False)


def test_a_reply_without_timings_is_a_reply() -> None:
    reader = tool.StreamReader()

    list(reader.feed(b'{"exit": 0, "output": "done"}\n'))

    assert reader.reply() == (tool.Reply(0, 'done', killed=False), None)


def test_a_reply_says_that_the_shim_killed_the_command_at_its_time_limit() -> None:
    reader = tool.StreamReader()

    list(reader.feed(b'{"exit": 124, "output": "[exit] 124", "killed": true}\n'))

    assert reader.reply() == (tool.Reply(124, '[exit] 124', killed=True), None)


def test_a_reply_with_the_status_of_a_kill_and_no_word_of_one_is_of_a_command_that_exited_so_itself() -> None:
    reader = tool.StreamReader()

    list(reader.feed(b'{"exit": 124, "output": "[exit] 124"}\n'))

    assert reader.reply() == (tool.Reply(124, '[exit] 124', killed=False), None)


@pytest.mark.parametrize('status', [0, 255])
def test_a_reply_carries_every_status_a_process_can_exit_with(status: int) -> None:
    reader = tool.StreamReader()

    list(reader.feed(b'{"exit": %d, "output": "done"}\n' % status))

    assert reader.reply() == (tool.Reply(status, 'done', killed=False), None)


@pytest.mark.parametrize(
    'stdout',
    [
        b'Traceback (most recent call last):\n',
        b'[]\n',
        b'"data"\n',
        b'7\n',
        b'{"data": "b25lCg==", "data": "dHdvCg=="}\n',
        b'{"exit": 1, "exit": 0, "output": ""}\n',
        b'{"exit": 0, "output": "a", "output": "b"}\n',
        b'{"exit": 0, "output": "a"}\n{"exit": 0, "output": "b"}\n',
        b'{"exit": 0, "output": "a"}\n{"data": "b25lCg=="}\n',
        b'{"exit": 0, "output": "a"}\n\n',
        b'{"data": 7}\n',
        b'{"data": "not base64!"}\n',
        b'{"data": "b25lCg==", "more": 1}\n',
        b'{"data": "b25lCg==", "exit": 0, "output": "a"}\n',
        b'{"data": "b25lCg==", "skipped": 5}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 5, "newlines": 0}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 5, "newlines": 0, "ends_with_newline": true, "more": 1}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": -1, "newlines": 0, "ends_with_newline": true}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 18446744073709551616, "newlines": 0, "ends_with_newline": true}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 5.0, "newlines": 0, "ends_with_newline": true}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": true, "newlines": 0, "ends_with_newline": true}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 5, "newlines": "0", "ends_with_newline": true}}\n',
        b'{"data": "b25lCg==", "skipped": {"bytes": 5, "newlines": 0, "ends_with_newline": 1}}\n',
    ],
    ids=[
        'no JSON',
        'an array',
        'a string',
        'a number',
        'a piece whose data repeats',
        'a reply whose exit repeats',
        'a reply whose output repeats',
        'a reply after the reply',
        'a piece after the reply',
        'an empty line after the reply',
        'data that is no string',
        'data that is no base64',
        'a piece with a member too many',
        'a piece with the members of a reply',
        'skipped that is no object',
        'skipped with a member missing',
        'skipped with a member too many',
        'a negative count',
        'a count of 2**64',
        'a count that is a fraction',
        'a count that is a boolean',
        'a count that is a string',
        'a flag that is a number',
    ],
)
def test_a_line_that_the_shim_does_not_write_makes_the_stdout_malformed_and_leaves_no_reply(stdout: bytes) -> None:
    reader = tool.StreamReader()

    list(reader.feed(stdout))

    assert reader.malformed
    assert reader.reply() is None


def test_a_reader_that_met_a_malformed_line_gives_no_further_piece_and_takes_no_reply() -> None:
    reader = tool.StreamReader()

    pieces = list(reader.feed(_ONE + b'not the shim\n' + _TWO))
    later = list(reader.feed(_TWO + _REPLY))

    assert (pieces, later) == ([tool.Piece(b'one\n', None)], [])
    assert reader.reply() is None


@pytest.mark.parametrize(
    'stdout',
    [
        b'',
        b'{"data": "b25lCg=="}\n',
        b'{"exit": 0, "output": "done"}',
        b'{"exit": 0, "output": "done"}\n{"da',
        b'{"exit": 0}\n',
        b'{"output": "done"}\n',
        b'{"exit": "0", "output": "done"}\n',
        b'{"exit": true, "output": "done"}\n',
        b'{"exit": -1, "output": "done"}\n',
        b'{"exit": 256, "output": "done"}\n',
        b'{"exit": 0.0, "output": "done"}\n',
        b'{"exit": 0, "output": null}\n',
        b'{"exit": 0, "output": "done", "more": 1}\n',
        b'{"exit": 124, "output": "done", "killed": false}\n',
        b'{"exit": 124, "output": "done", "killed": 1}\n',
        b'{}\n',
    ],
    ids=[
        'nothing',
        'pieces alone',
        'a reply without its line feed',
        'bytes after the reply that end no line',
        'no output',
        'no exit',
        'an exit that is a string',
        'an exit that is a boolean',
        'an exit below every status',
        'an exit above every status',
        'an exit that is a fraction',
        'an output that is no string',
        'a member too many',
        'a kill that is stated as false',
        'a kill that is a number',
        'an empty object',
    ],
)
def test_a_stdout_that_does_not_end_with_the_shims_reply_leaves_no_reply(stdout: bytes) -> None:
    reader = tool.StreamReader()

    list(reader.feed(stdout))

    assert reader.reply() is None


def test_a_line_of_the_longest_length_the_shim_writes_is_read() -> None:
    line = b'{"data": "' + b'A' * (tool.MAX_LINE_BYTES - 12) + b'"}'
    assert len(line) == tool.MAX_LINE_BYTES
    reader = tool.StreamReader()

    unfinished = list(reader.feed(line))
    (piece,) = reader.feed(b'\n')

    assert unfinished == []
    assert len(piece.data) == 786_423
    assert not reader.malformed


def test_a_line_longer_than_the_shim_writes_is_malformed_and_gives_no_piece() -> None:
    line = b'{"data": "' + b'A' * (tool.MAX_LINE_BYTES - 8) + b'"}\n'
    reader = tool.StreamReader()

    pieces = list(reader.feed(line))

    assert pieces == []
    assert reader.malformed


def test_a_reply_on_a_line_longer_than_the_shim_writes_is_no_reply() -> None:
    reader = tool.StreamReader()

    list(reader.feed(b'{"exit": 0, "output": "' + b'a' * tool.MAX_LINE_BYTES + b'"}\n'))

    assert reader.malformed
    assert reader.reply() is None


def test_bytes_past_the_longest_line_are_malformed_before_their_line_ends() -> None:
    """The reader holds an unfinished line in memory, so a guest that never ends one is cut off at the bound."""
    reader = tool.StreamReader()

    list(reader.feed(b'A' * (tool.MAX_LINE_BYTES + 1)))

    assert reader.malformed


def _read(stdout: bytes) -> tool.StreamReader:
    reader = tool.StreamReader()
    for _ in reader.feed(stdout):
        pass
    return reader


def test_the_reply_of_a_launch_is_the_commands_status_and_the_models_text() -> None:
    result = postern.ProcResult(0, '', _STARTED)

    assert tool.reply(result, _read(_ONE + _TWO + _REPLY), 130) == tool.Reply(3, 'one\ntwo\n[exit] 3', killed=False)


def test_what_the_shim_measured_goes_on_the_calls_span(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.step('execute_tool shell'):
        tool.reply(postern.ProcResult(0, '', _STARTED), _read(_REPLY), 130)

    (span,) = recorded_spans.get_finished_spans()
    assert span.attributes == {'themis.guest.startup.duration': 0.25, 'themis.guest.run.duration': 1.5}


@pytest.mark.parametrize(
    ('result', 'told'),
    [
        (postern.ProcResult(1, '', "bwrap: Can't find source path /x: No such file or directory"), 'could not be set'),
        (postern.ProcResult(127, '', "postern: cannot exec 'python3'"), 'ended with status 127 before the tool'),
        (postern.ProcResult(124, '', '', timed_out=True), 'stopped at its time limit before the tool had started'),
    ],
    ids=['a bind that was not made', 'an exit before the start line', 'a deadline before the start line'],
)
def test_a_launch_that_ended_before_the_shim_said_it_started_ran_nothing(result: postern.ProcResult, told: str) -> None:
    with pytest.raises(launch_failure.GuestNotStartedError, match=told) as raised:
        tool.reply(result, _read(b''), 130)

    assert str(raised.value).startswith('shell: ')
    assert 'nothing ran' in str(raised.value)


def test_a_launch_that_exited_non_zero_after_the_shim_started_has_an_outcome_nobody_knows() -> None:
    result = postern.ProcResult(137, '', f'{_STARTED}Killed\n')

    with pytest.raises(launch_failure.GuestDiedError, match='ended with status 137') as raised:
        tool.reply(result, _read(_ONE), 130)

    assert 'what it did is not known' in str(raised.value)


def test_a_reply_on_the_stdout_of_a_launch_that_exited_non_zero_is_not_the_calls_result() -> None:
    result = postern.ProcResult(137, '', _STARTED)

    with pytest.raises(launch_failure.GuestDiedError):
        tool.reply(result, _read(_REPLY), 130)


def test_a_launch_killed_at_postern_s_deadline_after_the_shim_started_is_told_with_the_deadline() -> None:
    result = postern.ProcResult(124, '', _STARTED, timed_out=True)

    with pytest.raises(launch_failure.NoReplyError) as raised:
        tool.reply(result, _read(_ONE), 130)

    assert str(raised.value) == 'shell: the guest was killed after 130 s'


@pytest.mark.parametrize(
    ('stdout', 'told'),
    [
        (b'', 'shell: the guest printed no reply'),
        (_ONE, 'shell: the guest printed no reply'),
        (_REPLY[:-1], 'shell: the guest printed no reply'),
        (b'{"exit": 0}\n', 'shell: the guest printed no reply'),
        (b'Traceback (most recent call last):\n', 'shell: the guest printed a malformed reply'),
        (_REPLY + _REPLY, 'shell: the guest printed a malformed reply'),
        (b'{"exit": 0, "output": "/srv/host/path"} trailing\n', 'shell: the guest printed a malformed reply'),
    ],
    ids=[
        'nothing',
        'pieces alone',
        'a reply without its line feed',
        'a reply without its output',
        'no JSON',
        'two replies',
        'a reply with more on its line',
    ],
)
def test_a_launch_that_exited_zero_without_the_shims_reply_is_told_without_a_word_of_its_stdout(
    stdout: bytes, told: str
) -> None:
    with pytest.raises(launch_failure.NoReplyError) as raised:
        tool.reply(postern.ProcResult(0, '', _STARTED), _read(stdout), 130)

    assert str(raised.value) == told


def test_what_bubblewrap_said_of_a_guest_it_did_not_start_goes_to_the_log_and_not_to_the_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    host_path = '/srv/host/hatch/files.sock'
    result = postern.ProcResult(1, '', f"bwrap: Can't find source path {host_path}: No such file or directory")

    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestNotStartedError) as raised,
    ):
        tool.reply(result, _read(b''), 130)

    assert host_path not in str(raised.value)
    assert 'bwrap' not in str(raised.value)
    assert host_path in caplog.text


class _Launcher:
    """Stands in for the sandbox of the worker's own commands: every launch ends as `result`.

    Attributes:
        launches: The argv, the deadline and the output cap of each launch.
    """

    def __init__(self, result: postern.ProcResult) -> None:
        self._result = result
        self.launches: list[tuple[list[str], float, int | None]] = []

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        self.launches.append((argv, timeout, max_output))
        return self._result


class _NeverLaunched:
    """A sandbox for a call that has to end before its launch."""

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del timeout, max_output
        raise AssertionError(f'launched {argv}')


def test_a_command_of_the_workers_own_runs_through_the_shim_and_gives_its_status_and_text() -> None:
    sandbox = _Launcher(fakes.shell_reply('nothing to commit\n[exit] 1', status=1))

    ran = tool.run_command(sandbox, fakes.SHELL_ARGV, 'git commit -m notes', timeout=30)

    assert ran == (1, 'nothing to commit\n[exit] 1')
    assert sandbox.launches == [([*fakes.SHELL_ARGV, '20', 'git commit -m notes'], 30, tool.MAX_REPLY_BYTES)]


def test_a_command_of_the_workers_own_gets_its_reply_past_the_pieces_of_its_output() -> None:
    sandbox = _Launcher(postern.ProcResult(0, (_ONE + _TWO + _REPLY).decode(), _STARTED))

    assert tool.run_command(sandbox, fakes.SHELL_ARGV, 'ls', timeout=30) == (3, 'one\ntwo\n[exit] 3')


def test_a_launch_that_printed_more_than_the_worker_buffers_has_no_reply() -> None:
    cut = postern.ProcResult(0, (_ONE + _REPLY).decode(), _STARTED, truncated=True)

    with pytest.raises(launch_failure.NoReplyError) as raised:
        tool.run_command(_Launcher(cut), fakes.SHELL_ARGV, 'yes', timeout=30)

    assert str(raised.value) == 'shell: the guest printed more than 1048576 bytes'


def test_a_launch_of_the_workers_own_that_never_started_ran_nothing() -> None:
    not_started = postern.ProcResult(1, '', 'bwrap: setting up uid map: Permission denied')

    with pytest.raises(launch_failure.GuestNotStartedError, match='nothing ran'):
        tool.run_command(_Launcher(not_started), fakes.SHELL_ARGV, 'ls', timeout=30)


@pytest.mark.parametrize('timeout', [10, 5])
def test_a_deadline_that_leaves_the_command_no_time_inside_the_kill_margin_is_refused_before_a_launch(
    timeout: float,
) -> None:
    with pytest.raises(ValueError, match='kill margin'):
        tool.run_command(_NeverLaunched(), fakes.SHELL_ARGV, 'ls', timeout=timeout)


def _refused_spawn(code: int) -> postern.IsolationError:
    """What postern raises when the kernel answers `code` to the spawn of its launch program."""
    program = '/opt/venv/lib/python3.13/site-packages/postern/_bin/postern-launch'
    answered = OSError(code, os.strerror(code), program)
    error = postern.IsolationError(f'cannot start {program}: {answered}')
    error.__cause__ = answered
    return error


def test_a_command_too_long_for_the_kernel_is_told_with_its_length_and_without_its_text() -> None:
    command = ': ' + 'x' * 200_000

    told = tool.too_long(command, _refused_spawn(errno.E2BIG))

    assert told == (
        'shell: the command is too long to pass to the sandbox (200,002 characters); '
        'shorten it, or write it to a script file and run that'
    )


@pytest.mark.parametrize(
    'error',
    [
        _refused_spawn(errno.ENOENT),
        postern.IsolationError('sandbox failed to launch'),
        OSError(errno.E2BIG, os.strerror(errno.E2BIG)),
        RuntimeError("can't start new thread"),
    ],
    ids=['another refusal of the spawn', 'no cause', 'not raised by postern', 'another error'],
)
def test_a_launch_that_failed_for_another_reason_is_not_explained_by_the_command(error: Exception) -> None:
    assert tool.too_long('ls', error) is None
