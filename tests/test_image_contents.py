"""Every module an image's entrypoint imports has to be importable inside that image.

The service Dockerfiles ship hand-listed subtrees, not the whole repo, so an import edge added to
reachable code leaves the image incomplete: `uv sync` installs the locked dependencies, not the
repo's own tree, and nothing in the build imports the entrypoint unless that Dockerfile says so.
The miss surfaces as a crash-looping revision after the deploy. This test walks the entrypoint's
transitive first-party imports statically and fails on one no `COPY` puts on the import path — for a
namespace package, which has no file of its own, that path is the directory the name resolves to.

Four things stay out of reach. A data file a module reads beside itself, a module reached through a
computed `importlib` string, and a `RUN` that deletes what a `COPY` put there: the walk follows
`import` statements, and what lands in the image is read off `COPY` and `WORKDIR` alone. Fourth, a
second import root inside the image — `themis/services/sandbox_worker/Dockerfile` builds a guest SDK
into a sibling stage's site-packages and ships it as a rootfs, and what imports it is code the model
writes at runtime, named in no Dockerfile. A `.dockerignore` would make the filesystem the wrong
place to read the build context from, so it raises rather than going unmodelled.

One thing is assumed rather than read: a `COPY --from=` is taken to land a directory, because what
another stage holds does not follow from this file. Where that decides whether a later single-file
`COPY` lands inside the destination or takes its name, the image reads as holding the more complete
of the two.

A third-party import can miss in the same way, and nothing before the merge builds an image. The
test environment installs every dependency group, so a module that imports a package its own image's
group does not install passes every test and fails at the image build. The same walk therefore
collects the third-party modules a shipped module imports, and each has to be provided by a
distribution that the Dockerfile installs from `uv.lock`. The distribution is the one that holds the
module's own file, so under a namespace package that several distributions share, such as `google`,
`google.cloud.storage` is provided by the storage client alone and not by whichever of them is
installed. A deferred import counts here too, and an image that goes without a distribution because
it never runs the path that imports from it says so by name (`_LEFT_OUT_BY_DESIGN`). One thing there
is looser than an image is: what a Dockerfile installs counts for the whole file, so a distribution
installed into a second import root, as the worker image's guest stage does, reads as installed for
the entrypoint too.

One image installs a group that the test environment leaves out, so the environment cannot say which
distribution holds the modules that group brings. That image names them (`_INSTALLED_BY_THE_IMAGE_ALONE`),
and a name is taken only where the lock bears it out: the image's Dockerfile installs the distribution,
the `test` group does not, and a module the image ships imports the module.

What a Dockerfile installs is read off its `RUN` instructions, and that reading denies by default.
Every command of a `RUN` whose program is `uv`, `pip` or `python -m` either of them has to be one of
the forms read here in full: `uv sync` and `uv export` taking groups named literally by `--group` or
`--only-group`, with the project's default groups added as uv adds them, and `pip install` or `uv pip
install` of nothing but a requirements file that such an export wrote. Any other form fails the test
that reads it, with the command it could not read: another subcommand, an option that is not listed
below, a group named by a variable, a package installed by name. So does a command that only mentions
an installer, as a `sh -c` string or the argument of `xargs` does. Three things stay out of reach: an
installer run under a name a variable holds, one that another command is handed by its path, and one
that is neither uv nor pip.

One distribution is held out by name: the site's registry client, which the tests use for the schema
it bundles. No tracked Dockerfile, listed in `images.json` or not, may take it from the lock, or a
distribution the lock holds only because of it.

The rest of the file tests the Dockerfile, import and lock parsing the walk rests on, against
synthetic inputs.
"""

from __future__ import annotations

import ast
import collections
import dataclasses
import importlib.machinery
import importlib.metadata
import json
import pathlib
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_IMAGES = tuple(json.loads((_REPO_ROOT / '.github' / 'images.json').read_text('utf-8')))
_LOCK = _REPO_ROOT / 'uv.lock'
# What a file that is a module ends in, an extension module's most specific ending first.
_MODULE_SUFFIXES = (*importlib.machinery.EXTENSION_SUFFIXES, *importlib.machinery.SOURCE_SUFFIXES)
# The package `uv.lock` records the repo's dependency groups under.
_PROJECT = 'themis'
_PYPROJECT = _REPO_ROOT / 'pyproject.toml'
# The group uv adds to a lock read by default where `tool.uv.default-groups` names none.
_UV_DEFAULT_GROUPS = ('dev',)

# How a `RUN` is read for what it installs. Every option of an installer command has to be in one of
# these sets, each of which leaves the choice of groups alone; an option in none of them fails the read.
_GROUP_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
_ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=')
_PYTHON = re.compile(r'python[0-9.]*')
# A word that may run an installer, by its bare name or a path to it: only a `RUN` with one is read.
_INSTALLER_WORD = re.compile(r'(?<![\w.=-])(?:uvx?|pip3?)(?![\w./-])')
# An installer named bare where it is not the command's program: in a `sh -c` string, after `xargs`.
_INSTALLER_MENTION = re.compile(r'(?<![\w./=-])(?:uvx?|pip3?)(?![\w./-])')
_UV_GLOBAL_FLAGS = frozenset({'--no-cache', '-n', '--quiet', '-q', '--verbose', '-v', '--no-progress', '--offline'})
_UV_GLOBAL_VALUES = frozenset({'--project', '--directory', '--cache-dir', '--color', '--config-file'})
_LOCK_READ_FLAGS = frozenset(
    {
        '--locked',
        '--frozen',
        '--no-emit-project',
        '--no-install-project',
        '--no-hashes',
        '--no-header',
        '--no-annotate',
        '--no-editable',
        '--compile-bytecode',
        '--no-cache',
        '--quiet',
        '-q',
        '--no-progress',
    }
)
_LOCK_READ_VALUES = frozenset(
    {
        '--python',
        '-p',
        '--project',
        '--format',
        '--index-url',
        '--extra-index-url',
        '--index',
        '--default-index',
        '--find-links',
        '--link-mode',
        '--cache-dir',
    }
)
_OUTPUT_FILE = frozenset({'-o', '--output-file'})
_NO_DEFAULT_GROUPS = '--no-default-groups'
_PIP_FLAGS = frozenset({'--no-cache-dir', '--no-cache', '--no-deps', '--system', '--quiet', '-q', '--require-hashes'})
_PIP_VALUES = frozenset({'--index-url', '--extra-index-url', '--find-links', '--python', '--cache-dir', '--link-mode'})
_REQUIREMENTS_FILE = frozenset({'-r', '--requirement'})
_STDIN = frozenset({'/dev/stdin', '-'})
# The distributions an image goes without by design, by its Dockerfile: a module the image ships imports from
# them, on a path the image never runs.
_LEFT_OUT_BY_DESIGN: Mapping[str, frozenset[str]] = {
    # The worker's sheaf store is the sheaf service's client (`themis.clients.sheaf.store`), never a bucket's.
    # `themis.sheaf.backends` defers the Cloud Storage backend's imports for a build without the storage client.
    'themis/services/sandbox_worker/Dockerfile': frozenset({'google-cloud-storage', 'google-api-core'}),
}
# The modules an image imports from distributions the test environment does not install, by its Dockerfile: each
# module with the distribution that holds it, which is otherwise read off the environment.
_INSTALLED_BY_THE_IMAGE_ALONE: Mapping[str, Mapping[str, str]] = {
    # pyproject's `spliceai2_model` group is in neither `test` nor `lint`, and says why. One module of the service
    # imports the two (`torch_model.py`).
    'themis/services/spliceai2_model/Dockerfile': {'torch': 'torch', 'spliceai2': 'spliceai2'},
}
# The dependency group the test environment is synced from (`.github/workflows/tests.yml`).
_TEST_GROUP = 'test'
# The site's sample registry's Python client. pyproject's `metamist_schema` group holds it for the
# tests, which read the GraphQL schema it bundles; no Dockerfile installs it or what only it brings.
_REGISTRY_CLIENT = 'metamist'

# Where the Python images put the repo tree, and so where a module has to land to be importable.
_APP = pathlib.PurePosixPath('/app')

# The `runtime` an entry declares. Only a Python image has an import path a `COPY` can miss, and the
# declaration decides which is which: inferred from the Dockerfile, an image that reaches Python
# through a wrapper script reads the same as one running no Python at all, and goes unwalked.
# `test_images_manifest.py` binds the vocabulary, so a runtime this does not handle cannot be
# declared; it raises rather than skipping if one is anyway.
_PYTHON_RUNTIME = 'python'
_RUNTIMES_WITHOUT_A_PYTHON_IMPORT_PATH = frozenset({'bun'})

# Dockerfile's instruction set is closed, so an unrecognised keyword is a typo — and one silently
# read as an instruction that ships nothing would understate what the image holds.
_KEYWORDS = frozenset(
    {
        'ADD',
        'ARG',
        'CMD',
        'COPY',
        'ENTRYPOINT',
        'ENV',
        'EXPOSE',
        'FROM',
        'HEALTHCHECK',
        'LABEL',
        'MAINTAINER',
        'ONBUILD',
        'RUN',
        'SHELL',
        'STOPSIGNAL',
        'USER',
        'VOLUME',
        'WORKDIR',
    }
)

# COPY flags that leave the source operands naming what they say; `--parents` and `--exclude` do not.
_OPERAND_PRESERVING_FLAGS = ('--chown=', '--chmod=', '--link', '--from=')

# Names an exclusion file takes: at the context root, and BuildKit's per-Dockerfile `<name>` + this.
# What a COPY carries is read off the filesystem here, so an excluded module would read as shipped —
# the one shape that could pass an image the deploy then crash-loops. Neither is modelled.
_DOCKERIGNORE = '.dockerignore'

_GLOB_CHARACTERS = '*?['

# `RUN <<EOF`, `COPY <<-"EOF" file`. A shell redirection reads `a << b`, with a space after the `<<`.
_HEREDOC = re.compile(r'<<-?[\'"]?[A-Za-z_]')

# A parser directive, which only appears before the first instruction.
_ESCAPE_DIRECTIVE = re.compile(r'^#\s*escape\s*=')


@dataclasses.dataclass(frozen=True)
class _Stage:
    """One `FROM` block: the image or stage it builds on, and the instructions it adds."""

    name: str | None
    base: str
    instructions: tuple[tuple[str, str], ...]


@dataclasses.dataclass(frozen=True)
class _Copy:
    """One source operand of a `COPY`, and where what it carries lands in the image."""

    source: pathlib.PurePosixPath | None
    """Repo-relative path read from the build context; `None` for a `COPY --from=`."""

    source_is_directory: bool
    destination: pathlib.PurePosixPath
    destination_is_directory: bool


def _instructions(dockerfile: pathlib.Path) -> list[tuple[str, str]]:
    """Split a Dockerfile into (keyword, argument) pairs, one per logical instruction.

    Args:
        dockerfile: Absolute path to the Dockerfile.

    Returns:
        The instructions in file order, line continuations joined and comments dropped.

    Raises:
        ValueError: On an `escape` directive, a heredoc, an unrecognised keyword, or a file ending
            mid-continuation — shapes whose instruction boundaries or content this does not read.
    """
    pairs: list[tuple[str, str]] = []
    pending = ''
    for raw in dockerfile.read_text('utf-8').splitlines():
        line = raw.strip()
        if line.startswith('#'):
            before_the_first_instruction = not pairs and not pending
            if before_the_first_instruction and _ESCAPE_DIRECTIVE.match(line):
                raise ValueError(f'{dockerfile}: an `escape` directive changes the continuation character')
            continue  # a comment may also sit between two continued lines
        if not line:
            continue
        if _HEREDOC.search(line):
            raise ValueError(f'{dockerfile}: heredoc instructions are not parsed')
        pending += line
        if pending.endswith('\\'):
            pending = f'{pending[:-1]} '
            continue
        keyword, _, argument = pending.partition(' ')
        if keyword.upper() not in _KEYWORDS:
            raise ValueError(f'{dockerfile}: {keyword!r} is not a Dockerfile instruction')
        pairs.append((keyword.upper(), argument.strip()))
        pending = ''
    if pending:
        raise ValueError(f'{dockerfile}: the last instruction ends in a line continuation')
    return pairs


