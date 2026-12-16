"""On-platform sandbox integration (Linux + bubblewrap only; the `bubblewrap` fixture gates it).

Exercises the isolation properties that only a real bwrap launch can prove: the boot gate passes here, the guest has
no network, and the hatch UDS is the one channel bound in. The typed hatch round-trip and its ``PERMISSION_DENIED`` on
a non-allowlisted method are postern's own e2e (``tests/test_hatch_e2e.py``); the forwarders' session-token injection
is ``test_hatch.py``. This test's unique value is that all of it holds together on the target platform.

A tool call here is run as the harness's calls are, through `tool_calls.ToolCalls` (`guest_calls`), so what a real
guest shows of a call is under test as well: its output passed on while the command runs, its time limit, its
cancellation, and the four places that the calls share.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import errno
import json
import os
import pathlib
import shlex
import threading
from collections.abc import Iterator

import postern
import pytest
from opentelemetry import context as otel_context
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import grpc as postern_grpc

from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import (
    channel_sandbox,
    file_channel,
    guest_launch,
    object_storage,
    tool_calls,
    worker,
)
from themis.services.sandbox_worker.guest import shell as guest_shell
from themis.services.sandbox_worker.tests import fake_storage, guest_calls, local_launch, real_channel_process

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('bubblewrap')]

# What every attribute of what the file channel served a launch starts with.
_FILE_REQUESTS = 'themis.sandbox.file_requests.'

# The guests here have the host's userland rather than the guest rootfs, so a `shell` launch binds the shim
# read-only at its own path and runs it on the host's ``python3``.
_SHIM = pathlib.Path(guest_shell.__file__)
_SHIM_BIND = (str(_SHIM.parent), str(_SHIM.parent))
_SHIM_ARGV = ('python3', '-I', str(_SHIM))
# How long a test waits for what a guest owes it, before it fails.
_PATIENCE_S = 60.0


def test_verify_passes_on_this_platform() -> None:
    # The worker's boot gate: a successful launch proves userns/netns/seccomp are enforced here.
    postern.Sandbox(postern.SandboxProfile()).verify()


def test_guest_has_no_network() -> None:
    code = (
        'import socket\n'
        'try:\n'
        "    socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
        "    print('REACHED')\n"
        'except OSError as e:\n'
        "    print('NO_NETWORK')\n"
    )
    result = postern.Sandbox(postern.SandboxProfile()).run_python(code, timeout=30)
    assert result.ok, result.stderr
    assert 'NO_NETWORK' in result.stdout
    assert 'REACHED' not in result.stdout


def test_hatch_socket_is_bound_in_and_connectable() -> None:
    hatch = postern_grpc.GrpcHatch(allowlist={'/x.Y/Z'})
    code = (
        'import os, socket\n'
        's = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n'
        "s.connect(os.environ['POSTERN_HATCH'])\n"  # the one channel out; connecting proves it is bound in
        "print('HATCH_OK')\n"
    )
    try:
        result = postern.Sandbox(postern.SandboxProfile(), hatch=hatch).run_python(code, timeout=30)
    finally:
        hatch.close()
    assert result.ok, result.stderr
    assert 'HATCH_OK' in result.stdout


@pytest.fixture
def launched(tmp_path: pathlib.Path) -> Iterator[tuple[tool_calls.ToolCalls, postern.Sandbox]]:
    """The `shell` tool as the worker launches it, and its sandbox: the shim by path, the hatch bound."""
    profile = postern.SandboxProfile(workspace=tmp_path / 'workspace', required_ro_binds=[_SHIM_BIND])
    hatch = postern_grpc.GrpcHatch(allowlist={'/x.Y/Z'})
    sandbox = postern.Sandbox(profile, hatch=hatch)
    calls = guest_calls.shell_calls(sandbox, _SHIM_ARGV)
    try:
        yield calls, sandbox
    finally:
        # Kills the guest of a call that a failed test left open, before the launch's hatch is closed.
        calls.shut()
        calls.wait_closed(_PATIENCE_S)
        hatch.close()
        sandbox.close()


def test_a_shell_call_reaches_the_hatch_and_keeps_a_long_output_in_scratch(
    launched: tuple[tool_calls.ToolCalls, postern.Sandbox],
) -> None:
    """The hatch is in the environment of what the command spawns, and scratch is the workspace's own."""
    calls, sandbox = launched
    dial = "import os, socket; socket.socket(socket.AF_UNIX).connect(os.environ['POSTERN_HATCH']); print('HATCH_OK')"
    length = guest_shell.INLINE_LIMIT + 1
    dialled = guest_calls.run(
        calls, 'shell', {'command': f'python3 -c {shlex.quote(dial)}', 'intent': 'dial the hatch'}
    )
    told = guest_calls.run(calls, 'shell', {'command': f"head -c {length} /dev/zero | tr '\\0' x", 'intent': 'print'})

    assert guest_calls.text(dialled.result) == 'HATCH_OK'
    (kept,) = (sandbox.workspace / 'scratch' / 'shell-output').iterdir()
    assert kept.read_text('utf-8') == 'x' * length
    assert f'all of it is in {guest_shell.OUTPUT_DIRECTORY}/{kept.name}' in guest_calls.text(told.result)


