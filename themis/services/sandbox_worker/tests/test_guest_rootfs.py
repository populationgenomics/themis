"""What the guest rootfs ships: import-closed, free of test suites, its libraries whole, its contract the guest tree.

The Dockerfile's guest stage copies named paths into the guest's site-packages, and that copy is the guest's only
source of first-party code, so a shipped module importing any `themis` module outside the copied set raises at
import time and leaves the hatch unreachable. Nothing about the failure is particular to `themis.rpc`: the guest
also ships hand-authored code and libraries copied module by module, and either can grow an import the copy
does not satisfy.

The stage names what each library ships — its modules and its data — rather than copying the package directory,
and two tests hold it to that from both sides: nothing under a `tests` directory lands, and everything else in the
library does. `themis/svcv4/tests` is the case that decides the first: transcribed evaluation corpus, naming the
reference-set variants and the class each should reach, inside a package the guest ships so the model can score
with it. Nothing is withheld from the build context, so a directory copy would land the corpus in the sandbox
those variants are classified in.

The contract is the last property. The stubs and the `.proto` sources the guest ships are the generated guest
contract tree — the exposed protos cut to the marked rpcs and the types they reach, and the stubs generated from
those cut sources — and nothing else: a stub copied from the full tree would offer rpcs the hatch refuses, and a
source copied from `schema/proto` would describe them. The model reads a `.proto` for what a stub does not say,
the field comments, so the sources land at a fixed path beside the stubs.

Beside what it copies, the stage installs what a family's sequencing files are read with: the library in the locked
`guest` group, and the command-line tools from the distribution's packages, each run once at build. The standard
command-line tools of the agent's shell come from the distribution's packages too, and the check the build runs on
the finished root is held to the commands of every package the stage installs. One of them is ripgrep, which the
guest's `grep` file tool searches with, so the stage lands the two configs that a launch points ripgrep at, and
searches once under each. The SQL engine reads a session's files over HTTP with an extension its wheel lacks, so
the stage unpacks the extension's file, fetched under a checksum, where the SQL helper loads it from.
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import itertools
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Mapping

import postern
import pysam
import pytest
from postern import _sandbox

from themis.services.sandbox_worker import _generated, git_hatches, guest_links, worker
from themis.services.sandbox_worker.guest import file_tool, shell, sql
from themis.services.sandbox_worker.tests import conftest, fakes
from tools.schema import guest_contract

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_DOCKERFILE = pathlib.Path(__file__).resolve().parents[1] / 'Dockerfile'
_GUEST_STAGE = 'guest'
# The stage that becomes the image, where the guest root lands at the path the profile binds from.
_RUNTIME_STAGE = 'runtime'
_FROM_GUEST = f'--from={_GUEST_STAGE}'
# bwrap's read-only binds: the first fails a launch whose source is missing, the second skips the bind.
_RO_BIND = '--ro-bind'
_RO_BIND_TRY = '--ro-bind-try'
_PROJECT = 'themis'
_SITE_PACKAGES = '/site-packages/'
_TESTS = 'tests'
_PYCACHE = '__pycache__'
# The libraries the guest ships whole but for their tests: modules, data files and subpackages alike.
_LIBRARIES = tuple(_REPO_ROOT / 'themis' / name for name in ('svcv4', 'document_linter', 'widgets'))
_GLOB_CHARACTERS = '*?['
# The generated guest contract tree, and where the guest stage lands its sources for the model to read.
_GUEST_CONTRACT = _REPO_ROOT / 'themis' / 'services' / 'sandbox_worker' / 'guest_contract'
# The guest SDK's modules, and the package the guest imports them from.
_GUEST_SDK = _REPO_ROOT / 'themis' / 'services' / 'sandbox_worker' / 'guest'
_AGENT_PACKAGE = 'themis/agent/'
_PROTO_ROOT = '/usr/local/share/themis/proto/'
# What the agent reads a family's sequencing files with: the Python library, and the command-line tools beside it.
_READ_LIBRARY = 'pysam'
_READ_PROGRAMS = ('samtools', 'bcftools', 'tabix')
# The commands the guest is meant to have from each package the guest stage installs, as the build's check is
# given them, and those the base image brings. A package may hold more commands than the ones stated for it here.
_COMMANDS_OF_PACKAGE: Mapping[str, tuple[str, ...]] = {
    'git': ('git',),
    'samtools': ('samtools',),
    'bcftools': ('bcftools',),
    'tabix': ('tabix', 'bgzip'),
    'time': ('/usr/bin/time',),
    'gawk': ('gawk', 'awk'),
    'jq': ('jq',),
    'less': ('less',),
    'file': ('file',),
    'bc': ('bc',),
    'tree': ('tree',),
    'xxd': ('xxd',),
    'bsdextrautils': ('column', 'hexdump'),
    'procps': ('ps', 'free'),
    'ripgrep': ('rg',),
    'patch': ('patch',),
    'bzip2': ('bzip2',),
    'xz-utils': ('xz',),
    'zstd': ('zstd',),
    'zip': ('zip',),
    'unzip': ('unzip',),
    'sqlite3': ('sqlite3',),
    'bedtools': ('bedtools',),
    'datamash': ('datamash',),
    'curl': ('curl',),
}
_COMMANDS_OF_THE_BASE_IMAGE = ('python3', 'bash')
# The packages the guest stage installs for a shared library and no command: pysam's wheel loads libcurl by the
# file name `libcurl.so.4`, which this package has it under. The stage's check that pysam opens an address is what
# the build holds the package to.
_LIBRARY_PACKAGES = ('libcurl4',)
# How a reader built on htslib words a failure to open: under an address whose scheme it has no reader for, and
# under an HTTP address on which nothing listens.
_NO_READER_FOR_THE_SCHEME = 'Protocol not supported'
_NOTHING_LISTENS = 'Connection refused'
_ADDRESS_WHERE_NOTHING_LISTENS = re.compile(r'http://127\.0\.0\.1:1/[\w.-]+')
# The SQL engine, and the extension it reads a file at an HTTP address with: the stages that fetch the extension's
# file, one for each architecture the image is built for, and where the file comes from.
_SQL_ENGINE = 'duckdb'
_EXTENSION_STAGE = 'httpfs'
_EXTENSION_FILE = 'httpfs.duckdb_extension'
_EXTENSION_REPOSITORY = 'https://extensions.duckdb.org'
_IMAGE_ARCHITECTURES = ('amd64', 'arm64')
_EXTENSION_FETCH = re.compile(r'--checksum=sha256:(?P<checksum>[0-9a-f]{64})[ \t]+(?P<url>\S+)[ \t]+(?P<landing>\S+)')
# The workflow that runs the tests, and the architecture of its runners.
_TESTS_WORKFLOW = _REPO_ROOT / '.github' / 'workflows' / 'tests.yml'
_CI_ARCHITECTURE = 'amd64'
# The ripgrep configs the worker points a launch at, each by its guest path, to the file in the repo it ships from.
_RIPGREP_CONFIGS: Mapping[str, pathlib.Path] = {
    worker._GUEST_RIPGREP_CONFIG: _GUEST_SDK / 'ripgreprc',
    worker._GUEST_GREP_TOOL_RIPGREP_CONFIG: _GUEST_SDK / 'ripgreprc-grep-tool',
}
# How the runtime stage runs the build's check on the guest root.
_BUILD_CHECK = ('python', '-m', guest_links.__name__)
_COPY = re.compile(r'^[ \t]*(?i:COPY|ADD)[ \t]+(?P<argv>.+)$', re.MULTILINE)
_SYSTEM_IDENTITY = re.compile(r"git config --system user\.(name|email) '([^']*)'")
_RUN = re.compile(r'^[ \t]*(?i:RUN)[ \t]+(?P<argv>.+)$', re.MULTILINE)
_FROM = re.compile(r'^[ \t]*(?i:FROM)[ \t]+\S+(?:[ \t]+(?i:AS)[ \t]+(?P<stage>\S+))?[ \t]*$', re.MULTILINE)


def _canonical(distribution: str) -> str:
    """A distribution name in the form the lock keys on (PEP 503)."""
    return re.sub(r'[-_.]+', '-', distribution).lower()


def _instructions() -> str:
    """The Dockerfile as one line per instruction: comment lines dropped, line continuations folded."""
    body = re.sub(r'^[ \t]*#[^\n]*\n', '', _DOCKERFILE.read_text('utf-8'), flags=re.MULTILINE)
    return re.sub(r'\\[ \t]*\r?\n[ \t]*', ' ', body)


def _stage(name: str) -> str:
    """The body of the named stage: the instructions between its FROM and the next."""
    instructions = _instructions()
    stages = list(_FROM.finditer(instructions))
    # A FROM the pattern does not match would not end the preceding stage, so the next stage's COPYs would
    # read as guest-bound — extra landings, which satisfy imports the guest does not ship.
    declared = re.findall(r'^[ \t]*(?i:FROM)[ \t]', instructions, re.MULTILINE)
    assert len(stages) == len(declared), 'the Dockerfile has a FROM the stage scan does not parse'
    bodies = [
        instructions[stage.end() : len(instructions) if following is None else following.start()]
        for stage, following in itertools.zip_longest(stages, stages[1:])
        if stage['stage'] == name
    ]
    assert len(bodies) == 1, f'the Dockerfile does not declare exactly one `{name}` stage'
    return bodies[0]


def _guest_stage() -> str:
    """The body of the stage that assembles the rootfs."""
    return _stage(_GUEST_STAGE)


def _carried(path: pathlib.Path, destination: str) -> dict[str, pathlib.Path]:
    """What one resolved COPY source lands: guest-side path → repo path, one entry per file.

    Args:
        path: A path in the build context (the repo root) a COPY source resolves to.
        destination: The COPY destination; a trailing `/` means a directory.
    """
    if path.is_dir():  # a directory source lands as its contents, under the destination
        return {
            f'{destination.rstrip("/")}/{found.relative_to(path).as_posix()}': found
            for found in path.rglob('*')
            if found.is_file()
        }
    return {destination + path.name if destination.endswith('/') else destination: path}


def _landings(source: str, destination: str) -> dict[str, pathlib.Path]:
    """Where a COPY source lands: guest-side path → repo path, one entry per file.

    A glob is expanded against the checkout, which is what the build expands it against — nothing is withheld
    from the build context — and every match lands as a literal source of its own would. A match that is a
    directory lands as its contents, so a glob reaching one carries everything under it.
    """
    if any(character in source for character in _GLOB_CHARACTERS):
        matched = sorted(_REPO_ROOT.glob(source))
        assert matched, f'the Dockerfile copies {source}, which matches nothing in the repo'
        return {landing: path for match in matched for landing, path in _carried(match, destination).items()}
    path = _REPO_ROOT / source
    assert path.exists(), f'the Dockerfile copies {source}, which is not a path in the repo'
    return _carried(path, destination)


def _guest_rootfs() -> dict[str, pathlib.Path]:
    """Every file the guest stage copies in: guest-side path → repo path.

    The stage's whole filesystem is bound in as the guest's world, so a COPY ships wherever it lands, not only
    under site-packages.
    """
    carried: dict[str, pathlib.Path] = {}
    for copy in _COPY.finditer(_guest_stage()):
        tokens = copy['argv'].split()
        *sources, destination = [token for token in tokens if not token.startswith('--')]
        # `--from` sources name another stage's filesystem, so they resolve against no path in the repo.
        assert not any(token.startswith('--from=') for token in tokens), f'guest COPY from a stage: {copy["argv"]}'
        assert len(sources) == 1 or destination.endswith('/'), (
            f'COPY {copy["argv"]} carries several sources to a destination that is not a directory'
        )
        for source in sources:
            carried.update(_landings(source, destination))
    return carried


def _guest_modules() -> dict[str, pathlib.Path]:
    """The Python modules the guest can import: import path under site-packages → repo path."""
    return {
        landing.split(_SITE_PACKAGES, 1)[1]: path
        for landing, path in _guest_rootfs().items()
        if _SITE_PACKAGES in landing and landing.endswith('.py')
    }


def _imported_module(package: str, name: str) -> str:
    """What `from <package> import <name>` needs: the submodule or subpackage if there is one, else the package.

    Which of the three it is cannot be read off the statement, so it is decided against the repo — the same
    source the COPY paths are resolved against. Falling back to the package is only right for a symbol: for a
    module or a subpackage it would be satisfied by the parent's landing, which passes over a rootfs that
    breaks. A package the repo does not hold (`themis.agent`, which the guest assembles rather than copies) is
    refused rather than answered: the fallback would be satisfied by a sibling's own landing.
    """
    directory = _REPO_ROOT / package.replace('.', '/')
    assert directory.is_dir(), f'`from {package} import {name}` names a package the repo does not hold'
    if (directory / f'{name}.py').is_file() or (directory / name).is_dir():
        return f'{package}.{name}'
    return package


def _relative_import(module: pathlib.Path, landing: str, node: ast.ImportFrom) -> set[str]:
    """What a relative import inside `module` needs, named by where the guest puts it.

    A relative import resolves against the *landing* path, not the repo path, and the guest renames as it copies —
    `guest/services.py` lands as `themis/agent/services.py`. So the module-or-symbol question is settled against
    the repo, where the sibling actually is, and the answer is then stated in the landing's package. Refusing
    relative imports outright would be the weaker check: it contributes no requirement, and the closure would pass
    over a guest that ships one of two siblings.
    """
    directory = module.parent
    package = landing.rsplit('/', 1)[0].replace('/', '.')
    for _ in range(node.level - 1):
        directory = directory.parent
        package = package.rsplit('.', 1)[0]
    if node.module is not None:
        directory = directory / node.module.replace('.', '/')
        package = f'{package}.{node.module}'
    return {
        f'{package}.{alias.name}'
        # A name that is neither module nor subpackage is a symbol, satisfied by its package landing.
        if (directory / f'{alias.name}.py').is_file() or (directory / alias.name).is_dir()
        else package
        for alias in node.names
    }


def _first_party_imports(module: pathlib.Path, landing: str) -> set[str]:
    """Every first-party module `module` imports, dotted and named by where the guest puts it."""
    required: set[str] = set()
    for node in ast.walk(ast.parse(module.read_text('utf-8'))):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                required.update(_relative_import(module, landing, node))
            elif node.module is not None and (node.module == 'themis' or node.module.startswith('themis.')):
                required.update(_imported_module(node.module, alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            required.update(alias.name for alias in node.names if alias.name.split('.')[0] == 'themis')
    return required


def _resolves(dotted: str, landings: frozenset[str]) -> bool:
    """Whether the guest ships the named module — as a file, or as a package with anything under it.

    A directory counts without an `__init__`: the packages here are namespace packages, so requiring one
    would report a package the guest ships as unshipped.
    """
    path = dotted.replace('.', '/')
    return (
        f'{path}.py' in landings
        or f'{path}/__init__.py' in landings
        or any(landing.startswith(f'{path}/') for landing in landings)
    )


def test_the_guest_ships_what_its_modules_import() -> None:
    guest = _guest_modules()
    landings = frozenset(guest)
    required = {landing: _first_party_imports(source, landing) for landing, source in sorted(guest.items())}
    # Both guards rule out a vacuous pass: nothing shipped, or nothing importing, satisfies the closure trivially.
    assert landings, 'no modules parsed out of the guest COPY instructions'
    assert any(required.values()), 'no guest module parsed as importing themis'
    for landing, imports in required.items():
        unresolved = sorted(name for name in imports if not _resolves(name, landings))
        assert not unresolved, f'{landing} imports {unresolved}, which the guest rootfs does not ship'


def test_the_guest_ships_a_stub_for_every_agent_exposed_service() -> None:
    """An exposed service whose stub the COPY set misses is an rpc nothing in the sandbox can dial.

    The rootfs is the guest's whole first-party world, so the failure is an `ImportError` a session away from any
    test that runs here. Import-closedness is the other property and does not imply this one: a rootfs that ships
    no stub at all is closed. The exposed set is read from the generated allowlist, so marking an rpc and
    forgetting the COPY fails here rather than in a session.
    """
    landings = frozenset(_guest_modules())
    packages = {method.split('/')[1].rsplit('.', 1)[0] for method in _generated.GUEST_METHODS}
    assert packages, 'no services parsed out of the generated allowlist'
    required = {f'{package.replace(".", "/")}_pb2{suffix}.py' for package in packages for suffix in ('', '_grpc')}
    assert not sorted(required - landings), f'agent-exposed stubs the guest rootfs does not ship: {required - landings}'


def test_the_guest_ships_no_test_suite() -> None:
    """Nothing under a `tests` directory reaches the guest, however the COPY set grows.

    `themis/svcv4/tests` is the case that decides it: transcribed evaluation corpus, naming the reference-set
    variants and the class each should reach, inside a package the guest stage copies from. A run classifying one
    of those variants would be reading its own answer key. Name the package directory rather than its modules and
    it lands.
    """
    rootfs = _guest_rootfs()
    assert rootfs, 'no files parsed out of the guest COPY instructions'
    shipped = sorted(
        str(source.relative_to(_REPO_ROOT))
        for source in rootfs.values()
        if _TESTS in source.relative_to(_REPO_ROOT).parts
    )
    assert not shipped, f'the guest rootfs ships a test suite: {shipped}'


@pytest.mark.parametrize('library', _LIBRARIES, ids=[library.name for library in _LIBRARIES])
def test_the_guest_ships_every_library_file_outside_its_tests(library: pathlib.Path) -> None:
    """A library's data files are as load-bearing as its modules, and a COPY naming modules alone drops them.

    `predictor_policy.json` and the GenCC framework file are read at runtime beside svcv4's code; a subpackage
    or data file added to either library later lands nowhere unless a COPY names it. The complement of the
    no-test-suite property: together they say the guest ships each library whole, minus exactly its tests.
    """
    shipped = set(_guest_rootfs().values())
    files = {
        path
        for path in library.rglob('*')
        if path.is_file() and _PYCACHE not in path.parts and _TESTS not in path.relative_to(library).parts
    }
    assert files, f'no files found under {library.name}'
    missing = sorted(str(path.relative_to(_REPO_ROOT)) for path in files - shipped)
    assert not missing, f'{library.name} files the guest rootfs does not ship: {missing}'


def test_the_guest_ships_every_guest_sdk_module() -> None:
    """A helper written beside the others and left out of the COPY is an `ImportError` in the agent's snippet.

    The stage names each module of `guest/`, so one added there lands nowhere until a COPY names it, a session
    away from any test that imports it from the repo. Each lands under its own name, which is the name the agent
    imports it by. The package's `__init__.py` is the exception: the stage touches an empty one into place.
    """
    guest = _guest_modules()
    modules = {path for path in _GUEST_SDK.glob('*.py') if path.name != '__init__.py'}
    assert modules, 'no guest SDK modules found'
    missing = sorted(path.name for path in modules if guest.get(_AGENT_PACKAGE + path.name) != path)
    assert not missing, f'guest SDK modules the guest rootfs does not ship under {_AGENT_PACKAGE}: {missing}'


def test_the_sql_helper_imports_from_the_tree_the_guest_stage_lands(tmp_path: pathlib.Path) -> None:
    """The helper finds a family's tables through the guest layout's module, which the guest has to be able to load.

    That module reads the kinds of file set off the sample metadata stub, and the guest's stub is the cut one. The
    import closure holds the stage to shipping both by name. Whether the layout's module loads against the cut
    stub shows only where the two meet, so the stage's Python tree is laid out here as the stage lands it and the
    helper is imported from it, in a process whose first-party code is that tree alone.
    """
    for landing, source in _guest_modules().items():
        landed = tmp_path / landing
        landed.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, landed)
    touched = [
        word.split(_SITE_PACKAGES, 1)[1] for argv in _guest_commands() if argv[:1] == ['touch'] for word in argv[1:]
    ]
    assert touched, 'the guest stage touches no package into place'
    for package_init in touched:
        (tmp_path / package_init).touch()
    imported = subprocess.run(
        [sys.executable, '-c', 'from themis.agent import sql; print(sql.guest_paths.ROOT, sql.guest_paths.__file__)'],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert imported.returncode == 0, imported.stderr
    root, layout_module = imported.stdout.split()
    assert root == '/data'
    assert pathlib.Path(layout_module).is_relative_to(tmp_path.resolve())


def test_the_guest_ships_the_contract_tree_and_no_other_stub_or_source() -> None:
    """Every service stub and every `.proto` the guest holds comes from the generated guest contract tree, whole.

    A stub copied from the full tree instead would offer the rpcs the hatch refuses; a source copied from
    `schema/proto` would describe them. So every service stub, and every module under a package the tree provides,
    resolves to a file under the tree's `python/`; the sources under the model's proto root are exactly the tree's
    `proto/`, each at its own path, and nothing else lands there. A library's own message module elsewhere
    (`themis/svcv4/models`, say) is that library's to ship.
    """
    python = _GUEST_CONTRACT / 'python'
    packages = {found.relative_to(python).parent.as_posix() for found in python.rglob('*.py')}
    assert packages, 'the guest contract tree holds no stubs — regen has not written it'
    astray = {
        landing: str(source)
        for landing, source in _guest_modules().items()
        if (landing.endswith('_pb2_grpc.py') or pathlib.PurePosixPath(landing).parent.as_posix() in packages)
        and not source.is_relative_to(python)
    }
    assert not astray, f'stubs shipped from outside the guest contract tree: {astray}'
    sources = {
        landing.removeprefix(_PROTO_ROOT): source
        for landing, source in _guest_rootfs().items()
        if landing.startswith(_PROTO_ROOT)
    }
    proto = _GUEST_CONTRACT / 'proto'
    tree = {path.relative_to(proto).as_posix(): path for path in proto.rglob('*') if path.is_file()}
    assert tree, 'the guest contract tree holds no sources — regen has not written it'
    assert sources == tree, f'the proto root holds {sorted(sources)}, the tree holds {sorted(tree)}'


def test_every_authored_message_stub_from_the_main_tree_is_one_the_cut_keeps_types_for() -> None:
    """A message stub the guest takes from the main tree names types its descriptor resolves in the guest tree.

    The cut keeps those types only for the trees `guest_contract.SHIPPED_WHOLE` lists, so an authored stub landed
    from anywhere else would import into a pool missing a type it names, which no import check by module name sees.
    """
    python = _GUEST_CONTRACT / 'python'
    astray = sorted(
        landing
        for landing, source in _guest_modules().items()
        if landing.startswith(f'{_PROJECT}/')
        and landing.endswith('_pb2.py')
        and not source.is_relative_to(python)
        and not landing.startswith(guest_contract.SHIPPED_WHOLE)
    )
    assert not astray, f'message stubs shipped from the main tree outside {guest_contract.SHIPPED_WHOLE}: {astray}'


def _locked_guest_distributions() -> set[str]:
    """Every distribution the `guest` dependency group resolves to, transitives included.

    The stage installs the group's *exported* set, so a direct-dependency list would report a module satisfied
    only through a transitive as unshipped. Read from the lock rather than resolved here: the lock is what the
    build installs from.
    """
    lock = tomllib.loads((_REPO_ROOT / 'uv.lock').read_text('utf-8'))
    packages = {package['name']: package for package in lock['package']}
    root = packages[_PROJECT]
    frontier = [entry['name'] for entry in root['metadata']['requires-dev'][_GUEST_STAGE]]
    closure: set[str] = set()
    while frontier:
        name = frontier.pop()
        if name in closure:
            continue
        closure.add(name)
        frontier += [entry['name'] for entry in packages.get(name, {}).get('dependencies', [])]
    return closure


def _third_party_roots(module: pathlib.Path) -> set[str]:
    """The top-level name of every non-stdlib, non-first-party module `module` imports."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(module.read_text('utf-8'))):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            roots.add(node.module.split('.')[0])
        elif isinstance(node, ast.Import):
            roots.update(alias.name.split('.')[0] for alias in node.names)
    return {root for root in roots if root != 'themis' and root not in sys.stdlib_module_names}


