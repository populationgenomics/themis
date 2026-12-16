"""Everything a skill tells the agent to import, open or run is something the guest has.

A skill names modules, files and commands as it names rpcs, and the same nothing holds those names to the guest: a
module the guest stage does not land, a contract file at another path, or a command the image lacks, each fails in a
session and in no test. What the guest has is read off the guest stage of the worker's Dockerfile, as
`test_guest_rootfs` reads it, so a name passes only where the stage lands what it names.

Three kinds of name are held. A Python import, in a snippet or in a code span, has to resolve to a module the stage
lands, or for a third-party module to a distribution of the locked `guest` group, which is all the stage installs.
A module that a sentence names as the one a keyword argument is passed in, as in "`reference_filename=` in `pysam`",
is held as an import of it. An attribute read off an imported module of the guest's own has to be a name that module
defines. An absolute path under `/usr/` has to be a file the stage lands, and one under `/skills/` a file of a
skill. A command, which is a code span or a line of a shell block that opens with a word and goes on with an option
or a path, has to be a program the guest's image carries, and the module it runs with `python3 -m` one the stage
lands. A program that a sentence says is on the PATH, which is each code span of one word in that sentence, has to be
one too. A path under `/workspace` is made when a session runs, and nothing here can hold it.

A file of a session is in no file system of the guest. A text names one by its address: the port of the guest's
loopback that the file channel is served on, followed by the file's name. So every address is held to the channel's
constant, and the name after it to what the file channel serves: a guest path of the layout's grammar, one of the
reference genome's two names, one of the three names of the PanelApp Australia snapshot, or the channel's own name
for its list. A text may name the snapshot's directory once and its files by their bare names after it, and then
those bare names are held to the snapshot's, as the views it names are held to the ones the SQL helper makes and a
column to the table's declaration. A bare path under `/data` or under the reference data's root names a file that
is not there, so no text has one.

The SpliceAI2 score table is named by its views and its columns. A view of its schema that any text names has to
be one the SQL helper makes. The skill that says what the tables hold names columns, effects and the fields of the
rpc's message bare, so every code span of it that is one lower-case name has to be a view, a column or an effect
of the table's contract, a field of `SpliceAi2Site`, or a chromosome the table has a file for.

The agent's system text and the declarations of its tools are read by the same model. The system text is held as a
skill's text is, and a path that it names is held outside a code span as well. A module that a description in the
tools' declarations names is held too. So is every figure in seconds that the system text or such a description
states: each is a bound the code sets. An address is held wherever the model reads one, a description included.

The module docstring of a helper in `themis.agent` is read by the same model as well. A path that one names is held
as a skill's is, so a docstring that names a skill's file fails here once the skill has no such file.
"""

from __future__ import annotations

import ast
import importlib.metadata
import json
import pathlib
import re
import sys
import textwrap
from collections.abc import Iterable, Iterator

import pytest

from themis.family_data import guest_paths
from themis.reference_data import panelapp_australia_snapshot, spliceai2_scores
from themis.rpc import splice_pb2
from themis.services.evidence.gene_disease.refresh.panelapp_australia import tables as snapshot_tables
from themis.services.sandbox_worker import file_channel, reference_data, reference_genome, tool, tool_declarations
from themis.services.sandbox_worker.guest import channel, sql
from themis.services.sandbox_worker.tests import skill_markdown, test_guest_rootfs

