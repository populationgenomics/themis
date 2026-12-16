"""The host uid mapping: bwrap dropped to a dedicated uid, from a root worker, on a bubblewrap host.

`SandboxProfile.host_uid` is the structural half of the guard that keeps the worker's git out of `/workspace`
(sandbox-worker.md §"The guest runs as a uid that owns nothing"): every file the guest creates is owned by a uid
that owns nothing else on the host, so a host-side `git` in the working tree fails git's ownership check. The file
tools run in the guest as that uid too, so what they make or rewrite stays the guest's, and the tests here hold both
directions. The image's skills are the worker's own files, which every launch that serves the agent binds
read-only at `/skills`, so a guest of that uid reads them and changes none. Root is needed because bwrap
drops only from a root worker; the `pytest-sandbox` CI job runs these under `sudo`.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator

import postern
import pytest
from postern import stream

from themis import sheaf
from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import (
    channel_sandbox,
    file_channel,
    file_tools,
    git_hatches,
    object_storage,
    tool_calls,
    worker,
)
from themis.services.sandbox_worker.guest import file_tool
from themis.services.sandbox_worker.tests import fake_storage, fakes, guest_calls, real_channel_process
from themis.sheaf.wire import bare

pytestmark = [pytest.mark.sandbox_root, pytest.mark.usefixtures('bubblewrap_root')]

# A uid and gid that own nothing on any host this runs on; the deploy chooses its own pair.
HOST_UID = 61000
HOST_GID = 61000
GUEST_GIT = [
    'git',
    '-c',
    'protocol.ext.allow=always',
    '-c',
    f'user.name={git_hatches.AGENT_IDENTITY.name}',
    '-c',
    f'user.email={git_hatches.AGENT_IDENTITY.email}',
]
# The guests here have the host's userland rather than the guest rootfs, so the file tools' entry point runs on this
# test's own interpreter and virtualenv, bound read-only at their own paths.
_ENTRY_POINT = pathlib.Path(file_tool.__file__)
_FILE_TOOL = (sys.executable, '-I', str(_ENTRY_POINT))
# With the read-only root that the worker's own command names for the image's skills.
_FILE_TOOL_WITH_THE_SKILLS = (*_FILE_TOOL, '--read-only-root', worker.GUEST_SKILLS)


@pytest.fixture
def root() -> Iterator[pathlib.Path]:
    """A parent every bind source can live under: bwrap runs as `HOST_UID` and has to traverse it."""
    path = pathlib.Path(tempfile.mkdtemp(prefix='uid-'))
    path.chmod(0o755)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def workspace(root: pathlib.Path) -> pathlib.Path:
    path = root / 'workspace'
    path.mkdir()
    return path


def _profile(workspace: pathlib.Path) -> postern.SandboxProfile:
    return postern.SandboxProfile(workspace=workspace, host_uid=HOST_UID, host_gid=HOST_GID)


def _host_git(*args: str, cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull}
    # The host's own git, run to prove the working tree refuses it.
    argv = ['git', *args]
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)  # noqa: S603


def test_a_file_the_guest_creates_is_owned_by_the_dedicated_uid(workspace: pathlib.Path) -> None:
    result = postern.Sandbox(_profile(workspace)).run_python("open('created.txt', 'w').write('from the guest')")

    assert result.ok, result.stderr
    created = (workspace / 'created.txt').stat()
    assert (created.st_uid, created.st_gid) == (HOST_UID, HOST_GID)
    assert created.st_uid != os.geteuid()


def test_a_repository_the_guest_cloned_over_the_hatch_refuses_the_hosts_git(
    workspace: pathlib.Path, root: pathlib.Path
) -> None:
    """The production path under the mapping: clone, commit and push from the dropped guest, then try from the host."""
    store = sheaf.Store(sheaf.LocalBackend(root / 'store'), 'analysis-1')
    socket_dir = root / 'sockets'
    socket_dir.mkdir(mode=0o711)
    hatches = git_hatches.GitHatches(
        bare.BareRepo(store, root / 'mirror.git'), protection=git_hatches.PROTECTION, socket_dir=socket_dir
    )
    profile = _profile(workspace)
    sandbox = postern.Sandbox(profile, hatch=hatches.hatches)
    fetch_url, push_url = hatches.guest_urls(profile)
    try:
        for argv in (
            [*GUEST_GIT, 'clone', fetch_url, '.'],
            [*GUEST_GIT, 'remote', 'set-url', '--push', 'origin', push_url],
            [*GUEST_GIT, 'commit', '-q', '--allow-empty', '-m', 'from the guest'],
            [*GUEST_GIT, 'push', '-q', 'origin', 'HEAD'],
        ):
            result = sandbox.run(argv, timeout=120)
            assert result.ok, f'{argv[-2:]}: {result.stderr}'
    finally:
        hatches.close()

    assert 'refs/heads/main' in store.read().refs
    assert (workspace / '.git').stat().st_uid == HOST_UID
    # git's ownership check does not exempt root, so an accidental host-side git in /workspace fails here.
    status = _host_git('status', cwd=workspace)
    assert status.returncode != 0
    assert 'dubious ownership' in status.stderr


def _entry_point_binds() -> list[tuple[str, str]]:
    """The read-only binds that give a guest the file tools' entry point and the interpreter that runs it."""
    return [*fakes.interpreter_binds(), (str(_ENTRY_POINT.parent), str(_ENTRY_POINT.parent))]