def _in_the_group(root: str, providers: Mapping[str, list[str]], locked: set[str]) -> bool:
    """Whether a distribution that provides the top-level module `root` is among `locked`.

    Args:
        root: The top-level name of a third-party module.
        providers: Each top-level name's distributions among those installed here, which need not be every
            distribution of the lock: a name with none is taken for the name of its distribution.
        locked: The canonical names of a group's distributions.
    """
    return any(_canonical(name) in locked for name in providers.get(root) or [root])


def test_the_guest_ships_the_distributions_its_modules_import() -> None:
    """A shipped module's third-party imports have to be in the guest's own dependency group.

    The rootfs installs that group and nothing else, so an import reaching past it fails at module load inside
    the sandbox — where no test runs. `themis/rpc/clinvar_pb2.py` is the case that decides it: it imports the
    upstream ClinVar record schema from a published wheel, which the group has to carry for the same reason the
    Dockerfile has to copy the stub.

    A namespace package's top-level name maps to several distributions (`google` to protobuf among many), so a
    module counts as satisfied when any distribution providing its top-level name is in the group. The mapping
    comes from what is installed here, which need not carry every group; a name that resolves to nothing
    installed falls back to matching the group's own names, so a distribution absent locally is not read as one
    the group fails to carry. A top-level name the rootfs ships itself — `buf`, the buf.validate stub the payload
    stubs import, which the `protovalidate` wheel expects its consumer to generate — needs no distribution.
    """
    providers = importlib.metadata.packages_distributions()
    locked = _locked_guest_distributions()
    landings = frozenset(_guest_modules())

    def satisfied(root: str) -> bool:
        return _resolves(root, landings) or _in_the_group(root, providers, locked)

    unsatisfied = {
        landing: sorted(root for root in _third_party_roots(source) if not satisfied(root))
        for landing, source in sorted(_guest_modules().items())
    }
    assert any(_third_party_roots(source) for source in _guest_modules().values()), 'no third-party import parsed'
    missing = {landing: roots for landing, roots in unsatisfied.items() if roots}
    assert not missing, f'guest modules import distributions the `guest` group does not carry: {missing}'


