"""The worker's side of the file channel's process: what a process is started with, and how it is watched and ended.

The process here is a stand-in (`channel_process_stand_in`), a small program that behaves in one of the ways a
process can meet its supervisor and reports what it found itself started with. It runs under this suite's
interpreter and needs nothing of the repository, so these tests run wherever the suite does. The real process
behind the supervisor is `test_channel_process_launches.py`'s to show, and one test here starts it as far as a file
map it refuses.

After every test, no thread of a supervisor is alive and the suite's process holds no descriptor it did not hold
before.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import pathlib
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from themis.services.sandbox_worker import channel_supervisor, file_channel_process, object_storage
from themis.services.sandbox_worker.tests import channel_process_stand_in

_WAIT_S = 10  # a process that does not start, exit or get reported fails a test and never hangs the suite
# All that a test of a process that never says it serves waits: what such a start comes to does not depend on
# how long the stand-in's interpreter takes to start.
_SHORT_S = 1.0
# What a stand-in has to do its first thing within where a test's outcome depends on it, on a machine whose every
# core is busy. A test whose stand-in stays until it is killed at this bound waits all of it.
_UP_WITHIN_S = 5.0
_CONTROL = '/nowhere/control.sock'
_PINNED = object_storage.PinnedObject('example-session-files', 'f-7/s-712/s-712.cram', 1700000000000001, 4096)
_FILES = {'/data/f-7/s-712/s-712.cram': _PINNED}
# What an interpreter adds to the environment it was started with: `LC_CTYPE` where it was given no locale, and on
# macOS the system's own entry for every process.
_ADDED_BY_THE_INTERPRETER = frozenset({'LC_CTYPE', '__CF_USER_TEXT_ENCODING'})
# The names of the two threads a supervisor starts. The file channel's own threads share their prefix.
_SUPERVISOR_THREADS = frozenset({'file-channel-wait', 'file-channel-map'})
# An environment with every name a worker's has: what the job's definition gives its container
# (`infra/themis_infra/sandbox.py`), what the dispatcher adds for an execution
# (`themis/services/dispatcher/job_runner.py`), what the image and Cloud Run set, and names that the libraries the
# process loads would read a credential, a project or an endpoint from.
_OF_A_WORKER = {
    'THEMIS_HELLO_URL': 'https://hello.example',
    'THEMIS_EVIDENCE_URL': 'https://evidence.example',
    'THEMIS_SHEAF_URL': 'https://sheaf.example',
    'THEMIS_AUTH_URL': 'https://auth.example',
    'THEMIS_SAMPLE_METADATA_URL': 'https://sample-metadata.example',
    'THEMIS_DATASET_STORAGE_TEMPLATE': 'example-{dataset}-main',
    'THEMIS_RESOURCES_BUCKET': 'example-resources',
    'THEMIS_SANDBOX_HOST_UID': '61000',
    'THEMIS_SANDBOX_HOST_GID': '61000',
    'THEMIS_TRACE_SAMPLE_RATIO': '1',
    'ANTHROPIC_SESSION_ID': 'a-session',
    'ANTHROPIC_WORK_ID': 'a-work-item',
    'ANTHROPIC_ENVIRONMENT_ID': 'an-environment',
    'ANTHROPIC_ENVIRONMENT_KEY': 'an-environment-key',
    'THEMIS_SESSION_TOKEN': 'a-session-token',
    'PATH': '/app/.venv/bin:/usr/local/bin:/usr/bin:/bin',
    'PYTHONPATH': '/somewhere/else',
    'PYTHONUNBUFFERED': '0',
    'PYTHONDONTWRITEBYTECODE': '0',
    'HOME': '/root',
    'LANG': 'C.UTF-8',
    'CLOUD_RUN_EXECUTION': 'themis-sandbox-abcde',
    'CLOUD_RUN_TASK_ATTEMPT': '0',
    'ANTHROPIC_API_KEY': 'an-api-key',
    'ANTHROPIC_WORK_SECRET': 'a-work-secret',
    'GOOGLE_CLOUD_PROJECT': 'example-project',
    'GOOGLE_APPLICATION_CREDENTIALS': '/somewhere/credentials.json',
    'GCE_METADATA_HOST': 'metadata.example',
    'OTEL_EXPORTER_OTLP_ENDPOINT': 'https://collector.example',
    'OTEL_EXPORTER_OTLP_HEADERS': 'authorization=a-header',
    'OTEL_SERVICE_NAME': 'another-service',
    'OTEL_TRACES_SAMPLER': 'always_on',
}


class _Deaths:
    """What a supervisor was told of exits that nothing asked for.

    Attributes:
        errors: The error of each call, in order.
        told: Set once a call was made.
    """

    def __init__(self) -> None:
        self.errors: list[channel_supervisor.FileChannelDiedError] = []
        self.told = threading.Event()

    def __call__(self, error: channel_supervisor.FileChannelDiedError) -> None:
        self.errors.append(error)
        self.told.set()


def _open_descriptors() -> set[str]:
    return set(os.listdir('/dev/fd'))


@pytest.fixture(autouse=True)
def _nothing_left() -> Iterator[None]:
    """Hold every test to leaving no thread of a supervisor and no descriptor behind."""
    # Collected first, so that a descriptor an earlier test left to the collector is closed before the count.
    gc.collect()
    before = _open_descriptors()
    yield
    left = [thread.name for thread in threading.enumerate() if thread.name in _SUPERVISOR_THREADS]
    assert left == []
    # Nothing added: a descriptor of an earlier test that was closed meanwhile is none that this test left.
    assert _open_descriptors() - before == set()


@pytest.fixture
def deaths() -> _Deaths:
    return _Deaths()


@pytest.fixture
def report(tmp_path: pathlib.Path) -> pathlib.Path:
    """Where a stand-in that serves writes what it found itself started with."""
    return tmp_path / 'report.json'


def _stand_in(behaviour: str, report: pathlib.Path) -> list[str]:
    """The command of a stand-in with `behaviour`."""
    return [sys.executable, '-S', str(pathlib.Path(channel_process_stand_in.__file__)), behaviour, str(report)]


def _reported(report: pathlib.Path) -> dict[str, object]:
    return json.loads(report.read_text('utf-8'))


def test_a_process_that_says_it_serves_is_started_with_the_control_path_and_the_number_of_a_descriptor_it_holds(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        pathlib.Path('/nowhere/control.sock'),
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )
    process.reap(_WAIT_S)

    reported = _reported(report)
    assert reported['arguments'] == ['--control', '/nowhere/control.sock', '--ready-fd', str(reported['ready'])]
    assert reported['directory'] == '/'


def test_the_process_is_given_the_file_maps_line_on_its_standard_input(deaths: _Deaths, report: pathlib.Path) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )
    process.reap(_WAIT_S)

    line = file_channel_process.encoded(_FILES)
    assert _reported(report)['line_sha256'] == hashlib.sha256(line).hexdigest()


def test_the_process_sees_the_environment_it_was_given_and_nothing_of_the_suites(
    deaths: _Deaths, report: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('THEMIS_SESSION_TOKEN', 'a-session-token')

    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={'THEMIS_TRACE_SAMPLE_RATIO': '0.25', 'A_NAME': 'a value'},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )
    process.reap(_WAIT_S)

    seen = _reported(report)['environment']
    assert isinstance(seen, dict)
    assert {name: value for name, value in seen.items() if name not in _ADDED_BY_THE_INTERPRETER} == {
        'THEMIS_TRACE_SAMPLE_RATIO': '0.25',
        'A_NAME': 'a value',
    }


def test_the_process_holds_its_standard_descriptors_and_the_readiness_descriptor_and_not_another_of_the_suites(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    kept, of_the_pipe = os.pipe()
    try:
        # A descriptor that a child inherits unless its starter closes every descriptor but those it names.
        os.set_inheritable(kept, True)
        pipe = os.fstat(kept)
        process = channel_supervisor.FileChannelProcess.started(
            _FILES,
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(channel_process_stand_in.SERVES, report),
        )
        process.reap(_WAIT_S)
    finally:
        os.close(kept)
        os.close(of_the_pipe)

    reported = _reported(report)
    held = reported['descriptors']
    assert isinstance(held, dict)
    assert {'0', '1', '2', str(reported['ready'])} <= held.keys()
    # By what it is open on and not by its number: an interpreter may hold descriptors of its own.
    assert [pipe.st_dev, pipe.st_ino] not in held.values()


def test_the_environment_of_the_process_is_the_listed_settings_and_nothing_else_of_the_workers() -> None:
    environment = channel_supervisor.environment(
        {**_OF_A_WORKER, 'THEMIS_TRACE_SAMPLE_RATIO': '0.25', 'THEMIS_LOG': 'DEBUG'}
    )

    import_root = environment.pop('PYTHONPATH')
    assert environment == {
        'PYTHONUNBUFFERED': '1',
        'PYTHONDONTWRITEBYTECODE': '1',
        'THEMIS_TRACE_SAMPLE_RATIO': '0.25',
        'THEMIS_LOG': 'DEBUG',
    }
    assert (pathlib.Path(import_root) / 'themis/services/sandbox_worker/file_channel_process.py').is_file()


def test_the_environment_has_no_log_level_where_the_worker_has_none() -> None:
    environment = channel_supervisor.environment({'THEMIS_TRACE_SAMPLE_RATIO': '1'})

    assert 'THEMIS_LOG' not in environment
    assert environment['THEMIS_TRACE_SAMPLE_RATIO'] == '1'


def test_no_environment_is_built_for_a_worker_without_its_fraction_of_traces() -> None:
    with pytest.raises(ValueError, match='THEMIS_TRACE_SAMPLE_RATIO'):
        channel_supervisor.environment({'THEMIS_LOG': 'DEBUG'})


def test_the_usual_command_is_this_interpreter_running_the_entry_module_by_name() -> None:
    usual = list(channel_supervisor.COMMAND)

    assert usual == [sys.executable, '-P', '-s', '-m', 'themis.services.sandbox_worker.file_channel_process']


def test_the_real_process_started_with_a_file_map_it_refuses_fails_the_start_with_its_own_status(
    deaths: _Deaths, capfd: pytest.CaptureFixture[str]
) -> None:
    # `/files` is the file channel's own name and no file's, which the process finds before it binds anything.
    with pytest.raises(channel_supervisor.FileChannelStartError) as failed:
        channel_supervisor.FileChannelProcess.started(
            {'/files': _PINNED},
            _CONTROL,
            environment=channel_supervisor.environment({'THEMIS_TRACE_SAMPLE_RATIO': '0'}),
            died=deaths,
        )

    assert failed.value.status == file_channel_process.COULD_NOT_START
    assert deaths.errors == []
    errors = [line for line in capfd.readouterr().err.splitlines() if line.startswith('ERROR:')]
    assert len(errors) == 1


def test_a_process_that_does_not_say_it_serves_in_time_is_killed_and_reaped(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    began = time.monotonic()

    with pytest.raises(channel_supervisor.FileChannelStartError, match='in time') as failed:
        channel_supervisor.FileChannelProcess.started(
            _FILES,
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(channel_process_stand_in.NEVER_SAYS, report),
            ready_within=_SHORT_S,
        )

    # The status of the kill, which only a reaped process has given.
    assert failed.value.status == -signal.SIGKILL
    assert _SHORT_S <= time.monotonic() - began < _WAIT_S
    assert deaths.errors == []


def test_a_process_that_exits_before_it_says_it_serves_fails_the_start_with_its_status(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    with pytest.raises(channel_supervisor.FileChannelStartError, match='exited with status 7') as failed:
        channel_supervisor.FileChannelProcess.started(
            _FILES,
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(channel_process_stand_in.EXITS_AT_ONCE, report),
            ready_within=_WAIT_S,
        )

    assert failed.value.status == channel_process_stand_in.EXIT_STATUS
    assert deaths.errors == []


@pytest.mark.parametrize(
    'behaviour', [channel_process_stand_in.ENDS_ITS_DESCRIPTOR, channel_process_stand_in.SAYS_SOMETHING_ELSE]
)
def test_a_process_that_ends_its_readiness_descriptor_without_the_line_and_stays_is_killed_at_the_bound(
    deaths: _Deaths, report: pathlib.Path, behaviour: str
) -> None:
    with pytest.raises(channel_supervisor.FileChannelStartError, match='without saying') as failed:
        channel_supervisor.FileChannelProcess.started(
            _FILES,
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(behaviour, report),
            ready_within=_UP_WITHIN_S,
        )

    assert failed.value.status == -signal.SIGKILL


def test_a_program_that_cannot_be_run_fails_the_start_without_a_status(deaths: _Deaths) -> None:
    with pytest.raises(channel_supervisor.FileChannelStartError, match='could not be spawned') as failed:
        channel_supervisor.FileChannelProcess.started(
            _FILES, _CONTROL, environment={}, died=deaths, command=['/nowhere/no-interpreter']
        )

    assert failed.value.status is None


def _megabytes_of_files() -> dict[str, object_storage.PinnedObject]:
    """A file map whose line is some megabytes, which is many times what a pipe holds."""
    name = 'n' * 200
    return {
        f'/data/f-7/{index}.cram': object_storage.PinnedObject('example-session-files', f'{name}-{index}', index, 1)
        for index in range(1, 16001)
    }


def test_a_file_map_of_megabytes_reaches_the_process_whole(deaths: _Deaths, report: pathlib.Path) -> None:
    files = _megabytes_of_files()
    line = file_channel_process.encoded(files)
    assert len(line) > 4 * 1024 * 1024

    process = channel_supervisor.FileChannelProcess.started(
        files,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )
    process.reap(_WAIT_S)

    reported = _reported(report)
    assert (reported['line_bytes'], reported['line_sha256']) == (len(line), hashlib.sha256(line).hexdigest())


def test_a_process_that_reads_nothing_of_a_file_map_of_megabytes_holds_the_start_no_longer_than_its_bound(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    began = time.monotonic()

    with pytest.raises(channel_supervisor.FileChannelStartError, match='had not read the file map') as failed:
        channel_supervisor.FileChannelProcess.started(
            _megabytes_of_files(),
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(channel_process_stand_in.SAYS_SO_UNREAD, report),
            ready_within=_UP_WITHIN_S,
        )

    assert failed.value.status == -signal.SIGKILL
    assert time.monotonic() - began < _WAIT_S


def test_a_process_that_serves_is_left_to_serve_until_it_is_asked_to_stop_and_then_exits_with_status_0(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    # The stand-in exits at the end of its input, so an input that ended with the start is found here.
    assert not deaths.told.wait(0.3)
    process.stop()

    assert process.reap(_WAIT_S) == 0
    assert deaths.errors == []


def test_a_second_request_to_stop_does_nothing(deaths: _Deaths, report: pathlib.Path) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    process.stop()
    process.stop()

    assert process.wait() == 0
    assert process.reap(_WAIT_S) == 0
    assert deaths.errors == []


def test_a_process_that_exits_while_nothing_asked_it_to_is_told_once_with_its_status(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )

    assert deaths.told.wait(_WAIT_S)
    assert process.wait() == channel_process_stand_in.EXIT_STATUS
    assert process.reap(_WAIT_S) == channel_process_stand_in.EXIT_STATUS

    (error,) = deaths.errors
    assert error.status == channel_process_stand_in.EXIT_STATUS
    assert 'status 7' in str(error)


def test_a_process_that_a_signal_ends_is_told_with_the_signals_number(deaths: _Deaths, report: pathlib.Path) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    os.kill(process.pid, signal.SIGKILL)

    assert deaths.told.wait(_WAIT_S)
    assert process.reap(_WAIT_S) == -signal.SIGKILL
    (error,) = deaths.errors
    assert error.status == -signal.SIGKILL
    assert 'signal 9' in str(error)


def test_a_process_that_ignores_the_stop_is_killed_once_the_wait_for_it_is_over(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.IGNORES_THE_STOP, report),
    )
    process.stop()

    assert process.reap(0.3) == -signal.SIGKILL
    assert deaths.errors == []


def test_reaping_a_process_that_nothing_asked_to_stop_asks_it_and_tells_of_no_death(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    assert process.reap(_WAIT_S) == 0
    assert deaths.errors == []


def test_reaping_a_process_whose_exit_is_recorded_signals_nothing_however_short_its_bound(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )
    # Recorded, so reaped: its number names no process now, or another one, and a signal to it raises or strays.
    assert process.wait() == channel_process_stand_in.EXIT_STATUS

    assert process.reap(0) == channel_process_stand_in.EXIT_STATUS


def test_a_process_that_has_exited_keeps_its_number_while_the_lock_a_kill_is_sent_under_is_held(
    deaths: _Deaths, report: pathlib.Path
) -> None:
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    with process._lock:
        os.kill(process.pid, signal.SIGKILL)
        # Returns once the process has exited, and leaves it unreaped.
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        # Long enough for a wait that reaps outside the lock to have reaped.
        assert not deaths.told.wait(0.3)
        # Raises where no process has the number.
        os.kill(process.pid, 0)

    assert process.reap(_WAIT_S) == -signal.SIGKILL


def test_reaping_returns_only_after_the_call_that_tells_of_the_exit_has(report: pathlib.Path) -> None:
    telling, release = threading.Event(), threading.Event()
    order: list[str] = []

    def held(error: channel_supervisor.FileChannelDiedError) -> None:
        del error
        telling.set()
        release.wait(_WAIT_S)
        order.append('told')

    def reap(process: channel_supervisor.FileChannelProcess) -> None:
        process.reap(_WAIT_S)
        order.append('reaped')

    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=held,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )
    assert telling.wait(_WAIT_S)
    reaping = threading.Thread(target=reap, args=(process,))
    reaping.start()
    # The exit is recorded before the call is made, so a reap that did not wait for the call has returned by now.
    reaping.join(0.3)
    release.set()
    reaping.join(_WAIT_S)

    assert order == ['told', 'reaped']


def test_a_call_that_tells_of_the_exit_and_raises_is_logged_once_and_the_process_is_reaped_as_any_other(
    report: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    told = threading.Event()

    def failing(error: channel_supervisor.FileChannelDiedError) -> None:
        del error
        told.set()
        raise RuntimeError('the call failed')

    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=failing,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )

    assert told.wait(_WAIT_S)
    assert process.wait() == channel_process_stand_in.EXIT_STATUS
    assert process.reap(_WAIT_S) == channel_process_stand_in.EXIT_STATUS
    (logged,) = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert logged.name == 'themis.services.sandbox_worker.channel_supervisor'
    assert logged.exc_info is not None
    assert logged.exc_info[0] is RuntimeError


def _reaped_by_something_else(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Have another wait in the suite's process reap each supervisor's child before the supervisor's own sees it.

    The supervisor's wait for an exit first waits as a wait for any child of the process would, which takes the
    child's status, and then makes its own call. No signal is sent for the rest of the test.

    Returns:
        The process and the signal of each kill that was asked for meanwhile.
    """
    waitid = os.waitid
    kills: list[tuple[int, int]] = []

    def reaped_first(idtype: int, child: int, options: int) -> object:
        os.waitpid(child, 0)
        return waitid(idtype, child, options)

    monkeypatch.setattr(channel_supervisor.os, 'waitid', reaped_first)
    # The child's number names no process of the supervisor's once it is reaped, so a kill could reach another.
    monkeypatch.setattr(channel_supervisor.os, 'kill', lambda process, number: kills.append((process, number)))
    return kills


