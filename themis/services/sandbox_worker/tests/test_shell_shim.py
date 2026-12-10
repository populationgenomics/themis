"""The shim the ``shell`` tool runs a command through, and what the tool makes of its reply.

The shim runs here on the host interpreter rather than inside postern. What is under test is its own behaviour: the
shell it runs the command under, the bounds it applies and the text it writes, none of which depends on the sandbox
around it. The commands are real, under the host's ``/bin/bash``.
"""

from __future__ import annotations

import asyncio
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
import traceback
from typing import NoReturn

import postern
import pytest
from anthropic.lib import tools
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import launch_failure, launch_gate, tool, tool_tracing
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
reply = shell.run(command, bound=float(bound), settle=float(settle), directory=pathlib.Path(directory))
json.dump(reply, sys.stdout)
"""
# What a command that printed `progress` and then overran a bound of one second is told.
_KILLED_AFTER_PROGRESS = f'progress\n[shell] command killed after 1 s\n[exit] {shell.KILLED}'
# Where a test leaves a job running, the job outlasts any wait, so how long the wait is decides nothing.
_SHORT_SETTLE_S = 0.2
_OUTLASTS_ANY_WAIT = 'sleep 600'


def _run(command: str, tmp_path: pathlib.Path, *, bound: float = _BOUND_S, settle: float = _BOUND_S) -> shell.Reply:
    """What `shell.run` gives for ``command``, keeping a long output under ``tmp_path``.

    The output gets as long to end after the command as the command gets to run, so no result turns on how fast
    this machine is: an output that ends is read to its end as soon as it does.
    """
    argv = [sys.executable, '-c', _RUN, command, str(bound), str(settle), str(tmp_path / 'shell-output')]
    ran = subprocess.run(  # noqa: S603
        argv, cwd=_REPO_ROOT, capture_output=True, text=True, timeout=3 * _BOUND_S, check=True
    )
    return json.loads(ran.stdout)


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
    assert reply == {'exit': shell.KILLED, 'output': _KILLED_AFTER_PROGRESS}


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
    reading, writing = os.pipe()
    with os.fdopen(reading, 'rb', buffering=0) as source:
        with os.fdopen(writing, 'wb', buffering=0) as sink:
            sink.write(b'first')
            assert not shell._read_ready(source.fileno(), capture)
            sink.write(b' second')
        assert shell._read_ready(source.fileno(), capture)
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


def test_the_reply_of_the_longest_inline_output_fits_under_the_workers_cap(tmp_path: pathlib.Path) -> None:
    """The cap is a backstop: the shim's own limits are what a command meets."""
    reply = _run(_printing(shell.INLINE_LIMIT, '😀'), tmp_path)
    assert reply['output'] == '😀' * shell.INLINE_LIMIT
    assert len(json.dumps(reply).encode()) < tool.MAX_REPLY_BYTES


def _program(*argv: str) -> subprocess.CompletedProcess[str]:
    # The shim under test, run as the worker launches it.
    return subprocess.run(  # noqa: S603
        [*_SHIM_ARGV, *argv], capture_output=True, text=True, timeout=2 * _BOUND_S, check=False
    )


def test_the_program_prints_one_reply_and_exits_zero_whatever_the_command_did() -> None:
    ran = _program('5', 'echo out; echo oops >&2; exit 3')
    assert ran.returncode == 0
    reply = json.loads(ran.stdout)
    # The timings are the worker's, beside the result and no part of it.
    timings = reply.pop(shell.TIMINGS)
    assert reply == {'exit': 3, 'output': 'out\noops\n[exit] 3'}
    assert set(timings) == {'startup_s', 'run_s'}
    assert all(isinstance(seconds, float) and seconds >= 0 for seconds in timings.values())
    # The command's stderr is in the reply, so what a launch's stderr holds is never the command's.
    assert 'oops' not in ran.stderr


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
    reply = json.loads(ran.stdout)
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


class _Ended:
    """A launch that ends as ``result`` without running anything."""

    def __init__(self, result: postern.ProcResult) -> None:
        self._result = result

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del argv, timeout, max_output
        return self._result