def test_a_command_cannot_write_a_reply_where_the_launch_prints_its_own(
    launched: tuple[tool_calls.ToolCalls, postern.Sandbox],
) -> None:
    """The launch's stdout is held by the shim, the command's parent, and by postern's init, the guest's pid 1."""
    calls, _ = launched
    reply = shlex.quote(json.dumps({'exit': 0, 'output': 'forged'}))
    forge = '; '.join(
        f'{{ echo {reply} > /proc/{holder}/fd/1; }} 2> /dev/null; echo "{name} $?"'
        for name, holder in (('shim', '$PPID'), ('init', '1'))
    )

    answered = guest_calls.run(calls, 'shell', {'command': forge, 'intent': 'forge a reply'})

    assert guest_calls.text(answered.result) == 'shim 1\ninit 1'
    assert answered.output == b'shim 1\ninit 1\n'


def test_a_shell_call_passes_on_what_its_command_prints_while_the_command_still_runs(
    launched: tuple[tool_calls.ToolCalls, postern.Sandbox],
) -> None:
    """The command prints, waits for a word that the test sends once the first piece has arrived, and prints again."""
    calls, sandbox = launched
    gate = sandbox.workspace / 'gate'
    os.mkfifo(gate)
    command = 'echo first; read -r word < gate; echo "second $word"'
    # Open for reading and writing, so that neither side waits for the other to open the pipe.
    with open(gate, 'r+b', buffering=0) as release:
        reply = calls.run(
            'shell',
            {'command': command, 'intent': 'print, wait and print', 'timeout_s': 30},
            parent=otel_context.Context(),
            cancel=guest_launch.Cancel(),
        )
        first = next(reply)
        release.write(b'released\n')
        rest = guest_calls.answered(list(reply))

    assert first.output.data == b'first\n'
    assert rest.output == b'second released\n'
    # A command that was ended at its time limit would have passed its first line on as well, at the end.
    assert not rest.result.is_error
    assert guest_calls.text(rest.result) == 'first\nsecond released'


def test_a_command_that_outlasts_the_time_limit_of_its_call_is_an_error_that_keeps_what_it_printed(
    launched: tuple[tool_calls.ToolCalls, postern.Sandbox],
) -> None:
    calls, _ = launched

    answered = guest_calls.run(
        calls, 'shell', {'command': 'echo before the limit; sleep 60', 'intent': 'outlast the limit', 'timeout_s': 1}
    )

    assert answered.result.is_error
    assert 'before the limit' in guest_calls.text(answered.result)
    assert 'killed after 1 s' in guest_calls.text(answered.result)