@pytest.fixture
def requests(root: pathlib.Path) -> pathlib.Path:
    """The file tools' request directory, which `HOST_UID` gets through and cannot list."""
    path = root / 'requests'
    path.mkdir(mode=0o711)
    return path


@pytest.fixture
def calls(workspace: pathlib.Path, requests: pathlib.Path) -> Iterator[tool_calls.ToolCalls]:
    """The file tools as the worker runs them under the mapping: the entry point, in a guest launch as `HOST_UID`."""
    profile = postern.SandboxProfile(
        workspace=workspace,
        host_uid=HOST_UID,
        host_gid=HOST_GID,
        required_ro_binds=[*_entry_point_binds(), (str(requests), file_tools.GUEST_REQUESTS)],
    )
    sandbox = postern.Sandbox(profile)
    try:
        yield guest_calls.file_tool_calls(sandbox, _FILE_TOOL, requests)
    finally:
        sandbox.close()


def _call(calls: tool_calls.ToolCalls, name: str, tool_input: dict[str, str]) -> harness_host_pb2.ToolResult:
    return guest_calls.run(calls, name, tool_input).result


@pytest.mark.parametrize(
    ('name', 'tool_input'),
    [
        ('write', {'file_path': 'guest.txt', 'content': 'from the file tool'}),
        ('edit', {'file_path': 'guest.txt', 'old_string': 'from the guest', 'new_string': 'from the file tool'}),
    ],
)
def test_a_guest_file_the_file_tools_rewrote_stays_the_guests(
    workspace: pathlib.Path, calls: tool_calls.ToolCalls, name: str, tool_input: dict[str, str]
) -> None:
    """The case a root worker failed: `protected_regular` refuses root's write to the guest's file in /workspace."""
    sandbox = postern.Sandbox(_profile(workspace))
    created = sandbox.run_python("open('guest.txt', 'w').write('from the guest')")
    assert created.ok, created.stderr

    rewritten = _call(calls, name, tool_input)
    changed = sandbox.run_python(
        "import os\nopen('guest.txt', 'a').write(' and the guest')\nprint(open('guest.txt').read())\n"
        "os.unlink('guest.txt')"
    )

    assert not rewritten.is_error, guest_calls.text(rewritten)
    assert changed.ok, changed.stderr
    assert changed.stdout.strip() == 'from the file tool and the guest'


def test_what_the_file_tools_make_is_the_guests(workspace: pathlib.Path, calls: tool_calls.ToolCalls) -> None:
    written = _call(calls, 'write', {'file_path': 'a/b/note.md', 'content': 'from the file tool'})

    assert not written.is_error, guest_calls.text(written)
    for path in ('a', 'a/b', 'a/b/note.md'):
        made = (workspace / path).stat()
        assert (made.st_uid, made.st_gid) == (HOST_UID, HOST_GID), path
    # A checkout replaces a file by unlinking it and creating another.
    replaced = postern.Sandbox(_profile(workspace)).run_python(
        "import os\nos.unlink('a/b/note.md')\nopen('a/b/note.md', 'w').write('replaced')"
    )
    assert replaced.ok, replaced.stderr


