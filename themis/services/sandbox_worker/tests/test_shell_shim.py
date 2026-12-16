"""The shim the ``shell`` tool runs a command through, and what the worker reads of what it prints.

The shim runs here on the host interpreter rather than inside postern. What is under test is its own behaviour: the
shell it runs the command under, the bounds it applies, the text it writes and the pieces of output it passes on
while the command runs, none of which depends on the sandbox around it. The commands are real, under the host's
``/bin/bash``. The rate at which output is passed on is tested on the relay itself, with a clock that the test
moves.
"""

from __future__ import annotations

import base64
import ctypes
import errno
import json
import logging
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Iterable
from typing import NoReturn

import postern
import pytest
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import launch_failure, tool, tool_tracing
from themis.services.sandbox_worker.guest import shell

_BOUND_S = 30  # a shim that failed to bound its command fails this way, never by hanging the suite
# One, two, three and four bytes as UTF-8, so a cut counted in bytes lands inside a character.
_MULTIBYTE = 'aé漢😀'
_LEFT_OUT = re.compile(r'\n\[shell\] ([\d,]+) characters left out\n')
_KEPT_FILE = re.compile(r'[0-9a-f]{32}\.txt')
_SHIM_ARGV = (sys.executable, '-I', shell.__file__)
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
# `shell.run` in an interpreter of its own, as in the guest. Called in this process it would fork a process that
# may have gRPC threads running, and such a fork logs to the child's stderr, which is the command's output.
_RUN = """\
import json, pathlib, sys
from themis.services.sandbox_worker.guest import shell
command, bound, settle, directory = sys.argv[1:]
lines = []
reply = shell.run(
    command, bound=float(bound), settle=float(settle), directory=pathlib.Path(directory), relay=lines.append
)
json.dump({'reply': reply, 'lines': b''.join(lines).decode('ascii').splitlines()}, sys.stdout)
"""
# What a command that printed `progress` and then overran a bound of one second is told.
_KILLED_AFTER_PROGRESS = f'progress\n[shell] command killed after 1 s\n[exit] {shell.KILLED}'
# Where a test leaves a job running, the job outlasts any wait, so how long the wait is decides nothing.
_SHORT_SETTLE_S = 0.2
_OUTLASTS_ANY_WAIT = 'sleep 600'


def _relayed(
    command: str, tmp_path: pathlib.Path, *, bound: float = _BOUND_S, settle: float = _BOUND_S
) -> tuple[shell.Reply, list[str]]:
    """What `shell.run` gives for ``command``, and the lines that it had given its relay when it returned.

    A long output is kept under ``tmp_path``. The output gets as long to end after the command as the command gets
    to run, so no result turns on how fast this machine is: an output that ends is read to its end as soon as it
    does.
    """
    argv = [sys.executable, '-c', _RUN, command, str(bound), str(settle), str(tmp_path / 'shell-output')]
    ran = subprocess.run(  # noqa: S603
        argv, cwd=_REPO_ROOT, capture_output=True, text=True, timeout=3 * _BOUND_S, check=True
    )
    printed = json.loads(ran.stdout)
    return printed['reply'], printed['lines']


def _run(command: str, tmp_path: pathlib.Path, *, bound: float = _BOUND_S, settle: float = _BOUND_S) -> shell.Reply:
    """What `shell.run` gives for ``command``, keeping a long output under ``tmp_path``."""
    reply, _ = _relayed(command, tmp_path, bound=bound, settle=settle)
    return reply


