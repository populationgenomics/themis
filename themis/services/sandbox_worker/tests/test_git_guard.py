"""The worker's only routes to a `git` binary are the guest's and the mirror's.

That is `Sandbox.run`, whose argv runs in the guest, and the mirror's `BareRepo.git` plus the `git upload-pack` /
`receive-pack` a hatch verdict names. The guest owns `/workspace`, `.git` included, so a `git` the trusted worker
ran there would execute whatever `core.hooksPath` or a clean filter pointed at, in the process holding the
credential (sandbox-worker.md). The structural guard is the host uid mapping, which the deploy may or may not
enable; this scan is the tripwire that holds regardless — for the shapes a reviewer would otherwise have to spot,
not for code written to evade it.

A launch that the worker starts and does not wait for (`start`, `astart`) is no route for a git argv. Those launches
run the shell shim, the file tools' entry point and the harness, so a git argv that is handed to one is flagged.

Two modules in the package spawn a process, and each is held to its one spawn. `guest/shell.py` is the shim that
runs the model's command. It runs in the guest and never in the worker, and no other module of the package may
import it. `channel_supervisor.py` runs in the worker and starts the file channel's process. Its one spawn is held
to the arguments it has: the program is the worker's own interpreter on a module of this package, in the root
directory and an environment built from nothing, so it is no route to a `git` and to nothing in the working tree.
The spawn was checked, with these arguments, to run none of a fork's handlers in a process with gRPC channels open,
and the guard holds the call to them: a function to run before the exec and a change of user or groups, each of
which makes the interpreter fork, are refused here, and so is every other argument the call does not have.
"""

from __future__ import annotations

import ast
import pathlib
from typing import TypeGuard

import pytest

_PACKAGE = pathlib.Path(__file__).resolve().parents[1]
_REPO_ROOT = _PACKAGE.parents[2]
_SOURCES = sorted(path for path in _PACKAGE.rglob('*.py') if 'tests' not in path.relative_to(_PACKAGE).parts)
# The shim that runs the model's command in the guest, the one call it spawns it with, and the name a worker module
# would import it by.
_GUEST_SHIM = _PACKAGE / 'guest' / 'shell.py'
_GUEST_SHIM_SPAWN = 'subprocess.Popen'
_GUEST_SHIM_MODULE = 'themis.services.sandbox_worker.guest.shell'
# The module that starts the file channel's process, the one call it spawns it with, and the arguments the call
# names: the process's standard input as a pipe that is written as it is, the one descriptor it inherits beside the
# standard three, its working directory and its environment.
_CHANNEL_SUPERVISOR = _PACKAGE / 'channel_supervisor.py'
_CHANNEL_SUPERVISOR_SPAWN = 'subprocess.Popen'
_CHANNEL_SUPERVISOR_SPAWN_KEYWORDS = {'stdin', 'bufsize', 'pass_fds', 'close_fds', 'cwd', 'env'}
_SPAWN_FREE_SOURCES = [path for path in _SOURCES if path not in (_GUEST_SHIM, _CHANNEL_SUPERVISOR)]
# Every way the stdlib spawns a process: outside the guest's shim and the one spawn of the file channel's process
# none is the worker's to call, so a `git` can reach neither the working tree nor anything else from here except
# through postern (the guest) and `themis.sheaf.wire.bare` (the mirror).
_SPAWNERS = (
    'subprocess',
    'os.system',
    'os.popen',
    'os.exec',
    'os.spawn',
    'os.posix_spawn',
    'os.fork',
    'pty.',
    'multiprocessing',
    'asyncio.create_subprocess',
    'importlib.import_module',
    '__import__',
)
# An event loop's own spawners, reached through whatever name the loop is bound to.
_SPAWNER_METHODS = ('subprocess_exec', 'subprocess_shell')
# A `'git'` literal at the head of an argv is allowed only as an argument of one of these calls: `run` on the
# sandbox, whose argv runs in the guest, and postern's `Process`, whose argv is the mirror's service.
_GIT_ROUTES = {'run', 'Process'}


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Local name to the dotted name it was imported as: `import os as o` binds `o` to `os`."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update({alias.asname or alias.name: alias.name for alias in node.names})
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            aliases.update({alias.asname or alias.name: f'{node.module}.{alias.name}' for alias in node.names})
    return aliases


