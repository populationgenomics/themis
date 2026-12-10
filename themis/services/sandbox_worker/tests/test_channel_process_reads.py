"""The file channel's real process between a launch and storage, and what a launch meets once the process is gone.

The process is started through its supervisor, as the worker starts it, and binds a real control socket. A test
stands in for postern's part of a launch: it opens a listener on this machine's loopback and hands it to the control
socket with `forward.hand_over`, and its own process is the reader. Storage is a stand-in that the process reads
over HTTP (`real_channel_process`). The control socket is an ``AF_UNIX`` socket of the type ``SOCK_SEQPACKET``, so
every test takes the `seqpacket` fixture.
"""

from __future__ import annotations

import contextlib
import http.client
import os
import pathlib
import signal
import socket
import threading
from collections.abc import Callable, Iterator

import pytest
from postern import forward

from themis.services.sandbox_worker import channel_supervisor, file_channel, object_storage
from themis.services.sandbox_worker.tests import fake_storage, local_launch, real_channel_process

_WAIT_S = 30  # a process that does not start, serve or end fails a test and never hangs the suite
_BUCKET = 'example-session-files'
_NAME = '/data/f-7/s-712/s-712.cram'
_DATA = bytes(range(256)) * 64
_TOKEN = b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'


@pytest.fixture
def control(seqpacket: None) -> Iterator[pathlib.Path]:
    """The path of the control socket that the process binds."""
    del seqpacket
    with local_launch.control_path() as path:
        yield path


def _hand_over(control: pathlib.Path, token: bytes = b'') -> tuple[socket.socket, int]:
    """Hand the process a launch that was given `token`: the launch's control connection, and its loopback port.

    Raises:
        ConnectionError: The control socket takes no connection.
    """
    with socket.create_server(('127.0.0.1', 0)) as listener:
        target = forward.PortForward(file_channel.GUEST_PORT, control)
        return forward.hand_over(target, listener, timeout=_WAIT_S, token=token), listener.getsockname()[1]


def test_a_launch_reads_a_range_of_a_file_that_the_process_reads_from_storage(control: pathlib.Path) -> None:
    storage = fake_storage.FakeStorage()
    storage.put(_BUCKET, 'f-7/s-712/s-712.cram', _DATA)
    with fake_storage.serving(storage) as endpoint:
        pool = object_storage.connection_pool(connections=1)
        with contextlib.closing(object_storage.CloudStorage(pool, endpoint=endpoint)) as reads:
            files = {_NAME: reads.pin(_BUCKET, 'f-7/s-712/s-712.cram')}
        with real_channel_process.serving(files, endpoint, control):
            of_the_launch, port = _hand_over(control, _TOKEN)
            asking = http.client.HTTPConnection('127.0.0.1', port, timeout=_WAIT_S)
            with of_the_launch, contextlib.closing(asking):
                asking.request('GET', _NAME, headers={'Range': 'bytes=250-259'})
                answer = asking.getresponse()
                answered = (answer.status, answer.read())

    assert answered == (206, _DATA[250:260])
    # The bytes came from storage through the process, which asked for the range and for no more.
    assert [asked.headers['range'] for asked in storage.media_requests()] == ['bytes=250-259']


def _stopped(process: channel_supervisor.FileChannelProcess, exited: threading.Event) -> None:
    del exited
    assert process.reap(_WAIT_S) == 0


def _killed(process: channel_supervisor.FileChannelProcess, exited: threading.Event) -> None:
    os.kill(process.pid, signal.SIGKILL)
    assert exited.wait(_WAIT_S)


@pytest.mark.parametrize('end', [_stopped, _killed], ids=['it was stopped', 'it was killed'])
def test_a_launch_cannot_hand_its_listener_over_once_the_process_is_gone(
    control: pathlib.Path, end: Callable[[channel_supervisor.FileChannelProcess, threading.Event], None]
) -> None:
    # postern raises this out of a launch before the launch's guest runs, which is how a tool call after the
    # process's end is told to the agent as a call that the sandbox could not start. A stopped process has unlinked
    # its control socket, and a killed one leaves a socket that nothing listens at.
    exited = threading.Event()
    process = channel_supervisor.FileChannelProcess.started(
        {_NAME: object_storage.PinnedObject(_BUCKET, 'f-7/s-712/s-712.cram', 1700000000000001, len(_DATA))},
        control,
        environment=channel_supervisor.environment({'THEMIS_TRACE_SAMPLE_RATIO': '0'}),
        died=lambda _error: exited.set(),
    )
    try:
        of_the_launch, _ = _hand_over(control)
        of_the_launch.close()
        end(process, exited)

        with pytest.raises(ConnectionError):
            _hand_over(control)
    finally:
        process.reap(_WAIT_S)