def _kept(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    directory = tmp_path / 'shell-output'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _notice(reply: shell.Reply, preview: str) -> str:
    """What the shim wrote of its own ahead of ``preview``, which the text has to end with."""
    notice = reply['output'].removesuffix(f'\n{preview}')
    assert notice != reply['output']
    assert all(line.startswith('[shell] ') for line in notice.split('\n'))
    return notice


def _python(snippet: str) -> str:
    return f'{shlex.quote(sys.executable)} -c {shlex.quote(snippet)}'


def _text(length: int, alphabet: str = 'abcdefghij') -> str:
    return (alphabet * (length // len(alphabet) + 1))[:length]


def _printing(length: int, alphabet: str = 'abcdefghij') -> str:
    """A command that prints `_text(length, alphabet)` and no newline."""
    snippet = (
        f'import sys; alphabet = {alphabet!r}; '
        f'sys.stdout.write((alphabet * ({length} // len(alphabet) + 1))[:{length}])'
    )
    return _python(snippet)


def test_a_command_that_succeeds_is_given_back_whole(tmp_path: pathlib.Path) -> None:
    assert _run('echo one; echo two', tmp_path) == {'exit': 0, 'output': 'one\ntwo'}


def test_a_command_that_prints_nothing_reads_as_no_output(tmp_path: pathlib.Path) -> None:
    assert _run('true', tmp_path) == {'exit': 0, 'output': shell.NO_OUTPUT}


def test_stdout_and_stderr_are_one_stream_in_the_order_written(tmp_path: pathlib.Path) -> None:
    reply = _run('echo a; echo b >&2; echo c; echo d >&2', tmp_path)
    assert reply == {'exit': 0, 'output': 'a\nb\nc\nd'}


def test_the_command_runs_under_bash(tmp_path: pathlib.Path) -> None:
    assert _run('echo "$0"', tmp_path)['output'] == shell.SHELL
    assert _run('[[ -o posix ]] || echo bash', tmp_path)['output'] == 'bash'


@pytest.mark.parametrize(
    ('command', 'status', 'printed'),
    [
        ('[[ abc == a* ]] && echo matched', 0, 'matched'),
        ('set -o pipefail; false | true', 1, '[exit] 1'),
        ('time true', 0, 'real'),
    ],
)
def test_a_bash_only_construct_works(tmp_path: pathlib.Path, command: str, status: int, printed: str) -> None:
    reply = _run(command, tmp_path)
    assert reply['exit'] == status
    assert printed in reply['output']


def test_a_python_the_command_spawns_writes_unbuffered(tmp_path: pathlib.Path) -> None:
    assert _run(_python('import sys; print(sys.stdout.write_through)'), tmp_path)['output'] == 'True'


def test_an_output_at_the_inline_limit_is_returned_whole_and_no_file_is_kept(tmp_path: pathlib.Path) -> None:
    reply = _run(_printing(shell.INLINE_LIMIT), tmp_path)
    assert reply == {'exit': 0, 'output': _text(shell.INLINE_LIMIT)}
    assert _kept(tmp_path) == []


@pytest.mark.parametrize('length', [shell.INLINE_LIMIT + 1, 157_000])
def test_an_output_past_the_inline_limit_is_kept_in_a_file_and_previewed(tmp_path: pathlib.Path, length: int) -> None:
    reply = _run(_printing(length), tmp_path)
    (kept,) = _kept(tmp_path)
    notice = _notice(reply, _text(shell.PREVIEW))
    assert reply['exit'] == 0
    assert kept.read_text('utf-8') == _text(length)
    for told in (f'{length:,}', f'{shell.INLINE_LIMIT:,}', str(kept), f'{shell.PREVIEW:,}'):
        assert told in notice
    assert len(notice.split('\n')) == 2


@pytest.mark.parametrize(
    ('command', 'lines', 'told'),
    [
        ('seq 1 20000', 20_000, ' characters in 20,000 lines, '),
        ('seq 1 20000; printf unfinished', 20_001, ' characters in 20,001 lines, '),
        (_printing(shell.INLINE_LIMIT + 1), 1, ' characters in 1 line, '),
    ],
    ids=['every-line-ended', 'last-line-open', 'one-line'],
)
def test_the_notice_of_a_kept_output_counts_its_lines(
    tmp_path: pathlib.Path, command: str, lines: int, told: str
) -> None:
    """A last line without a newline counts, as it does for a reader that numbers the file's lines."""
    reply = _run(command, tmp_path)
    (kept,) = _kept(tmp_path)
    assert len(kept.read_text('utf-8').splitlines()) == lines
    assert told in reply['output'].partition('\n')[0]


def test_the_limits_count_characters_and_never_cut_inside_one(tmp_path: pathlib.Path) -> None:
    """A character of several bytes counts once, and no cut or read boundary leaves half of one behind."""
    inline = _run(_printing(shell.INLINE_LIMIT, _MULTIBYTE), tmp_path)
    assert inline['output'] == _text(shell.INLINE_LIMIT, _MULTIBYTE)

    length = 10 * shell.INLINE_LIMIT + 1
    reply = _run(_printing(length, _MULTIBYTE), tmp_path)
    (kept,) = _kept(tmp_path)
    assert kept.read_text('utf-8') == _text(length, _MULTIBYTE)
    assert reply['output'].split('\n', 2)[2] == _text(shell.PREVIEW, _MULTIBYTE)

    failed = _run(f'{_printing(length, _MULTIBYTE)}; exit 1', tmp_path)
    head, tail = _LEFT_OUT.split(failed['output'].removesuffix('\n[exit] 1'))[::2]
    assert _text(length, _MULTIBYTE).startswith(head)
    assert _text(length, _MULTIBYTE).endswith(tail)
    assert '�' not in failed['output']


@pytest.mark.parametrize(
    ('command', 'told'),
    [
        (r"printf 'a\377\376b'", 'a��b'),
        (r"printf 'ok\346\274'", 'ok�'),  # the first two bytes of a three-byte character, then the end
    ],
)
def test_bytes_that_are_not_utf8_are_replaced_and_never_raise(tmp_path: pathlib.Path, command: str, told: str) -> None:
    assert _run(command, tmp_path) == {'exit': 0, 'output': told}


def test_an_output_at_the_file_limit_is_kept_whole(tmp_path: pathlib.Path) -> None:
    reply = _run(f"head -c {shell.FILE_LIMIT_BYTES} /dev/zero | tr '\\0' x", tmp_path)
    (kept,) = _kept(tmp_path)
    assert kept.read_text('utf-8') == 'x' * shell.FILE_LIMIT_BYTES
    assert f'all of it is in {kept}' in reply['output'].partition('\n')[0]


def test_an_output_past_the_file_limit_is_cut_in_the_file_and_the_notice_says_so(tmp_path: pathlib.Path) -> None:
    length = shell.FILE_LIMIT_BYTES + 1_234
    reply = _run(f"head -c {length} /dev/zero | tr '\\0' x", tmp_path)
    (kept,) = _kept(tmp_path)
    notice = _notice(reply, 'x' * shell.PREVIEW)
    assert reply['exit'] == 0
    assert kept.read_text('utf-8') == 'x' * shell.FILE_LIMIT_BYTES
    for told in (f'{length:,}', f'{shell.FILE_LIMIT_BYTES:,}', str(kept), f'{shell.PREVIEW:,}'):
        assert told in notice


def test_the_file_limit_counts_bytes_and_never_cuts_inside_a_character(tmp_path: pathlib.Path) -> None:
    """The file is what takes the worker's memory, so characters of several bytes each do not make it larger."""
    wide = '漢'
    width = len(wide.encode())
    assert shell.FILE_LIMIT_BYTES % width, 'the limit has to fall inside a character for the cut to be seen'
    fit = shell.FILE_LIMIT_BYTES // width
    reply = _run(_printing(fit + 1_234, wide), tmp_path)
    (kept,) = _kept(tmp_path)
    assert kept.stat().st_size == fit * width
    assert kept.read_text('utf-8') == wide * fit
    size = reply['output'].partition('\n')[0]
    assert f'its first {fit:,} characters are in {kept} and the rest was discarded' in size


def _keep(directory: pathlib.Path, written: int) -> pathlib.Path:
    """Keep one long output under ``directory``, as written at second ``written``."""
    capture = shell._Capture(directory)
    capture.feed(b'x' * (shell.INLINE_LIMIT + 1))
    capture.finish(keep_file=True)
    assert capture.file is not None
    os.utime(capture.file, (written, written))
    return capture.file


def test_the_directory_holds_the_most_recent_kept_files_and_no_more(tmp_path: pathlib.Path) -> None:
    """A model that prints a kept file whole gets another, so without a bound the files fill the workspace."""
    directory = tmp_path / 'shell-output'
    files = [_keep(directory, written) for written in range(1, shell.FILES_KEPT + 4)]
    assert sorted(directory.iterdir()) == sorted(files[-shell.FILES_KEPT :])
    assert sum(file.stat().st_size for file in directory.iterdir()) <= shell.FILES_KEPT * shell.FILE_LIMIT_BYTES


def test_a_file_of_the_models_own_in_the_directory_is_not_removed(tmp_path: pathlib.Path) -> None:
    directory = tmp_path / 'shell-output'
    directory.mkdir()
    own = directory / 'notes.txt'
    own.write_text('mine', 'utf-8')
    os.utime(own, (0, 0))
    for written in range(1, shell.FILES_KEPT + 2):
        _keep(directory, written)
    assert own.read_text('utf-8') == 'mine'


def test_a_failing_long_output_costs_no_kept_file(tmp_path: pathlib.Path) -> None:
    """Its own file is removed, so room made for it would cost an output the model was told is there."""
    directory = tmp_path / 'shell-output'
    files = [_keep(directory, written) for written in range(1, shell.FILES_KEPT + 1)]
    reply = _run(f'{_printing(shell.INLINE_LIMIT + 1)}; exit 1', tmp_path)
    assert reply['exit'] == 1
    assert _kept(tmp_path) == sorted(files)


def test_an_output_that_cannot_be_kept_is_still_given_and_the_notice_says_so(tmp_path: pathlib.Path) -> None:
    """The command has run by the time the file fails, so its result goes back all the same."""
    (tmp_path / 'shell-output').write_text('in the way', 'utf-8')
    reply = _run(_printing(shell.INLINE_LIMIT + 1), tmp_path)
    notice, _, given = reply['output'].partition('\n')
    assert reply['exit'] == 0
    assert f'the full output could not be kept in a file under {tmp_path / "shell-output"} (' in notice
    assert notice.endswith(f'its first {shell.INLINE_LIMIT:,} characters follow')
    assert given == _text(shell.INLINE_LIMIT)


def _once_kept(directory: pathlib.Path, then: str) -> str:
    """A command that prints a long output, waits for the shim to have a file for it in ``directory``, then ``then``."""
    kept = f'ls {shlex.quote(str(directory))} 2>/dev/null | grep -q .'
    return f'{_printing(shell.INLINE_LIMIT + 1)}; until {kept}; do sleep 0.05; done; {then}'


def test_a_kept_file_the_command_removed_is_not_named_as_holding_the_output(tmp_path: pathlib.Path) -> None:
    """A write to a removed file succeeds, so the shim would otherwise name a file that is not there."""
    directory = tmp_path / 'shell-output'
    reply = _run(_once_kept(directory, f'rm -r {shlex.quote(str(directory))}'), tmp_path)
    notice, _, given = reply['output'].partition('\n')
    assert reply['exit'] == 0
    assert 'it was removed while the command ran' in notice
    assert not _KEPT_FILE.search(notice)
    assert given == _text(shell.INLINE_LIMIT)


@pytest.mark.skipif(os.geteuid() == 0, reason='root removes a file from a directory it cannot write')
def test_a_failing_commands_file_that_cannot_be_removed_does_not_cost_the_reply(tmp_path: pathlib.Path) -> None:
    directory = tmp_path / 'shell-output'
    try:
        reply = _run(_once_kept(directory, f'chmod a-w {shlex.quote(str(directory))}; exit 1'), tmp_path)
    finally:
        directory.chmod(0o755)
    (left,) = _kept(tmp_path)
    assert reply['exit'] == 1
    assert _LEFT_OUT.search(reply['output'])
    assert len(reply['output']) <= shell.FAILURE_LIMIT
    assert reply['output'].endswith(
        f'\n[shell] the output was left in {left}, which could not be removed (Permission denied)\n[exit] 1'
    )


def test_a_command_that_fails_is_given_back_with_its_status(tmp_path: pathlib.Path) -> None:
    assert _run('echo out; echo oops >&2; exit 3', tmp_path) == {'exit': 3, 'output': 'out\noops\n[exit] 3'}
    assert _run('exit 7', tmp_path) == {'exit': 7, 'output': '[exit] 7'}


def test_a_failing_output_that_fits_the_failure_limit_is_whole_and_one_character_more_is_not(
    tmp_path: pathlib.Path,
) -> None:
    fits = shell.FAILURE_LIMIT - len('\n[exit] 1')
    whole = _run(f'{_printing(fits)}; exit 1', tmp_path)
    assert whole['output'] == f'{_text(fits)}\n[exit] 1'
    assert len(whole['output']) == shell.FAILURE_LIMIT

    clipped = _run(f'{_printing(fits + 1)}; exit 1', tmp_path)
    assert _LEFT_OUT.search(clipped['output'])
    assert len(clipped['output']) <= shell.FAILURE_LIMIT


@pytest.mark.parametrize('length', [shell.INLINE_LIMIT + 1, 157_000])
def test_a_long_failing_output_is_its_two_ends_and_a_true_count_of_what_lies_between(
    tmp_path: pathlib.Path, length: int
) -> None:
    reply = _run(f'{_printing(length)}; exit 2', tmp_path)
    head, left_out, tail = _LEFT_OUT.split(reply['output'].removesuffix('\n[exit] 2'))
    assert reply['exit'] == 2
    assert len(reply['output']) <= shell.FAILURE_LIMIT
    assert head
    assert _text(length).startswith(head)
    assert tail
    assert _text(length).endswith(tail)
    assert len(head) + int(left_out.replace(',', '')) + len(tail) == length
    assert _kept(tmp_path) == []


def test_a_command_that_overruns_is_killed_at_its_bound_with_its_output_intact(tmp_path: pathlib.Path) -> None:
    """The progress a run printed before stalling survives the kill, and the model is told which bound fired."""
    started = time.monotonic()
    reply = _run(_python('import time; print("progress"); time.sleep(60)'), tmp_path, bound=1)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply == {'exit': shell.KILLED, 'output': _KILLED_AFTER_PROGRESS, 'killed': True}


def test_the_kill_reaches_a_pipeline_the_shell_forked(tmp_path: pathlib.Path) -> None:
    """The shell forks a pipeline's stages; killing the shell alone leaves them holding the pipe open."""
    started = time.monotonic()
    reply = _run(f'{_python("import time; time.sleep(60)")} | cat', tmp_path, bound=1)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply['exit'] == shell.KILLED


def test_a_command_killed_while_it_floods_the_pipe_is_clipped_and_keeps_no_file(tmp_path: pathlib.Path) -> None:
    started = time.monotonic()
    reply = _run('yes', tmp_path, bound=1)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply['exit'] == shell.KILLED
    assert len(reply['output']) <= shell.FAILURE_LIMIT
    assert _LEFT_OUT.search(reply['output'])
    assert reply['output'].endswith(f'\n[shell] command killed after 1 s\n[exit] {shell.KILLED}')
    assert _kept(tmp_path) == []


def test_a_command_that_exits_with_the_kill_status_itself_is_not_said_to_be_killed(tmp_path: pathlib.Path) -> None:
    assert _run(f'exit {shell.KILLED}', tmp_path) == {'exit': shell.KILLED, 'output': f'[exit] {shell.KILLED}'}


def test_a_command_ended_by_a_signal_reads_as_the_shells_status_for_it(tmp_path: pathlib.Path) -> None:
    assert _run('kill -TERM $$', tmp_path)['exit'] == 128 + 15


def test_a_background_job_does_not_hold_the_call_open_and_the_model_is_told_it_was_killed(
    tmp_path: pathlib.Path,
) -> None:
    """The job inherits the pipe, so a read to its end would last as long as the job does."""
    started = time.monotonic()
    reply = _run(f'{_OUTLASTS_ANY_WAIT} & echo started', tmp_path, settle=_SHORT_SETTLE_S)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply == {'exit': 0, 'output': f'started\n{shell.LEFT_RUNNING}'}


def test_output_a_killed_process_substitution_never_wrote_is_said_to_be_missing(tmp_path: pathlib.Path) -> None:
    """The shell exits at once and the substitution is killed before it writes, which would read as no output."""
    reply = _run(f'echo important > >({_OUTLASTS_ANY_WAIT}; cat)', tmp_path, settle=_SHORT_SETTLE_S)
    assert reply == {'exit': 0, 'output': f'{shell.NO_OUTPUT}\n{shell.LEFT_RUNNING}'}


def test_a_failing_command_that_left_a_job_running_is_told_so_before_its_status(tmp_path: pathlib.Path) -> None:
    reply = _run(f'{_OUTLASTS_ANY_WAIT} & echo started; exit 3', tmp_path, settle=_SHORT_SETTLE_S)
    assert reply == {'exit': 3, 'output': f'started\n{shell.LEFT_RUNNING}\n[exit] 3'}


def test_a_job_left_writing_without_end_does_not_hold_the_call_open(tmp_path: pathlib.Path) -> None:
    """Its pipe always has more to read, so a read of what is ready has to stop at what a pipe can hold."""
    started = time.monotonic()
    reply = _run('yes & echo started', tmp_path, settle=_SHORT_SETTLE_S)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply['exit'] == 0
    assert shell.LEFT_RUNNING in reply['output'].split('\n')


def test_a_job_the_command_waits_for_is_in_the_result_whole(tmp_path: pathlib.Path) -> None:
    assert _run('(sleep 0.3; echo late) & echo early; wait', tmp_path) == {'exit': 0, 'output': 'early\nlate'}


def test_a_job_that_closed_its_output_is_killed_without_a_word(tmp_path: pathlib.Path) -> None:
    """Nothing of the output can be missing once no process holds it open."""
    started = time.monotonic()
    reply = _run(f'{_OUTLASTS_ANY_WAIT} > /dev/null 2>&1 & echo started', tmp_path)
    assert time.monotonic() - started < _BOUND_S / 2
    assert reply == {'exit': 0, 'output': 'started'}


@pytest.mark.parametrize('length', [2, shell.INLINE_LIMIT])
def test_an_output_read_after_the_wait_is_over_is_whole_and_no_process_is_said_to_be_left(
    tmp_path: pathlib.Path, length: int
) -> None:
    """With no wait at all the shim reads late what the command wrote, as it does on a machine too busy to read."""
    assert _run(_printing(length), tmp_path, settle=0) == {'exit': 0, 'output': _text(length)}


def test_what_a_pipe_holds_is_read_without_waiting_and_its_end_is_told_from_a_writer_left(
    tmp_path: pathlib.Path,
) -> None:
    capture = shell._Capture(tmp_path)
    output = shell._Output(capture, shell._Relay(shell._discard))
    reading, writing = os.pipe()
    with os.fdopen(reading, 'rb', buffering=0) as source:
        with os.fdopen(writing, 'wb', buffering=0) as sink:
            sink.write(b'first')
            assert not shell._read_ready(source.fileno(), output)
            sink.write(b' second')
        assert shell._read_ready(source.fileno(), output)
    assert capture.head == 'first second'


def test_a_background_job_that_has_ended_leaves_the_result_as_it_is(tmp_path: pathlib.Path) -> None:
    """The job is a zombie when the shell has exited, and signalling a process group of zombies is an error on macOS."""
    assert _run('true & echo started', tmp_path) == {'exit': 0, 'output': 'started'}


def test_a_command_that_starts_with_a_dash_is_a_command_and_not_an_option_of_the_shell(tmp_path: pathlib.Path) -> None:
    reply = _run('-x', tmp_path)
    assert reply['exit'] == 127
    assert 'command not found' in reply['output']


@pytest.mark.parametrize(
    ('command', 'reply'),
    [
        ('echo through > >(cat)', {'exit': 0, 'output': 'through'}),
        ("echo oops 2> >(sed 's/^/E:/' >&2) >&2; exit 1", {'exit': 1, 'output': 'E:oops\n[exit] 1'}),
    ],
)
def test_output_written_through_a_process_substitution_is_in_the_result(
    tmp_path: pathlib.Path, command: str, reply: shell.Reply
) -> None:
    """The shell exits without waiting for the substitution, which writes its output a moment later."""
    assert _run(command, tmp_path) == reply


def test_the_reply_of_the_longest_inline_output_fits_in_the_longest_line_the_worker_reads(
    tmp_path: pathlib.Path,
) -> None:
    """The bound on a line is a backstop: the shim's own limits are what a command meets."""
    reply = _run(_printing(shell.INLINE_LIMIT, '😀'), tmp_path)
    assert reply['output'] == '😀' * shell.INLINE_LIMIT
    assert len(json.dumps(reply).encode()) < tool.MAX_LINE_BYTES


class _Clock:
    """A clock that a test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _pieces(lines: Iterable[bytes | str]) -> list[dict[str, object]]:
    """The pieces that `lines` pass on, as the shim writes them, each with its data decoded."""
    pieces: list[dict[str, object]] = []
    for line in lines:
        piece = json.loads(line)
        pieces.append({**piece, shell.DATA: base64.b64decode(piece[shell.DATA])})
    return pieces


def _passed_on(written: list[bytes]) -> list[dict[str, object]]:
    """The pieces in what a relay wrote, where each write is whole lines."""
    return _pieces(b''.join(written).splitlines())


def _data(piece: dict[str, object]) -> bytes:
    data = piece[shell.DATA]
    assert isinstance(data, bytes)
    return data


def _skipped_bytes(piece: dict[str, object]) -> int:
    skipped = piece.get(shell.SKIPPED, {'bytes': 0})
    assert isinstance(skipped, dict)
    return skipped['bytes']


def test_output_is_passed_on_as_a_line_of_json_with_its_bytes_in_base64() -> None:
    written: list[bytes] = []
    relay = shell._Relay(written.append, _Clock())

    relay.feed(b'one\n')
    relay.flush()

    assert written == [b'{"data": "b25lCg=="}\n']


def test_a_relay_that_was_fed_nothing_writes_nothing() -> None:
    written: list[bytes] = []
    relay = shell._Relay(written.append, _Clock())

    relay.flush()
    relay.flush(final=True)

    assert written == []
    assert relay.due_in() is None


@pytest.mark.parametrize(
    ('left_out', 'skipped'),
    [
        (b'left\nout\n', {'bytes': 9, 'newlines': 2, 'ends_with_newline': True}),
        (b'left\nout', {'bytes': 8, 'newlines': 1, 'ends_with_newline': False}),
        (b'\n', {'bytes': 1, 'newlines': 1, 'ends_with_newline': True}),
        (b'x', {'bytes': 1, 'newlines': 0, 'ends_with_newline': False}),
    ],
)
def test_output_past_the_allowance_is_left_out_and_the_next_piece_states_it(
    left_out: bytes, skipped: dict[str, object]
) -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)

    relay.feed(b'a' * shell.RELAY_BURST_BYTES + left_out)
    clock.now += 1.0
    relay.feed(b'next\n')
    relay.flush()

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES},
        {'data': b'next\n', 'skipped': skipped},
    ]


def test_what_is_left_out_over_several_reads_is_counted_together() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)

    relay.feed(b'a' * shell.RELAY_BURST_BYTES)
    relay.feed(b'one\n')
    relay.feed(b'two')
    clock.now += 1.0
    relay.feed(b'next\n')
    relay.flush()

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES},
        {'data': b'next\n', 'skipped': {'bytes': 7, 'newlines': 1, 'ends_with_newline': False}},
    ]


def test_output_left_out_at_the_end_is_stated_by_a_last_piece_without_data() -> None:
    written: list[bytes] = []
    relay = shell._Relay(written.append, _Clock())

    relay.feed(b'a' * shell.RELAY_BURST_BYTES + b'the end\n')
    relay.flush(final=True)

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES},
        {'data': b'', 'skipped': {'bytes': 8, 'newlines': 1, 'ends_with_newline': True}},
    ]


def test_the_allowance_grows_with_time_at_the_relays_rate() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)

    relay.feed(b'a' * shell.RELAY_BURST_BYTES)
    clock.now += 1.0
    relay.feed(b'b' * shell.RELAY_BYTES_PER_S + b'c' * 100)
    relay.flush(final=True)

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES + b'b' * shell.RELAY_BYTES_PER_S},
        {'data': b'', 'skipped': {'bytes': 100, 'newlines': 0, 'ends_with_newline': False}},
    ]


def test_a_quiet_stretch_does_not_raise_the_allowance_past_the_burst() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)

    clock.now += 3600.0
    relay.feed(b'a' * shell.RELAY_BURST_BYTES + b'b')
    relay.flush(final=True)

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES},
        {'data': b'', 'skipped': {'bytes': 1, 'newlines': 0, 'ends_with_newline': False}},
    ]


def test_once_output_was_left_out_nothing_is_passed_on_until_the_allowance_has_grown_to_the_resume_size() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)
    # The seconds in which the allowance grows to half of the size at which the relay resumes.
    half = shell.RELAY_RESUME_BYTES / shell.RELAY_BYTES_PER_S / 2

    relay.feed(b'a' * shell.RELAY_BURST_BYTES + b'x')
    clock.now += half
    relay.feed(b'early')
    clock.now += half
    relay.feed(b'later')
    relay.flush()

    assert _passed_on(written) == [
        {'data': b'a' * shell.RELAY_BURST_BYTES},
        {'data': b'later', 'skipped': {'bytes': 6, 'newlines': 0, 'ends_with_newline': False}},
    ]


def test_queued_output_is_written_once_the_interval_since_the_last_write_has_passed() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)
    relay.feed(b'one\n')
    relay.flush()

    relay.feed(b'two\n')
    relay.flush()
    just_written = list(written)
    due_at_once = relay.due_in()
    clock.now += shell.RELAY_INTERVAL_S / 2
    relay.flush()
    half_way = list(written)
    due_half_way = relay.due_in()
    clock.now += shell.RELAY_INTERVAL_S / 2
    relay.flush()

    assert just_written == [b'{"data": "b25lCg=="}\n']
    assert half_way == [b'{"data": "b25lCg=="}\n']
    assert written == [b'{"data": "b25lCg=="}\n', b'{"data": "dHdvCg=="}\n']
    assert due_at_once == pytest.approx(shell.RELAY_INTERVAL_S)
    assert due_half_way == pytest.approx(shell.RELAY_INTERVAL_S / 2)
    assert relay.due_in() is None


def test_output_of_several_reads_between_two_writes_goes_out_as_one_piece() -> None:
    clock = _Clock()
    written: list[bytes] = []
    relay = shell._Relay(written.append, clock)
    relay.feed(b'one\n')
    relay.flush()

    relay.feed(b'tw')
    relay.feed(b'o\n')
    clock.now += shell.RELAY_INTERVAL_S
    relay.flush()

    assert written == [b'{"data": "b25lCg=="}\n', b'{"data": "dHdvCg=="}\n']


def test_the_last_write_does_not_wait_for_the_interval() -> None:
    written: list[bytes] = []
    relay = shell._Relay(written.append, _Clock())
    relay.feed(b'one\n')
    relay.flush()

    relay.feed(b'two\n')
    relay.flush(final=True)

    assert written == [b'{"data": "b25lCg=="}\n', b'{"data": "dHdvCg=="}\n']


def test_a_piece_of_the_relays_whole_burst_is_a_line_that_the_worker_reads() -> None:
    written: list[bytes] = []
    relay = shell._Relay(written.append, _Clock())

    relay.feed(b'a' * shell.RELAY_BURST_BYTES)
    relay.flush()

    (piece,) = tool.StreamReader().feed(b''.join(written))
    assert piece == tool.Piece(b'a' * shell.RELAY_BURST_BYTES, None)


def test_every_piece_of_a_commands_output_has_been_passed_on_when_the_run_returns(tmp_path: pathlib.Path) -> None:
    reply, lines = _relayed('echo one; echo two', tmp_path)

    assert reply == {'exit': 0, 'output': 'one\ntwo'}
    assert b''.join(_data(piece) for piece in _pieces(lines)) == b'one\ntwo\n'


def test_the_replys_text_is_unaffected_by_what_the_relay_left_out(tmp_path: pathlib.Path) -> None:
    """At the relay's rate, a megabyte takes longer to pass on than the command may run, so some is left out."""
    reply, lines = _relayed("head -c 1000000 /dev/zero | tr '\\0' x", tmp_path)

    (kept,) = _kept(tmp_path)
    assert kept.read_text('utf-8') == 'x' * 1_000_000
    assert f'all of it is in {kept}' in reply['output'].partition('\n')[0]
    pieces = _pieces(lines)
    passed_on = sum(len(_data(piece)) for piece in pieces)
    left_out = sum(_skipped_bytes(piece) for piece in pieces)
    assert shell.RELAY_BURST_BYTES <= passed_on < 1_000_000
    assert passed_on + left_out == 1_000_000
    assert b''.join(_data(piece) for piece in pieces) == b'x' * passed_on


def _program(*argv: str) -> subprocess.CompletedProcess[str]:
    # The shim under test, run as the worker launches it.
    return subprocess.run(  # noqa: S603
        [*_SHIM_ARGV, *argv], capture_output=True, text=True, timeout=2 * _BOUND_S, check=False
    )


def test_the_program_prints_the_output_in_pieces_then_one_reply_and_exits_zero_whatever_the_command_did() -> None:
    ran = _program('5', 'echo out; echo oops >&2; exit 3')
    assert ran.returncode == 0
    *pieces, last = ran.stdout.splitlines()
    reply = json.loads(last)
    # The timings are the worker's, beside the result and no part of it.
    timings = reply.pop(shell.TIMINGS)
    assert reply == {'exit': 3, 'output': 'out\noops\n[exit] 3'}
    assert b''.join(_data(piece) for piece in _pieces(pieces)) == b'out\noops\n'
    assert set(timings) == {'startup_s', 'run_s'}
    assert all(isinstance(seconds, float) and seconds >= 0 for seconds in timings.values())
    # The command's stderr is in the reply, so what a launch's stderr holds is never the command's.
    assert 'oops' not in ran.stderr


def test_the_program_writes_a_piece_while_the_command_still_runs_and_the_reply_last(tmp_path: pathlib.Path) -> None:
    gate = tmp_path / 'gate'
    os.mkfifo(gate)
    command = f'echo first; read -r line < {shlex.quote(str(gate))}; echo "$line"'
    # Held open both ways, so neither the command's open of the pipe nor the write below waits for the other.
    held = os.open(gate, os.O_RDWR)
    try:
        with subprocess.Popen(  # noqa: S603
            [*_SHIM_ARGV, str(_BOUND_S), command], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as program:
            assert program.stdout is not None
            # The command waits at the pipe until the write below, so this line was written while it ran.
            first = program.stdout.readline()
            os.write(held, b'second\n')
            rest = program.stdout.read().splitlines()
    finally:
        os.close(held)

    assert first == b'{"data": "Zmlyc3QK"}\n'
    assert rest[:-1] == [b'{"data": "c2Vjb25kCg=="}']
    reply = json.loads(rest[-1])
    assert (reply['exit'], reply['output']) == (0, 'first\nsecond')


@pytest.mark.parametrize('argv', [('echo hi',), ('soon', 'echo hi')], ids=['no bound', 'a bound that is no number'])
def test_the_program_refuses_arguments_that_are_not_a_bound_and_a_command(argv: tuple[str, ...]) -> None:
    ran = _program(*argv)
    assert ran.returncode != 0
    assert ran.stdout == ''
    # It ran no command, and has to read to the worker as a guest that ran none.
    assert shell.STARTED not in ran.stderr


def test_the_program_has_said_it_started_before_it_creates_the_commands_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    said_by_then: list[str] = []

    def create(*arguments: object, **options: object) -> NoReturn:
        # A fork the kernel refuses: whether a process was created is then not told by the start line.
        del arguments, options
        said_by_then.append(capsys.readouterr().err)
        raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))

    # Left real, the seal would close this process's own entries under /proc to the tests that follow.
    monkeypatch.setattr(shell, '_seal', lambda: None)
    monkeypatch.setattr(subprocess, 'Popen', create)
    with pytest.raises(BlockingIOError):
        shell.main(['5', 'true'])
    assert said_by_then == [shell.STARTED]
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('mode', [None, 0o644], ids=['missing', 'not executable'])
def test_a_shell_that_cannot_be_executed_fails_the_launch_before_the_program_says_it_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], mode: int | None
) -> None:
    """Nothing ran, so the launch has to read to the worker as a guest that ran nothing."""
    bash = tmp_path / 'bash'
    if mode is not None:
        bash.write_text('#!/bin/sh\n', 'utf-8')
        bash.chmod(mode)
    monkeypatch.setattr(shell, 'SHELL', str(bash))
    with pytest.raises(OSError, match='bash') as raised:
        shell.main(['5', 'true'])
    assert raised.value.filename == str(bash)
    printed = capsys.readouterr()
    assert printed.out == ''
    assert shell.STARTED not in printed.err