def _guest_commands() -> list[list[str]]:
    """Every command the guest stage's RUN instructions run, as its arguments: `&&` chains split, mounts dropped."""
    commands: list[list[str]] = []
    for run in _RUN.finditer(_guest_stage()):
        for command in run['argv'].split('&&'):
            argv = [word for word in shlex.split(command) if not word.startswith('--mount=')]
            commands.append(argv)
    return commands


def _apt_installed() -> set[str]:
    """Every package the guest stage names to `apt-get install`."""
    return {
        word
        for argv in _guest_commands()
        if argv[:2] == ['apt-get', 'install']
        for word in argv[2:]
        if not word.startswith('-')
    }


def test_the_guest_ships_the_library_a_familys_reads_and_calls_are_read_with() -> None:
    """The agent reads a family's CRAMs and VCFs in code, so the import has to resolve inside the sandbox.

    The rootfs installs the locked `guest` group and nothing else, and no module the stage copies imports the
    library, so the import closure above never asks for it: the group has to carry it by name. It is a compiled
    extension over a C library its wheel bundles, so the stage also loads it once at build, where a wheel that
    does not fit the image's platform fails the build and not a session.
    """
    assert _READ_LIBRARY in _locked_guest_distributions()
    loads = [
        argv for argv in _guest_commands() if argv[:2] == ['python', '-c'] and f'import {_READ_LIBRARY}' in argv[2]
    ]
    assert loads, f'the guest stage does not import {_READ_LIBRARY} at build'


