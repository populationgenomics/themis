"""The proof of the file channel: one read through a launch's port, the file channel's server and storage.

Everything on the path is the worker's own code but the guest and postern's part of the launch. The sandbox here is
the worker's `ChannelSandbox` over `local_launch.LocalSandbox`: a launch's listener is on this machine's loopback,
its hand-over goes to the launches of a file channel as the file channel's process gives it to them, and the
launch's program, the shell shim with the proof's program under it, runs on this machine's interpreter. No control
socket is bound, so the tests run wherever the suite does. That a guest can do the same against the real process is
`test_session_integration.py`'s to show.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator

import postern
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import (
    channel_proof,
    channel_sandbox,
    file_channel,
    file_request_spans,
    launch_failure,
    object_storage,
)
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage, local_launch
from themis.testing import loopback

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_BUCKET = dataset_fakes.STORAGE.name
_NAME = '/data/f-7/s-712/s-712.cram'
_EMPTY_NAME = '/data/f-7/annotation-tables-57/empty.parquet'
_DATA = bytes(range(256)) * 64
_WAIT_S = 10  # a span that was not recorded fails a test and never hangs the suite
# The shim's `main` with the output directory a test names, as the worker's argv runs it in a guest.
_SHIM = """\
import sys
from themis.services.sandbox_worker.guest import shell
shell.OUTPUT_DIRECTORY = sys.argv[1]
shell.main(sys.argv[2:])
"""


def _run_here(argv: list[str], port: int) -> postern.ProcResult:
    """Run a launch's program on this machine, where the launch's port is on this machine's loopback."""
    del port
    # The proof's program is `python3`, which has to be this interpreter and not whatever the machine has.
    environment = dict(os.environ, PATH=f'{pathlib.Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}')
    ran = subprocess.run(  # noqa: S603
        argv, cwd=_REPO_ROOT, env=environment, capture_output=True, text=True, timeout=60, check=False
    )
    return postern.ProcResult(returncode=ran.returncode, stdout=ran.stdout, stderr=ran.stderr)


@dataclasses.dataclass(frozen=True)
class _Path:
    """One working path of the file channel, from the shim's argv to storage."""

    storage: fake_storage.FakeStorage
    reads: object_storage.CloudStorage
    files: dict[str, object_storage.PinnedObject]
    local: local_launch.LocalSandbox
    sandbox: channel_sandbox.ChannelSandbox
    spans_ended: local_launch.SpansEnded
    shim_argv: tuple[str, ...]
    port: int


@pytest.fixture
def path(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Path]:
    storage = fake_storage.FakeStorage()
    storage.put(_BUCKET, 'cram/inst-0042.cram', _DATA)
    storage.put(_BUCKET, 'tables/empty.parquet', b'')
    # The proof's program asks the port by its number, so the port is held for all the launches of a test.
    with loopback.held_port() as port, dataset_fakes.reading(storage) as reads:
        monkeypatch.setattr(file_channel, 'GUEST_PORT', port)
        # The empty file comes first, as a map may hold one first.
        files = {
            _EMPTY_NAME: reads.pin(_BUCKET, 'tables/empty.parquet'),
            _NAME: reads.pin(_BUCKET, 'cram/inst-0042.cram'),
        }
        launches, spans_ended = local_launch.launches_of(file_channel.FileChannel(files, reads))
        local = local_launch.LocalSandbox(launches, _run_here, port=port)
        sandbox = channel_sandbox.ChannelSandbox(local)
        storage.asked.clear()
        try:
            shim_argv = (sys.executable, '-c', _SHIM, str(tmp_path / 'shell-output'))
            yield _Path(storage, reads, files, local, sandbox, spans_ended, shim_argv, port)
        finally:
            launches.close()


def _prove(path: _Path, files: dict[str, object_storage.PinnedObject] | None = None) -> None:
    channel_proof.prove(path.sandbox, path.shim_argv, path.files if files is None else files, path.reads)