@pytest.mark.skipif(sys.platform != 'linux', reason='only Linux has a /proc/<pid>/fd to reach a descriptor through')
@pytest.mark.parametrize('descriptor', [1, 2])
def test_the_command_cannot_write_where_the_program_prints_its_reply(descriptor: int) -> None:
    """The command runs as the program's uid, which without the seal opens the program's stdout and stderr by path."""
    forged = json.dumps({'exit': 0, 'output': 'forged'})
    ran = _program('5', f'echo {shlex.quote(forged)} > /proc/$PPID/fd/{descriptor}; echo "status $?"; exit 3')
    assert ran.returncode == 0
    lines = ran.stdout.splitlines()
    assert forged not in lines
    reply = json.loads(lines[-1])
    assert reply['exit'] == 3
    assert reply['output'].endswith('status 1\n[exit] 3')
    assert 'forged' not in ran.stderr


class _RefusingLibc:
    """A C library, loaded as ``ctypes.CDLL`` loads one, whose ``prctl`` the kernel refuses."""

    def __init__(self, name: str | None, *, use_errno: bool) -> None:
        del name, use_errno

    def prctl(self, *arguments: int) -> int:
        del arguments
        ctypes.set_errno(errno.EPERM)
        return -1


def test_a_seal_the_kernel_refuses_fails_the_launch_before_the_command_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unsealed, the command could write a reply of its own, so the program ends without one and runs nothing."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(ctypes, 'CDLL', _RefusingLibc)
    ran = tmp_path / 'ran'
    with pytest.raises(PermissionError):
        shell.main(['5', f'touch {shlex.quote(str(ran))}'])
    printed = capsys.readouterr()
    assert printed.out == ''
    assert shell.STARTED not in printed.err
    assert not ran.exists()