@pytest.mark.parametrize('program', _READ_PROGRAMS)
def test_the_guest_stage_installs_each_command_line_reader_and_runs_it_at_build(program: str) -> None:
    """A tool the agent is told it has is on the guest's PATH, or the command fails a session away from any test.

    Each comes from a package of the distribution, installed as the agent's git is, and the stage runs each
    once: a package that left out its program, or a program whose shared libraries the install did not bring,
    fails the build.
    """
    assert program in _apt_installed(), f'the guest stage does not install {program}'
    assert [program, '--version'] in _guest_commands(), f'the guest stage does not run {program} at build'


def _address_checks() -> dict[str, list[str]]:
    """The guest stage's commands that hand a reader an address on which nothing listens, by the reader.

    Returns:
        Each such command as its words, the pipeline after the reader included.
    """
    checks: dict[str, list[str]] = {}
    for run in _RUN.finditer(_guest_stage()):
        for argv in _commands(run):
            if not any(_ADDRESS_WHERE_NOTHING_LISTENS.search(word) for word in argv):
                continue
            in_code = argv[:2] == ['python', '-c'] and f'import {_READ_LIBRARY}' in argv[2]
            checks[_READ_LIBRARY if in_code else argv[0]] = argv
    return checks


@pytest.mark.parametrize('reader', [*_READ_PROGRAMS, _READ_LIBRARY])
def test_the_guest_stage_holds_each_reader_to_opening_an_http_address(reader: str) -> None:
    """A session's files are read by HTTP, and a reader gets its HTTP part from outside its own program.

    The distribution's readers load it as a plugin of the shared htslib, and the library's wheel loads a libcurl
    that the image has to bring. A reader that runs and lacks that part passes every other check of the stage and
    fails each read of a session's file. So the stage hands each one an address on which nothing listens, and
    takes only the refused connection for an answer.
    """
    checks = _address_checks()
    assert reader in checks, f'the guest stage gives {reader} no address to open at build'
    check = checks[reader]
    assert '2>&1' in check, f'the check of {reader} does not read what it says of the failure'
    assert check[-3:] == ['grep', '-q', _NOTHING_LISTENS]