_SITE_PACKAGES = '/usr/local/lib/python3.13/site-packages/'
_SKILLS_IN_THE_GUEST = '/skills/'
_IMPORT_IN_A_SPAN = re.compile(r'\b(?:from\s+([\w.]+)\s+import\s+([\w, ]+)|import\s+([\w.]+))')
# A keyword argument and the module it is passed in: "`reference_filename=` in `pysam`".
_ARGUMENT_IN_A_MODULE = re.compile(r'`\w+=`\s+in\s+`([a-z_][\w.]*)`')
_SECONDS = re.compile(r'\b(\d+(?:\.\d+)?) (?:s|seconds?)\b')
_DOTTED = re.compile(r'^(themis(?:\.[a-z_][a-z_0-9]*)+)(?:\(\))?$')
_PATH_START = r'(?<![\w.<>-])'
_PATH_REST = r"/[^\s'\"`),;\]]*"
_PATH = re.compile(rf'{_PATH_START}(/(?:usr|workspace|skills){_PATH_REST})')
_COMMAND = re.compile(r'^([a-z][a-z0-9]*)\s+(?:-{1,2}[A-Za-z]|/|[a-z]+\s+-{1,2}[A-Za-z])')
_SAYS_ON_THE_PATH = re.compile(r'\bon the PATH\b')
_ONE_WORD = re.compile(r'[a-z][a-z0-9]*')
_RUNS_A_MODULE = re.compile(r'^python3\s+-m\s+([\w.]+)')
_APT_INSTALL = re.compile(r'apt-get install -y --no-install-recommends ([^\\&]+)')
_SHELL = frozenset({'sh', 'bash', 'shell'})
_GUEST_CONTRACT = skill_markdown.REPO_ROOT / 'themis' / 'services' / 'sandbox_worker' / 'guest_contract'
_MESSAGE_MODULE = '_pb2.py'
_DECLARED_IN_A_PROTO = re.compile(r'^(?:message|enum) (\w+)', re.MULTILINE)
# What the guest's base image, a Python image on a Debian userland, carries without the stage installing it.
_IN_THE_BASE_IMAGE = frozenset({'python3', 'cat'})
_SKILL_IDS = [skill.name for skill in skill_markdown.SKILLS]
_MODULE_IN_PROSE = re.compile(r'\bthemis(?:\.[a-z_][a-z_0-9]*)+')
# An HTTP address on a numbered port: its base, and the name after the base where it has one.
_ADDRESS = re.compile(rf'(http://[\w.-]+:\d+)({_PATH_REST})?')
# What a text writes where a session's own id stands in a name: `<family_id>`.
_PLACEHOLDER = re.compile(r'<\w+>')
# The directory of the PanelApp Australia snapshot as an address names it, before the bare names of its files.
_SNAPSHOT_DIRECTORY = f'{panelapp_australia_snapshot.GUEST_DIRECTORY}/'
_SNAPSHOT_COLUMNS = {
    table.name: {column.name for column in table.columns} for table in (snapshot_tables.PANELS, snapshot_tables.ENTRIES)
}
# A view of the snapshot, or a column of one of its tables: `panelapp_australia.entries`, `entries.evaluations`.
_OF_THE_SNAPSHOT = re.compile(
    rf'({re.escape(sql.PANELAPP_AUSTRALIA_SCHEMA)}|{"|".join(panelapp_australia_snapshot.TABLES)})\.(\w+)'
)
# The skill that says what the tables of the SpliceAI2 score table hold.
_SCORE_TABLE_SKILL = skill_markdown.SKILLS_DIR / 'reading-spliceai2-scores'
_SCORE_TABLE_VIEWS = frozenset({*(table.name for table in spliceai2_scores.SCORE_TABLES), spliceai2_scores.GENES})
# A view of the score table's schema, wherever a text names one: `spliceai2.snvs`.
_OF_THE_SCORE_TABLE = re.compile(rf'\b{re.escape(sql.SPLICEAI2_SCHEMA)}\.(\w+)')
_LOWER_CASE_NAME = re.compile(r'[a-z][a-z0-9_]*')
_DECIMAL_FIGURE = re.compile(r'(?<![\w.])\d+\.\d+(?![\w.]*\d)')
_SITE_FIELDS_OF_THE_RPC = frozenset(splice_pb2.SpliceAi2Site.DESCRIPTOR.fields_by_name)


def _rootfs() -> dict[str, pathlib.Path]:
    return test_guest_rootfs._guest_rootfs()


def _source(module: str) -> pathlib.Path | None:
    """The repo file the guest imports `module` from, or None where the stage lands no such module."""
    landings = _rootfs()
    stem = _SITE_PACKAGES + module.replace('.', '/')
    return landings.get(f'{stem}.py') or landings.get(f'{stem}/__init__.py')


def _is_a_package(module: str) -> bool:
    stem = _SITE_PACKAGES + module.replace('.', '/') + '/'
    return any(landing.startswith(stem) for landing in _rootfs())