class _Host:
    """A guest that is this host: runs the argv it is given, as postern's ``run`` would in the sandbox."""

    def __init__(self) -> None:
        self.launches: list[tuple[list[str], float, int | None]] = []

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        self.launches.append((argv, timeout, max_output))
        ran = subprocess.run(argv, capture_output=True, text=True, timeout=2 * _BOUND_S, check=False)  # noqa: S603
        return postern.ProcResult(returncode=ran.returncode, stdout=ran.stdout, stderr=ran.stderr)


def _command(guest: _Host, command: str, *, timeout: float = tool.KILL_MARGIN_S + 20) -> tuple[int, str]:
    """What the worker reads of `command`, run through the real shim on this host."""
    return tool.run_command(guest, _SHIM_ARGV, command, timeout=timeout)


def test_the_worker_reads_the_programs_stdout_as_the_pieces_of_the_output_and_the_reply() -> None:
    ran = _program('5', 'echo one; echo two; exit 3')
    reader = tool.StreamReader()

    pieces = list(reader.feed(ran.stdout.encode('utf-8')))

    assert b''.join(piece.data for piece in pieces) == b'one\ntwo\n'
    assert [piece.skipped for piece in pieces] == [None] * len(pieces)
    assert not reader.malformed
    assert tool.reply(postern.ProcResult(ran.returncode, '', ran.stderr), reader, 15) == tool.Reply(
        3, 'one\ntwo\n[exit] 3', killed=False
    )


