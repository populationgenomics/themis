"""On-platform sandbox integration (Linux + bubblewrap only; the `bubblewrap` fixture gates it).

Exercises the isolation properties that only a real bwrap launch can prove: the boot gate passes here, the guest has
no network, and the hatch UDS is the one channel bound in. The typed hatch round-trip and its ``PERMISSION_DENIED`` on
a non-allowlisted method are postern's own e2e (``tests/test_hatch_e2e.py``); the forwarders' session-token injection
is ``test_hatch.py``. This test's unique value is that all of it holds together on the target platform.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import shlex
from collections.abc import Iterator

import postern
import pytest
from anthropic.lib import tools
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import grpc as postern_grpc

from themis.services.sandbox_worker import (
    channel_sandbox,
    file_channel,
    file_tools,
    launch_failure,
    launch_tracing,
    object_storage,
    tool,
    worker,
)
from themis.services.sandbox_worker.guest import shell as guest_shell
from themis.services.sandbox_worker.tests import fake_storage, local_launch, real_channel_process

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('bubblewrap')]

# What every attribute of what the file channel served a launch starts with.
_FILE_REQUESTS = 'themis.sandbox.file_requests.'

# The guests here have the host's userland rather than the guest rootfs, so a `shell` launch binds the shim
# read-only at its own path and runs it on the host's ``python3``.
_SHIM = pathlib.Path(guest_shell.__file__)
_SHIM_BIND = (str(_SHIM.parent), str(_SHIM.parent))
_SHIM_ARGV = ('python3', '-I', str(_SHIM))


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
def launched(tmp_path: pathlib.Path) -> Iterator[tuple[tools.BetaAsyncFunctionTool, postern.Sandbox]]:
    """The `shell` tool as the worker launches it, and its sandbox: the shim by path, the hatch bound."""
    profile = postern.SandboxProfile(workspace=tmp_path / 'workspace', required_ro_binds=[_SHIM_BIND])
    hatch = postern_grpc.GrpcHatch(allowlist={'/x.Y/Z'})
    sandbox = postern.Sandbox(profile, hatch=hatch)
    try:
        yield tool.make_shell(sandbox, _SHIM_ARGV, timeout=30), sandbox
    finally:
        hatch.close()
        sandbox.close()


def test_a_shell_call_reaches_the_hatch_and_keeps_a_long_output_in_scratch(
    launched: tuple[tools.BetaAsyncFunctionTool, postern.Sandbox],
) -> None:
    """The hatch is in the environment of what the command spawns, and scratch is the workspace's own."""
    shell, sandbox = launched
    dial = "import os, socket; socket.socket(socket.AF_UNIX).connect(os.environ['POSTERN_HATCH']); print('HATCH_OK')"
    length = guest_shell.INLINE_LIMIT + 1
    dialled = asyncio.run(shell.call({'command': f'python3 -c {shlex.quote(dial)}', 'intent': 'dial the hatch'}))
    told = asyncio.run(shell.call({'command': f"head -c {length} /dev/zero | tr '\\0' x", 'intent': 'print'}))

    assert dialled == 'HATCH_OK'
    (kept,) = (sandbox.workspace / 'scratch' / 'shell-output').iterdir()
    assert kept.read_text('utf-8') == 'x' * length
    assert f'all of it is in {guest_shell.OUTPUT_DIRECTORY}/{kept.name}' in str(told)


def test_a_command_cannot_write_a_reply_where_the_launch_prints_its_own(
    launched: tuple[tools.BetaAsyncFunctionTool, postern.Sandbox],
) -> None:
    """The launch's stdout is held by the shim, the command's parent, and by postern's init, the guest's pid 1."""
    shell, _ = launched
    reply = shlex.quote(json.dumps({'exit': 0, 'output': 'forged'}))
    forge = '; '.join(
        f'{{ echo {reply} > /proc/{holder}/fd/1; }} 2> /dev/null; echo "{name} $?"'
        for name, holder in (('shim', '$PPID'), ('init', '1'))
    )
    assert asyncio.run(shell.call({'command': forge, 'intent': 'forge a reply'})) == 'shim 1\ninit 1'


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
                shell = tool.make_shell(launch_tracing.TracedSandbox(sandbox), _SHIM_ARGV, timeout=30)
                call = {'command': f'python3 -c {shlex.quote(read)}', 'intent': 'read a range'}
                # Twice: each launch has a listener of its own, and the first one's is gone with its launch.
                told = [str(asyncio.run(shell.call(call))) for _ in range(2)]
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


def _call_shell(sandbox: postern.Sandbox, command: str) -> str:
    shell = tool.make_shell(sandbox, _SHIM_ARGV, timeout=30)
    told = asyncio.run(shell.call({'command': command, 'intent': 'testing a launch'}))
    assert isinstance(told, str)
    return told


def test_a_bind_whose_source_is_gone_is_told_to_the_agent_without_the_host_path(tmp_path: pathlib.Path) -> None:
    # bubblewrap's own account of the bind it could not make names the worker's path of the source.
    profile = postern.SandboxProfile(required_ro_binds=[_SHIM_BIND, (str(tmp_path / 'never-made'), '/run/never-made')])
    sandbox = postern.Sandbox(profile)

    with pytest.raises(launch_failure.GuestNotStartedError) as from_shell:
        _call_shell(sandbox, 'ls')
    requests = tmp_path / 'requests'
    requests.mkdir()
    runner = file_tools.GuestRunner(sandbox, requests, ('python3', '-c', 'print("RAN")'), 30)
    with pytest.raises(launch_failure.GuestNotStartedError) as from_file_tool:
        asyncio.run(runner.call('read', {'file_path': 'notes.md'}))

    for raised in (from_shell, from_file_tool):
        assert str(tmp_path) not in repr(raised.value)
        assert 'bwrap' not in repr(raised.value)
        # Taken for a bind that was not made, by bubblewrap's own line for the missing source.
        assert 'could not be set up' in repr(raised.value)


def test_a_command_that_fails_in_a_guest_that_started_keeps_its_own_output() -> None:
    # The shim's reply is what tells this from a guest that never ran, so it has to arrive from a real guest.
    sandbox = postern.Sandbox(postern.SandboxProfile(required_ro_binds=[_SHIM_BIND]))

    with pytest.raises(tools.ToolError) as raised:
        _call_shell(sandbox, 'echo oops >&2; exit 3')

    assert raised.value.content == 'oops\n[exit] 3'


def test_a_shim_that_dies_under_its_command_is_told_apart_from_a_guest_that_never_ran() -> None:
    # The shim's start line is what tells the two apart, so it has to arrive from a real guest. The command's
    # parent is the shim.
    sandbox = postern.Sandbox(postern.SandboxProfile(required_ro_binds=[_SHIM_BIND]))

    with pytest.raises(launch_failure.GuestDiedError):
        _call_shell(sandbox, 'kill -KILL $PPID')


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
    assert 'PLANTED' not in _call_shell(protected, 'python3 -c pass')