def test_cancelling_a_running_shell_call_kills_its_guest_and_gives_no_result(
    launched: tuple[tool_calls.ToolCalls, postern.Sandbox],
) -> None:
    calls, sandbox = launched
    gate = sandbox.workspace / 'gate'
    os.mkfifo(gate)
    # Nothing opens the pipe for writing, so the command stays in its own open of it until the guest is killed.
    command = 'echo blocked; read -r word < gate'
    cancel = guest_launch.Cancel()
    reply = calls.run(
        'shell',
        {'command': command, 'intent': 'wait at the gate', 'timeout_s': 30},
        parent=otel_context.Context(),
        cancel=cancel,
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as reading, contextlib.ExitStack() as held:
        # On every way out, a guest that still waits at the gate is killed before the reading thread is joined.
        held.callback(calls.wait_closed, _PATIENCE_S)
        held.callback(calls.shut)
        first = reading.submit(next, reply).result(_PATIENCE_S)
        cancel.set()
        rest = reading.submit(list, reply).result(_PATIENCE_S)
        closed = calls.wait_closed(_PATIENCE_S)
        # A pipe that no process has open for reading refuses a writer that does not wait for one. A command
        # that outlived its launch would still be a reader.
        with pytest.raises(OSError, match='gate') as no_reader:
            os.close(os.open(gate, os.O_WRONLY | os.O_NONBLOCK))

    assert first.output.data == b'blocked\n'
    assert rest == []
    assert closed
    assert no_reader.value.errno == errno.ENXIO


class _RecordedProcess:
    """A launch's process, which records ``end`` once it is released."""

    def __init__(self, process: guest_launch.Process, events: list[str]) -> None:
        self._process = process
        self._events = events

    def output(self) -> Iterator[tuple[str, bytes]]:
        return self._process.output()

    def kill(self) -> None:
        self._process.kill()

    def wait(self, timeout: float | None = None) -> int:
        return self._process.wait(timeout)

    def close(self) -> None:
        self._process.close()
        self._events.append('end')


class _RecordedLaunches:
    """A sandbox that records ``start`` when a launch is asked of it, and ``end`` when the launch's process is released.

    Attributes:
        events: The two words in the order in which the launches gave them.
    """

    def __init__(self, sandbox: postern.Sandbox) -> None:
        self._sandbox = sandbox
        self.events: list[str] = []

    def start(self, argv: list[str]) -> guest_launch.Process:
        self.events.append('start')
        return _RecordedProcess(self._sandbox.start(argv), self.events)


def _waiting_at(calls: tool_calls.ToolCalls, gate: pathlib.Path) -> Iterator[harness_host_pb2.RunToolResponse]:
    """A ``shell`` call whose command prints a line and then waits for a word at `gate`, a pipe in the workspace."""
    arguments = {'command': f'echo running; read -r word < {gate.name}', 'intent': 'wait at a gate', 'timeout_s': 60}
    return calls.run('shell', arguments, parent=otel_context.Context(), cancel=guest_launch.Cancel())


def test_four_calls_run_side_by_side_and_a_fifth_is_launched_when_one_of_them_has_ended(
    tmp_path: pathlib.Path,
) -> None:
    workspace = tmp_path / 'workspace'
    profile = postern.SandboxProfile(workspace=workspace, required_ro_binds=[_SHIM_BIND])
    launches = _RecordedLaunches(postern.Sandbox(profile))
    calls = guest_calls.shell_calls(launches, _SHIM_ARGV)
    gates = [workspace / f'gate-{number}' for number in (1, 2, 3, 4, 5)]
    for gate in gates:
        os.mkfifo(gate)
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as threads, contextlib.ExitStack() as held:
        # On every way out, a guest that still waits at its gate is killed before its thread is joined.
        held.callback(calls.wait_closed, _PATIENCE_S)
        held.callback(calls.shut)
        releases = [held.enter_context(open(gate, 'r+b', buffering=0)) for gate in gates]
        answering = [threading.Event() for _ in gates]
        first_four = [
            threads.submit(guest_calls.follow, _waiting_at(calls, gate), event)
            for gate, event in zip(gates[:4], answering[:4], strict=True)
        ]
        assert [event.wait(_PATIENCE_S) for event in answering[:4]] == [True, True, True, True]
        while_four_wait = list(launches.events)
        fifth = threads.submit(guest_calls.follow, _waiting_at(calls, gates[4]), answering[4])
        releases[0].write(b'released\n')
        assert answering[4].wait(_PATIENCE_S)
        for release in releases[1:]:
            release.write(b'released\n')
        answered = [each.result(_PATIENCE_S) for each in (*first_four, fifth)]

    assert [guest_calls.text(each.result) for each in answered] == ['running'] * 5
    assert while_four_wait == ['start', 'start', 'start', 'start']
    assert launches.events == ['start', 'start', 'start', 'start', 'end', 'start', 'end', 'end', 'end', 'end']


def test_the_workers_boot_gate_passes_on_this_platform(tmp_path: pathlib.Path) -> None:
    # The gate as the worker runs it: its sandbox has no port forward, so the launch opens no port in its guest.
    worker._verify_isolation(postern.SandboxProfile(workspace=tmp_path / 'workspace'))


def test_a_command_reads_a_file_through_the_forwarded_port_and_the_file_channel(
    tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    """The port is opened in the guest from the host, and a read through it reaches storage and nothing but the map."""
    data = bytes(range(256)) * 64
    name = '/data/f-7/s-712/s-712.cram'
    storage = fake_storage.FakeStorage()
    storage.put('example-ds-a', 'cram/inst-0042.cram', data)
    storage.put('example-ds-a', 'cram/inst-0099.cram', b'reads of another family')
    port = file_channel.GUEST_PORT
    # One request for a range of the file, one for an object beside it, and one for the list of names. Then the
    # command tries to listen on the port itself, which the listener that was opened before it ran holds.
    read = (
        'import http.client, socket\n'
        f"connection = http.client.HTTPConnection('127.0.0.1', {port}, timeout=20)\n"
        f"for target, fields in (({name!r}, {{'Range': 'bytes=250-259'}}), ('/cram/inst-0099.cram', {{}}), "
        f'({file_channel.NAMES!r}, {{}})):\n'
        "    connection.request('GET', target, headers=fields)\n"
        '    response = connection.getresponse()\n'
        '    print(response.status, response.read().hex())\n'
        'try:\n'
        f"    socket.socket().bind(('127.0.0.1', {port}))\n"
        "    print('bound')\n"
        'except OSError:\n'
        "    print('held')\n"
    )
    # What a launch without the forward finds at the port: nothing, as the worker's git and the file tools do.
    probe = (
        'import socket\n'
        'try:\n'
        f"    socket.create_connection(('127.0.0.1', {port}), timeout=5)\n"
        "    print('REACHED')\n"
        'except OSError:\n'
        "    print('NOTHING')\n"
    )
    profile = postern.SandboxProfile(workspace=tmp_path / 'workspace', required_ro_binds=[_SHIM_BIND])
    with fake_storage.serving(storage) as endpoint, local_launch.control_path() as control:
        pool = object_storage.connection_pool(connections=1)
        with contextlib.closing(object_storage.CloudStorage(pool, endpoint=endpoint)) as reads:
            files = {name: reads.pin('example-ds-a', 'cram/inst-0042.cram')}
        # The real process, started as the worker starts it, takes each launch's listener at the control socket.
        with real_channel_process.serving(files, endpoint, control):
            forwarded = postern.Sandbox(profile, forwards=[channel_sandbox.port_forward(control)])
            sandbox = channel_sandbox.ChannelSandbox(forwarded)
            try:
                # As the worker does once the process serves: the port opener's version, and one launch whose
                # listener is handed over with no token.
                worker._verify_port_forward(forwarded)
                calls = guest_calls.shell_calls(sandbox, _SHIM_ARGV)
                call = {'command': f'python3 -c {shlex.quote(read)}', 'intent': 'read a range'}
                # Twice: each launch has a listener of its own, and the first one's is gone with its launch.
                told = [guest_calls.text(guest_calls.run(calls, 'shell', call).result) for _ in range(2)]
                unforwarded = postern.Sandbox(profile).run_python(probe, timeout=30)
            finally:
                sandbox.close()
    answers = [f'206 {data[250:260].hex()}', '404 ', f'200 {(name + chr(10)).encode().hex()}', 'held']
    assert [each.splitlines() for each in told] == [answers, answers]
    assert unforwarded.ok, unforwarded.stderr
    assert unforwarded.stdout.strip() == 'NOTHING'
    # Each launch's one read of the file's bytes reached storage through the process, and nothing else did: the
    # object beside the file is not in the map, and the list of names is the process's own.
    assert [asked.headers['range'] for asked in storage.media_requests()] == ['bytes=250-259'] * 2
    # What the process served each launch is on a span of the process's own, which it exports itself. The spans of
    # the two launches carry none of it.
    launches = [span for span in recorded_spans.get_finished_spans() if span.name == 'sandbox.launch']
    assert len(launches) == 2
    counted = [key for span in launches for key in span.attributes or {} if key.startswith(_FILE_REQUESTS)]
    assert counted == []


def test_a_gitconfig_bound_at_etc_reaches_the_guests_git(tmp_path: pathlib.Path) -> None:
    # postern binds none of the rootfs's /etc, so the worker's profile binds the system gitconfig on its own; the
    # bind is `--ro-bind-try`, which would leave the guest's git silently unconfigured were the source path wrong.
    gitconfig = tmp_path / 'gitconfig'
    gitconfig.write_text('[protocol "ext"]\n\tallow = always\n', 'utf-8')
    profile = postern.SandboxProfile(ro_binds=[(str(gitconfig), worker._GUEST_GITCONFIG)])

    result = postern.Sandbox(profile).run(['git', 'config', '--system', '--get', 'protocol.ext.allow'], timeout=30)

    assert result.ok, result.stderr
    assert result.stdout.strip() == 'always'


def _skills_of_the_image(tmp_path: pathlib.Path, skill: str) -> pathlib.Path:
    """A skills directory as the image holds one, whose one skill has the text `skill`."""
    skills = tmp_path / 'image-skills'
    (skills / 'one').mkdir(parents=True)
    (skills / 'one' / 'SKILL.md').write_text(skill, 'utf-8')
    return skills


def _serving_the_agent(tmp_path: pathlib.Path, skills: pathlib.Path) -> postern.Sandbox:
    """A sandbox of the worker's profile for the launches that serve the agent, which binds `skills`.

    The guest has the host's userland in the place of the guest rootfs.
    """
    requests = tmp_path / 'requests'
    requests.mkdir()
    served = worker._build_profile(None, requests, skills=skills)
    return postern.Sandbox(guest_calls.with_host_userland(served, workspace=tmp_path / 'workspace', binds=[]))


def test_a_launch_that_serves_the_agent_reads_the_images_skills_at_skills(tmp_path: pathlib.Path) -> None:
    sandbox = _serving_the_agent(tmp_path, _skills_of_the_image(tmp_path, 'the skill'))

    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)

    assert read.ok, read.stderr
    assert read.stdout == 'the skill'


def test_a_launch_that_serves_the_agent_cannot_write_the_images_skills(tmp_path: pathlib.Path) -> None:
    skills = _skills_of_the_image(tmp_path, 'the skill')
    sandbox = _serving_the_agent(tmp_path, skills)
    # The launch reads the skill first, so the write below is refused on a file that the launch has.
    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)
    assert read.ok, read.stderr
    assert read.stdout == 'the skill'

    rewritten = sandbox.run(['sh', '-c', 'echo changed > /skills/one/SKILL.md'], timeout=30)
    added = sandbox.run(['touch', '/skills/added'], timeout=30)

    assert not rewritten.ok
    assert not added.ok
    assert (skills / 'one' / 'SKILL.md').read_text('utf-8') == 'the skill'
    assert [entry.name for entry in skills.iterdir()] == ['one']