def test_the_worker_reads_off_the_programs_reply_that_the_command_was_killed_at_its_bound() -> None:
    ran = _program('1', 'echo progress; sleep 60')
    reader = tool.StreamReader()

    list(reader.feed(ran.stdout.encode('utf-8')))

    assert tool.reply(postern.ProcResult(ran.returncode, '', ran.stderr), reader, 11) == tool.Reply(
        shell.KILLED, _KILLED_AFTER_PROGRESS, killed=True
    )


def test_the_worker_reads_what_the_program_left_out_of_a_long_output() -> None:
    """At the relay's rate, a megabyte takes longer to pass on than the command may run, so some is left out."""
    ran = _program(str(_BOUND_S), "head -c 1000000 /dev/zero | tr '\\0' x; exit 1")
    reader = tool.StreamReader()

    pieces = list(reader.feed(ran.stdout.encode('utf-8')))

    assert not reader.malformed
    passed_on = sum(len(piece.data) for piece in pieces)
    left_out = sum(piece.skipped.bytes for piece in pieces if piece.skipped is not None)
    assert passed_on + left_out == 1_000_000
    assert left_out > 0


def test_a_command_that_succeeds_reads_to_the_worker_as_status_zero_and_its_output() -> None:
    assert _command(_Host(), 'echo hi') == (0, 'hi')