def test_a_file_tool_reads_what_the_guest_wrote(workspace: pathlib.Path, calls: tool_calls.ToolCalls) -> None:
    created = postern.Sandbox(_profile(workspace)).run_python("open('guest.txt', 'w').write('from the guest')")
    assert created.ok, created.stderr

    read = _call(calls, 'read', {'file_path': 'guest.txt'})

    assert not read.is_error
    assert 'from the guest' in guest_calls.text(read)


def _skills_of_the_image(root: pathlib.Path, skill: str) -> pathlib.Path:
    """A skills directory as the image holds one: the worker's own files, which every user reads and no other writes."""
    skills = root / 'skills'
    (skills / 'one').mkdir(parents=True)
    (skills / 'one' / 'SKILL.md').write_text(skill, 'utf-8')
    skills.chmod(0o755)
    (skills / 'one').chmod(0o755)
    (skills / 'one' / 'SKILL.md').chmod(0o644)
    return skills


def _serving_the_agent(workspace: pathlib.Path, requests: pathlib.Path, skills: pathlib.Path) -> postern.Sandbox:
    """A sandbox of the worker's profile for the launches that serve the agent under the mapping, which binds `skills`.

    The guest has the host's userland in the place of the guest rootfs.
    """
    served = worker._build_profile((HOST_UID, HOST_GID), requests, skills=skills)
    return postern.Sandbox(guest_calls.with_host_userland(served, workspace=workspace, binds=_entry_point_binds()))


def test_a_guest_of_the_dedicated_uid_and_its_file_tools_read_the_images_skills_at_skills(
    workspace: pathlib.Path, root: pathlib.Path, requests: pathlib.Path
) -> None:
    skills = _skills_of_the_image(root, 'the skill')
    sandbox = _serving_the_agent(workspace, requests, skills)
    calls = guest_calls.file_tool_calls(sandbox, _FILE_TOOL_WITH_THE_SKILLS, requests)

    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)
    by_the_tool = _call(calls, 'read', {'file_path': '/skills/one/SKILL.md'})

    assert read.ok, read.stderr
    assert read.stdout == 'the skill'
    assert not by_the_tool.is_error, guest_calls.text(by_the_tool)
    assert 'the skill' in guest_calls.text(by_the_tool)


def test_neither_a_guest_of_the_dedicated_uid_nor_its_file_tools_change_the_images_skills(
    workspace: pathlib.Path, root: pathlib.Path, requests: pathlib.Path
) -> None:
    skills = _skills_of_the_image(root, 'the skill')
    sandbox = _serving_the_agent(workspace, requests, skills)
    calls = guest_calls.file_tool_calls(sandbox, _FILE_TOOL_WITH_THE_SKILLS, requests)
    # Both read the skill first, so the writes below are refused on a file that the launch has.
    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)
    read_by_the_tool = _call(calls, 'read', {'file_path': '/skills/one/SKILL.md'})
    assert read.ok, read.stderr
    assert read.stdout == 'the skill'
    assert not read_by_the_tool.is_error, guest_calls.text(read_by_the_tool)
    assert 'the skill' in guest_calls.text(read_by_the_tool)

    rewritten = sandbox.run(['sh', '-c', 'echo changed > /skills/one/SKILL.md'], timeout=30)
    written = _call(calls, 'write', {'file_path': '/skills/one/SKILL.md', 'content': 'changed'})
    edit = {'file_path': '/skills/one/SKILL.md', 'old_string': 'the skill', 'new_string': 'changed'}
    edited = _call(calls, 'edit', edit)

    assert not rewritten.ok
    # The tool's own refusal, and not a launch that failed for another reason.
    assert written.is_error
    assert 'read-only directory' in guest_calls.text(written)
    assert edited.is_error
    assert 'read-only directory' in guest_calls.text(edited)
    assert (skills / 'one' / 'SKILL.md').read_text('utf-8') == 'the skill'