def test_the_library_words_a_refused_connection_and_a_scheme_without_a_reader_as_the_check_takes_them() -> None:
    """The stage's check tells the two failures apart by their wording, which is the library's and the system's."""
    (address,) = set(_ADDRESS_WHERE_NOTHING_LISTENS.findall(' '.join(_address_checks()[_READ_LIBRARY])))
    with pytest.raises(OSError, match=_NOTHING_LISTENS):
        pysam.AlignmentFile(address)
    with pytest.raises(OSError, match=_NO_READER_FOR_THE_SCHEME):
        pysam.AlignmentFile(address.replace('http://', 'nosuch://'))


def _locked_version(distribution: str) -> str:
    """The version of `distribution` that the lock installs."""
    lock = tomllib.loads((_REPO_ROOT / 'uv.lock').read_text('utf-8'))
    versions = [package['version'] for package in lock['package'] if package['name'] == distribution]
    assert len(versions) == 1, f'the lock does not hold exactly one version of {distribution}'
    return versions[0]


def _extension_fetch(architecture: str) -> re.Match[str]:
    """The one ADD of the stage that fetches the SQL engine's extension for `architecture`, held to a checksum."""
    adds = list(_COPY.finditer(_stage(f'{_EXTENSION_STAGE}-{architecture}')))
    assert len(adds) == 1, f'the stage for {architecture} does not fetch exactly one file'
    fetch = _EXTENSION_FETCH.fullmatch(adds[0]['argv'])
    assert fetch is not None, f'the stage for {architecture} fetches a file it holds to no SHA-256: {adds[0]["argv"]}'
    return fetch


@pytest.mark.parametrize('architecture', _IMAGE_ARCHITECTURES)
def test_the_engines_extension_is_fetched_for_the_locked_engine_and_each_architecture(architecture: str) -> None:
    """The engine refuses an extension built for another version or platform, which would fail every build.

    The engine's version is the lock's, and a bump of it there does not edit the Dockerfile. So the address each
    stage fetches from is held to the lock's version, and to the platform of the stage's architecture.
    """
    fetch = _extension_fetch(architecture)
    version = _locked_version(_SQL_ENGINE)
    assert fetch['url'] == f'{_EXTENSION_REPOSITORY}/v{version}/linux_{architecture}/{_EXTENSION_FILE}.gz'