def _defined(source: pathlib.Path) -> set[str]:
    """The names a module defines at its top level.

    A generated message module builds its names from a descriptor when it is imported, so they are read from its
    stub, and where the guest's contract tree ships none, from the messages and enums of the `.proto` it was
    generated from.
    """
    stub = source.with_suffix('.pyi')
    contract_python = _GUEST_CONTRACT / 'python'
    if not stub.is_file() and source.name.endswith(_MESSAGE_MODULE) and source.is_relative_to(contract_python):
        relative = source.relative_to(contract_python).as_posix().removesuffix(_MESSAGE_MODULE)
        return set(_DECLARED_IN_A_PROTO.findall((_GUEST_CONTRACT / 'proto' / f'{relative}.proto').read_text('utf-8')))
    tree = ast.parse((stub if stub.is_file() else source).read_text('utf-8'))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            names.update((alias.asname or alias.name).split('.')[0] for alias in node.names)
    return names


def _installed_in_the_guest(root: str) -> bool:
    """Whether the locked `guest` group carries a distribution of the top-level module `root`."""
    return test_guest_rootfs._in_the_group(
        root, importlib.metadata.packages_distributions(), test_guest_rootfs._locked_guest_distributions()
    )


def _unresolved(package: str, name: str | None) -> str | None:
    """What `import <package>` or `from <package> import <name>` cannot find in the guest, or None."""
    root = package.partition('.')[0]
    if root != 'themis':
        if root in sys.stdlib_module_names or _installed_in_the_guest(root):
            return None
        return f'{package}: neither a standard-library module nor one the locked `guest` group installs'
    if name is None:
        return None if _source(package) is not None or _is_a_package(package) else package
    if _source(f'{package}.{name}') is not None or _is_a_package(f'{package}.{name}'):
        return None
    source = _source(package)
    if source is not None and name in _defined(source):
        return None
    return f'{package}.{name}'


def _snippets(skill: pathlib.Path) -> Iterator[tuple[pathlib.Path, ast.Module]]:
    for source in skill_markdown.files(skill):
        for block in skill_markdown.blocks(source):
            if block.language == 'python':
                yield source, ast.parse(textwrap.dedent(block.text))


def _imports(skill: pathlib.Path) -> set[tuple[str, str | None]]:
    """Every `(package, name)` a skill imports: in a snippet, in a code span, or as the module an argument goes in."""
    found: set[tuple[str, str | None]] = set()
    for _, tree in _snippets(skill):
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                found.update((node.module, alias.name) for alias in node.names)
            elif isinstance(node, ast.Import):
                found.update((alias.name, None) for alias in node.names)
    for source in skill_markdown.files(skill):
        for span in skill_markdown.code_spans(source):
            for package, names, module in _IMPORT_IN_A_SPAN.findall(span):
                if module:
                    found.add((module, None))
                found.update((package, name.strip()) for name in names.split(',') if name.strip())
            dotted = _DOTTED.match(span)
            if dotted:
                package, _, name = dotted.group(1).rpartition('.')
                # A name such as `__file__` is one every module has.
                found.add((package, None) if name.startswith('__') else (package, name))
        for sentence in skill_markdown.sentences(source):
            found.update((module, None) for module in _ARGUMENT_IN_A_MODULE.findall(sentence))
    return found


def _attributes(skill: pathlib.Path) -> set[tuple[str, str]]:
    """Every `(module, attribute)` a snippet reads off a module it imported from the guest's own code."""
    found: set[tuple[str, str]] = set()
    for _, tree in _snippets(skill):
        modules: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None and node.module.startswith('themis'):
                modules.update({alias.asname or alias.name: f'{node.module}.{alias.name}' for alias in node.names})
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules:
                found.add((modules[node.value.id], node.attr))
    return found


def _lines(skill: pathlib.Path) -> Iterator[str]:
    """Every code span of a skill, and every line of its fenced blocks."""
    for source in skill_markdown.files(skill):
        yield from skill_markdown.code_spans(source)
        for block in skill_markdown.blocks(source):
            yield from block.text.splitlines()


