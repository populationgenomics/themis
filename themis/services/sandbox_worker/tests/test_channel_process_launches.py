"""The file channel's process as the worker runs it: the real program, behind a real control socket.

The supervisor starts ``python -m themis.services.sandbox_worker.file_channel_process`` with the environment it
builds for it, and the process binds the control socket with postern's `forward.Receiver`. A test stands in for
postern's part of a launch: it opens a listener on this machine's loopback and hands it to the control socket with
`forward.hand_over`, and its own process is the reader. The control socket is an ``AF_UNIX`` socket of the type
``SOCK_SEQPACKET``, so every test takes the `seqpacket` fixture.

No test asks for a file's bytes, so the process asks storage for nothing: a storage client of the instance's
account asks the metadata server for a token at its first request and not before.
"""

from __future__ import annotations

import contextlib
import http.client
import os
import pathlib
import re
import signal
import socket
import stat
import threading
from collections.abc import Iterator

import pytest
from postern import forward

from themis.services.sandbox_worker import channel_supervisor, file_channel, file_channel_process, object_storage
from themis.services.sandbox_worker.tests import local_launch

_WAIT_S = 30  # a process that does not start, serve or end fails a test and never hangs the suite
_FILES = {
    '/data/f-7/s-712/s-712.cram': object_storage.PinnedObject(
        'example-session-files', 'f-7/s-712/s-712.cram', 1700000000000001, 4096
    ),
    '/reference/genome.fa': object_storage.PinnedObject(
        'example-resources', 'reference/genome.fa', 1700000000000002, 3100000000
    ),
}
_NAMES = b'/data/f-7/s-712/s-712.cram\n/reference/genome.fa\n'
_TOKEN = b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'


class _Deaths:
    """What the supervisor was told of exits that nothing asked for.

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


@pytest.fixture
def deaths() -> _Deaths:
    return _Deaths()


@pytest.fixture
def control(seqpacket: None) -> Iterator[pathlib.Path]:
    """The path of the control socket that the process binds."""
    del seqpacket
    with local_launch.control_path() as path:
        yield path


@contextlib.contextmanager
def _serving(control: pathlib.Path, deaths: _Deaths) -> Iterator[channel_supervisor.FileChannelProcess]:
    """The real process, serving `_FILES` and recording no trace, for the block; it is reaped after it."""
    started = channel_supervisor.FileChannelProcess.started(
        _FILES,
        control,
        environment=channel_supervisor.environment({'THEMIS_TRACE_SAMPLE_RATIO': '0'}),
        died=deaths,
    )
    try:
        yield started
    finally:
        started.reap(_WAIT_S)


@pytest.fixture
def process(control: pathlib.Path, deaths: _Deaths) -> Iterator[channel_supervisor.FileChannelProcess]:
    """The real process, started before the test's body.

    A test that reads what the process logged starts it in its body (`_serving`): the process inherits its
    standard error where it is started, and `capfd` captures in a test's body alone.
    """
    with _serving(control, deaths) as started:
        yield started


def _launched(control: pathlib.Path, token: bytes = b'') -> tuple[socket.socket, int]:
    """Hand the process a launch that was given `token`: the launch's control connection, and its loopback port."""
    with socket.create_server(('127.0.0.1', 0)) as listener:
        target = forward.PortForward(file_channel.GUEST_PORT, control)
        return forward.hand_over(target, listener, timeout=_WAIT_S, token=token), listener.getsockname()[1]


def _ask(port: int, name: str) -> tuple[int, bytes]:
    """What a reader on a launch's port is answered for `name`: the status and the body."""
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=_WAIT_S)) as connection:
        connection.request('GET', name)
        response = connection.getresponse()
        return response.status, response.read()


def _error_lines(captured: str) -> list[str]:
    return [line for line in captured.splitlines() if line.startswith('ERROR:')]


def test_the_process_says_it_serves_once_its_control_socket_is_bound_for_its_owner_alone(
    process: channel_supervisor.FileChannelProcess, control: pathlib.Path
) -> None:
    del process
    bound = control.stat()

    assert stat.S_ISSOCK(bound.st_mode)
    assert stat.S_IMODE(bound.st_mode) == 0o600