def test_a_process_that_something_else_reaps_once_its_exit_was_seen_keeps_its_status(
    deaths: _Deaths, report: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The interpreter's own wait for a child that is gone answers 0, which would read as a clean stop.
    waitid = os.waitid

    def reaped_after(idtype: int, child: int, options: int) -> object:
        seen = waitid(idtype, child, options)
        os.waitpid(child, 0)
        return seen

    monkeypatch.setattr(channel_supervisor.os, 'waitid', reaped_after)

    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )

    assert deaths.told.wait(_WAIT_S)
    (error,) = deaths.errors
    assert error.status == channel_process_stand_in.EXIT_STATUS
    assert process.reap(_WAIT_S) == channel_process_stand_in.EXIT_STATUS


def _returned[T](call: Callable[[], T]) -> T:
    """What `call` returns, made on a thread of its own: a call that does not return fails the test."""
    returned: list[T] = []
    calling = threading.Thread(target=lambda: returned.append(call()), daemon=True)
    calling.start()
    calling.join(_WAIT_S)
    assert returned, 'the call did not return'
    return returned[0]


def test_a_process_that_something_else_reaped_is_told_as_an_exit_of_unknown_status(
    deaths: _Deaths, report: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    kills = _reaped_by_something_else(monkeypatch)

    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES_THEN_EXITS, report),
    )

    assert deaths.told.wait(_WAIT_S)
    (error,) = deaths.errors
    assert error.status is channel_supervisor.StatusUnknown.REAPED_ELSEWHERE
    assert 'unknown status' in str(error)
    assert _returned(process.wait) is channel_supervisor.StatusUnknown.REAPED_ELSEWHERE
    assert _returned(lambda: process.reap(0)) is channel_supervisor.StatusUnknown.REAPED_ELSEWHERE
    assert kills == []
    (logged,) = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert 'reaped by something else in the worker' in logged.getMessage()