def _said_to_be_on_the_path(skill: pathlib.Path) -> set[str]:
    """Every program a skill says is on the PATH: each one-word code span of a sentence that says so."""
    return {
        span
        for source in skill_markdown.files(skill)
        for sentence in skill_markdown.sentences(source)
        if _SAYS_ON_THE_PATH.search(sentence)
        for span in skill_markdown.spans(sentence)
        if _ONE_WORD.fullmatch(span)
    }


def _commands(skill: pathlib.Path) -> set[str]:
    """Every command a skill names, and every program it says is on the PATH, which is a command of one word."""
    commands = _said_to_be_on_the_path(skill)
    for source in skill_markdown.files(skill):
        candidates = list(skill_markdown.code_spans(source))
        for block in skill_markdown.blocks(source):
            if block.language in _SHELL:
                candidates.extend(line.strip() for line in block.text.splitlines())
        commands.update(candidate for candidate in candidates if _COMMAND.match(candidate))
    return commands


def _programs() -> set[str]:
    installed = {package for line in _APT_INSTALL.findall(test_guest_rootfs._guest_stage()) for package in line.split()}
    return installed | _IN_THE_BASE_IMAGE


def test_the_skills_name_something_of_each_kind() -> None:
    """A reading that finds nothing in any skill leaves the tests below with nothing to refuse."""
    skills = skill_markdown.SKILLS
    assert any(_imports(skill) for skill in skills), 'no skill imports anything'
    assert any(_attributes(skill) for skill in skills), 'no snippet reads an attribute off a module'
    assert any(_PATH.search(line) for skill in skills for line in _lines(skill)), 'no skill names a path'
    assert any(_commands(skill) for skill in skills), 'no skill names a command'
    assert 'git' in _programs(), 'the guest stage installs git, so the reading of its installs has moved'


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_the_guest_has_every_module_the_skill_imports(skill: pathlib.Path) -> None:
    missing = sorted(filter(None, (_unresolved(package, name) for package, name in _imports(skill))))
    assert not missing, f'{skill.name} imports what the guest stage does not land: {missing}'


def test_a_module_an_argument_is_passed_in_is_held_as_an_import(tmp_path: pathlib.Path) -> None:
    """No skill has to name a module this way, so the reading of a sentence that does is held on this one."""
    (tmp_path / 'SKILL.md').write_text(
        'Pass it as `indent=` in `json` or as `path=` in\n`nosuchpackage`, never as `-T` in `notes`.\n', 'utf-8'
    )
    assert _imports(tmp_path) == {('json', None), ('nosuchpackage', None)}
    assert [package for package, name in sorted(_imports(tmp_path)) if _unresolved(package, name)] == ['nosuchpackage']


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_a_module_defines_every_name_a_snippet_reads_off_it(skill: pathlib.Path) -> None:
    undefined = []
    for module, attribute in sorted(_attributes(skill)):
        source = _source(module)
        if source is not None and attribute not in _defined(source):
            undefined.append(f'{module}.{attribute}')
    assert not undefined, f'{skill.name} reads names their modules do not define: {undefined}'


def _files_the_guest_lacks(lines: Iterable[str]) -> set[str]:
    """Every path under `/usr/` or under `/skills/` that `lines` name and the guest does not have."""
    landings = _rootfs()
    missing = set()
    for line in lines:
        for match in _PATH.findall(line):
            path = match.rstrip('.:')
            if '<' in path or '*' in path or '…' in path:
                continue
            if path.startswith(_SKILLS_IN_THE_GUEST):
                held = (skill_markdown.SKILLS_DIR / path.removeprefix(_SKILLS_IN_THE_GUEST)).exists()
            elif path.startswith('/usr/'):
                held = path in landings or any(landing.startswith(path.rstrip('/') + '/') for landing in landings)
            else:
                continue
            if not held:
                missing.add(path)
    return missing


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_the_guest_has_every_file_the_skill_names(skill: pathlib.Path) -> None:
    missing = _files_the_guest_lacks(_lines(skill))
    assert not missing, f'{skill.name} names files the guest does not have: {sorted(missing)}'