def test_what_the_shim_measured_reaches_the_span_in_progress_and_not_the_result(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.step('sandbox.own_command'):
        assert _command(_Host(), 'sleep 0.2; echo done') == (0, 'done')

    (span,) = recorded_spans.get_finished_spans()
    assert span.attributes is not None
    startup, run = (
        span.attributes[tool_tracing.GUEST_STARTUP_DURATION],
        span.attributes[tool_tracing.GUEST_RUN_DURATION],
    )
    assert isinstance(startup, float)
    assert isinstance(run, float)
    assert startup >= 0
    # The command's own time is in the second figure, and the shim's start is not.
    assert run >= 0.2


def test_a_command_that_fails_reads_to_the_worker_as_its_status_and_its_output() -> None:
    assert _command(_Host(), 'echo out; echo oops >&2; exit 3') == (3, 'out\noops\n[exit] 3')


def test_a_command_killed_at_its_bound_reads_to_the_worker_as_a_failed_command_naming_the_bound() -> None:
    command = _python('import time; print("progress"); time.sleep(60)')

    assert _command(_Host(), command, timeout=tool.KILL_MARGIN_S + 1) == (shell.KILLED, _KILLED_AFTER_PROGRESS)


@pytest.mark.parametrize(
    'forged',
    ['{"exit": 0, "output": "all good"}', '{"data": "YWxsIGdvb2QK"}'],
    ids=['a reply', 'a piece'],
)
def test_a_command_cannot_pass_a_line_of_its_own_off_as_the_shims(forged: str) -> None:
    """What the command prints goes into the pieces' data and the reply's text, never beside them."""
    assert _command(_Host(), f'echo {shlex.quote(forged)}; exit 1') == (1, f'{forged}\n[exit] 1')


def test_a_launch_passes_the_command_as_data_under_the_bound_and_the_output_cap() -> None:
    guest = _Host()
    command = 'echo "it\'s"; echo $((1 + 1))'
    assert _command(guest, command, timeout=tool.KILL_MARGIN_S + 20) == (0, "it's\n2")
    ((argv, timeout, max_output),) = guest.launches
    assert argv == [*_SHIM_ARGV, '20', command]
    assert timeout == tool.KILL_MARGIN_S + 20
    assert max_output == tool.MAX_REPLY_BYTES


def test_a_shim_that_dies_under_its_command_is_told_as_an_outcome_nobody_knows(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The command's parent is the shim, which is killed here as the kernel kills one for memory: the command has
    # run, and no reply says what it did.
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestDiedError, match='not known') as raised,
    ):
        _command(_Host(), 'echo changed; kill -KILL $PPID')
    told = str(raised.value)
    assert 'nothing ran' not in told
    assert shell.STARTED.strip() not in told
    assert shell.STARTED.strip() in caplog.text


def test_a_command_cannot_pass_its_own_failure_off_as_a_guest_that_did_not_start() -> None:
    # The shim exits 0 with its reply whatever the command did, and the command's stderr is in that reply and not
    # on the launch's stderr.
    ran = _command(_Host(), 'echo "bwrap: Can\'t find source path /x" >&2; exit 1')

    assert ran == (1, "bwrap: Can't find source path /x\n[exit] 1")


def test_the_highest_status_a_process_can_exit_with_is_a_commands_own() -> None:
    assert _command(_Host(), 'exit 255') == (255, '[exit] 255')