def test_reaping_a_process_that_something_else_reaped_returns_an_unknown_status_and_sends_no_kill(
    deaths: _Deaths, report: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kills = _reaped_by_something_else(monkeypatch)
    process = channel_supervisor.FileChannelProcess.started(
        _FILES,
        _CONTROL,
        environment={},
        died=deaths,
        command=_stand_in(channel_process_stand_in.SERVES, report),
    )

    # The stand-in exits at the end of its input, which the reap ends, and the other wait takes its status.
    status = _returned(lambda: process.reap(_UP_WITHIN_S))

    assert status is channel_supervisor.StatusUnknown.REAPED_ELSEWHERE
    assert kills == []
    # The stop was asked for, so the exit is none to tell of.
    assert deaths.errors == []


def test_starting_a_process_runs_no_handler_registered_for_a_fork(deaths: _Deaths, report: pathlib.Path) -> None:
    ran: list[str] = []
    armed = threading.Event()

    def note(handler: str) -> None:
        if armed.is_set():
            ran.append(handler)

    # Registered for the rest of the suite's process: nothing takes a handler back, so these note nothing once
    # the test is over.
    os.register_at_fork(
        before=lambda: note('before'),
        after_in_parent=lambda: note('after in the parent'),
        after_in_child=lambda: note('after in the child'),
    )
    armed.set()
    try:
        process = channel_supervisor.FileChannelProcess.started(
            _FILES,
            _CONTROL,
            environment={},
            died=deaths,
            command=_stand_in(channel_process_stand_in.SERVES, report),
        )
    finally:
        armed.clear()
    process.reap(_WAIT_S)

    assert ran == []