def _helper_docstrings() -> dict[str, str]:
    """The module docstring of each of the guest's own helpers that has one, by the module's path in `themis.agent`."""
    docstrings: dict[str, str] = {}
    for module, source in test_guest_rootfs._guest_modules().items():
        if module.startswith(test_guest_rootfs._AGENT_PACKAGE):
            docstring = ast.get_docstring(ast.parse(source.read_text('utf-8')))
            if docstring is not None:
                docstrings[module] = docstring
    return docstrings


def test_the_guest_has_every_file_a_helpers_docstring_names() -> None:
    """A skill sends the agent to a helper's module docstring, and a docstring may send it on to a skill's file."""
    docstrings = _helper_docstrings()
    assert docstrings, 'no helper of the guest has a module docstring, so the reading of the guest stage has moved'
    missing = {module: sorted(_files_the_guest_lacks(text.splitlines())) for module, text in docstrings.items()}
    assert not any(missing.values()), f'helper docstrings name files the guest does not have: {missing}'


def test_a_file_a_docstring_names_between_double_backticks_is_held() -> None:
    """No docstring has to name a file the guest lacks, so the reading of one that does is held on this one."""
    of_a_skill = sorted(skill_markdown.SKILLS_DIR.glob('*/SKILL.md'))[0].relative_to(skill_markdown.SKILLS_DIR)
    gone = f'{_SKILLS_IN_THE_GUEST}no-such-skill/SKILL.md'
    docstring = (
        f'- The tables are views, and ``{_SKILLS_IN_THE_GUEST}{of_a_skill.as_posix()}`` says what they do not show.\n'
        f'  The engine is not at ``/usr/local/lib/no-such-engine``, and ``{gone}`` says nothing.\n'
    )
    assert _files_the_guest_lacks(docstring.splitlines()) == {'/usr/local/lib/no-such-engine', gone}


def _commands_the_guest_cannot_run(skill: pathlib.Path) -> set[str]:
    programs = _programs()
    missing = set()
    for command in _commands(skill):
        program = command.split()[0]
        if program not in programs:
            missing.add(command)
        module = _RUNS_A_MODULE.match(command)
        if module and _source(module.group(1)) is None and _source(f'{module.group(1)}.__main__') is None:
            missing.add(command)
    return missing


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_the_guest_has_every_command_the_skill_names(skill: pathlib.Path) -> None:
    missing = _commands_the_guest_cannot_run(skill)
    assert not missing, f'{skill.name} names commands the guest cannot run: {sorted(missing)}'


def test_a_program_a_sentence_says_is_on_the_path_is_held_as_a_command(tmp_path: pathlib.Path) -> None:
    """No skill has to say that a program is on the PATH, so the reading of such a sentence is held on this one."""
    (tmp_path / 'SKILL.md').write_text(
        'For a region, `git` and\n`nosuchprogram` are on the PATH. The other file is `notes`.\n', 'utf-8'
    )
    assert _said_to_be_on_the_path(tmp_path) == {'git', 'nosuchprogram'}
    assert _commands_the_guest_cannot_run(tmp_path) == {'nosuchprogram'}


def _descriptions(declared: object) -> Iterator[str]:
    """Every description in the tools' declarations: each tool's own, and each one inside its input schema."""
    if isinstance(declared, dict):
        for key, value in declared.items():
            if key == 'description' and isinstance(value, str):
                yield value
            else:
                yield from _descriptions(value)
    elif isinstance(declared, list):
        for entry in declared:
            yield from _descriptions(entry)


def _tool_descriptions() -> list[str]:
    return list(_descriptions(json.loads(tool_declarations.PATH.read_text('utf-8'))))


def _texts_the_agent_reads() -> dict[str, str]:
    """Every text the model reads, by the name of its source: a skill, the system text and the tools' declarations."""
    texts = {skill.name: skill_markdown.text(skill) for skill in skill_markdown.SKILLS}
    texts[tool_declarations.PATH.name] = '\n'.join(_tool_descriptions())
    return texts


def _addresses(text: str) -> list[tuple[str, str]]:
    """Every HTTP address on a numbered port that `text` names: its base, and the name after the base."""
    return [(base, name.rstrip('.:')) for base, name in _ADDRESS.findall(text)]