def _words(argument: str, dockerfile: pathlib.Path) -> list[str]:
    """An instruction argument as words, in either the exec (JSON) or the shell form.

    Raises:
        ValueError: If the exec form holds a non-string.
    """
    if not argument.startswith('['):
        return shlex.split(argument)
    exec_form = json.loads(argument)
    if not all(isinstance(word, str) for word in exec_form):
        raise ValueError(f'{dockerfile}: exec form {argument!r} holds a non-string')
    return [str(word) for word in exec_form]


def _stages(dockerfile: pathlib.Path) -> list[_Stage]:
    """The Dockerfile's `FROM` blocks, in file order.

    Raises:
        ValueError: If the file has no `FROM`, puts something other than an `ARG` before the first
            one, or writes a `FROM` in a form other than `FROM [flags] <image> [AS <name>]`.
    """
    instructions = _instructions(dockerfile)
    starts = [index for index, (keyword, _) in enumerate(instructions) if keyword == 'FROM']
    if not starts:
        raise ValueError(f'{dockerfile}: no FROM instruction')
    # Only ARG may precede the first FROM, and it declares a build argument rather than image content.
    preamble = {keyword for keyword, _ in instructions[: starts[0]]} - {'ARG'}
    if preamble:
        raise ValueError(f'{dockerfile}: {sorted(preamble)} precedes the first FROM')
    stages = []
    for start, end in zip(starts, [*starts[1:], len(instructions)], strict=True):
        header = instructions[start][1]
        words = [word for word in _words(header, dockerfile) if not word.startswith('--')]
        block = tuple(instructions[start + 1 : end])
        if len(words) == 3 and words[1].upper() == 'AS':
            stages.append(_Stage(words[2], words[0], block))
        elif len(words) == 1:
            stages.append(_Stage(None, words[0], block))
        else:
            raise ValueError(f'{dockerfile}: FROM {header!r} is not `FROM [flags] <image> [AS <name>]`')
    return stages


def _image_chain(dockerfile: pathlib.Path) -> list[_Stage]:
    """The stages a plain `docker build` produces, ancestors first.

    The last `FROM` is the stage a build with no `--target` produces, and a stage carries the `ENV`,
    `COPY` and command of the stage it names in `FROM`. So the ancestors come first and the final
    stage overrides them; a `FROM` naming an image from outside the file ends the chain.

    Raises:
        ValueError: If the `FROM` chain is circular.
    """
    stages = _stages(dockerfile)
    by_name = {stage.name: stage for stage in stages if stage.name is not None}
    chain = [stages[-1]]
    while chain[0].base in by_name:
        inherited = by_name[chain[0].base]
        if inherited in chain:
            raise ValueError(f'{dockerfile}: the FROM chain through {inherited.name} is circular')
        chain.insert(0, inherited)
    return chain


def _image_instructions(dockerfile: pathlib.Path) -> list[tuple[str, str]]:
    """Every instruction in force in the image a plain `docker build` produces, in chain order.

    Raises:
        ValueError: If the `FROM` chain is circular.
    """
    return [instruction for stage in _image_chain(dockerfile) for instruction in stage.instructions]


def _last_argument(instructions: Iterable[tuple[str, str]], keyword: str) -> str | None:
    """The argument of the last instruction with this keyword — a later one overrides an earlier."""
    arguments = [argument for instruction, argument in instructions if instruction == keyword]
    return arguments[-1] if arguments else None


def _environment(instructions: Iterable[tuple[str, str]], dockerfile: pathlib.Path) -> dict[str, str]:
    """The image's `ENV` assignments.

    Raises:
        ValueError: On the legacy `ENV name value` form, which this does not parse.
    """
    values: dict[str, str] = {}
    for keyword, argument in instructions:
        if keyword != 'ENV':
            continue
        for word in _words(argument, dockerfile):
            name, assigned, value = word.partition('=')
            if not assigned:
                raise ValueError(f'{dockerfile}: ENV word {word!r} without `=` is not parsed')
            values[name] = value
    return values


def _walks_the_import_path(runtime: str, source: str) -> bool:
    """Whether an image declaring this runtime has a Python import path a `COPY` could miss.

    Raises:
        ValueError: On a runtime this does not handle. `test_images_manifest.py` binds the vocabulary,
            so one arriving here is a gap between the two files — never a reason to skip the image.
    """
    if runtime == _PYTHON_RUNTIME:
        return True
    if runtime in _RUNTIMES_WITHOUT_A_PYTHON_IMPORT_PATH:
        return False
    raise ValueError(f'{source}: images.json declares runtime {runtime!r}, which this does not handle')


def _import_root(
    instructions: Iterable[tuple[str, str]],
    dockerfile: pathlib.Path,
    context: str,
) -> pathlib.PurePosixPath:
    """The image path a `python -m` module name resolves against.

    Args:
        instructions: The instructions in force in the image.
        dockerfile: Absolute path to the Dockerfile, for error messages.
        context: The build context, repo-relative, as `.github/images.json` declares it.

    Returns:
        The directory the module names resolve under.

    Raises:
        ValueError: If the build context is not the repo root, or `PYTHONPATH` does not carry it —
            either way a `COPY` destination no longer decides whether a module is importable.
    """
    if context != '.':
        raise ValueError(f'{dockerfile}: the build context is {context!r}, so {_APP} does not hold the repo tree')
    declared = _environment(instructions, dockerfile).get('PYTHONPATH')
    if declared is None or str(_APP) not in declared.split(':'):
        raise ValueError(f'{dockerfile}: PYTHONPATH={declared!r} does not put {_APP} on the import path')
    return _APP


def _entrypoint_module(dockerfile: pathlib.Path) -> str:
    """The module name the image's command runs.

    The command is the image's `ENTRYPOINT` followed by its `CMD`, each the last one the chain
    declares. A stage that declares an `ENTRYPOINT` resets the `CMD` it inherited, so only a `CMD`
    that stage writes itself — before the `ENTRYPOINT` or after it — survives into the command.

    Raises:
        ValueError: If the image declares no command, or the command is not `python -m <module>`.
    """
    entrypoint: list[str] = []
    cmd: list[str] = []
    for stage in _image_chain(dockerfile):
        declared_entrypoint = _last_argument(stage.instructions, 'ENTRYPOINT')
        if declared_entrypoint is not None:
            entrypoint = _words(declared_entrypoint, dockerfile)
            cmd = []
        declared_cmd = _last_argument(stage.instructions, 'CMD')
        if declared_cmd is not None:
            cmd = _words(declared_cmd, dockerfile)
    command = entrypoint + cmd
    if not command:
        raise ValueError(f'{dockerfile}: no CMD or ENTRYPOINT; one from an image outside this file is not read')
    if not pathlib.PurePosixPath(command[0]).name.startswith('python'):
        raise ValueError(f'{dockerfile}: the command {shlex.join(command)!r} runs no Python interpreter')
    if '-m' not in command[1:]:
        raise ValueError(f'{dockerfile}: the command {shlex.join(command)!r} is not `python -m <module>`')
    flag = command.index('-m', 1)
    if flag + 1 == len(command):
        raise ValueError(f'{dockerfile}: the command {shlex.join(command)!r} names no module after `-m`')
    return command[flag + 1]


def _copies(root: pathlib.Path, instructions: Iterable[tuple[str, str]], dockerfile: pathlib.Path) -> list[_Copy]:
    """Where each of the image's `COPY` operands puts what it carries.

    Args:
        root: The build context, which for these images is the repo root.
        instructions: The instructions in force in the image.
        dockerfile: Absolute path to the Dockerfile, for error messages.

    Returns:
        One entry per source operand, in file order.

    Raises:
        ValueError: On a `.dockerignore`, `ADD`, a `WORKDIR` relative to the one before it, a `COPY`
            flag that changes what the operands name, a `COPY` missing a source or a destination, a
            globbed source, a source absent from the build context, or a relative destination with no
            `WORKDIR` ahead of it.
    """
    for ignore in (root / _DOCKERIGNORE, pathlib.Path(f'{dockerfile}{_DOCKERIGNORE}')):
        if ignore.exists():
            raise ValueError(
                f'{ignore} keeps paths out of the build context, which this reads from the filesystem, '
                f'so a module it excludes would read as shipped'
            )
    copies: list[_Copy] = []
    workdir: pathlib.PurePosixPath | None = None
    for keyword, argument in instructions:
        if keyword == 'WORKDIR':
            workdir = pathlib.PurePosixPath(argument)
            if not workdir.is_absolute():
                raise ValueError(f'{dockerfile}: WORKDIR {argument!r} is relative, which this does not track')
            continue
        if keyword == 'ADD':
            raise ValueError(f'{dockerfile}: ADD is not parsed, so what the image holds would be understated')
        if keyword != 'COPY':
            continue
        words = _words(argument, dockerfile)
        flags = [word for word in words if word.startswith('--')]
        unparsed = [flag for flag in flags if not flag.startswith(_OPERAND_PRESERVING_FLAGS)]
        if unparsed:
            raise ValueError(f'{dockerfile}: COPY flag(s) {unparsed} change what the operands name')
        operands = [word for word in words if not word.startswith('--')]
        if len(operands) < 2:
            raise ValueError(f'{dockerfile}: COPY {argument!r} lacks a source, a destination, or both')
        destination = pathlib.PurePosixPath(operands[-1])
        if not destination.is_absolute():
            if workdir is None:
                raise ValueError(f'{dockerfile}: COPY {argument!r} has a relative destination and no WORKDIR')
            destination = workdir / destination
        named_directory = len(operands) > 2 or operands[-1].endswith('/')
        reads_a_stage = any(flag.startswith('--from=') for flag in flags)
        for operand in operands[:-1]:
            if any(character in operand for character in _GLOB_CHARACTERS):
                raise ValueError(f'{dockerfile}: COPY source {operand!r} is a glob; only literal paths are matched')
            if reads_a_stage:
                copies.append(_Copy(None, False, destination, True))
                continue
            source = pathlib.PurePosixPath(operand)
            if (root / source).is_dir():
                is_directory = True
            elif (root / source).is_file():
                is_directory = False
            else:
                raise ValueError(f'{dockerfile}: COPY source {operand!r} is not in the build context')
            into_directory = named_directory or is_directory or _already_a_directory(destination, copies, workdir, root)
            copies.append(_Copy(source, is_directory, destination, into_directory))
    return copies


def _already_a_directory(
    path: pathlib.PurePosixPath,
    copies: Sequence[_Copy],
    workdir: pathlib.PurePosixPath | None,
    root: pathlib.Path,
) -> bool:
    """Whether the image holds this path as a directory by the time a later `COPY` names it.

    Docker's destination is a directory if it ends in a slash, if the `COPY` has several sources, or
    if it *already exists* as one — in which case a single file operand lands inside it rather than
    taking its name. What an earlier `COPY` put there and the `WORKDIR` are knowable from the file; a
    directory a `RUN` made is not.
    """
    if workdir is not None and (path == workdir or path in workdir.parents):
        return True
    return _copies_make_a_directory(path, copies, root)