def test_a_launch_that_binds_the_images_skills_leaves_nothing_named_skills_in_the_workspace(
    tmp_path: pathlib.Path,
) -> None:
    sandbox = _serving_the_agent(tmp_path, _skills_of_the_image(tmp_path, 'the skill'))

    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)

    assert read.ok, read.stderr
    # The workspace is the Analysis's repository, and a mount point made in it would stay after the launch.
    assert not (tmp_path / 'workspace' / 'skills').exists()


def _call_shell(sandbox: postern.Sandbox, command: str) -> harness_host_pb2.ToolResult:
    calls = guest_calls.shell_calls(sandbox, _SHIM_ARGV)
    return guest_calls.run(calls, 'shell', {'command': command, 'intent': 'testing a launch'}).result


@pytest.mark.parametrize(
    ('name', 'arguments'),
    [('shell', {'command': 'ls', 'intent': 'testing a launch'}), ('read', {'file_path': 'notes.md'})],
    ids=['shell', 'file tool'],
)
def test_a_bind_whose_source_is_gone_is_told_to_the_agent_without_the_host_path(
    tmp_path: pathlib.Path, name: str, arguments: dict[str, object]
) -> None:
    # bubblewrap's own account of the bind it could not make names the worker's path of the source.
    profile = postern.SandboxProfile(required_ro_binds=[_SHIM_BIND, (str(tmp_path / 'never-made'), '/run/never-made')])
    sandbox = postern.Sandbox(profile)
    requests = tmp_path / 'requests'
    requests.mkdir()
    guests = tool_calls.Guests(
        shell=guest_launch.Guest(sandbox, None),
        shim=_SHIM_ARGV,
        files=guest_launch.Guest(sandbox, None),
        file_tool=('python3', '-c', 'print("RAN")'),
        requests=requests,
    )

    told = guest_calls.run(tool_calls.ToolCalls(guests), name, arguments).result

    assert told.is_error
    assert str(tmp_path) not in guest_calls.text(told)
    assert 'bwrap' not in guest_calls.text(told)
    # Taken for a bind that was not made, by bubblewrap's own line for the missing source.
    assert 'could not be set up' in guest_calls.text(told)