def _is_served(name: str) -> bool:
    """Whether the file channel can serve `name`, with a sample id in the place of each `<placeholder>`.

    The directory of the PanelApp Australia snapshot passes too. The channel serves the files in it, which a text
    names after the directory, and `test_a_text_names_the_snapshots_files_views_and_columns_as_they_are` holds
    those names.
    """
    genome = reference_genome.BROAD_HG38
    snapshot = [panelapp_australia_snapshot.guest_path(name) for name in panelapp_australia_snapshot.file_names()]
    if name in (file_channel.NAMES, genome.guest_fasta, genome.guest_index, *snapshot, _SNAPSHOT_DIRECTORY):
        return True
    try:
        guest_paths.require_guest_path(_PLACEHOLDER.sub('id-1', name))
    except guest_paths.GuestPathError:
        return False
    return True


def _bare_session_paths(text: str) -> list[str]:
    """Every path under the roots of a session's files that `text` names outside an address."""
    roots = '|'.join(re.escape(root) for root in (guest_paths.ROOT, reference_data.GUEST_ROOT))
    return re.findall(rf'{_PATH_START}((?:{roots})(?:{_PATH_REST})?)(?![\w-])', text)


def test_every_address_a_text_names_is_the_file_channels_and_its_name_one_the_channel_serves() -> None:
    """A text states where a session's files are read in plain words, and nothing in the image holds an address.

    A reader handed another port finds nothing listening, and one handed a name outside the layout is answered
    that no such file exists. The reference genome has two names, which the worker states in one constant, and the
    PanelApp Australia snapshot three, which the module of the snapshot's names states.
    """
    base = f'http://127.0.0.1:{file_channel.GUEST_PORT}'
    named = {source: _addresses(text) for source, text in _texts_the_agent_reads().items()}
    assert any(name for addresses in named.values() for _, name in addresses), 'no text names a file by its address'
    astray = {
        source: [found for found in addresses if found[0] != base or (found[1] and not _is_served(found[1]))]
        for source, addresses in named.items()
    }
    assert not any(astray.values()), f'addresses the file channel does not serve: {astray}'


def _snapshot_names_astray(sentences: list[str]) -> list[str]:
    """What `sentences` name of the PanelApp Australia snapshot that is not there, each with what is.

    A sentence that names the snapshot's directory by its address has to name, as code spans, the three files in
    it and no other file. A code span that reads as a view of the snapshot's schema has to be a view the SQL helper
    makes, and one that reads as a column of one of the two tables has to be a column the table declares.
    """
    astray: list[str] = []
    views = set(panelapp_australia_snapshot.TABLES)
    for sentence in sentences:
        spans = skill_markdown.spans(sentence)
        if any(name == _SNAPSHOT_DIRECTORY for _, name in _addresses(sentence)):
            files = {span for span in spans if guest_paths.is_file_name(span)}
            if files != set(panelapp_australia_snapshot.file_names()):
                astray.append(f'files {sorted(files)} in the snapshot directory, which holds other files')
        for span in spans:
            named = _OF_THE_SNAPSHOT.fullmatch(span)
            # A table's file reads as a column of the table: `entries.parquet`.
            if named is None or span in panelapp_australia_snapshot.file_names():
                continue
            owner, member = named.groups()
            known = views if owner == sql.PANELAPP_AUSTRALIA_SCHEMA else _SNAPSHOT_COLUMNS[owner]
            if member not in known:
                astray.append(f'{span}, where {owner} has {sorted(known)}')
    return astray


def test_a_text_names_the_snapshots_files_views_and_columns_as_they_are() -> None:
    """A skill tells the agent the snapshot's file names, view names and columns in plain words.

    A wrong file name is answered that no such file exists, and a wrong view or column fails the agent's query.
    """
    sentences = {
        skill.name: [
            sentence for source in skill_markdown.files(skill) for sentence in skill_markdown.sentences(source)
        ]
        for skill in skill_markdown.SKILLS
    }
    named = [
        sentence
        for of_a_text in sentences.values()
        for sentence in of_a_text
        if _SNAPSHOT_DIRECTORY in sentence or sql.PANELAPP_AUSTRALIA_SCHEMA in sentence
    ]
    assert named, 'no text names the PanelApp Australia snapshot'
    astray = {source: _snapshot_names_astray(of_a_text) for source, of_a_text in sentences.items()}
    assert not any(astray.values()), f'names of the PanelApp Australia snapshot that are not there: {astray}'