def test_the_launches_that_bind_the_images_skills_leave_nothing_named_skills_in_the_workspace(
    workspace: pathlib.Path, root: pathlib.Path, requests: pathlib.Path
) -> None:
    sandbox = _serving_the_agent(workspace, requests, _skills_of_the_image(root, 'the skill'))
    calls = guest_calls.file_tool_calls(sandbox, _FILE_TOOL_WITH_THE_SKILLS, requests)

    read = sandbox.run(['cat', '/skills/one/SKILL.md'], timeout=30)
    by_the_tool = _call(calls, 'read', {'file_path': '/skills/one/SKILL.md'})

    assert read.ok, read.stderr
    assert not by_the_tool.is_error, guest_calls.text(by_the_tool)
    # The workspace is the Analysis's repository, and a mount point made in it would stay after the launches.
    assert not (workspace / 'skills').exists()


def test_a_hatch_bound_under_a_directory_the_dedicated_uid_can_traverse_is_reachable(
    workspace: pathlib.Path, root: pathlib.Path
) -> None:
    """Binding a socket into the guest means bwrap opens it: the directory must let `HOST_UID` through, not own it."""
    socket_dir = root / 'sockets'
    socket_dir.mkdir(mode=0o711)
    hatch = stream.StreamHatch(stream.splice_subprocess(['cat']), name='echo', socket_path=socket_dir / 'echo.sock')
    code = (
        'import os, socket\n'
        's = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n'
        "s.connect(os.environ['POSTERN_HATCH_ECHO'])\n"
        "s.sendall(b'ping')\n"
        's.shutdown(socket.SHUT_WR)\n'
        'print(s.recv(16).decode())\n'
    )
    try:
        result = postern.Sandbox(_profile(workspace), hatch=hatch).run_python(code, timeout=30)
    finally:
        hatch.close()

    assert result.ok, result.stderr
    assert result.stdout.strip() == 'ping'


def test_the_boot_gate_passes_for_a_guest_of_the_dedicated_uid(workspace: pathlib.Path) -> None:
    # A root worker's gate: bwrap is dropped to `HOST_UID` for the self-test's launch as for every other.
    worker._verify_isolation(_profile(workspace))


def test_the_file_channels_port_is_forwarded_into_a_guest_of_the_dedicated_uid(
    workspace: pathlib.Path, root: pathlib.Path
) -> None:
    """The production path under the mapping: a root worker, and a port opened by a program that runs as `HOST_UID`.

    The control socket lies in a directory that only the worker's uid can enter: the file channel's process, which
    is the real one and runs as that uid, binds it there, postern connects to it as the worker, and the program
    that opens the port is not given it.
    """
    data = bytes(range(256))
    name = '/data/f-7/s-712/s-712.cram'
    storage = fake_storage.FakeStorage()
    storage.put('example-ds-a', 'cram/inst-0042.cram', data)
    control_dir = root / 'forward'
    control_dir.mkdir(mode=0o700)
    control = control_dir / 'control.sock'
    read = (
        'import http.client\n'
        f"connection = http.client.HTTPConnection('127.0.0.1', {file_channel.GUEST_PORT}, timeout=20)\n"
        f"connection.request('GET', {name!r}, headers={{'Range': 'bytes=10-19'}})\n"
        'response = connection.getresponse()\n'
        'print(response.status, response.read().hex())\n'
    )
    profile = _profile(workspace)
    with fake_storage.serving(storage) as endpoint:
        pool = object_storage.connection_pool(connections=1)
        with contextlib.closing(object_storage.CloudStorage(pool, endpoint=endpoint)) as reads:
            files = {name: reads.pin('example-ds-a', 'cram/inst-0042.cram')}
        with real_channel_process.serving(files, endpoint, control):
            forwarded = postern.Sandbox(profile, forwards=[channel_sandbox.port_forward(control)])
            sandbox = channel_sandbox.ChannelSandbox(forwarded)
            try:
                # The worker's own self-test of this sandbox: the port opener runs as `HOST_UID` there too.
                worker._verify_port_forward(forwarded)
                result = sandbox.run(['python3', '-c', read], timeout=30)
            finally:
                sandbox.close()

    assert result.ok, result.stderr
    assert result.stdout.strip() == f'206 {data[10:20].hex()}'