def _dotted(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """A callee as its imported dotted name, so `o.system` under `import os as o` reads `os.system`."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = _dotted(node.value, aliases)
        return f'{prefix}.{node.attr}' if prefix else None
    return None


def _is_spawner(callee: str) -> bool:
    return any(callee == spawner or callee.startswith(spawner) for spawner in _SPAWNERS) or (
        callee.rsplit('.', 1)[-1] in _SPAWNER_METHODS
    )


def _spawns(tree: ast.AST) -> list[str]:
    """Every call whose callee names a process spawner, as `module.attr at line N`."""
    aliases = _aliases(tree)
    return [
        f'{callee} at line {node.lineno}'
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (callee := _dotted(node.func, aliases)) is not None and _is_spawner(callee)
    ]


def _imported_names(tree: ast.AST) -> set[str]:
    """Every dotted name an import brings in: `import x`, and `x.y` for `from x import y`.

    So `from subprocess import run` counts as `subprocess.run` and `from os import system` as
    `os.system`, whatever the local name.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.update(f'{node.module}.{alias.name}' for alias in node.names)
    return names


def _is_git_argv(node: ast.AST) -> TypeGuard[ast.List]:
    return (
        isinstance(node, ast.List)
        and bool(node.elts)
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == 'git'
    )


def _unrouted_git_argvs(tree: ast.AST) -> list[int]:
    """Line numbers of every git argv that is not the direct argument of an allowed route.

    A `['git', ...]` list anywhere but as a route's argument, and a bare `'git'` as any call's first
    positional argument — the unpacked-argv shape `asyncio.create_subprocess_exec('git', ...)` takes.
    """
    aliases = _aliases(tree)
    routed: set[int] = set()
    unpacked: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == 'git':
            unpacked.append(node.lineno)
        callee = _dotted(node.func, aliases)
        if callee is None or _is_spawner(callee) or callee.rsplit('.', 1)[-1] not in _GIT_ROUTES:
            continue
        routed.update(id(argument) for argument in node.args if _is_git_argv(argument))
    listed = [node.lineno for node in ast.walk(tree) if _is_git_argv(node) and id(node) not in routed]
    return sorted(set(listed + unpacked))


def test_the_scan_covers_the_package() -> None:
    assert {path.name for path in _SOURCES} >= {
        'worker.py',
        'guest_git.py',
        'git_hatches.py',
        'sync.py',
        'guest_launch.py',
        'tool_calls.py',
        'harness_launch.py',
    }


@pytest.mark.parametrize('source', _SPAWN_FREE_SOURCES, ids=lambda path: path.relative_to(_PACKAGE).as_posix())
def test_the_worker_spawns_no_process_of_its_own(source: pathlib.Path) -> None:
    tree = ast.parse(source.read_text('utf-8'))
    assert _spawns(tree) == [], f'{source.name} spawns a process outside postern and the mirror'
    spawning = sorted(name for name in _imported_names(tree) if _is_spawner(name))
    assert not spawning, f'{source.name} imports a process spawner: {spawning}'
    assert not _imports_the_guest_shim(tree, source), f'{source.name} imports the shim, which spawns where it runs'


def _imports_the_guest_shim(tree: ast.AST, source: pathlib.Path) -> bool:
    """Whether the module at ``source`` imports the shim or a name from it, by an absolute or a relative import."""
    package = source.parent.relative_to(_REPO_ROOT).parts
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = list(package[: len(package) - (node.level - 1)]) if node.level else []
            base += node.module.split('.') if node.module is not None else []
            names.update('.'.join([*base, alias.name]) for alias in node.names)
    return any(name == _GUEST_SHIM_MODULE or name.startswith(f'{_GUEST_SHIM_MODULE}.') for name in names)


def test_the_guest_shim_spawns_the_command_and_nothing_else() -> None:
    tree = ast.parse(_GUEST_SHIM.read_text('utf-8'))
    assert [spawn.split(' at ')[0] for spawn in _spawns(tree)] == [_GUEST_SHIM_SPAWN]
    assert sorted(name for name in _imported_names(tree) if _is_spawner(name)) == ['subprocess']


def _spawn_calls(tree: ast.AST) -> list[ast.Call]:
    """Every call whose callee names a process spawner."""
    aliases = _aliases(tree)
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (callee := _dotted(node.func, aliases)) is not None and _is_spawner(callee)
    ]


def _keywords_outside(call: ast.Call, allowed: set[str]) -> list[str]:
    """The keyword arguments of `call` that `allowed` does not name; an unpacked mapping counts as ``**``."""
    return sorted(keyword.arg or '**' for keyword in call.keywords if keyword.arg not in allowed)


def test_the_channel_supervisor_spawns_the_file_channels_process_and_nothing_else() -> None:
    tree = ast.parse(_CHANNEL_SUPERVISOR.read_text('utf-8'))
    assert [spawn.split(' at ')[0] for spawn in _spawns(tree)] == [_CHANNEL_SUPERVISOR_SPAWN]
    assert sorted(name for name in _imported_names(tree) if _is_spawner(name)) == ['subprocess']
    (spawn,) = _spawn_calls(tree)
    assert _keywords_outside(spawn, _CHANNEL_SUPERVISOR_SPAWN_KEYWORDS) == []
    # One positional argument, the argv: a second would be the buffer size, and a later one the program or a
    # function to run before the exec.
    assert len(spawn.args) == 1
    assert not any(isinstance(argument, ast.Starred) for argument in spawn.args)
    assert not _imports_the_guest_shim(tree, _CHANNEL_SUPERVISOR)