def test_a_wrong_name_of_the_snapshot_is_read_out_of_a_sentence() -> None:
    """No text has to hold a wrong name of the snapshot, so the reading of one that does is held on these."""
    directory = f'`http://127.0.0.1:1{_SNAPSHOT_DIRECTORY}`'
    right = (
        f'The files under {directory} are `panels.parquet`, `entries.parquet` and `manifest.json`, with `crawled_at`.',
        'Query `panelapp_australia.panels` and `panelapp_australia.entries`, where `entries.evaluations` is a list.',
    )
    assert _snapshot_names_astray(list(right)) == []
    wrong = (
        f'The files under {directory} are `panels.parquet` and `manifest.json`.',
        f'The files under {directory} are `panels.parquet`, `entries.parquet`, `genes.parquet` and `manifest.json`.',
        'Query `panelapp_australia.genes`.',
        'Read `entries.reviews` and `panels.rating`.',
    )
    assert [len(_snapshot_names_astray([sentence])) for sentence in wrong] == [1, 1, 1, 2]


def _score_table_views_astray(text: str) -> list[str]:
    """Every view of the score table's schema that `text` names and the SQL helper does not make."""
    return [
        f'{sql.SPLICEAI2_SCHEMA}.{view}' for view in _OF_THE_SCORE_TABLE.findall(text) if view not in _SCORE_TABLE_VIEWS
    ]


def _score_table_names_astray(spans: Iterable[str]) -> list[str]:
    """Each of `spans` that is one lower-case name and names nothing of the score table or of the rpc's site."""
    known = {
        *_SCORE_TABLE_VIEWS,
        *spliceai2_scores.SCORE_COLUMNS,
        *spliceai2_scores.GENE_COLUMNS,
        *spliceai2_scores.EFFECTS,
        *_SITE_FIELDS_OF_THE_RPC,
        *spliceai2_scores.SNVS.chromosomes,
    }
    return [span for span in spans if _LOWER_CASE_NAME.fullmatch(span) and span not in known]


def test_every_view_of_the_score_table_that_a_text_names_is_one_the_sql_helper_makes() -> None:
    """A skill, the system text and a helper's docstring each tell the agent a view by its name, in plain words."""
    texts = {**_texts_the_agent_reads(), **_helper_docstrings()}
    assert any(_OF_THE_SCORE_TABLE.search(text) for text in texts.values()), 'no text names a view of the score table'
    astray = {source: _score_table_views_astray(text) for source, text in texts.items()}
    assert not any(astray.values()), f'views of the SpliceAI2 score table that the SQL helper does not make: {astray}'


def test_the_score_tables_skill_names_columns_effects_and_fields_as_the_contract_and_the_rpc_have_them() -> None:
    """A wrong column fails the agent's query, and a wrong field sends it to a comment the contract does not have."""
    spans = {span for source in skill_markdown.files(_SCORE_TABLE_SKILL) for span in skill_markdown.code_spans(source)}
    assert spans & set(spliceai2_scores.SCORE_COLUMNS), 'the skill names no column of a score table'
    assert _score_table_names_astray(spans) == []


def test_every_decimal_figure_the_score_tables_skill_states_is_the_tables_cutoff() -> None:
    """The skill says where the table is cut, and a table cut elsewhere would leave every such sentence wrong."""
    stated = {float(figure) for figure in _DECIMAL_FIGURE.findall(skill_markdown.text(_SCORE_TABLE_SKILL))}
    assert stated == {spliceai2_scores.SCORE_CUTOFF}


def test_a_wrong_name_of_the_score_table_is_read_out_of_a_text() -> None:
    """No text has to hold a wrong name of the score table, so the reading of one that does is held on these."""
    assert _score_table_views_astray('Query ``spliceai2.snvs`` and `spliceai2.genes`, in `splice.proto`.') == []
    assert _score_table_views_astray('Query `spliceai2.variants`, or ``spliceai2.snv``.') == [
        'spliceai2.variants',
        'spliceai2.snv',
    ]
    right = [
        'snvs',
        'chr7',
        'pos',
        'gene_end',
        'acceptor_loss',
        'acceptor_loss_dist_2',
        'distance',
        'SpliceAi2Site',
        '+',
    ]
    assert _score_table_names_astray(right) == []
    assert _score_table_names_astray(['snv', 'chr23', 'position', 'donor_gain_dist', 'donor_gain_dist_3', 'usage']) == [
        'snv',
        'chr23',
        'position',
        'donor_gain_dist',
        'donor_gain_dist_3',
        'usage',
    ]