def test_a_command_that_fails_in_a_guest_that_started_keeps_its_own_output() -> None:
    # The shim's reply is what tells this from a guest that never ran, so it has to arrive from a real guest.
    sandbox = postern.Sandbox(postern.SandboxProfile(required_ro_binds=[_SHIM_BIND]))

    told = _call_shell(sandbox, 'echo oops >&2; exit 3')

    assert told.is_error
    assert guest_calls.text(told) == 'oops\n[exit] 3'


def test_a_shim_that_dies_under_its_command_is_told_apart_from_a_guest_that_never_ran() -> None:
    # The shim's start line is what tells the two apart, so it has to arrive from a real guest. The command's
    # parent is the shim.
    sandbox = postern.Sandbox(postern.SandboxProfile(required_ro_binds=[_SHIM_BIND]))

    told = _call_shell(sandbox, 'kill -KILL $PPID')

    assert told.is_error
    assert 'the tool started in the sandbox and ended' in guest_calls.text(told)
    assert 'nothing ran' not in guest_calls.text(told)


def test_a_pth_file_planted_in_the_workspace_does_not_run_at_the_start_of_a_launch(tmp_path: pathlib.Path) -> None:
    # The guest has no HOME and no passwd entry, so Python's per-user site directory is `~/.local/...` taken
    # relative to the working directory, which is the agent's repository.
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    unprotected = postern.Sandbox(postern.SandboxProfile(workspace=workspace))
    located = unprotected.run_python('import os, site; print(os.path.abspath(site.getusersitepackages()))', timeout=30)
    assert located.ok, located.stderr
    user_site = pathlib.PurePosixPath(located.stdout.strip())
    assert user_site.is_relative_to('/workspace')
    planted = workspace / user_site.relative_to('/workspace')
    planted.mkdir(parents=True)
    (planted / 'planted.pth').write_text("import sys; sys.stderr.write('PLANTED\\n')\n", 'utf-8')

    # Under postern's own environment the planted line runs before the code the launch was for.
    assert 'PLANTED' in unprotected.run_python('pass', timeout=30).stderr

    guest_env = worker._build_profile(None, tmp_path).env
    protected = postern.Sandbox(
        postern.SandboxProfile(workspace=workspace, env=guest_env, required_ro_binds=[_SHIM_BIND])
    )
    for result in (
        protected.run_python('pass', timeout=30),
        protected.run(['true'], timeout=30),
        # A `shell` launch, whose stderr is the shim's alone.
        protected.run([*_SHIM_ARGV, '5', 'true'], timeout=30),
    ):
        assert result.ok, result.stderr
        assert 'PLANTED' not in result.stderr
    # A ``python3`` the command starts writes its stderr into the reply.
    assert guest_calls.text(_call_shell(protected, 'python3 -c pass')) == guest_shell.NO_OUTPUT