@pytest.mark.parametrize(
    ('argument', 'found'),
    [
        ('preexec_fn=drop', 'preexec_fn'),
        ('user=1000', 'user'),
        ('group=1000', 'group'),
        ('extra_groups=[]', 'extra_groups'),
        ('start_new_session=True', 'start_new_session'),
        ('**options', '**'),
    ],
)
def test_the_guard_recognises_a_spawn_that_runs_a_forks_handlers_or_leaves_the_workers_user_or_session(
    argument: str, found: str
) -> None:
    source = f"import subprocess\nsubprocess.Popen(argv, stdin=subprocess.PIPE, cwd='/', env=env, {argument})\n"
    (spawn,) = _spawn_calls(ast.parse(source))
    assert _keywords_outside(spawn, _CHANNEL_SUPERVISOR_SPAWN_KEYWORDS) == [found]


def test_the_guard_recognises_an_import_of_the_guest_shim() -> None:
    worker_module, guest_module = _PACKAGE / 'tool.py', _PACKAGE / 'guest' / 'file_tool.py'
    for source, importer in (
        ('from themis.services.sandbox_worker.guest import shell\n', worker_module),
        ('from themis.services.sandbox_worker.guest import shell as guest_shell\n', worker_module),
        ('import themis.services.sandbox_worker.guest.shell\n', worker_module),
        ('from themis.services.sandbox_worker.guest.shell import run\n', worker_module),
        ('from .guest import shell\n', worker_module),
        ('from .guest.shell import run\n', worker_module),
        ('from . import shell\n', guest_module),
        ('from ..guest import shell\n', guest_module),
    ):
        assert _imports_the_guest_shim(ast.parse(source), importer), source
    for source, importer in (
        ('from themis.services.sandbox_worker.guest import file_tool\n', worker_module),
        ('from . import file_tools\n', worker_module),
        ('from . import channel\n', guest_module),
    ):
        assert not _imports_the_guest_shim(ast.parse(source), importer), source


@pytest.mark.parametrize('source', _SOURCES, ids=lambda path: path.relative_to(_PACKAGE).as_posix())
def test_every_git_argv_is_the_guests_or_the_mirrors(source: pathlib.Path) -> None:
    tree = ast.parse(source.read_text('utf-8'))
    unrouted = _unrouted_git_argvs(tree)
    assert unrouted == [], f'{source.name}:{unrouted} builds a git argv outside Sandbox.run and Process'


def test_the_guard_recognises_a_host_side_git() -> None:
    """The scan has to catch the shapes it exists for, or a green run proves nothing."""
    spawned = ast.parse("import subprocess\nsubprocess.run(['git', 'status'], cwd='/workspace')\n")
    assert _spawns(spawned) == ['subprocess.run at line 2']
    assert _unrouted_git_argvs(spawned) == [2]
    assert _unrouted_git_argvs(ast.parse("argv = ['git', 'status']\nsandbox.run(argv)\n")) == [1]
    assert _unrouted_git_argvs(ast.parse("os.execvp('git', ['git', 'status'])\n")) == [1]
    unpacked = ast.parse("await asyncio.create_subprocess_exec('git', 'status', cwd='/workspace')\n")
    assert _spawns(unpacked) == ['asyncio.create_subprocess_exec at line 1']
    assert _unrouted_git_argvs(unpacked) == [1]
    assert _spawns(ast.parse("loop.subprocess_exec(proto, 'git')\n")) == ['loop.subprocess_exec at line 1']
    # `run` is a route name, so an imported symbol has to be caught at the import, whatever it is called locally.
    for source in (
        "from subprocess import run\nrun(['git', 'status'], cwd='/workspace')\n",
        'from os import system as sh\nsh(cmd)\n',
        'from pty import spawn\n',
        'from asyncio import create_subprocess_exec\n',
    ):
        assert any(_is_spawner(name) for name in _imported_names(ast.parse(source))), source
    # An alias resolves back to the module it names, at the call and in the argv check alike.
    aliased = ast.parse("import os as o\no.system(cmd)\nfrom subprocess import run as r\nr(['git', 'x'])\n")
    assert _spawns(aliased) == ['os.system at line 2', 'subprocess.run at line 4']
    assert _unrouted_git_argvs(aliased) == [4]
    assert (
        _unrouted_git_argvs(ast.parse("sandbox.run(['git', 'status'])\nstream.Process(['git', 'upload-pack'])\n")) == []
    )
    # A launch that is started and not waited for carries no git argv of the worker's.
    assert _unrouted_git_argvs(ast.parse("sandbox.start(['git', 'status'])\n")) == [1]