def test_the_guest_stage_unpacks_the_engines_extension_where_the_sql_helper_loads_it_and_loads_it_at_build() -> None:
    """The helper loads the extension by a path, and a guest has only the bound part of the root and its own user.

    A path that differs from the stage's, lies outside what a launch binds, or is closed to other users fails
    `connect()` in every session with files, a session away from any test. The stage's own load of the file names
    the path through the helper, so the build fails on an engine that does not take the file from there. The
    stage loads it as root, which reads a file of any mode, so the build's check of the root is given the path
    too and fails on a file or a directory that some user cannot read.
    """
    path = str(sql.HTTPFS_EXTENSION)
    runs = [run for run in _RUN.finditer(_guest_stage()) if f'from={_EXTENSION_STAGE},' in run['argv']]
    assert len(runs) == 1, 'the guest stage does not mount the fetched extension into exactly one RUN'
    mount = next(word for word in shlex.split(runs[0]['argv']) if word.startswith('--mount='))
    options = dict(option.split('=', 1) for option in mount.removeprefix('--mount=').split(','))
    assert {_extension_fetch(architecture)['landing'] for architecture in _IMAGE_ARCHITECTURES} == {options['source']}
    commands = [[word for word in argv if not word.startswith('--mount=')] for argv in _commands(runs[0])]
    assert ['gunzip', '-c', options['target'], '>', path] in commands
    assert ['chmod', '0644', path] in commands
    loads = [argv[2] for argv in commands if argv[:2] == ['python', '-c']]
    assert len(loads) == 1, 'the guest stage does not load the extension at build'
    assert 'LOAD' in loads[0]
    assert 'sql.HTTPFS_EXTENSION' in loads[0]
    bound = _bound_from_the_rootfs(worker._build_profile(None, pathlib.Path('/requests')), _RO_BIND)
    assert any(sql.HTTPFS_EXTENSION.is_relative_to(directory) for directory in bound)
    checked = {str(file) for file in _build_check_arguments().files}
    assert path in checked, f'the build passes a root whose guest cannot read {path}'


def test_the_tests_fetch_the_extension_the_image_is_built_with() -> None:
    """The CI job that runs the SQL helper's tests reads through the file the image ships, under the same checksum."""
    fetch = _extension_fetch(_CI_ARCHITECTURE)
    workflow = _TESTS_WORKFLOW.read_text('utf-8')
    assert fetch['url'] in workflow
    assert f'{fetch["checksum"]}  ' in workflow
    assert conftest.HTTPFS_EXTENSION_ENV in workflow


def test_the_guest_stage_installs_its_distributions_against_the_locks_hashes() -> None:
    """The guest's distributions come through pip, which checks a file against a hash only when told to.

    The other stages install with `uv sync --locked`, which holds every file to the lock's hash by itself. Here the
    lock is exported for pip, so the export has to carry the hashes and pip has to require them, or a wheel that
    differs from the locked one installs unchecked.
    """
    installs = [run['argv'] for run in _RUN.finditer(_guest_stage()) if 'pip install' in run['argv']]
    assert installs, 'the guest stage installs nothing with pip'
    for install in installs:
        assert 'uv export' in install, f'a guest pip install that does not read the lock: {install}'
        assert '--no-hashes' not in install, f'the export drops the hashes of the lock: {install}'
        assert '--require-hashes' in install, f'pip is not told to require hashes: {install}'


def test_the_guest_stage_writes_the_gitconfig_the_profile_binds() -> None:
    """The guest's git reaches the hatch only with `protocol.ext.allow`, and postern binds none of the rootfs's /etc.

    So the file the guest stage writes and the file the worker's profile binds into the guest have to be the same
    one: a rename on either side leaves the agent's `git` unable to clone, a session away from any test here.
    """
    runs = [match['argv'] for match in _RUN.finditer(_guest_stage())]
    configured = [run for run in runs if 'git config --system protocol.ext.allow always' in run]
    assert configured, 'the guest stage does not allow the ext:: transport its clone runs over'
    assert any('user.name' in run and 'user.email' in run for run in configured), 'no identity for the agent'
    # The hook takes new commits and tags under this one identity only, so the agent's own must be it.
    identities = {(key, value) for run in configured for key, value in _SYSTEM_IDENTITY.findall(run)}
    expected = {('name', git_hatches.AGENT_IDENTITY.name), ('email', git_hatches.AGENT_IDENTITY.email)}
    assert identities == expected, f'the guest commits as {identities}; the hook admits {git_hatches.AGENT_IDENTITY}'
    assert any('git config --system pull.rebase true' in run for run in configured), 'a pull would merge, not rebase'
    bound = dict(worker._build_profile(None, pathlib.Path('/requests')).ro_binds)
    assert bound[worker._GUEST_ROOTFS + worker._GUEST_GITCONFIG] == worker._GUEST_GITCONFIG
    assert worker._GUEST_GITCONFIG == '/etc/gitconfig'  # where `git config --system` writes


def _bound_from_the_rootfs(profile: postern.SandboxProfile, flag: str) -> set[str]:
    """The guest paths a launch binds from the guest root under one bwrap flag, read off the arguments postern builds.

    The system directories, and which of them a launch fails without, are postern's own choice and no public name
    carries them, so the arguments are the one place the whole set can be read from.
    """
    # Private to postern: an error here after a version bump says the builder moved, and nothing about the binds.
    argv = _sandbox.build_base_argv(profile, None)
    return {
        guest
        for found, host, guest in zip(argv, argv[1:], argv[2:], strict=False)
        if found == flag and host == f'{profile.rootfs}{guest}'
    }


def _build_check() -> re.Match[str]:
    """The runtime stage's one RUN of the build's check on the guest root."""
    checks = [
        run
        for run in _RUN.finditer(_stage(_RUNTIME_STAGE))
        if tuple(shlex.split(run['argv'])[: len(_BUILD_CHECK)]) == _BUILD_CHECK
    ]
    assert len(checks) == 1, f'the runtime stage does not run `{shlex.join(_BUILD_CHECK)}` exactly once'
    return checks[0]


def _build_check_arguments() -> argparse.Namespace:
    """What the runtime stage hands the build's check, as the check's own parser reads it."""
    return guest_links.parser().parse_args(shlex.split(_build_check()['argv'])[len(_BUILD_CHECK) :])