def test_a_launch_reads_the_names_of_the_map_and_finds_no_file_under_another_name(
    process: channel_supervisor.FileChannelProcess, control: pathlib.Path, deaths: _Deaths
) -> None:
    of_the_launch, port = _launched(control)
    with of_the_launch:
        assert _ask(port, '/files') == (200, _NAMES)
        assert _ask(port, '/data/f-7/s-712/another.cram') == (404, b'')

    assert process.reap(_WAIT_S) == 0
    assert deaths.errors == []


def test_two_launches_at_once_are_each_served_on_their_own_listener(
    process: channel_supervisor.FileChannelProcess, control: pathlib.Path, deaths: _Deaths
) -> None:
    first, first_port = _launched(control)
    second, second_port = _launched(control, _TOKEN)
    with first, second:
        assert first_port != second_port
        assert _ask(first_port, '/files') == (200, _NAMES)
        assert _ask(second_port, '/files') == (200, _NAMES)
        assert _ask(first_port, '/data/f-7/s-712/another.cram') == (404, b'')

    assert process.reap(_WAIT_S) == 0
    assert deaths.errors == []


def test_a_launch_token_of_no_known_form_ends_the_process_with_its_status_and_one_error_line(
    control: pathlib.Path, deaths: _Deaths, capfd: pytest.CaptureFixture[str]
) -> None:
    with _serving(control, deaths) as process:
        of_the_launch, _ = _launched(control, b'themis-launch-1 hunter2')
        with of_the_launch:
            assert deaths.told.wait(_WAIT_S)
        status = process.wait()

    (error,) = deaths.errors
    assert error.status == file_channel_process.SERVING_FAILED
    assert status == file_channel_process.SERVING_FAILED
    captured = capfd.readouterr().err
    (line,) = _error_lines(captured)
    assert '23' in line
    assert 'hunter2' not in captured


def test_a_process_that_is_killed_is_told_with_the_signal_that_ended_it(
    process: channel_supervisor.FileChannelProcess, deaths: _Deaths
) -> None:
    os.kill(process.pid, signal.SIGKILL)

    assert deaths.told.wait(_WAIT_S)
    (error,) = deaths.errors
    assert error.status == -signal.SIGKILL


def test_the_end_of_standard_input_stops_the_process_with_status_0_and_its_control_socket_is_gone(
    control: pathlib.Path, deaths: _Deaths, capfd: pytest.CaptureFixture[str]
) -> None:
    with _serving(control, deaths) as process:
        process.stop()
        status = process.reap(_WAIT_S)

    assert status == 0
    assert not control.exists()
    assert deaths.errors == []
    captured = capfd.readouterr().err
    assert _error_lines(captured) == []
    assert captured.splitlines()[-1].startswith('INFO:themis.services.sandbox_worker.file_channel_process:')


def test_a_stop_ends_a_launch_in_progress_and_the_process_exits_with_status_0(
    process: channel_supervisor.FileChannelProcess, control: pathlib.Path
) -> None:
    of_the_launch, port = _launched(control)
    with of_the_launch:
        # Answered, so the process has taken the launch's hand-over.
        assert _ask(port, '/files') == (200, _NAMES)

        assert process.reap(_WAIT_S) == 0

        of_the_launch.settimeout(_WAIT_S)
        assert of_the_launch.recv(1) == b''
        with pytest.raises(ConnectionError):
            _ask(port, '/files')


def test_the_last_line_states_the_peak_of_the_process_itself_and_not_what_its_starter_had_resident(
    control: pathlib.Path, deaths: _Deaths, capfd: pytest.CaptureFixture[str]
) -> None:
    megabyte = 1024 * 1024
    # Resident in this process while it starts the other, and several times what the other needs: every page of
    # it is written to.
    ballast = bytearray(512 * megabyte)
    ballast[::4096] = b'\x01' * (len(ballast) // 4096)
    with _serving(control, deaths) as process:
        del ballast
        status = process.reap(_WAIT_S)

    assert status == 0
    stated = re.fullmatch(r'INFO:.* peaked at (\d+) bytes', capfd.readouterr().err.splitlines()[-1])
    assert stated is not None
    assert 16 * megabyte < int(stated[1]) < 256 * megabyte


def test_sigterm_stops_the_process_with_status_0(
    process: channel_supervisor.FileChannelProcess, deaths: _Deaths
) -> None:
    os.kill(process.pid, signal.SIGTERM)

    assert deaths.told.wait(_WAIT_S)
    (error,) = deaths.errors
    assert error.status == 0