def _copies_make_a_directory(
    path: pathlib.PurePosixPath,
    copies: Sequence[_Copy],
    root: pathlib.Path,
) -> bool:
    """Whether these `COPY`s leave the image holding this path as a directory.

    A `COPY` landing at or under the path makes it one, as does one whose source tree carries it.
    """
    for copy in copies:
        if path in copy.destination.parents:
            return True  # a COPY landed something under `path`
        if path == copy.destination and copy.destination_is_directory:
            return True
        # `path` sits inside a directory operand's destination, so the source's own shape decides.
        if (
            copy.destination in path.parents
            and copy.source is not None
            and copy.source_is_directory
            and (root / copy.source / path.relative_to(copy.destination)).is_dir()
        ):
            return True
    return False


def _lands_at(copy: _Copy, file: pathlib.PurePosixPath) -> pathlib.PurePosixPath | None:
    """Where a repo-relative file ends up in the image, or `None` if this `COPY` does not carry it."""
    if copy.source is None:
        return None
    if copy.source_is_directory:
        # A directory operand copies the directory's *contents* into the destination, not itself.
        if copy.source != file and copy.source not in file.parents:
            return None
        return copy.destination / file.relative_to(copy.source)
    if copy.source != file:
        return None
    return copy.destination / copy.source.name if copy.destination_is_directory else copy.destination


def _source_files(root: pathlib.Path, module: str) -> list[pathlib.PurePosixPath]:
    """The repo-relative files Python reads to import a module name.

    Args:
        root: The repo root the name resolves against.
        module: Dotted module name.

    Returns:
        The `__init__.py` of every package on the way down, then the module's own file. Empty for a
        name the repo root does not hold, and for a namespace package, which has no file of its own.
    """
    parts = module.split('.')
    files = [
        package
        for depth in range(1, len(parts) + 1)
        if (root / (package := pathlib.PurePosixPath(*parts[:depth], '__init__.py'))).is_file()
    ]
    leaf = pathlib.PurePosixPath(*parts).with_suffix('.py')
    if (root / leaf).is_file():
        files.append(leaf)
    return files


def _is_first_party(root: pathlib.Path, module: str) -> bool:
    """Whether a module name resolves inside the repo, which `PYTHONPATH` searches ahead of the venv.

    A third-party name resolves in the venv instead, where the lock — not a `COPY` — puts it. The
    repo root holds more than `themis`: the vendored `buf.validate` stubs the generated proto
    modules import are reached the same way, and need the same `COPY`.
    """
    path = root / pathlib.PurePosixPath(*module.split('.'))
    return path.is_dir() or path.with_suffix('.py').is_file()


def _imported_names(root: pathlib.Path, file: pathlib.PurePosixPath) -> set[str]:
    """Every module name a source file imports, including names that turn out to be symbols.

    A `from x import y` gives both `x` and `x.y`, because `y` may be either a module or a symbol
    defined in `x`; the caller drops whichever does not resolve. Imports nested in a function count:
    a deferred import runs on the path that needs it.

    Raises:
        ValueError: On a relative import this cannot resolve.
    """
    tree = ast.parse((root / file).read_text('utf-8'), filename=str(file))
    package = '.'.join(file.parts[:-1])
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _absolute_base(node, package, file)
            names.add(base)
            names.update(f'{base}.{alias.name}' for alias in node.names if alias.name != '*')
    return names


def _absolute_base(node: ast.ImportFrom, package: str, file: pathlib.PurePosixPath) -> str:
    """The absolute module a `from ... import ...` reads, resolving the relative forms.

    Args:
        node: The import statement.
        package: Dotted name of the package holding `file` — the same for a module and for that
            package's own `__init__.py`, which is what a single leading dot means in both.
        file: Repo-relative path of the importing file, for error messages.

    Raises:
        ValueError: If the import names neither a module nor a level, or climbs past the repo root.
    """
    if not node.level:
        if node.module is None:
            raise ValueError(f'{file}: a `from` import with neither a module nor a leading dot')
        return node.module
    parts = package.split('.') if package else []
    if node.level > len(parts):
        raise ValueError(f'{file}: relative import of level {node.level} climbs above the repo root')
    climbed = parts[: len(parts) - node.level + 1]
    return '.'.join(climbed + ([node.module] if node.module else []))


def _reachable(root: pathlib.Path, entrypoint_module: str) -> dict[str, tuple[str, ...]]:
    """Walk the first-party imports out from the entrypoint module.

    Args:
        root: The repo root module names resolve against.
        entrypoint_module: The module the image's command runs.

    Returns:
        Every first-party module name reached, mapped to the import chain that reaches it — the
        entrypoint first, the module itself last. Breadth-first, so each chain is a shortest one.
    """
    chains: dict[str, tuple[str, ...]] = {entrypoint_module: (entrypoint_module,)}
    queue = collections.deque([entrypoint_module])
    while queue:
        module = queue.popleft()
        for file in _source_files(root, module):
            for imported in sorted(_imported_names(root, file)):
                if imported in chains or not _is_first_party(root, imported):
                    continue
                chains[imported] = (*chains[module], imported)
                queue.append(imported)
    return chains


def _executed_module(root: pathlib.Path, named: str, dockerfile: pathlib.Path) -> str:
    """The module `python -m <named>` executes: a package's `__main__`, or the module itself.

    Raises:
        ValueError: If the name has no source file in the repo.
    """
    module = f'{named}.__main__' if (root / pathlib.PurePosixPath(*named.split('.'))).is_dir() else named
    if not _source_files(root, module):
        raise ValueError(f'{dockerfile}: the entrypoint module {module} has no source file in the repo')
    return module


def _reaches_the_import_path(
    root: pathlib.Path,
    import_root: pathlib.PurePosixPath,
    reached: pathlib.PurePosixPath,
    copies: Sequence[_Copy],
    source: str,
) -> bool:
    """Whether a `COPY` puts a path a module needs where the image's import of it would look.

    A module's source file has to land under the import root at its own repo-relative name. A
    namespace package has no source file, so what it needs is the directory the name resolves to —
    which any `COPY` landing at or under it, or carrying it inside a source tree, brings.

    Args:
        root: The repo root module names resolve against.
        import_root: The image path those names resolve under.
        reached: The repo-relative file, or namespace-package directory, the module needs.
        copies: Where the image's `COPY` operands land.
        source: The Dockerfile's repo-relative path, for error messages.

    Raises:
        ValueError: If a `COPY --from=` lands where the path would have to be. Its source is a path
            in another stage, so whether the path is under it does not follow from this file, and
            passing over it is only sound where it cannot be the one shipping the module. The
            question is asked only of a path no context `COPY` accounts for, and ignores instruction
            order, so a stage copy that lands *over* one already shipped is passed over too.
    """
    importable = import_root / reached
    if (root / reached).is_dir():  # the namespace-package case: only this path's existence is asked
        shipped = _copies_make_a_directory(importable, copies, root)
    else:
        shipped = any(_lands_at(copy, reached) == importable for copy in copies)
    if shipped:
        return True
    for copy in copies:
        if copy.source is None and (copy.destination == importable or copy.destination in importable.parents):
            raise ValueError(
                f'{source}: a COPY --from= into {copy.destination} may be what ships {reached}, and what a '
                f'stage holds does not follow from this file'
            )
    return False


def _unshipped(
    root: pathlib.Path,
    import_root: pathlib.PurePosixPath,
    chains: Mapping[str, tuple[str, ...]],
    copies: Sequence[_Copy],
    source: str,
) -> dict[pathlib.PurePosixPath, tuple[str, ...]]:
    """The reached paths no `COPY` puts on the image's import path, with the chain reaching each.

    Args:
        root: The repo root module names resolve against.
        import_root: The image path those names resolve under.
        chains: Reachable module names, mapped to the import chain reaching each.
        copies: Where the image's `COPY` operands land.
        source: The Dockerfile's repo-relative path, for error messages.

    Returns:
        One entry per absent path, along the shortest chain that reaches it: the file a module is
        read from — a package's `__init__.py` is a source file of every module beneath it — or, for
        a namespace package, the directory the name resolves to.

    Raises:
        ValueError: If a `COPY --from=` may be what ships a path none of the context `COPY`s
            account for.
    """
    absent: dict[pathlib.PurePosixPath, tuple[str, ...]] = {}
    for module, chain in chains.items():
        files = _source_files(root, module)
        # A namespace package has no source file; its directory is what has to reach the image.
        reached = files if files else [pathlib.PurePosixPath(*module.split('.'))]
        for path in reached:
            if not _reaches_the_import_path(root, import_root, path, copies, source):
                absent.setdefault(path, chain)
    return absent


@pytest.mark.parametrize('image', _IMAGES, ids=[image['name'] for image in _IMAGES])
def test_every_module_the_entrypoint_imports_is_shipped(image: dict[str, str]) -> None:
    runtime = image.get('runtime')
    assert runtime is not None, f'images.json entry {image["name"]!r} declares no runtime'
    if not _walks_the_import_path(runtime, image['file']):
        pytest.skip(f'a {runtime} image has no Python import path for a COPY to miss')
    dockerfile = _REPO_ROOT / image['file']
    instructions = _image_instructions(dockerfile)
    import_root = _import_root(instructions, dockerfile, image['context'])
    module = _entrypoint_module(dockerfile)
    chains = _reachable(_REPO_ROOT, _executed_module(_REPO_ROOT, module, dockerfile))
    # A resolver that quietly stopped at the entrypoint would pass every image here.
    assert len(chains) > 1, f'the walk from {module} reached no first-party import'
    copies = _copies(_REPO_ROOT, instructions, dockerfile)
    absent = _unshipped(_REPO_ROOT, import_root, chains, copies, image['file'])
    assert not absent, '\n'.join(
        f'{file} is on no import path {image["file"]} builds\n  imported along {" -> ".join(chain)}'
        for file, chain in sorted(absent.items())
    )


@dataclasses.dataclass(frozen=True)
class _Requirement:
    """A locked distribution, with the extras of it that are asked for."""

    name: str
    extras: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class _Locked:
    """What `uv.lock` resolves: each dependency group's members, and what each distribution requires.

    Attributes:
        groups: Each dependency group's requirements, included groups flattened in, by the group's name.
        requires: What each distribution requires whenever it is installed.
        extra_requires: What a distribution requires in addition under one of its extras.
        project: The project's own requirements, which a lock read takes unless it takes groups only.
    """

    groups: Mapping[str, tuple[_Requirement, ...]]
    requires: Mapping[str, tuple[_Requirement, ...]]
    extra_requires: Mapping[tuple[str, str], tuple[_Requirement, ...]]
    project: tuple[_Requirement, ...]


def _distribution(name: str) -> str:
    """A distribution's or a group's name as the lock spells it."""
    return re.sub(r'[-_.]+', '-', name).lower()


def _requirements(entries: Iterable[Mapping[str, object]]) -> tuple[_Requirement, ...]:
    requirements = []
    for entry in entries:
        extras = entry.get('extra', ())
        assert isinstance(extras, Sequence), entry
        requirements.append(_Requirement(_distribution(str(entry['name'])), tuple(str(extra) for extra in extras)))
    return tuple(requirements)