def test_a_read_through_the_whole_path_that_matches_storages_own_bytes_is_the_proof(
    path: _Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    _prove(path)
    path.spans_ended.wait(_WAIT_S)

    assert len(path.local.launches) == 1
    # The worker read the bytes itself, and the launch read them through the channel: a file that has bytes,
    # since a read of an empty one never reaches storage.
    first, second = path.storage.media_requests()
    assert first.headers['range'] == second.headers['range'] == 'bytes=0-1023'
    spans = {span.name: span for span in recorded_spans.get_finished_spans()}
    assert set(spans) == {'sandbox.prove_file_channel', 'sandbox.file_requests'}
    proof, served = spans['sandbox.prove_file_channel'], spans['sandbox.file_requests']
    assert proof.status.status_code is trace.StatusCode.UNSET
    # What the proof's launch was served is a span under the proof's, and the proof's own carries none of it.
    assert proof.context is not None
    assert served.parent is not None
    assert served.parent.span_id == proof.context.span_id
    assert not [key for key in proof.attributes or {} if key.startswith('themis.sandbox.file_requests.')]
    assert served.attributes is not None
    assert served.attributes[file_request_spans.FILE_REQUESTS_COUNT] == 1
    assert served.attributes[file_request_spans.FILE_REQUESTS_SIZE] == 1024
    assert served.attributes[file_request_spans.FILE_REQUESTS_PIECES_COUNT] == 1
    assert file_request_spans.FILE_REQUESTS_STORAGE_DURATION in served.attributes
    assert file_request_spans.FILE_REQUESTS_SEND_DURATION in served.attributes
    shown = repr([dict(span.attributes or {}) for span in spans.values()])
    assert _NAME not in shown
    assert _BUCKET not in shown


def test_a_map_of_empty_files_alone_is_proven_by_a_read_of_one(path: _Path) -> None:
    _prove(path, {_EMPTY_NAME: path.files[_EMPTY_NAME]})
    assert path.storage.asked == []


def test_a_launch_in_which_nothing_listens_on_the_port_fails_the_proof_and_says_so(path: _Path) -> None:
    # A launch that was handed no listener, as one of a sandbox that was built without the port forward.
    path.local.hands_over = False
    with pytest.raises(channel_proof.ChannelProofError, match='nothing listens on the file channel') as failed:
        _prove(path)
    assert _NAME not in str(failed.value)


class _Unserved:
    """A sandbox whose launches have a listener on the port that no server answers on.

    postern lets a guest run once its listener is handed over, whether or not the file channel's process takes
    its connections. Here each connection is taken and closed without an answer.
    """

    def __init__(self, port: int) -> None:
        self._port = port

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        del timeout, max_output
        ended = threading.Event()
        with socket.create_server(('127.0.0.1', self._port)) as listener:
            listener.settimeout(0.05)
            closing = threading.Thread(target=self._close_each, args=(listener, ended), daemon=True)
            closing.start()
            try:
                return _run_here(argv, self._port)
            finally:
                ended.set()
                closing.join()

    @staticmethod
    def _close_each(listener: socket.socket, ended: threading.Event) -> None:
        while not ended.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            connection.close()


def test_a_listener_that_no_server_answers_on_fails_the_proof_and_says_so(path: _Path) -> None:
    with pytest.raises(channel_proof.ChannelProofError, match='no answer came back'):
        channel_proof.prove(_Unserved(path.port), path.shim_argv, path.files, path.reads)


def test_a_channel_that_answers_another_status_fails_the_proof_and_names_the_status(path: _Path) -> None:
    # The worker holds a file the channel was never given.
    unknown = {'/data/f-7/s-713/s-713.cram': path.files[_NAME]}
    with pytest.raises(channel_proof.ChannelProofError, match='status 404'):
        _prove(path, unknown)


def test_a_channel_that_answers_other_bytes_than_storage_holds_fails_the_proof(path: _Path) -> None:
    # The same name, length and status, of another object than the one the worker reads for itself.
    path.storage.put(_BUCKET, 'cram/inst-0043.cram', bytes(reversed(_DATA)))
    other = path.reads.pin(_BUCKET, 'cram/inst-0043.cram')
    with pytest.raises(channel_proof.ChannelProofError, match='another validator or other bytes'):
        _prove(path, {_NAME: other})


def test_a_launch_that_never_started_is_told_as_one_and_not_as_an_answer(path: _Path) -> None:
    class _NotStarted:
        def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
            del argv, timeout, max_output
            return postern.ProcResult(returncode=1, stdout='', stderr='bwrap: setting up uid map: Permission denied')

    with pytest.raises(launch_failure.GuestNotStartedError):
        channel_proof.prove(_NotStarted(), path.shim_argv, path.files, path.reads)


def test_a_launch_that_postern_could_not_start_fails_the_proof_with_posterns_own_error(path: _Path) -> None:
    # The proof is the worker's own launch, before the ack, so the error is not told to an agent and keeps its text.
    error = postern.IsolationError('/opt/venv/postern/_bin/postern-listen failed: join the network namespace')
    path.local.start_error = error
    with pytest.raises(postern.IsolationError) as raised:
        _prove(path)
    assert raised.value is error