def test_the_build_checks_the_guests_commands_against_what_a_launch_binds() -> None:
    """A command linked through a path no bind covers is `not found` in a session, and no earlier step reports it.

    `/usr/bin/awk -> /etc/alternatives/awk -> /usr/bin/gawk` is the case that decides it: every link is in the image,
    and the guest holds only the bound part of the image. So the build runs `guest_links` over the root once it has
    landed, with the launch's own root, PATH and bound paths. If the line named a bind that the profile lacks, the
    check would pass while the command dangles in the guest. If it named as skippable a bind the launch fails
    without, the check would pass a root that lacks the source, and every launch from that image would fail.
    """
    body = _stage(_RUNTIME_STAGE)
    landed = [copy for copy in _COPY.finditer(body) if copy['argv'].split() == [_FROM_GUEST, '/', worker._GUEST_ROOTFS]]
    assert len(landed) == 1, 'the runtime stage does not land the guest root at the path the profile binds from'
    check = _build_check()
    assert check.start() > landed[0].start(), 'the check runs before the guest root it reads has landed'
    args = _build_check_arguments()
    profile = worker._build_profile(None, pathlib.Path('/requests'))
    assert args.root == profile.rootfs
    assert ':'.join(str(directory) for directory in args.path) == profile.env['PATH']
    required = _bound_from_the_rootfs(profile, _RO_BIND)
    assert {str(bound) for bound in args.required} == required
    assert {str(bound) for bound in args.if_present} == _bound_from_the_rootfs(profile, _RO_BIND_TRY)
    under_the_root = {guest for host, guest in profile.required_ro_binds if host == f'{profile.rootfs}{guest}'}
    assert under_the_root <= required, 'the bwrap arguments read here lack a bind the profile requires'


def test_the_build_checks_for_the_commands_of_every_package_the_guest_stage_installs() -> None:
    """A package that leaves the guest stage takes its commands out of the guest, and no link is left to dangle.

    The build's check finds such a command only when it is told to look for it, so the commands on its line and the
    packages of the guest stage have to change together. `_COMMANDS_OF_PACKAGE` states which package brings which
    command, and both lists are held to it: the stage installs exactly the packages stated there, and the check is
    given exactly their commands and the base image's. A package added with no command to look for fails here, and
    so does a command that the check is no longer given. A package that is there for a shared library has no
    command, and is stated apart (`_LIBRARY_PACKAGES`).
    """
    assert set(_LIBRARY_PACKAGES) <= _apt_installed(), 'the guest stage does not install a library package stated'
    installed = _apt_installed() - set(_LIBRARY_PACKAGES)
    assert installed == set(_COMMANDS_OF_PACKAGE), 'the packages the guest stage installs are not the ones stated'
    without_a_command = [package for package, commands in _COMMANDS_OF_PACKAGE.items() if not commands]
    assert not without_a_command, f'packages with no command for the check to look for: {without_a_command}'
    stated = {command for commands in _COMMANDS_OF_PACKAGE.values() for command in commands}
    looked_for = {str(command) for command in _build_check_arguments().commands}
    assert looked_for == stated | set(_COMMANDS_OF_THE_BASE_IMAGE), 'the check is not given the commands stated'


def test_a_launch_points_ripgrep_at_a_config_the_guest_stage_lands() -> None:
    """Pointed at a path that leads to no file it can read, ripgrep warns and searches without its config.

    The guest's `grep` file tool would then pass over hidden files and the files git ignores, and no call would
    report an error. So for each of the two configs, the three places that state its path have to agree: the
    environment of a launch, the guest stage's COPY, and the build's check, which fails on a root where the guest
    cannot read the file. `test_serve_wiring.py` holds each of the worker's sandboxes to its config.
    """
    requests = pathlib.Path('/requests')
    grep_tool = worker._GUEST_GREP_TOOL_RIPGREP_CONFIG
    named = {
        worker._build_profile(None, requests).env[worker._RIPGREP_CONFIG_ENV],
        worker._build_profile((61000, 61000), requests).env[worker._RIPGREP_CONFIG_ENV],
        worker._build_profile(None, requests, ripgrep_config=grep_tool).env[worker._RIPGREP_CONFIG_ENV],
    }
    assert named == set(_RIPGREP_CONFIGS)
    landed = _guest_rootfs()
    checked = {str(file) for file in _build_check_arguments().files}
    for config, source in _RIPGREP_CONFIGS.items():
        assert landed.get(config) == source, f'the guest stage lands no config at {config}'
        assert config in checked, f'the build passes a root whose guest cannot read {config}'


def _ripgrep_arguments(config: pathlib.Path) -> list[str]:
    """The arguments a ripgrep config holds: its lines, less the blank ones and the comments."""
    lines = [line.strip() for line in config.read_text('utf-8').splitlines()]
    return [line for line in lines if line and not line.startswith('#')]


def test_the_grep_tools_ripgrep_config_holds_every_argument_of_the_general_one() -> None:
    """A ripgrep config cannot include another, so the `grep` tool's config repeats the general one's arguments.

    A launch that serves the file tools names the tool's config alone. The general config's arguments decide which
    files are searched, so one added there and not to the tool's would leave the `grep` tool passing over a file
    that the agent's own `rg` reads.

    The tool's config holds more than these: arguments that suit its one form of call and change what `rg` prints
    in a shell. `test_grep_with_ripgrep.py` holds the general config to printing what ripgrep prints without one.
    """
    general = _ripgrep_arguments(_RIPGREP_CONFIGS[worker._GUEST_RIPGREP_CONFIG])
    grep_tool = _ripgrep_arguments(_RIPGREP_CONFIGS[worker._GUEST_GREP_TOOL_RIPGREP_CONFIG])
    assert general, 'the general config holds no argument'
    assert set(general) <= set(grep_tool), f'the grep tool lacks {sorted(set(general) - set(grep_tool))}'


# The files ripgrep reads ignore rules from in a directory it searches. It reads the first in any tree, and the
# second only in a git repository, which a tree is to ripgrep where it holds a directory of the name below.
_RIPGREP_IGNORE_FILES = ('.ignore', '.gitignore')
_GIT_DIRECTORY = '.git'
# In its quotes: the shell replaces a bare `*` with the names in its working directory.
_IGNORE_EVERY_FILE = "'*'"


def _commands(run: re.Match[str]) -> list[list[str]]:
    """The commands of one RUN instruction, each as its arguments."""
    return [shlex.split(command) for command in run['argv'].split('&&')]


def _commands_as_written(run: re.Match[str]) -> list[str]:
    """The commands of one RUN instruction in the order of `_commands`, each as its text with single spaces.

    `_commands` drops a command's quotes, so it reads a quoted argument and a bare one as the same.
    """
    return [' '.join(command.split()) for command in run['argv'].split('&&')]