class _Raising:
    """A launch that raises ``error`` and runs nothing."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del argv, timeout, max_output
        raise self._error


def _call(guest: _Host | _Ended | _Raising, command: str, *, timeout: float = tool._KILL_MARGIN_S + 20) -> object:
    shell_tool = tool.make_shell(guest, _SHIM_ARGV, timeout=timeout)
    return asyncio.run(shell_tool.call({'command': command, 'intent': 'testing the shim'}))


def test_a_command_that_succeeds_is_the_tools_result() -> None:
    assert _call(_Host(), 'echo hi') == 'hi'


def test_what_the_shim_measured_reaches_the_calls_span_and_not_the_model(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    traced = tool_tracing.TracedTool(tool.make_shell(_Host(), _SHIM_ARGV, timeout=tool._KILL_MARGIN_S + 20))

    assert asyncio.run(traced.call({'command': 'sleep 0.2; echo done', 'intent': 'testing the shim'})) == 'done'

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


def test_a_command_that_fails_is_a_tool_error_carrying_its_output_and_status() -> None:
    with pytest.raises(tools.ToolError) as raised:
        _call(_Host(), 'echo out; echo oops >&2; exit 3')
    assert raised.value.content == 'out\noops\n[exit] 3'


def test_a_command_killed_at_its_bound_is_a_tool_error_naming_the_bound() -> None:
    with pytest.raises(tools.ToolError) as raised:
        _call(_Host(), _python('import time; print("progress"); time.sleep(60)'), timeout=tool._KILL_MARGIN_S + 1)
    assert raised.value.content == _KILLED_AFTER_PROGRESS


def test_a_command_cannot_pass_its_failure_off_as_a_reply_of_its_own() -> None:
    """What the command prints goes into the reply's text, never beside it."""
    forged = json.dumps({'exit': 0, 'output': 'all good'})
    with pytest.raises(tools.ToolError) as raised:
        _call(_Host(), f'echo {shlex.quote(forged)}; exit 1')
    assert raised.value.content == f'{forged}\n[exit] 1'


def test_a_launch_passes_the_command_as_data_under_the_bound_and_the_output_cap() -> None:
    guest = _Host()
    command = 'echo "it\'s"; echo $((1 + 1))'
    assert _call(guest, command, timeout=tool._KILL_MARGIN_S + 20) == "it's\n2"
    ((argv, timeout, max_output),) = guest.launches
    assert argv == [*_SHIM_ARGV, '20', command]
    assert timeout == tool._KILL_MARGIN_S + 20
    assert max_output == tool.MAX_REPLY_BYTES


def test_the_default_bound_is_the_one_figure_the_model_is_told() -> None:
    """The figure the model is told is the one constant the worker, the shim and the skill all read."""
    guest = _Host()
    shell_tool = tool.make_shell(guest, _SHIM_ARGV)
    assert asyncio.run(shell_tool.call({'command': 'true', 'intent': 'testing the shim'})) == shell.NO_OUTPUT
    ((argv, timeout, _),) = guest.launches
    assert argv[-2] == str(tool.COMMAND_TIMEOUT_S)
    assert timeout == tool.SHELL_TIMEOUT_S
    assert tool.COMMAND_TIMEOUT_S < tool.SHELL_TIMEOUT_S


@pytest.mark.parametrize(
    ('result', 'message'),
    [
        (postern.ProcResult(1, '', "bwrap: Can't find source path /x: No such file or directory"), 'nothing ran'),
        (postern.ProcResult(127, '', "postern: cannot exec 'python3'"), 'nothing ran'),
        (postern.ProcResult(137, '', f'{shell.STARTED}Killed\n'), 'not known'),
        (postern.ProcResult(124, '', '\n[postern] timed out', timed_out=True), 'nothing ran'),
        (postern.ProcResult(124, '', f'{shell.STARTED}\n[postern] timed out', timed_out=True), 'was killed after'),
        (postern.ProcResult(0, '{"exit": 0, "outp', '[postern] output truncated', truncated=True), 'printed more than'),
        # Cut at the cap, stderr may have lost the start line, so its absence says nothing.
        (
            postern.ProcResult(
                124, 'x' * 9, '[postern] output truncated\n[postern] timed out', timed_out=True, truncated=True
            ),
            'printed more than',
        ),
        (postern.ProcResult(0, '', ''), 'no reply'),
        (postern.ProcResult(0, 'Traceback', ''), 'malformed'),
        (postern.ProcResult(0, '[]', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 0}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": "0", "output": ""}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": true, "output": ""}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": -1, "output": ""}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 256, "output": ""}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 0, "output": null}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 1, "exit": 0, "output": ""}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 0, "output": "a", "output": "b"}', ''), 'malformed'),
        (postern.ProcResult(0, '{"exit": 0, "output": "a"}\n{"exit": 0, "output": "b"}', ''), 'malformed'),
    ],
)
def test_a_launch_that_ends_without_the_shims_reply_is_not_a_failing_command(
    result: postern.ProcResult, message: str
) -> None:
    """A guest that never started ran nothing, so it is the launch's fault and never a command's exit status."""
    with pytest.raises(RuntimeError, match=message):
        _call(_Ended(result), 'ls')