def test_no_text_names_a_file_of_a_session_as_a_path_of_the_file_system() -> None:
    """A guest has no file under `/data` or under the reference data's root, so a bare path there opens nothing."""
    bare = {source: _bare_session_paths(text) for source, text in _texts_the_agent_reads().items()}
    assert not any(bare.values()), f'paths of files that are in no file system of the guest: {bare}'


def test_an_address_and_a_bare_path_are_read_out_of_a_sentence() -> None:
    """No text has to hold a wrong address or a bare path, so the reading of one that does is held on this one."""
    text = (
        'Read `http://127.0.0.1:1/data/<family_id>/<sample_id>/<sample_id>.cram`, then http://127.0.0.1:1/files. '
        'The file at /data/f-7/sv-41.vcf.gz and `/reference/broad-hg38/genome.fa` are not there, and neither is\n'
        '/data. A `/database` and `metadata/data/x` are something else.'
    )
    assert _addresses(text) == [
        ('http://127.0.0.1:1', '/data/<family_id>/<sample_id>/<sample_id>.cram'),
        ('http://127.0.0.1:1', '/files'),
    ]
    assert all(_is_served(name) for _, name in _addresses(text))
    assert not _is_served('/data/<family_id>/no-extension')
    assert not _is_served('/elsewhere/genome.fa')
    assert not _is_served(f'{_SNAPSHOT_DIRECTORY}genes.parquet')
    assert _bare_session_paths(text) == ['/data/f-7/sv-41.vcf.gz', '/reference/broad-hg38/genome.fa', '/data']


def _modules_the_guest_lacks(description: str) -> list[str]:
    """Every module of the guest's own that a tool's description names and the guest stage does not land."""
    named = set(_MODULE_IN_PROSE.findall(description))
    return sorted(filter(None, (_unresolved(*module.rpartition('.')[::2]) for module in named)))


def test_the_guest_has_every_module_a_tool_description_names() -> None:
    """A description in the tools' declarations is read by the same model, in plain prose."""
    descriptions = _tool_descriptions()
    assert descriptions, 'the declarations hold no description, so the reading of the file has moved'
    missing = [module for description in descriptions for module in _modules_the_guest_lacks(description)]
    assert not missing, f'a tool description names what the guest stage does not land: {missing}'


def test_the_guest_has_every_file_the_system_text_names_outside_a_code_span() -> None:
    """The system text names a service's contract by its path in plain prose, with no backticks around it."""
    text = skill_markdown.text(skill_markdown.SYSTEM_DIR)
    assert '/usr/' in text, 'the system text names no file of the guest, so there is nothing to hold'
    missing = _files_the_guest_lacks(text.splitlines())
    assert not missing, f'the system text names files the guest does not have: {sorted(missing)}'


def test_every_figure_in_seconds_the_agent_is_told_is_a_bound_the_code_sets() -> None:
    """The model is told how long an rpc and a `shell` call get, and plans by both figures."""
    set_in_code = {channel.DEFAULT_TIMEOUT_S, float(tool.DEFAULT_TIMEOUT_S)}
    texts = [skill_markdown.text(skill_markdown.SYSTEM_DIR), *_tool_descriptions()]
    stated = {float(seconds) for text in texts for seconds in _SECONDS.findall(text)}
    assert stated == set_in_code, f'the agent is told {sorted(stated)} s, and the code sets {sorted(set_in_code)}'


def test_a_module_a_description_names_is_held_to_the_guest_stage() -> None:
    """No description has to name a module, so the reading of one that does is held on this one."""
    description = 'The SQL engine through the themis.agent.sql helper, and themis.agent.no_such_module.'
    assert _modules_the_guest_lacks(description) == ['themis.agent.no_such_module']