def _locked(lock: str, project: str) -> _Locked:
    """Read a `uv.lock`, whose dependency groups are those of the package `project`.

    A distribution locked at several versions is one node here, requiring what any of them does: which
    version a platform gets does not follow from a Dockerfile, and too much is the safe side to err on.
    """
    requires: dict[str, tuple[_Requirement, ...]] = collections.defaultdict(tuple)
    extra_requires: dict[tuple[str, str], tuple[_Requirement, ...]] = collections.defaultdict(tuple)
    groups: dict[str, tuple[_Requirement, ...]] = {}
    for package in tomllib.loads(lock)['package']:
        name = _distribution(package['name'])
        requires[name] += _requirements(package.get('dependencies', ()))
        for extra, entries in package.get('optional-dependencies', {}).items():
            extra_requires[name, extra] += _requirements(entries)
        if name == _distribution(project):
            groups = {
                _distribution(group): _requirements(entries)
                for group, entries in package.get('dev-dependencies', {}).items()
            }
    return _Locked(
        groups=groups, requires=requires, extra_requires=extra_requires, project=requires[_distribution(project)]
    )


def _installed(
    locked: _Locked, requirements: Iterable[_Requirement], *, without: frozenset[str] = frozenset()
) -> set[str]:
    """Every distribution that installing `requirements` brings, never entering one of `without`."""
    reached: set[_Requirement] = set()
    pending = list(requirements)
    while pending:
        requirement = pending.pop()
        if requirement in reached or requirement.name in without:
            continue
        reached.add(requirement)
        pending.extend(locked.requires.get(requirement.name, ()))
        for extra in requirement.extras:
            pending.extend(locked.extra_requires.get((requirement.name, extra), ()))
    return {requirement.name for requirement in reached}


def _only_through(locked: _Locked, distribution: str) -> set[str]:
    """The distributions the lock holds only because of `distribution`, itself included."""
    every_group = [requirement for group in locked.groups.values() for requirement in group]
    return _installed(locked, every_group) - _installed(locked, every_group, without=frozenset({distribution}))


@dataclasses.dataclass(frozen=True)
class _LockRead:
    """One `uv sync` or `uv export`.

    Attributes:
        groups: The groups it names.
        only: Whether it names them with `--only-group`, which leaves out the project and the default groups.
        defaults: Whether uv adds the default groups to it.
        export: Whether it is an export, whose requirements go to its output and not into an environment.
        output: The name of the file an export writes, or `None` where it writes to its standard output.
    """

    groups: frozenset[str]
    only: bool
    defaults: bool
    export: bool
    output: str | None


@dataclasses.dataclass(frozen=True)
class _RequirementsInstall:
    """One `pip install` or `uv pip install` of nothing but requirements files, which are named."""

    files: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class _Taken:
    """What a Dockerfile takes from the lock.

    Attributes:
        groups: The dependency groups, the default ones included where uv adds them.
        project: Whether a read takes the project's own dependencies too, as each does but an `--only-group` one.
    """

    groups: frozenset[str]
    project: bool


def _default_groups(pyproject: str) -> frozenset[str]:
    """The groups uv adds to a lock read that does not leave them out.

    `tool.uv.default-groups` names them, and where it is unset they are `dev`. A group the project does
    not declare adds nothing.
    """
    config = tomllib.loads(pyproject)
    declared = frozenset(_distribution(group) for group in config.get('dependency-groups', {}))
    named = config.get('tool', {}).get('uv', {}).get('default-groups', _UV_DEFAULT_GROUPS)
    if named == 'all':
        return declared
    return frozenset(_distribution(group) for group in named) & declared


def _unread(dockerfile: pathlib.Path, words: Iterable[str], why: str) -> ValueError:
    return ValueError(f'{dockerfile}: `{" ".join(words)}` is not a form this reads: {why}')


def _run_arguments(dockerfile: pathlib.Path) -> list[str]:
    """The argument of every `RUN`, one that an `ONBUILD` defers included."""
    arguments = []
    for keyword, argument in _instructions(dockerfile):
        deferred = argument.partition(' ') if keyword == 'ONBUILD' else None
        if deferred is not None and deferred[0].upper() == 'RUN':
            arguments.append(deferred[2].strip())
        elif keyword == 'RUN':
            arguments.append(argument)
    return arguments