def test_a_malformed_reply_is_not_quoted_to_the_model() -> None:
    """What the session posts is the error's ``repr``, and stdout that is no reply can hold anything."""
    result = postern.ProcResult(0, '{"exit": 0, "output": "/srv/host/path"} trailing', '')
    with pytest.raises(RuntimeError) as raised:
        _call(_Ended(result), 'ls')
    assert repr(raised.value) == "RuntimeError('shell: the guest printed a malformed reply')"


@pytest.mark.parametrize(
    ('result', 'known'),
    [
        (postern.ProcResult(124, '', '\n[postern] timed out', timed_out=True), 'timed_out=True'),
        (postern.ProcResult(124, '', f'{shell.STARTED}\n[postern] timed out', timed_out=True), 'timed_out=True'),
        (postern.ProcResult(0, 'x' * 9, '[postern] output truncated', truncated=True), 'truncated=True'),
        (postern.ProcResult(137, '', ''), 'exit=137'),
        (postern.ProcResult(137, '', shell.STARTED), 'exit=137'),
        (postern.ProcResult(0, 'Traceback', ''), 'exit=0'),
    ],
)
def test_a_launch_without_a_reply_still_logs_the_calls_intent(
    caplog: pytest.LogCaptureFixture, result: postern.ProcResult, known: str
) -> None:
    """The command of a launch that timed out after the shim started may have run, so the audit has to name the call."""
    with caplog.at_level(logging.INFO, logger=tool.__name__), pytest.raises(RuntimeError):
        _call(_Ended(result), 'ls')
    # The tool's own line: a launch that exited non-zero has one of `launch_failure`'s beside it.
    (logged,) = (record.getMessage() for record in caplog.records if record.name == tool.__name__)
    assert '[testing the shim]' in logged
    assert known in logged


def test_a_launch_with_a_reply_logs_the_calls_intent_and_the_commands_status(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=tool.__name__), pytest.raises(tools.ToolError):
        _call(_Ended(postern.ProcResult(0, json.dumps({'exit': 3, 'output': '[exit] 3'}), '')), 'ls')
    (logged,) = (record.getMessage() for record in caplog.records if record.name == tool.__name__)
    assert '[testing the shim]' in logged
    assert 'exit=3' in logged


def test_the_worker_looks_for_the_start_line_the_shim_writes() -> None:
    assert tool._STARTED == shell.STARTED


def test_the_worker_looks_for_the_timings_where_the_shim_prints_them() -> None:
    assert tool._TIMINGS == shell.TIMINGS


def test_a_guest_that_bubblewrap_did_not_start_is_told_without_the_workers_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A hatch's socket gone from under the launch, in bubblewrap's words: the shim's start line is absent.
    host_path = '/tmp/themis-hatch-x/files.sock'  # noqa: S108 — text in a message, never opened
    failed = postern.ProcResult(
        returncode=1, stdout='', stderr=f"bwrap: Can't find source path {host_path}: No such file or directory"
    )
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestNotStartedError, match='nothing ran') as raised,
    ):
        _call(_Ended(failed), 'ls')
    told = repr(raised.value)  # what the session runner sends the agent
    assert host_path not in told
    assert 'bwrap' not in told
    assert 'could not be set up' in told
    assert host_path in caplog.text