def _searched_under(argv: list[str]) -> str | None:
    """The ripgrep config a command searches under, where it is `rg` with the config named in its environment."""
    assignment = f'{worker._RIPGREP_CONFIG_ENV}='
    if len(argv) > 1 and argv[0].startswith(assignment) and argv[1] == 'rg':
        return argv[0].removeprefix(assignment)
    return None


def _copy_that_lands(guest_path: str) -> re.Match[str]:
    """The guest stage's one COPY that lands a file at `guest_path`."""
    copies: list[re.Match[str]] = []
    for copy in _COPY.finditer(_guest_stage()):
        *sources, destination = [token for token in copy['argv'].split() if not token.startswith('--')]
        if any(guest_path in _landings(source, destination) for source in sources):
            copies.append(copy)
    assert len(copies) == 1, f'the guest stage does not land {guest_path} exactly once'
    return copies[0]


@pytest.mark.parametrize('config', _RIPGREP_CONFIGS)
def test_the_guest_stage_searches_under_each_ripgrep_config_for_a_match_ripgrep_finds_only_with_it(config: str) -> None:
    """A config the installed ripgrep rejects, or does not find, fails the image build and not a session's search.

    `rg --version` exits 0 under a config that holds an argument ripgrep does not take, so it shows nothing. A
    search does: ripgrep exits 2 on such an argument. Pointed at no file it can read, ripgrep searches by its
    defaults, which pass over a hidden file and over a file that an ignore rule covers, and both configs make it
    read each. So the stage searches under each config a tree whose every match lies in a hidden directory, with
    ignore rules at the tree's root that cover every file, where finding nothing exits 1. A tree with only the
    hidden directory would pass a config that reads hidden files and still obeys ignore rules.

    ripgrep reads such rules from two files, and has an argument that turns off each alone. So the tree holds the
    rule in both, and the `.git` directory without which ripgrep does not read the second. The rule is read from
    the Dockerfile's own text, quotes included: without them the shell writes the names in its working directory
    to the file in place of the rule.

    The search runs once the packages are installed and the config has landed, and the stage removes the tree,
    since its whole file system becomes the guest's.
    """
    stage_runs = list(_RUN.finditer(_guest_stage()))
    proofs = [run for run in stage_runs if config in map(_searched_under, _commands(run))]
    assert len(proofs) == 1, f'the guest stage does not search under {config} in exactly one RUN'
    (proof,) = proofs
    installs = [run for run in stage_runs if ['apt-get', 'install'] in (argv[:2] for argv in _commands(run))]
    assert installs, 'no package install parsed out of the guest stage'
    assert all(proof.start() > install.start() for install in installs), 'the search runs before ripgrep is installed'
    assert proof.start() > _copy_that_lands(config).start(), f'the search runs before {config} has landed'
    commands = _commands(proof)
    (search,) = (argv for argv in commands if _searched_under(argv) == config)
    *options, separator, tree = search[2:]
    assert separator == '--', f'the search names no tree after `--`: {search}'
    pattern = options[options.index('-e') + 1]
    written = [argv[3] for argv in commands if argv[:3] == ['echo', pattern, '>']]
    assert written, f'the RUN writes no match for {pattern!r} before it searches'
    for file in written:
        inside = pathlib.PurePosixPath(file).relative_to(tree).parent.parts
        assert any(part.startswith('.') for part in inside), f'{file} is found by a config that reads no hidden file'
    as_written = _commands_as_written(proof)
    rules = [f'echo {_IGNORE_EVERY_FILE} > {tree}/{name}' for name in _RIPGREP_IGNORE_FILES]
    unwritten = [rule for rule in rules if rule not in as_written]
    assert not unwritten, f'{written} are found by a config that obeys an ignore file: the RUN lacks {unwritten}'
    repository = f'{tree}/{_GIT_DIRECTORY}'
    made = [index for index, argv in enumerate(commands) if argv[0] == 'mkdir' and repository in argv]
    assert made, f'the RUN makes no {repository}, so ripgrep reads no {_RIPGREP_IGNORE_FILES[1]} in the tree'
    matches = [index for index, argv in enumerate(commands) if argv[:3] == ['echo', pattern, '>']]
    prepared = [*made, *matches, *(as_written.index(rule) for rule in rules)]
    assert commands.index(search) > max(prepared), 'the search runs before its tree is whole'
    assert ['rm', '-r', tree] in commands[commands.index(search) :], f'{tree} is left in the guest root'


def test_the_worker_launches_the_file_tool_entry_point_where_the_guest_stage_lands_it() -> None:
    """Every file-tool call fails, a session away from any other test, if the path the worker runs is not shipped."""
    _python, _isolated, entry_point, *_arguments = worker._GUEST_FILE_TOOL
    assert _guest_rootfs().get(entry_point) == pathlib.Path(file_tool.__file__)


def test_the_worker_launches_the_shell_shim_where_the_guest_stage_lands_it() -> None:
    """Every `shell` call fails, a session away from any other test, if the path the worker runs is not shipped."""
    *interpreter, shim = worker._GUEST_SHELL
    assert _guest_rootfs().get(shim) == pathlib.Path(shell.__file__)
    # Isolated, so that nothing in /workspace is on the import path of the program that runs the command.
    assert '-I' in interpreter


def test_the_guest_stage_runs_the_shell_the_shim_runs_commands_under() -> None:
    """The shim names its shell by path, so a rootfs without one there has to fail the build, not the first call."""
    runs = [shlex.split(match['argv']) for match in _RUN.finditer(_guest_stage())]
    assert any(run[0] == shell.SHELL for run in runs), f'the guest stage never runs {shell.SHELL}'


def test_the_host_stand_in_configures_git_as_the_guest_stage_does() -> None:
    """The host stand-in for the guest's git passes the guest's system gitconfig as `-c` pairs, setting for setting.

    The push tests run the agent's git through the stand-in, so a setting the guest stage adds and the stand-in lacks
    passes them and fails a session: a pull that merges in the tests and rebases in the guest, say.
    """
    written: dict[str, str] = {}
    for run in _RUN.finditer(_guest_stage()):
        for command in run['argv'].split('&&'):
            argv = shlex.split(command)
            if argv[:3] == ['git', 'config', '--system']:
                key, value = argv[3:]
                written[key] = value
    assert written, 'the guest stage writes no system gitconfig'
    flags, settings = fakes.GIT_CONFIG[0::2], fakes.GIT_CONFIG[1::2]
    assert set(flags) == {'-c'}
    assert dict(setting.split('=', 1) for setting in settings) == written