def _pipelines(argument: str, dockerfile: pathlib.Path) -> list[list[list[str]]]:
    """A `RUN` as its pipelines, each as its commands, each as its words, or nothing where no word may run an installer.

    The exec form is one command. The shell form is read after its leading options, such as `--mount`,
    and split at `&&`, `||`, `;` and `|`.

    Raises:
        ValueError: The shell form of a `RUN` that may run an installer uses an operator beyond those: a
            redirection, a subshell, a command substitution or a background job.
    """
    if argument.startswith('['):
        return [[_words(argument, dockerfile)]]
    lexer = shlex.shlex(argument, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    words = list(lexer)
    while words and words[0].startswith('--'):
        words.pop(0)
    if not any(_INSTALLER_WORD.search(word) for word in words):
        return []
    pipelines: list[list[list[str]]] = [[[]]]
    for word in words:
        if word == '|':
            pipelines[-1].append([])
        elif word in ('&&', '||', ';'):
            pipelines.append([[]])
        elif word and set(word) <= set(lexer.punctuation_chars):
            raise _unread(dockerfile, words, f'the shell operator {word}')
        else:
            pipelines[-1][-1].append(word)
    return [[command for command in pipeline if command] for pipeline in pipelines]


def _option(word: str) -> tuple[str, str | None]:
    """A long option as its name and the value joined to it by `=`; any other word as itself."""
    name, joined, value = word.partition('=')
    return (name, value) if joined and name.startswith('--') else (word, None)


def _lock_read(options: Sequence[str], *, export: bool, dockerfile: pathlib.Path) -> _LockRead:
    """A `uv sync` or `uv export` from the words after its subcommand.

    Raises:
        ValueError: An option is not one listed at the top of this file, a group is no literal name, or
            a word is no option at all.
    """
    groups: set[str] = set()
    only, defaults, output = False, True, None
    rest = list(options)
    while rest:
        name, value = _option(rest.pop(0))
        grouping = name in ('--group', '--only-group')
        writes = export and name in _OUTPUT_FILE
        if (grouping or writes or name in _LOCK_READ_VALUES) and value is None:
            if not rest:
                raise _unread(dockerfile, options, f'{name} has no value')
            value = rest.pop(0)
        if grouping:
            if value is None or not _GROUP_NAME.fullmatch(value):
                raise _unread(dockerfile, options, 'a group that is not named literally')
            groups.add(_distribution(value))
            only = only or name == '--only-group'
        elif writes:
            output = pathlib.PurePosixPath(value or '').name
        elif name == _NO_DEFAULT_GROUPS and value is None:
            defaults = False
        elif name not in _LOCK_READ_VALUES and (name not in _LOCK_READ_FLAGS or value is not None):
            raise _unread(dockerfile, options, f'{name} is not an option this knows to leave the groups alone')
    return _LockRead(frozenset(groups), only=only, defaults=defaults and not only, export=export, output=output)


def _requirements_install(options: Sequence[str], dockerfile: pathlib.Path) -> _RequirementsInstall:
    """A `pip install` from the words after `install`.

    Raises:
        ValueError: It installs anything but requirements files, or carries an option not listed at the
            top of this file.
    """
    files: list[str] = []
    rest = list(options)
    while rest:
        name, value = _option(rest.pop(0))
        if (name in _REQUIREMENTS_FILE or name in _PIP_VALUES) and value is None:
            if not rest:
                raise _unread(dockerfile, options, f'{name} has no value')
            value = rest.pop(0)
        if name in _REQUIREMENTS_FILE:
            files.append(value or '')
        elif name not in _PIP_VALUES and (name not in _PIP_FLAGS or value is not None):
            raise _unread(dockerfile, options, f'{name} is neither a requirements file nor an option this knows')
    if not files:
        raise _unread(dockerfile, options, 'it installs from no requirements file')
    return _RequirementsInstall(tuple(files))


def _installer_command(words: Sequence[str], dockerfile: pathlib.Path) -> _LockRead | _RequirementsInstall | None:
    """One command of a `RUN` as what it takes from the lock or installs, or `None` where it is no installer's.

    Raises:
        ValueError: The command runs uv or pip in a form not read here, or names one without running it.
    """
    rest = list(words)
    while rest and _ASSIGNMENT.match(rest[0]):
        rest.pop(0)
    program = pathlib.PurePosixPath(rest.pop(0)).name if rest else ''
    if _PYTHON.fullmatch(program) and rest[:1] == ['-m'] and rest[1:2] in (['uv'], ['pip']):
        program, rest = rest[1], rest[2:]
    if program == 'uv':
        while rest and rest[0].startswith('-'):
            name, value = _option(rest.pop(0))
            if name in _UV_GLOBAL_VALUES and value is None and rest:
                rest.pop(0)
            elif name not in _UV_GLOBAL_VALUES and (name not in _UV_GLOBAL_FLAGS or value is not None):
                raise _unread(dockerfile, words, f'{name} is not a uv option this knows')
        if rest[:1] in (['sync'], ['export']):
            return _lock_read(rest[1:], export=rest[0] == 'export', dockerfile=dockerfile)
        if rest[:2] == ['pip', 'install']:
            return _requirements_install(rest[2:], dockerfile)
        raise _unread(dockerfile, words, 'a uv subcommand other than sync, export and pip install')
    if program in ('pip', 'pip3'):
        if rest[:1] != ['install']:
            raise _unread(dockerfile, words, 'a pip subcommand other than install')
        return _requirements_install(rest[1:], dockerfile)
    if any(_INSTALLER_MENTION.search(word) for word in words):
        raise _unread(dockerfile, words, 'an installer is named where it is not the command')
    return None


def _taken(dockerfile: pathlib.Path, default_groups: frozenset[str]) -> _Taken:
    """What the Dockerfile's `RUN` instructions take from the lock, in any of its stages.

    An export counts as taken whether or not its requirements are installed afterwards.

    Raises:
        ValueError: A `RUN` that mentions an installer holds a command that is not read in full, or
            installs from a requirements file that no export in the Dockerfile wrote.
    """
    groups: set[str] = set()
    project = False
    written: set[str] = set()
    installed_from: list[str] = []
    for argument in _run_arguments(dockerfile):
        if not _INSTALLER_WORD.search(argument):
            continue
        for pipeline in _pipelines(argument, dockerfile):
            before: _LockRead | _RequirementsInstall | None = None
            for words in pipeline:
                command = _installer_command(words, dockerfile)
                if isinstance(command, _LockRead):
                    groups |= command.groups | (default_groups if command.defaults else frozenset())
                    project = project or not command.only
                    written |= {command.output} if command.output else set()
                elif isinstance(command, _RequirementsInstall):
                    piped = isinstance(before, _LockRead) and before.export and before.output is None
                    if any(file in _STDIN for file in command.files) and not piped:
                        raise _unread(dockerfile, words, 'it installs from its input, which no `uv export` pipes to it')
                    installed_from += [pathlib.PurePosixPath(file).name for file in command.files if file not in _STDIN]
                before = command
    unwritten = sorted(set(installed_from) - written)
    if unwritten:
        raise ValueError(f'{dockerfile}: installs from {unwritten}, which no `uv export` in it writes')
    return _Taken(frozenset(groups), project)


def _lock_installed(locked: _Locked, dockerfile: pathlib.Path, default_groups: frozenset[str]) -> set[str]:
    """Every distribution the Dockerfile installs from the lock, in any of its stages.

    Raises:
        ValueError: If the Dockerfile takes a group the lock does not hold, or `_taken` cannot read it.
    """
    taken = _taken(dockerfile, default_groups)
    unknown = sorted(taken.groups - set(locked.groups))
    if unknown:
        raise ValueError(f'{dockerfile}: takes group(s) {unknown} the lock does not hold')
    requirements = [requirement for group in taken.groups for requirement in locked.groups[group]]
    return _installed(locked, [*requirements, *(locked.project if taken.project else ())])


def _third_party_imports(root: pathlib.Path, chains: Mapping[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """The third-party names the reached modules import, each with a chain that reaches the import.

    A name is dotted as the import writes it, so it may end in a symbol: `_provided` finds the module in it.
    """
    imported: dict[str, tuple[str, ...]] = {}
    for module, chain in chains.items():
        for file in _source_files(root, module):
            for name in sorted(_imported_names(root, file)):
                top = name.partition('.')[0]
                if top in sys.stdlib_module_names or _is_first_party(root, top):
                    continue
                imported.setdefault(name, chain)
    return imported


def _module_name(file: str) -> str | None:
    """The module a distribution's file is, by its dotted name, or None for a file that is no module."""
    path = pathlib.PurePosixPath(file)
    suffix = next((suffix for suffix in _MODULE_SUFFIXES if path.name.endswith(suffix)), None)
    if suffix is None:
        return None
    parts = [*path.parts[:-1], path.name.removesuffix(suffix)]
    if parts[-1] == '__init__':
        parts.pop()
    # A data directory's script or a path out of site-packages is on no import path.
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    return '.'.join(parts)


def _module_providers(files: Mapping[str, Iterable[str]]) -> dict[str, frozenset[str]]:
    """The distributions that hold each module, by the module's dotted name.

    A namespace package has no file of its own, so it is no key here: `google` and `google.cloud` are held by
    no distribution, and `google.cloud.storage` by the one that ships its `__init__.py`.

    Args:
        files: The files each distribution installs, relative to site-packages, by the distribution's name.
    """
    providers: dict[str, set[str]] = collections.defaultdict(set)
    for distribution, installed in files.items():
        for file in installed:
            module = _module_name(file)
            if module is not None:
                providers[module].add(_distribution(distribution))
    return {module: frozenset(held_by) for module, held_by in providers.items()}


def _provided(name: str, providers: Mapping[str, frozenset[str]]) -> tuple[str, frozenset[str]] | None:
    """The module an imported name reaches and the distributions that hold it.

    The module is the deepest one the dotted name runs through: a `from x.y import z` reads `x.y.z` where `z`
    is a module, and `x.y` where it is a symbol.

    Returns:
        The module and its distributions. For a name no distribution holds any part of, the name and no
        distribution. None for a name that is a namespace package and nothing deeper: importing it installs
        nothing, and what is imported from it is a name of its own.
    """
    parts = name.split('.')
    for length in range(len(parts), 0, -1):
        module = '.'.join(parts[:length])
        if module in providers:
            return module, providers[module]
    if any(module.startswith(f'{name}.') for module in providers):
        return None
    return name, frozenset()


def _uninstalled(
    imports: Mapping[str, tuple[str, ...]],
    providers: Mapping[str, frozenset[str]],
    installed: set[str],
    left_out: frozenset[str],
) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    """The imported modules an image lacks, and the distributions it is passed over for lacking.

    Args:
        imports: The third-party names the image's modules import, each with a chain that reaches the import.
        providers: The distributions that hold each module (`_module_providers`).
        installed: The distributions the image installs.
        left_out: The distributions the image goes without by design.

    Returns:
        Each module that no installed distribution holds and that is not held by left-out ones alone, with its
        chain; and the left-out distributions that held a module the image imports.
    """
    absent: dict[str, tuple[str, ...]] = {}
    passed_over: set[str] = set()
    for name, chain in imports.items():
        provided = _provided(name, providers)
        if provided is None:
            continue
        module, held_by = provided
        if held_by & installed:
            continue
        if held_by and held_by <= left_out:
            passed_over |= held_by
        else:
            absent.setdefault(module, chain)
    return absent, passed_over


def _named_providers(
    named: Mapping[str, str],
    *,
    installed: set[str],
    by_the_tests: set[str],
    imports: Iterable[str],
    providers: Mapping[str, frozenset[str]],
) -> dict[str, frozenset[str]]:
    """The modules an image names a distribution for, as `_module_providers` would hold them.

    Args:
        named: The image's entry of `_INSTALLED_BY_THE_IMAGE_ALONE`: each module with its distribution.
        installed: The distributions the image's Dockerfile installs from the lock.
        by_the_tests: The distributions the `test` group installs from the lock.
        imports: The third-party names the image's modules import.
        providers: The distributions that hold each module the environment installs.

    Raises:
        ValueError: A named distribution is not one the image installs, or is one the tests install, whose
            modules the environment holds; a named module is imported by nothing the image ships; or the
            environment holds the module after all and gives it to another distribution.
    """
    imported = set(imports)
    faults = []
    for module, distribution in named.items():
        held_by = _distribution(distribution)
        if held_by not in installed:
            faults.append(f"{module} is named as {held_by}'s, which the image does not install from the lock")
        if held_by in by_the_tests:
            faults.append(f"{module} is named as {held_by}'s, which the {_TEST_GROUP} group installs: drop the name")
        if not any(name == module or name.startswith(f'{module}.') for name in imported):
            faults.append(f'{module} is named, and no module the image ships imports it')
        if module in providers and providers[module] != {held_by}:
            faults.append(
                f"{module} is named as {held_by}'s, and the environment holds it as {sorted(providers[module])}'s"
            )
    if faults:
        raise ValueError('; '.join(faults))
    return {module: frozenset({_distribution(distribution)}) for module, distribution in named.items()}


def _python_image(image: Mapping[str, str]) -> pathlib.Path:
    """The image's Dockerfile, or a skip where the image installs no Python dependencies."""
    runtime = image.get('runtime')
    assert runtime is not None, f'images.json entry {image["name"]!r} declares no runtime'
    if not _walks_the_import_path(runtime, image['file']):
        pytest.skip(f'a {runtime} image installs nothing from the Python lock')
    return _REPO_ROOT / image['file']


@pytest.fixture(scope='module')
def default_groups() -> frozenset[str]:
    """The groups uv adds to a lock read in this repo."""
    return _default_groups(_PYPROJECT.read_text('utf-8'))


def _tracked_dockerfiles(root: pathlib.Path) -> list[str]:
    """Every Dockerfile git tracks in the repository at `root`, by its path relative to `root`.

    A tracked file with `Dockerfile` in its path counts as one, so a file named like a Dockerfile
    that the tests cannot read fails them. The exclusion file that BuildKit reads beside a Dockerfile
    is the exception: its name is the Dockerfile's plus a suffix, and it holds patterns.
    """
    listed = subprocess.run(
        ['git', 'ls-files', '*Dockerfile*'],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [name for name in listed.stdout.split() if not name.endswith(_DOCKERIGNORE)]


@pytest.fixture(scope='module')
def tracked_dockerfiles() -> list[str]:
    """Every Dockerfile git tracks, by its repo-relative path."""
    names = _tracked_dockerfiles(_REPO_ROOT)
    assert names, 'git lists no Dockerfile'
    return names


@pytest.fixture(scope='module')
def module_providers() -> dict[str, frozenset[str]]:
    """The distributions that hold each module the test environment installs.

    That is every group's but one an image alone installs (`_INSTALLED_BY_THE_IMAGE_ALONE`).
    """
    files = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata['Name']
        assert distribution.files is not None, f'{name} records no files, so the modules it holds are unknown'
        files[name] = [str(file) for file in distribution.files]
    return _module_providers(files)


@pytest.mark.parametrize('image', _IMAGES, ids=[image['name'] for image in _IMAGES])
def test_every_third_party_module_a_shipped_module_imports_is_installed(
    image: dict[str, str], default_groups: frozenset[str], module_providers: dict[str, frozenset[str]]
) -> None:
    """A module the entrypoint reaches imports only what some stage of its Dockerfile takes from the lock."""
    dockerfile = _python_image(image)
    locked = _locked(_LOCK.read_text('utf-8'), _PROJECT)
    installed = _lock_installed(locked, dockerfile, default_groups)
    assert installed, f'{image["file"]} installs nothing from the lock'
    chains = _reachable(_REPO_ROOT, _executed_module(_REPO_ROOT, _entrypoint_module(dockerfile), dockerfile))
    left_out = _LEFT_OUT_BY_DESIGN.get(image['file'], frozenset())
    assert not left_out & installed, f'{image["file"]} installs {sorted(left_out & installed)}, listed as left out'
    imports = _third_party_imports(_REPO_ROOT, chains)
    named = _named_providers(
        _INSTALLED_BY_THE_IMAGE_ALONE.get(image['file'], {}),
        installed=installed,
        by_the_tests=_installed(locked, locked.groups[_TEST_GROUP]),
        imports=imports,
        providers=module_providers,
    )
    absent, passed_over = _uninstalled(imports, {**module_providers, **named}, installed, left_out)
    assert not absent, '\n'.join(
        f'{name} is provided by no distribution {image["file"]} installs\n  imported along {" -> ".join(chain)}'
        for name, chain in sorted(absent.items())
    )
    assert passed_over == left_out, f'{image["file"]} imports nothing from {sorted(left_out - passed_over)}'


def test_every_dockerfile_that_is_named_or_passed_over_for_a_distribution_is_tracked(
    tracked_dockerfiles: list[str],
) -> None:
    """Each Dockerfile the two maps of exceptions name is a tracked one, so no entry outlives its image."""
    excepted = {*_LEFT_OUT_BY_DESIGN, *_INSTALLED_BY_THE_IMAGE_ALONE}
    assert excepted <= set(tracked_dockerfiles), sorted(excepted - set(tracked_dockerfiles))


def test_every_uv_and_pip_command_of_a_tracked_dockerfile_is_of_a_form_read_in_full(
    tracked_dockerfiles: list[str], default_groups: frozenset[str]
) -> None:
    """Each `RUN` of a tracked Dockerfile that may run uv or pip holds only commands of the forms `_taken` reads."""
    unread = []
    for name in tracked_dockerfiles:
        try:
            _taken(_REPO_ROOT / name, default_groups)
        except ValueError as e:
            unread.append(str(e))
    assert not unread, '\n'.join(unread)


def test_no_tracked_dockerfile_takes_the_registry_client_or_what_only_it_brings_from_the_lock(
    tracked_dockerfiles: list[str], default_groups: frozenset[str]
) -> None:
    """No `uv sync` or `uv export` of a tracked Dockerfile takes a group that holds the client or what only it brings.

    What the test cannot see is an install that does not go through the lock, which the test above
    refuses for uv and pip, and an installer under another name.
    """
    locked = _locked(_LOCK.read_text('utf-8'), _PROJECT)
    brought = _only_through(locked, _REGISTRY_CLIENT)
    # The lock holds the client for the tests; were it gone, this test would pass without checking anything.
    assert _REGISTRY_CLIENT in brought
    installed = {name: _lock_installed(locked, _REPO_ROOT / name, default_groups) for name in tracked_dockerfiles}
    # Every Python image's Dockerfile is among those found to install something, so the reading finds installs.
    python_images = {image['file'] for image in _IMAGES if image.get('runtime') == _PYTHON_RUNTIME}
    assert python_images
    assert not [file for file in python_images if not installed.get(file)]
    carried = {name: sorted(found & brought) for name, found in installed.items() if found & brought}
    assert not carried, f'installed, though only the test-only {_REGISTRY_CLIENT} brings them: {carried}'


# The resolving above, against synthetic inputs.

_PYTHON_IMAGE = 'FROM python:3.13-slim AS runtime\nWORKDIR /app\nENV PYTHONPATH=/app\n'


def _write(root: pathlib.Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, 'utf-8')


def _absent(root: pathlib.Path, dockerfile_body: str) -> list[str]:
    """The synthetic image's verdict: the root-relative files it leaves off the import path."""
    dockerfile = root / 'Dockerfile'
    dockerfile.write_text(f'{_PYTHON_IMAGE}{dockerfile_body}', 'utf-8')
    instructions = _image_instructions(dockerfile)
    import_root = _import_root(instructions, dockerfile, '.')
    module = _entrypoint_module(dockerfile)
    chains = _reachable(root, _executed_module(root, module, dockerfile))
    copies = _copies(root, instructions, dockerfile)
    return [str(file) for file in _unshipped(root, import_root, chains, copies, 'Dockerfile')]


def test_the_walk_follows_imports_transitively(tmp_path: pathlib.Path) -> None:
    _write(
        tmp_path,
        {
            'pkg/__main__.py': 'import pkg.a\n',
            'pkg/a.py': 'import pkg.b\n',
            'pkg/b.py': 'import pkg.c\n',
            'pkg/c.py': '',
        },
    )
    assert _reachable(tmp_path, 'pkg.__main__')['pkg.c'] == ('pkg.__main__', 'pkg.a', 'pkg.b', 'pkg.c')


def test_the_walk_counts_an_import_deferred_into_a_function(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': 'def serve():\n    import pkg.late\n', 'pkg/late.py': ''})
    assert 'pkg.late' in _reachable(tmp_path, 'pkg.__main__')


def test_a_from_import_of_a_symbol_resolves_to_the_module_defining_it(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/a.py': 'from pkg.b import Thing\n', 'pkg/b.py': 'class Thing: ...\n'})
    assert set(_reachable(tmp_path, 'pkg.a')) == {'pkg.a', 'pkg.b'}


def test_a_from_import_of_a_module_resolves_to_that_module(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/a.py': 'from pkg import b\n', 'pkg/b.py': ''})
    assert set(_reachable(tmp_path, 'pkg.a')) == {'pkg.a', 'pkg', 'pkg.b'}


@pytest.mark.parametrize(
    ('importing', 'expected'),
    [
        ('from . import sibling\n', 'pkg.inner.sibling'),
        ('from .sibling import Thing\n', 'pkg.inner.sibling'),
        ('from .. import outer\n', 'pkg.outer'),
        ('from ..outer import Thing\n', 'pkg.outer'),
    ],
)
def test_a_relative_import_resolves_against_the_containing_package(
    tmp_path: pathlib.Path,
    importing: str,
    expected: str,
) -> None:
    _write(tmp_path, {'pkg/inner/a.py': importing, 'pkg/inner/sibling.py': '', 'pkg/outer.py': ''})
    assert expected in _reachable(tmp_path, 'pkg.inner.a')


@pytest.mark.parametrize(
    ('module', 'files'),
    [
        ('pkg.a', {'pkg/a.py': 'from ... import nothing\n'}),
        # A module at the root has no containing package for a single dot to mean.
        ('a', {'a.py': 'from . import b\n', 'b.py': ''}),
    ],
)
def test_a_relative_import_above_the_repo_root_raises(
    tmp_path: pathlib.Path,
    module: str,
    files: Mapping[str, str],
) -> None:
    _write(tmp_path, files)
    with pytest.raises(ValueError, match='climbs above the repo root'):
        _reachable(tmp_path, module)


def test_stdlib_and_third_party_imports_are_not_followed(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/a.py': 'import json\nimport grpc.aio\nfrom collections.abc import Iterable\n'})
    assert set(_reachable(tmp_path, 'pkg.a')) == {'pkg.a'}


def test_every_package_init_on_the_way_down_must_be_shipped(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__init__.py': '', 'pkg/sub/__init__.py': '', 'pkg/sub/leaf.py': ''})
    assert _absent(tmp_path, 'COPY pkg/sub/leaf.py ./pkg/sub/\nCMD ["python", "-m", "pkg.sub.leaf"]\n') == [
        'pkg/__init__.py',
        'pkg/sub/__init__.py',
    ]


@pytest.mark.parametrize(
    ('copies', 'absent'),
    [
        # Nothing lands under `/app/ns`, so the deployed image raises ModuleNotFoundError on it.
        ('COPY pkg ./pkg', ['ns']),
        ('COPY pkg ./pkg\nCOPY ns ./ns', []),
        # The directory is all the name needs; a COPY that creates it in passing is enough.
        ('COPY pkg ./pkg\nCOPY ns/leaf.py ./ns/', []),
        ('COPY . .', []),
    ],
)
def test_a_namespace_package_needs_its_directory_in_the_image(
    tmp_path: pathlib.Path,
    copies: str,
    absent: list[str],
) -> None:
    # `ns` has no `__init__.py`, so it contributes no source file for a COPY to be measured against.
    _write(tmp_path, {'pkg/__main__.py': 'import ns\n', 'ns/leaf.py': ''})
    assert _absent(tmp_path, f'{copies}\nCMD ["python", "-m", "pkg"]\n') == absent


@pytest.mark.parametrize(
    ('copy', 'absent'),
    [
        ('COPY pkg ./pkg', []),
        ('COPY . .', []),
        ('COPY pkg /app/pkg', []),
        ('COPY pkg/__main__.py pkg/a.py ./pkg/', []),
        ('COPY pkg/__main__.py ./pkg/__main__.py\nCOPY pkg/a.py ./pkg/', []),
        # A directory operand copies the directory's contents, so these land beside `pkg`, not in it.
        ('COPY pkg ./', ['pkg/__main__.py', 'pkg/a.py']),
        ('COPY pkg ./pkg/nested', ['pkg/__main__.py', 'pkg/a.py']),
        ('COPY pkg/__main__.py pkg/a.py ./', ['pkg/__main__.py', 'pkg/a.py']),
        ('COPY pkg/__main__.py ./pkg/renamed.py\nCOPY pkg/a.py ./pkg/', ['pkg/__main__.py']),
        ('COPY pkg/__main__.py ./pkg/', ['pkg/a.py']),
    ],
)
def test_a_copy_ships_a_module_only_where_it_lands_on_the_import_path(
    tmp_path: pathlib.Path,
    copy: str,
    absent: list[str],
) -> None:
    _write(tmp_path, {'pkg/__main__.py': 'import pkg.a\n', 'pkg/a.py': ''})
    assert _absent(tmp_path, f'{copy}\nCMD ["python", "-m", "pkg"]\n') == absent


def test_a_copy_in_a_sibling_stage_does_not_ship(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': 'import pkg.a\n', 'pkg/a.py': ''})
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(
        'FROM python:3.13-slim AS base\nENV PYTHONPATH=/app\nWORKDIR /app\nRUN uv sync\n'
        'FROM base AS build\nCOPY pkg ./pkg\n'
        'FROM base AS runtime\nCOPY pkg/__main__.py ./pkg/\nCMD ["python", "-m", "pkg"]\n',
        'utf-8',
    )
    instructions = _image_instructions(dockerfile)
    chains = _reachable(tmp_path, 'pkg.__main__')
    copies = _copies(tmp_path, instructions, dockerfile)
    assert list(_unshipped(tmp_path, _APP, chains, copies, 'Dockerfile')) == [pathlib.PurePosixPath('pkg/a.py')]


def test_a_copy_inherited_from_the_stage_built_on_does_ship(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': 'import pkg.a\n', 'pkg/a.py': ''})
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(
        'FROM python:3.13-slim AS base\nENV PYTHONPATH=/app\nWORKDIR /app\nRUN uv sync\nCOPY pkg/a.py ./pkg/\n'
        'FROM base AS runtime\nCOPY pkg/__main__.py ./pkg/\nCMD ["python", "-m", "pkg"]\n',
        'utf-8',
    )
    instructions = _image_instructions(dockerfile)
    copies = _copies(tmp_path, instructions, dockerfile)
    assert not _unshipped(tmp_path, _APP, _reachable(tmp_path, 'pkg.__main__'), copies, 'Dockerfile')


def test_a_relative_destination_resolves_against_workdir(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': ''})
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(
        'FROM python:3.13-slim AS runtime\nWORKDIR /srv\nENV PYTHONPATH=/app\nRUN uv sync\n'
        'COPY pkg ./pkg\nCMD ["python", "-m", "pkg"]\n',
        'utf-8',
    )
    instructions = _image_instructions(dockerfile)
    copies = _copies(tmp_path, instructions, dockerfile)
    # The tree lands under /srv, so it is on no import path rooted at /app.
    absent = _unshipped(tmp_path, _APP, _reachable(tmp_path, 'pkg.__main__'), copies, 'Dockerfile')
    assert list(absent) == [pathlib.PurePosixPath('pkg/__main__.py')]


@pytest.mark.parametrize(
    'copies',
    [
        # An earlier COPY has made the destination a directory, so the file lands inside it rather
        # than taking its name — the shape `themis/services/auth/Dockerfile` writes with one COPY.
        'COPY pkg/__main__.py ./pkg/\nCOPY pkg/a.py ./pkg',
        'COPY pkg/a.py ./pkg/\nCOPY pkg/__main__.py ./pkg',
        # A directory operand makes its destination one too.
        'COPY nested ./pkg\nCOPY pkg/__main__.py ./pkg\nCOPY pkg/a.py ./pkg',
        # An earlier COPY landing deeper makes every directory above it one.
        'COPY extra/note.py ./pkg/sub/\nCOPY pkg/__main__.py ./pkg\nCOPY pkg/a.py ./pkg',
        # A directory operand's own subdirectories arrive with it.
        'COPY nested ./\nCOPY pkg/__main__.py ./pkg\nCOPY pkg/a.py ./pkg',
    ],
)
def test_a_destination_an_earlier_copy_made_a_directory_takes_files_into_it(
    tmp_path: pathlib.Path,
    copies: str,
) -> None:
    _write(
        tmp_path,
        {'pkg/__main__.py': 'import pkg.a\n', 'pkg/a.py': '', 'nested/pkg/keep.py': '', 'extra/note.py': ''},
    )
    assert _absent(tmp_path, f'{copies}\nCMD ["python", "-m", "pkg"]\n') == []


def test_a_destination_that_is_the_workdir_takes_the_file_into_it(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'mod.py': ''})
    # The WORKDIR exists as a directory, so `.` takes the file into it rather than replacing it.
    assert _absent(tmp_path, 'COPY mod.py .\nCMD ["python", "-m", "mod"]\n') == []


def test_a_destination_no_copy_has_made_a_directory_renames_the_file(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': ''})
    # /app/pkg is not a directory yet, so this names the file /app/pkg and nothing is importable.
    assert _absent(tmp_path, 'COPY pkg/__main__.py ./pkg\nCMD ["python", "-m", "pkg"]\n') == ['pkg/__main__.py']


def test_a_copy_source_absent_from_the_build_context_raises(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': ''})
    with pytest.raises(ValueError, match='is not in the build context'):
        _absent(tmp_path, 'COPY pkg/renamed ./pkg/\nCMD ["python", "-m", "pkg"]\n')


def test_a_stage_copy_that_could_be_shipping_the_module_raises(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': ''})
    with pytest.raises(ValueError, match='COPY --from='):
        _absent(tmp_path, 'COPY --from=build /src/pkg ./pkg\nCMD ["python", "-m", "pkg"]\n')


def test_a_stage_copy_landing_clear_of_the_tree_is_passed_over(tmp_path: pathlib.Path) -> None:
    # `pkg/a.py` is absent, so the stage copy is weighed and has to be ruled out rather than raised on.
    _write(tmp_path, {'pkg/__main__.py': 'import pkg.a\n', 'pkg/a.py': ''})
    body = 'COPY --from=build /app/.venv /app/.venv\nCOPY pkg/__main__.py ./pkg/\nCMD ["python", "-m", "pkg"]\n'
    assert _absent(tmp_path, body) == ['pkg/a.py']


def test_a_declared_runtime_the_walk_does_not_handle_raises() -> None:
    with pytest.raises(ValueError, match='does not handle'):
        _walks_the_import_path('deno', 'Dockerfile')


@pytest.mark.parametrize(
    ('dockerfile', 'message'),
    [
        ('FROM x AS a\nRUN <<EOF\necho hi\nEOF\n', 'heredoc'),
        ('# escape=`\nFROM x AS a\n', 'escape'),
        ('FROM x AS a\nCOPYY pkg ./pkg\n', 'not a Dockerfile instruction'),
        ('FROM x AS a\nCOPY pkg \\\n', 'ends in a line continuation'),
        ('FROM x AS a\nADD pkg /pkg\n', 'ADD is not parsed'),
        ('FROM x AS a\nCOPY --parents pkg /pkg\n', 'change what the operands name'),
        ('FROM x AS a\nCOPY pkg/*.py /pkg/\n', 'is a glob'),
        ('FROM x AS a\nCOPY pkg\n', 'lacks a source'),
        ('FROM x AS a\nCOPY pkg ./pkg\n', 'relative destination and no WORKDIR'),
        ('FROM x AS a\nWORKDIR app\nCOPY pkg ./pkg\n', 'is relative'),
        ('RUN true\nFROM x AS a\n', 'precedes the first FROM'),
        ('ENV A=1\n', 'no FROM instruction'),
        ('FROM x AS a\nFROM y z w AS b\n', 'is not `FROM'),
        ('FROM two AS one\nFROM one AS two\n', 'circular'),
    ],
)
def test_a_dockerfile_shape_the_parser_does_not_model_raises(
    tmp_path: pathlib.Path,
    dockerfile: str,
    message: str,
) -> None:
    (tmp_path / 'Dockerfile').write_text(dockerfile, 'utf-8')
    with pytest.raises(ValueError, match=message):
        _copies(tmp_path, _image_instructions(tmp_path / 'Dockerfile'), tmp_path / 'Dockerfile')


# Both the context-root file and BuildKit's per-Dockerfile one, whose name is the Dockerfile's plus
# the suffix — the whole point being that a walk which missed either would pass an incomplete image.
@pytest.mark.parametrize('ignore', [_DOCKERIGNORE, f'Dockerfile{_DOCKERIGNORE}'])
def test_a_dockerignore_the_parser_does_not_model_raises(tmp_path: pathlib.Path, ignore: str) -> None:
    _write(tmp_path, {'pkg/__main__.py': '', ignore: 'pkg/a.py\n'})
    with pytest.raises(ValueError, match='would read as shipped'):
        _absent(tmp_path, 'COPY pkg ./pkg\nCMD ["python", "-m", "pkg"]\n')


def test_a_dockerfile_s_exclusion_file_is_not_listed_as_a_dockerfile(tmp_path: pathlib.Path) -> None:
    _write(
        tmp_path,
        {
            'web/Dockerfile': 'FROM x AS a\n',
            'web/Dockerfile.dockerignore': '*\n!web\n',
            'jobs/build.Dockerfile': 'FROM x AS a\n',
            'jobs/build.Dockerfile.dockerignore': '*\n!jobs\n',
        },
    )
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)  # noqa: S603, S607 — a test fixture's git
    subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)  # noqa: S607
    assert sorted(_tracked_dockerfiles(tmp_path)) == ['jobs/build.Dockerfile', 'web/Dockerfile']


@pytest.mark.parametrize(
    'instruction',
    [
        'RUN test $((1 << 3))',  # a shift, not a heredoc marker
        'RUN echo "a << b"',
        'RUN echo shifted <<3',
    ],
)
def test_a_shell_shift_is_not_read_as_a_heredoc(tmp_path: pathlib.Path, instruction: str) -> None:
    (tmp_path / 'Dockerfile').write_text(f'FROM x AS a\n{instruction}\n', 'utf-8')
    assert _instructions(tmp_path / 'Dockerfile') == [('FROM', 'x AS a'), ('RUN', instruction[len('RUN ') :])]


def test_an_escape_mention_after_the_first_instruction_is_a_comment(tmp_path: pathlib.Path) -> None:
    # Docker reads a parser directive only above the first instruction; below it the line is prose.
    (tmp_path / 'Dockerfile').write_text('FROM x AS a\n# escape=`\nRUN true\n', 'utf-8')
    assert _instructions(tmp_path / 'Dockerfile') == [('FROM', 'x AS a'), ('RUN', 'true')]


@pytest.mark.parametrize(
    ('body', 'message'),
    [
        ('CMD ["python", "app.py"]\n', 'is not `python -m'),
        ('CMD ["python", "-m"]\n', 'names no module'),
        ('', 'no CMD or ENTRYPOINT'),
        # A wrapper script hides the interpreter, so the module it runs is not knowable from here.
        ('CMD ["/app/start.sh"]\n', 'runs no Python interpreter'),
    ],
)
def test_an_entrypoint_that_is_not_python_dash_m_raises(tmp_path: pathlib.Path, body: str, message: str) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(f'{_PYTHON_IMAGE}{body}', 'utf-8')
    with pytest.raises(ValueError, match=message):
        _entrypoint_module(dockerfile)


def test_an_entrypoint_drops_the_cmd_its_stage_inherited(tmp_path: pathlib.Path) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(
        f'{_PYTHON_IMAGE}CMD ["python", "-m", "inherited"]\nFROM runtime AS final\nENTRYPOINT ["python"]\n',
        'utf-8',
    )
    # The reset leaves `python` alone as the command, which names no module to walk from.
    with pytest.raises(ValueError, match='is not `python -m'):
        _entrypoint_module(dockerfile)


@pytest.mark.parametrize(
    'command',
    ['ENTRYPOINT ["python"]\nCMD ["-m", "pkg"]\n', 'CMD ["-m", "pkg"]\nENTRYPOINT ["python"]\n'],
)
def test_a_cmd_the_entrypoints_own_stage_writes_stands(tmp_path: pathlib.Path, command: str) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(f'{_PYTHON_IMAGE}{command}', 'utf-8')
    assert _entrypoint_module(dockerfile) == 'pkg'


@pytest.mark.parametrize(
    ('layout', 'context', 'message'),
    [
        ('ENV PYTHONPATH=/app\n', 'apps/web', 'the build context is'),
        ('', '.', 'does not put /app on the import path'),
        ('ENV PYTHONPATH=/srv\n', '.', 'does not put /app on the import path'),
        ('ENV PYTHONPATH=/application\n', '.', 'does not put /app on the import path'),
        ('ENV OTHER value\n', '.', 'without `=`'),
    ],
)
def test_a_layout_that_does_not_import_off_the_context_raises(
    tmp_path: pathlib.Path,
    layout: str,
    context: str,
    message: str,
) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(f'FROM python:3.13-slim AS runtime\nWORKDIR /app\n{layout}', 'utf-8')
    with pytest.raises(ValueError, match=message):
        _import_root(_image_instructions(dockerfile), dockerfile, context)


@pytest.mark.parametrize('declared', ['/app', '/app:/app/vendor', '/opt/extra:/app'])
def test_pythonpath_carrying_the_import_root_among_others_is_accepted(
    tmp_path: pathlib.Path,
    declared: str,
) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(f'FROM python:3.13-slim AS runtime\nENV PYTHONPATH={declared}\n', 'utf-8')
    assert _import_root(_image_instructions(dockerfile), dockerfile, '.') == _APP


def test_an_entrypoint_module_absent_from_the_repo_raises(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, {'pkg/__main__.py': ''})
    with pytest.raises(ValueError, match='has no source file in the repo'):
        _executed_module(tmp_path, 'nonesuch', tmp_path / 'Dockerfile')


# The lock reading and the third-party walk, against synthetic inputs.

_SYNTHETIC_LOCK = """
[[package]]
name = "project"

[package.dev-dependencies]
service = [{ name = "client", extra = ["fast"] }, { name = "shared" }]
tests = [{ name = "schema-source" }, { name = "shared" }]

[[package]]
name = "client"
dependencies = [{ name = "core" }]

[package.optional-dependencies]
fast = [{ name = "speedups" }]
slow = [{ name = "fallback" }]

[[package]]
name = "schema_source"
dependencies = [{ name = "shared" }, { name = "heavy" }]

[[package]]
name = "heavy"
dependencies = [{ name = "heavier" }]
"""


def test_a_group_installs_its_members_what_they_require_and_the_extras_asked_for() -> None:
    locked = _locked(_SYNTHETIC_LOCK, 'project')
    assert _installed(locked, locked.groups['service']) == {'client', 'core', 'speedups', 'shared'}


def test_what_only_one_distribution_brings_leaves_out_what_another_group_also_requires() -> None:
    locked = _locked(_SYNTHETIC_LOCK, 'project')
    assert _only_through(locked, 'schema-source') == {'schema-source', 'heavy', 'heavier'}


def test_a_dockerfile_installs_the_groups_its_build_stage_syncs_and_not_one_a_comment_names(
    tmp_path: pathlib.Path,
) -> None:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(
        'FROM python:3.13-slim AS build\n'
        '# Never `uv sync --group tests` here.\n'
        'RUN uv sync --locked --group service --python 3.13\n'
        'FROM python:3.13-slim AS runtime\n'
        'COPY --from=build /app/.venv /app/.venv\n',
        'utf-8',
    )
    installed = _lock_installed(_locked(_SYNTHETIC_LOCK, 'project'), dockerfile, frozenset())
    assert installed == {'client', 'core', 'speedups', 'shared'}


def _dockerfile(tmp_path: pathlib.Path, instructions: str) -> pathlib.Path:
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text(f'FROM python:3.13-slim AS build\n{instructions}\n', 'utf-8')
    return dockerfile


@pytest.mark.parametrize(
    ('install', 'groups'),
    [
        pytest.param('RUN uv sync --locked --group service --python 3.13', {'service'}, id='sync'),
        pytest.param('RUN uv sync --locked --group=service --group "tests"', {'service', 'tests'}, id='a-quoted-group'),
        pytest.param('RUN UV_LINK_MODE=copy /bin/uv sync --group service', {'service'}, id='a-path-and-an-assignment'),
        pytest.param('RUN uv --no-cache --project /app export --only-group tests', {'tests'}, id='global-options'),
        pytest.param(
            'RUN uv sync --locked --group service --extra-index-url https://example.org/simple',
            {'service'},
            id='an-extra-index',
        ),
        pytest.param(
            'RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \\\n'
            '    uv export --frozen --no-emit-project --only-group tests --no-hashes \\\n'
            '    | pip install --no-cache-dir --no-deps -r /dev/stdin',
            {'tests'},
            id='export-piped-to-pip',
        ),
        pytest.param(
            'RUN uv export --locked --no-emit-project --group tests -o requirements.txt\n'
            'RUN uv pip install --system -r /tmp/requirements.txt',
            {'tests'},
            id='export-to-a-file-installed-later',
        ),
        pytest.param(
            'RUN uv export --group tests --output-file=reqs.txt && python3 -m pip install --requirement reqs.txt',
            {'tests'},
            id='python-m-pip',
        ),
        pytest.param('RUN ["uv", "sync", "--locked", "--group", "service"]', {'service'}, id='exec-form'),
        pytest.param('ONBUILD RUN uv sync --locked --group service', {'service'}, id='onbuild'),
        pytest.param(
            'RUN apt-get install -y python3-pip && rm -rf /root/.cache/pip /root/.cache/uv\n'
            'RUN python -m compileall -q /app > /dev/null',
            set(),
            id='commands-that-run-no-installer',
        ),
    ],
)
def test_a_dockerfile_takes_the_groups_each_form_of_reading_the_lock_names(
    tmp_path: pathlib.Path, install: str, groups: set[str]
) -> None:
    assert _taken(_dockerfile(tmp_path, install), frozenset()).groups == groups


@pytest.mark.parametrize(
    'install',
    [
        pytest.param('RUN uv sync --locked --all-groups', id='all-groups'),
        pytest.param('RUN uv export --locked --group service --extra fast -o requirements.txt', id='an-extra'),
        pytest.param('RUN uv export --locked --all-extras --group service', id='all-extras'),
        pytest.param('ARG EXTRA\nRUN uv sync --locked --group service --group ${EXTRA}', id='a-group-from-an-argument'),
        pytest.param('RUN uv sync --locked --group service --group "$EXTRA"', id='a-quoted-variable'),
        pytest.param('RUN uv sync --locked --group', id='a-group-option-with-no-name'),
        pytest.param('RUN uv --frobnicate sync --group service', id='an-unknown-global-option'),
        pytest.param('RUN uv run --group service pytest', id='uv-run'),
        pytest.param('RUN uv tool install ruff', id='uv-tool'),
        pytest.param('RUN uv add requests', id='uv-add'),
        pytest.param('RUN uvx ruff check', id='uvx'),
        pytest.param('RUN uv pip install requests', id='uv-pip-install-by-name'),
        pytest.param('RUN pip install --no-cache-dir requests', id='pip-install-by-name'),
        pytest.param('RUN pip3 install -r requirements.txt requests', id='a-name-beside-a-requirements-file'),
        pytest.param('RUN pip install -e .', id='an-editable-install'),
        pytest.param('RUN pip download requests', id='another-pip-subcommand'),
        pytest.param('RUN pip install -r requirements.txt', id='a-requirements-file-no-export-wrote'),
        pytest.param('RUN cat requirements.txt | pip install -r /dev/stdin', id='input-no-export-pipes'),
        pytest.param('RUN uv sync --group service | pip install -r -', id='input-from-a-sync'),
        pytest.param('RUN sh -c "uv sync --locked --group service"', id='inside-a-shell-string'),
        pytest.param('RUN find . -name "*.txt" | xargs pip install -r', id='after-xargs'),
        pytest.param('RUN uv sync --locked --group service > /tmp/log', id='a-redirection'),
        pytest.param('RUN (uv sync --locked --group service)', id='a-subshell'),
        pytest.param('RUN --mount=type=cache,target=/c ["uv", "sync"]', id='exec-form-after-an-option'),
        pytest.param('ONBUILD RUN pip install requests', id='onbuild-install-by-name'),
    ],
)
def test_an_installer_command_of_another_form_fails_the_reading(tmp_path: pathlib.Path, install: str) -> None:
    with pytest.raises(ValueError, match=r'not a form this reads|which no `uv export` in it writes'):
        _taken(_dockerfile(tmp_path, install), frozenset())


@pytest.mark.parametrize(
    ('install', 'taken'),
    [
        pytest.param('RUN uv sync --locked --group service', _Taken(frozenset({'service', 'dev'}), True), id='group'),
        pytest.param('RUN uv sync --locked', _Taken(frozenset({'dev'}), True), id='no-group'),
        pytest.param('RUN uv export --only-group service', _Taken(frozenset({'service'}), False), id='only-group'),
        pytest.param(
            'RUN uv sync --locked --group service --no-default-groups',
            _Taken(frozenset({'service'}), True),
            id='no-default-groups',
        ),
    ],
)
def test_the_default_groups_and_the_project_are_taken_where_uv_takes_them(
    tmp_path: pathlib.Path, install: str, taken: _Taken
) -> None:
    assert _taken(_dockerfile(tmp_path, install), frozenset({'dev'})) == taken


@pytest.mark.parametrize(
    ('pyproject', 'defaults'),
    [
        pytest.param('[dependency-groups]\ndev = []\nservice = []\n', {'dev'}, id='dev-by-default'),
        pytest.param('[dependency-groups]\nservice = []\n', set(), id='no-dev-group'),
        pytest.param(
            '[dependency-groups]\ndev = []\nmy_tools = []\n[tool.uv]\ndefault-groups = ["my_tools"]\n',
            {'my-tools'},
            id='named',
        ),
        pytest.param(
            '[dependency-groups]\ndev = []\nservice = []\n[tool.uv]\ndefault-groups = "all"\n',
            {'dev', 'service'},
            id='all',
        ),
        pytest.param('[dependency-groups]\ndev = []\n[tool.uv]\ndefault-groups = []\n', set(), id='none'),
    ],
)
def test_the_default_groups_are_those_uv_adds(pyproject: str, defaults: set[str]) -> None:
    assert _default_groups(pyproject) == defaults


def test_a_lock_read_that_takes_the_project_installs_what_the_project_itself_requires(tmp_path: pathlib.Path) -> None:
    lock = _SYNTHETIC_LOCK.replace('name = "project"\n', 'name = "project"\ndependencies = [{ name = "heavy" }]\n', 1)
    locked = _locked(lock, 'project')
    with_project = _lock_installed(locked, _dockerfile(tmp_path, 'RUN uv sync --group service'), frozenset())
    assert with_project == {'client', 'core', 'speedups', 'shared', 'heavy', 'heavier'}
    groups_only = _lock_installed(locked, _dockerfile(tmp_path, 'RUN uv export --only-group service'), frozenset())
    assert groups_only == {'client', 'core', 'speedups', 'shared'}


def test_a_dockerfile_that_takes_a_group_the_lock_does_not_hold_raises(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match='nonesuch'):
        _lock_installed(
            _locked(_SYNTHETIC_LOCK, 'project'),
            _dockerfile(tmp_path, 'RUN uv sync --locked --group nonesuch'),
            frozenset(),
        )


def test_the_third_party_imports_are_the_names_that_are_neither_stdlib_nor_the_repo_s(
    tmp_path: pathlib.Path,
) -> None:
    _write(
        tmp_path,
        {
            'pkg/__main__.py': 'import json\nfrom pkg import helper\nimport grpc.aio\n',
            'pkg/helper.py': 'def late() -> None:\n    from yaml import safe_load\n',
        },
    )
    imports = _third_party_imports(tmp_path, _reachable(tmp_path, 'pkg.__main__'))
    assert imports == {
        'grpc.aio': ('pkg.__main__',),
        'yaml': ('pkg.__main__', 'pkg.helper'),
        'yaml.safe_load': ('pkg.__main__', 'pkg.helper'),
    }


# Two distributions under one namespace package, as the Google clients are, and the other forms a module's file takes.
_SYNTHETIC_FILES = {
    'Shared-Auth': ['shared/auth/__init__.py', 'shared/auth/transport.py', 'shared_auth-1.0.dist-info/RECORD'],
    'shared-cloud-store': ['shared/cloud/store/__init__.py', 'shared/cloud/store/blob.py', '../../bin/store'],
    'single': ['single.py', 'single-1.0.data/scripts/run.py', '__pycache__/single.cpython-313.pyc'],
    'compiled': [f'compiled/_speedups{importlib.machinery.EXTENSION_SUFFIXES[0]}', 'compiled/__init__.py'],
}


@pytest.mark.parametrize(
    ('name', 'provided'),
    [
        pytest.param('shared.auth', ('shared.auth', {'shared-auth'}), id='a-package'),
        pytest.param('shared.auth.transport.Request', ('shared.auth.transport', {'shared-auth'}), id='a-symbol'),
        pytest.param('shared.cloud.store', ('shared.cloud.store', {'shared-cloud-store'}), id='under-the-namespace'),
        pytest.param('shared.cloud.store.blob', ('shared.cloud.store.blob', {'shared-cloud-store'}), id='a-module'),
        pytest.param('shared', None, id='the-namespace'),
        pytest.param('shared.cloud', None, id='a-namespace-within-it'),
        pytest.param('shared.cloud.tasks', ('shared.cloud.tasks', set()), id='a-sibling-nothing-holds'),
        pytest.param('single', ('single', {'single'}), id='a-single-file'),
        pytest.param('compiled._speedups', ('compiled._speedups', {'compiled'}), id='an-extension-module'),
        pytest.param('run', ('run', set()), id='a-script-in-a-data-directory'),
        pytest.param('nonesuch.module', ('nonesuch.module', set()), id='held-by-nothing'),
    ],
)
def test_an_imported_name_is_provided_by_what_holds_the_deepest_module_it_reaches(
    name: str, provided: tuple[str, set[str]] | None
) -> None:
    assert _provided(name, _module_providers(_SYNTHETIC_FILES)) == provided


def test_a_module_under_a_shared_namespace_is_absent_though_another_distribution_of_it_is_installed() -> None:
    providers = _module_providers(_SYNTHETIC_FILES)
    imports = {'shared.auth': ('a',), 'shared.cloud': ('a',), 'shared.cloud.store': ('a', 'b')}
    assert _uninstalled(imports, providers, {'shared-auth'}, frozenset()) == ({'shared.cloud.store': ('a', 'b')}, set())
    assert _uninstalled(imports, providers, {'shared-auth', 'shared-cloud-store'}, frozenset()) == ({}, set())


def test_a_distribution_left_out_by_design_is_passed_over_and_one_held_by_nothing_is_not() -> None:
    providers = _module_providers(_SYNTHETIC_FILES)
    imports = {'shared.cloud.store': ('a',), 'nonesuch': ('a',)}
    left_out = frozenset({'shared-cloud-store', 'single'})
    # `single` is left out and never imported, which the caller reads off what was passed over.
    assert _uninstalled(imports, providers, set(), left_out) == ({'nonesuch': ('a',)}, {'shared-cloud-store'})


def _named(
    named: Mapping[str, str], *, imports: Iterable[str], environment: Mapping[str, Iterable[str]] | None = None
) -> dict[str, frozenset[str]]:
    """`_named_providers` for an image that installs `only-the-image`, beside tests that install `shared-auth`."""
    return _named_providers(
        named,
        installed={'only-the-image', 'shared-auth'},
        by_the_tests={'shared-auth'},
        imports=imports,
        providers=_module_providers(environment or _SYNTHETIC_FILES),
    )


def test_a_module_named_for_a_distribution_only_the_image_installs_is_provided_by_it() -> None:
    providers = _named({'heavy': 'Only_The.Image'}, imports=['heavy.nn.functional'])
    assert providers == {'heavy': frozenset({'only-the-image'})}
    assert _provided('heavy.nn.functional', providers) == ('heavy', {'only-the-image'})


@pytest.mark.parametrize(
    ('named', 'imports', 'fault'),
    [
        pytest.param({'heavy': 'nonesuch'}, ['heavy'], 'which the image does not install', id='not-installed'),
        pytest.param(
            {'shared.auth': 'shared-auth'}, ['shared.auth'], 'test group installs', id='installed-by-the-tests'
        ),
        pytest.param(
            {'heavy': 'only-the-image'}, ['heavyweight', 'json'], 'no module the image ships', id='unimported'
        ),
        pytest.param({'single': 'only-the-image'}, ['single'], r"environment holds it as \['single'\]", id='another-s'),
    ],
)
def test_a_name_the_lock_or_the_environment_does_not_bear_out_is_refused(
    named: Mapping[str, str], imports: list[str], fault: str
) -> None:
    with pytest.raises(ValueError, match=fault):
        _named(named, imports=imports)


def test_a_name_the_environment_agrees_with_stands_where_a_developer_installed_the_image_s_group() -> None:
    environment = {**_SYNTHETIC_FILES, 'only-the-image': ['heavy/__init__.py', 'heavy/nn.py']}
    assert _named({'heavy': 'only-the-image'}, imports=['heavy.nn'], environment=environment) == {
        'heavy': frozenset({'only-the-image'})
    }