def test_a_shim_that_dies_under_its_command_is_told_as_an_outcome_nobody_knows(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The command's parent is the shim, which is killed here as the kernel kills one for memory: the command has
    # run, and no reply says what it did.
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestDiedError, match='not known') as raised,
    ):
        _call(_Host(), 'echo changed; kill -KILL $PPID')
    told = repr(raised.value)
    assert 'nothing ran' not in told
    assert shell.STARTED.strip() not in told
    assert shell.STARTED.strip() in caplog.text


def test_a_launch_killed_at_its_deadline_before_the_shim_started_is_told_as_a_guest_that_ran_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # bubblewrap stalled on a bind, say. The launcher keeps what stderr held when it kills the launch, and the
    # shim's start line is not in it.
    host_path = '/run/themis-hatch-x/files.sock'
    killed = postern.ProcResult(124, '', f'bwrap: binding {host_path}\n[postern] timed out', timed_out=True)
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestNotStartedError, match='nothing ran') as raised,
    ):
        _call(_Ended(killed), 'ls')
    told = repr(raised.value)
    assert 'was killed after' not in told
    assert host_path not in told
    assert host_path in caplog.text


def test_a_launch_killed_at_its_deadline_after_the_shim_started_is_told_as_a_killed_guest() -> None:
    killed = postern.ProcResult(124, '', f'{shell.STARTED}\n[postern] timed out', timed_out=True)
    with pytest.raises(RuntimeError, match='was killed after 30 s') as raised:
        _call(_Ended(killed), _OUTLASTS_ANY_WAIT, timeout=tool._KILL_MARGIN_S + 20)
    assert not isinstance(raised.value, launch_failure.GuestNotStartedError)
    assert 'nothing ran' not in repr(raised.value)


def test_a_command_cannot_pass_its_own_failure_off_as_a_guest_that_did_not_start() -> None:
    # The shim exits 0 with its reply whatever the command did, and the command's stderr is in that reply and not
    # on the launch's stderr.
    with pytest.raises(tools.ToolError) as raised:
        _call(_Host(), 'echo "bwrap: Can\'t find source path /x" >&2; exit 1')
    assert raised.value.content == "bwrap: Can't find source path /x\n[exit] 1"


def test_the_highest_status_a_process_can_exit_with_is_a_commands_own() -> None:
    with pytest.raises(tools.ToolError) as raised:
        _call(_Host(), 'exit 255')
    assert raised.value.content == '[exit] 255'


def test_a_command_holding_a_nul_character_is_a_tool_error_and_is_not_launched(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No argument list carries one, so the model is told what to correct instead of being shown a failed launch."""
    guest = _Host()
    with caplog.at_level(logging.INFO, logger=tool.__name__), pytest.raises(tools.ToolError) as raised:
        _call(guest, 'echo a\0b')
    assert 'NUL' in str(raised.value.content)
    assert guest.launches == []
    (logged,) = (record.getMessage() for record in caplog.records)
    assert '[testing the shim]' in logged


def _launch_program_not_started(code: int) -> postern.IsolationError:
    """What postern raises when the kernel answers ``code`` to the spawn of its launch program."""
    program = '/opt/venv/lib/python3.13/site-packages/postern/_bin/postern-launch'
    answered = OSError(code, os.strerror(code), program)
    try:
        raise postern.IsolationError(f'cannot start {program}: {answered}') from answered
    except postern.IsolationError as error:
        return error


def test_a_command_too_long_to_launch_is_a_tool_error_naming_its_length(caplog: pytest.LogCaptureFixture) -> None:
    """The kernel refuses an argument list past its size limits, and postern raises from what the kernel answered."""
    command = ': ' + 'x' * 200_000
    with caplog.at_level(logging.INFO, logger=tool.__name__), pytest.raises(tools.ToolError) as raised:
        _call(_Raising(_launch_program_not_started(errno.E2BIG)), command)
    assert f'{len(command):,} characters' in str(raised.value.content)
    assert 'x' * 100 not in str(raised.value.content)
    (logged,) = (record.getMessage() for record in caplog.records)
    assert '[testing the shim]' in logged


# What a launch raises where it was not started: postern's errors, each with a path or a process id of the worker's
# own. The last is what a launch with the file channel's port raises once the file channel's process is gone.
_NOT_STARTED = [
    pytest.param(postern.IsolationError('sandbox failed to launch'), id='not launched'),
    pytest.param(_launch_program_not_started(errno.ENOENT), id='no launch program'),
    pytest.param(
        postern.IsolationError(
            '/opt/venv/lib/python3.13/site-packages/postern/_bin/postern-listen failed: postern-listen: open '
            '/proc/4242/ns/net: Permission denied'
        ),
        id='port not opened',
    ),
    pytest.param(
        postern.IsolationError(
            'this postern install carries no port opener '
            '(/opt/venv/lib/python3.13/site-packages/postern/_bin/postern-listen is missing)'
        ),
        id='no port opener',
    ),
    pytest.param(
        ConnectionError(
            "port forward 7375: cannot hand the listener to '/run/themis-forward-x/files-control.sock': [Errno 111] "
            'Connection refused'
        ),
        id='listener not handed over',
    ),
]
# What else a launch can raise in the worker, which says nothing of how far the launch got.
_LOST = [
    pytest.param(OSError(errno.ENOMEM, os.strerror(errno.ENOMEM)), id='no memory'),
    pytest.param(
        ChildProcessError('bwrap (pid 4242) was reaped by something else in this process'), id='reaped elsewhere'
    ),
    pytest.param(RuntimeError("can't start new thread"), id='no thread'),
]


@pytest.mark.parametrize('error', [*_NOT_STARTED, *_LOST])
def test_a_launch_that_raises_for_another_reason_is_a_fault_told_without_the_workers_paths(
    caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    with caplog.at_level(logging.INFO), pytest.raises(launch_failure.LaunchFaultError) as raised:
        _call(_Raising(error), 'ls')
    # What the session runner posts to the model is the error's `repr`.
    told = repr(raised.value)
    assert 'fault of the platform' in told
    assert not any(own in told for own in ('/', '4242', '7375', 'postern', 'bwrap', 'Errno'))
    # The audit log has the call's intent, and the worker's log the error itself with its traceback.
    (audited,) = (record.getMessage() for record in caplog.records if record.name == tool.__name__)
    assert '[testing the shim]' in audited
    (logged,) = (record for record in caplog.records if record.name == launch_failure.__name__)
    assert logged.exc_info is not None
    assert logged.exc_info[1] is error
    # That record is the one place that holds it. The session runner logs what a tool raised with its traceback and
    # those of its causes, and the launch's error is not among them.
    assert str(error) not in ''.join(traceback.format_exception(raised.value))


@pytest.mark.parametrize('error', _NOT_STARTED)
def test_a_launch_that_postern_could_not_start_is_told_as_a_call_the_sandbox_could_not_start(error: Exception) -> None:
    with pytest.raises(launch_failure.LaunchFaultError, match='the sandbox could not start this call'):
        _call(_Raising(error), 'ls')


@pytest.mark.parametrize('error', _LOST)
def test_a_launch_lost_in_the_worker_is_told_as_one_whose_outcome_is_not_known(error: Exception) -> None:
    with pytest.raises(launch_failure.LaunchFaultError, match='what the tool did is not known'):
        _call(_Raising(error), 'ls')


def test_a_launch_the_gate_refused_is_told_in_the_gates_own_words() -> None:
    refusal = launch_gate.SessionNoLongerResolvesError("the Analysis's session no longer resolves")
    with pytest.raises(launch_gate.SessionNoLongerResolvesError) as raised:
        _call(_Raising(refusal), 'ls')
    assert raised.value is refusal


@pytest.mark.parametrize(
    ('timeout', 'message'),
    [(tool._KILL_MARGIN_S, 'kill margin'), (tool.SHELL_TIMEOUT_S + 1, 'SDK allows')],
)
def test_the_tool_refuses_a_bound_it_could_not_run_a_command_under_at_construction(
    timeout: float, message: str
) -> None:
    """A bad bound fails where the tool is built, not on the model's first call."""
    with pytest.raises(ValueError, match=message):
        tool.make_shell(_Host(), _SHIM_ARGV, timeout=timeout)
