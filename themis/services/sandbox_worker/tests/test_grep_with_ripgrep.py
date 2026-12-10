"""The guest's `grep` file tool over a real ripgrep, under the two configs the guest ships.

The SDK's `grep` searches with `rg` when the PATH holds one, and the guest's PATH does. ripgrep left to its defaults
passes over hidden files and the files git ignores, which the SDK's own walk of the tree reads. So every launch names
a config in the environment (`worker._build_profile`): the launches that serve the file tools name the `grep` tool's,
and every other launch names the general one. Here the entry point runs against a git repository under `tmp_path`,
with this machine's `rg` and each of the two files from the repo, and what it finds is held to what the SDK's own walk
finds in the same tree. `test_guest_rootfs.py` holds each file to the path a launch names.

The general config also reaches the agent's own `rg` in the shell. So `rg` is run directly as well, and what it prints
under the general config is held, byte for byte, to what it prints with no config.

The `rg` is this machine's. The worker image's own `rg` is put to a search under each config when the image is built.
The `pytest-sandbox` CI job installs one on its runner, and the `ripgrep` fixture gates on it as `bubblewrap` gates on
bubblewrap.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
from collections.abc import Sequence

import pytest

from themis.services.sandbox_worker import worker
from themis.services.sandbox_worker.guest import file_tool

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('ripgrep')]

_GUEST_SDK = pathlib.Path(file_tool.__file__).parent
_VARIABLE = worker._RIPGREP_CONFIG_ENV
_PATTERN = 'needle'
# Every file below holds a match. The first group is what the SDK's own walk reads.
_SEARCHED = {
    'plain.txt': b'needle in a plain file\n',
    'scratch/ignored.txt': b'needle in a directory git ignores\n',
    '.hidden.txt': b'needle in a hidden file\n',
    '.hidden/inner.txt': b'needle in a hidden directory\n',
    'sub/.git': b'gitdir: needle in a file named as the git directory is\n',
}
_PASSED_OVER = {
    '.git/planted.txt': b'needle in the git directory\n',
    'node_modules/package/index.js': b'needle in node_modules\n',
    'sub/node_modules/index.js': b'needle in a nested node_modules\n',
    'binary.bin': b'needle before a NUL byte\n\x00\n',
}
_OUTSIDE = 'needle outside the tree'
# A line longer than the SDK's own walk reads (`agent_toolset.GREP_MAX_LINE_LENGTH`).
_LONG_LINE_START = 'needle at the start of a long line'
_LONG_LINE_END = 'the end of the long line'
_LONG_LINE = f'{_LONG_LINE_START} {"x" * 3000} {_LONG_LINE_END}'


def _shipped(guest_path: str) -> pathlib.Path:
    """The file in the repo that the guest stage lands at a config's guest path."""
    return _GUEST_SDK / pathlib.PurePosixPath(guest_path).name


_GENERAL = _shipped(worker._GUEST_RIPGREP_CONFIG)
_GREP_TOOL = _shipped(worker._GUEST_GREP_TOOL_RIPGREP_CONFIG)
_BOTH = pytest.mark.parametrize('config', [_GENERAL, _GREP_TOOL], ids=['general', 'grep tool'])


@pytest.fixture(scope='module')
def ripgrep() -> None:
    """Gate a test on this machine's `rg`: skipped where absent, an error under CI.

    Raises:
        RuntimeError: If `rg` is absent under CI, where a skip would read as a pass.
    """
    if shutil.which('rg') is not None:
        return
    if os.environ.get('CI'):
        raise RuntimeError('rg is not on PATH: the grep tool cannot be run over a real ripgrep')
    pytest.skip('needs ripgrep on this machine')


@pytest.fixture
def tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """A git repository that ignores `scratch/` and links to a file outside it and to that file's directory."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret.txt').write_text(f'{_OUTSIDE}\n', 'utf-8')
    tree = tmp_path / 'workspace'
    tree.mkdir()
    subprocess.run(['git', 'init', '--quiet', str(tree)], check=True, capture_output=True, timeout=30)  # noqa: S603, S607
    (tree / '.gitignore').write_text('scratch/\n', 'utf-8')
    for name, content in (_SEARCHED | _PASSED_OVER).items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(content)
    (tree / 'link-to-a-file.txt').symlink_to(outside / 'secret.txt')
    (tree / 'link-to-a-directory').symlink_to(outside, target_is_directory=True)
    return tree


def _reply(tree: pathlib.Path, pattern: str = _PATTERN, path: str | None = None) -> dict[str, object]:
    """The entry point's reply to a `grep` for a pattern, over the whole tree or over one path in it.

    The reply is the result alone: the timings the entry point returns beside it are for the worker's trace.
    """
    request = tree.parent / 'request.json'
    tool_input = {'pattern': pattern} if path is None else {'pattern': pattern, 'path': path}
    request.write_text(json.dumps({'tool': 'grep', 'input': tool_input}), 'utf-8')
    reply = file_tool.run(request, str(tree))
    del reply[file_tool.TIMINGS]
    return reply


def _grep(tree: pathlib.Path, pattern: str = _PATTERN, path: str | None = None) -> str:
    """What the entry point finds for a pattern, where the search is no error."""
    reply = _reply(tree, pattern, path)
    content = reply.get('content')
    assert isinstance(content, str), reply
    return content


def _files(content: str, tree: pathlib.Path) -> list[str]:
    """The file of each match line of a reply, relative to the tree: every line has to name a file under it."""
    root = f'{tree.resolve()}/'
    lines = content.splitlines()
    assert all(line.startswith(root) for line in lines), content
    return [line.removeprefix(root).split(':', 1)[0] for line in lines]


def _own_walk(
    monkeypatch: pytest.MonkeyPatch, tree: pathlib.Path, pattern: str = _PATTERN, path: str | None = None
) -> str:
    """What the entry point replies where the PATH holds no `rg`, so that the SDK walks the tree itself."""
    with monkeypatch.context() as patch:
        patch.setattr(shutil, 'which', lambda *_args, **_kwargs: None)
        return _grep(tree, pattern, path)


def test_ripgrep_left_to_its_defaults_passes_over_what_the_sdks_own_walk_finds(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reason the guest ships a config, and the control for the tests below: the tree does tell the two apart."""
    monkeypatch.delenv(_VARIABLE, raising=False)
    (tree / 'crlf.txt').write_bytes(b'needle with crlf\r\n')

    found = set(_files(_grep(tree), tree))

    assert 'plain.txt' in found
    assert not found & {'scratch/ignored.txt', '.hidden.txt', '.hidden/inner.txt'}
    assert _grep(tree, 'crlf$') == 'no matches'
    assert _files(_own_walk(monkeypatch, tree, 'crlf$'), tree) == ['crlf.txt']


@_BOTH
def test_under_either_config_ripgrep_finds_a_match_in_the_files_the_sdks_own_walk_reads(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch, config: pathlib.Path
) -> None:
    """A file git ignores and a hidden file are searched; the git directory, `node_modules`, links and binaries are not.

    The files with a match are stated here, and the lines are held to those of the SDK's own walk over the same
    tree, which is the search `test_file_tools.py` compares the entry point against. The two order their lines
    differently, so the comparison sorts both.
    """
    monkeypatch.setenv(_VARIABLE, str(config))

    with_ripgrep = _grep(tree)

    assert set(_files(with_ripgrep, tree)) == set(_SEARCHED)
    assert _OUTSIDE not in with_ripgrep
    assert sorted(with_ripgrep.splitlines()) == sorted(_own_walk(monkeypatch, tree).splitlines())


def test_under_the_grep_tools_config_a_pattern_anchored_at_the_end_matches_a_line_that_ends_in_a_carriage_return(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    (tree / 'crlf.txt').write_bytes(b'needle with crlf\r\nsecond line\r\n')

    assert _files(_grep(tree, 'crlf$'), tree) == ['crlf.txt']


@pytest.mark.parametrize('pattern', [r'needle\r', r'needle\x0d', r'needle[\r]'], ids=['escape', 'code', 'class'])
def test_under_the_grep_tools_config_a_pattern_that_holds_a_carriage_return_is_an_error(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch, pattern: str
) -> None:
    """The argument that makes `$` match before a carriage return makes ripgrep take no pattern that holds one.

    The model gets ripgrep's message, which advises an argument the tool cannot pass. The general config has no
    such argument, and under it the same pattern is searched for.
    """
    (tree / 'crlf.txt').write_bytes(b'needle\r\n')

    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    under_the_tools_config = _reply(tree, pattern)
    monkeypatch.setenv(_VARIABLE, str(_GENERAL))
    under_the_general_config = _grep(tree, pattern)

    assert set(under_the_tools_config) == {'error'}
    assert _files(under_the_general_config, tree) == ['crlf.txt']


def test_under_the_grep_tools_config_a_line_whose_end_ripgrep_writes_ends_in_a_carriage_return_and_a_line_feed(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole line is printed with the ending the file gives it, and ripgrep writes an ending where there is none.

    That is after a line it cut and after a last line without a line feed, and the argument that makes `$` match
    before a carriage return makes the ending it writes a carriage return and a line feed.
    """
    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    (tree / 'long.txt').write_text(f'{_LONG_LINE}\n', 'utf-8')
    (tree / 'unended.txt').write_bytes(b'needle on a last line without a line feed')

    whole, cut, unended = (_grep(tree, path=name) for name in ('plain.txt', 'long.txt', 'unended.txt'))

    assert whole.endswith('\n')
    assert not whole.endswith('\r\n')
    assert cut.endswith('\r\n')
    assert unended.endswith('without a line feed\r\n')


@pytest.mark.parametrize(
    'pattern', [r'(needle)\1', 'needle(?= in)', '(?<=a )needle'], ids=['back-reference', 'look-ahead', 'look-behind']
)
def test_with_ripgrep_a_back_reference_or_a_look_around_is_an_error_where_the_sdks_own_walk_takes_it(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch, pattern: str
) -> None:
    """A pattern is read in ripgrep's own dialect, which has neither, and the tool has no argument to change that."""
    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    (tree / 'dialect.txt').write_bytes(b'needleneedle after a needle in one line\n')

    assert set(_reply(tree, pattern)) == {'error'}
    assert 'dialect.txt' in _files(_own_walk(monkeypatch, tree, pattern), tree)


def test_under_the_grep_tools_config_the_files_come_in_the_order_of_their_paths(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool keeps the start of a long output, so the order decides which matches the model sees."""
    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    for directory in ('m', 'a', 'z', 'k', 'c', 'x', 'e', 'q'):
        (tree / directory).mkdir()
        (tree / directory / 'file.txt').write_text('needle\n', 'utf-8')

    found = _files(_grep(tree), tree)

    assert len(found) > len(_SEARCHED)
    assert found == sorted(found, key=lambda file: pathlib.PurePosixPath(file).parts)


def test_under_the_grep_tools_config_a_search_of_one_file_names_the_file_as_the_sdks_own_walk_does(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))

    with_ripgrep = _grep(tree, path='plain.txt')

    assert _files(with_ripgrep, tree) == ['plain.txt']
    assert with_ripgrep.splitlines() == _own_walk(monkeypatch, tree, path='plain.txt').splitlines()


def test_under_the_grep_tools_config_a_long_line_reaches_the_model_cut(
    tree: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One line of a minified file would otherwise fill the model's context. The SDK's own walk passes it over."""
    (tree / 'long.txt').write_text(f'{_LONG_LINE}\n', 'utf-8')
    assert _LONG_LINE_START not in _own_walk(monkeypatch, tree, path='long.txt')

    monkeypatch.setenv(_VARIABLE, str(_GREP_TOOL))
    cut = _grep(tree, path='long.txt')
    monkeypatch.setenv(_VARIABLE, str(_GENERAL))
    whole = _grep(tree, path='long.txt')

    assert _LONG_LINE_START in cut
    assert _LONG_LINE_END not in cut
    assert len(cut) < len(_LONG_LINE)
    assert _LONG_LINE in whole


# Every file here holds a match, and ripgrep left to its defaults searches each: none is hidden, ignored or binary.
_OPEN_TREE = {
    'first.txt': b'needle one\nneedle two needle\nno match\n',
    'sub/second.txt': b'other\nneedle\n',
    'crlf.txt': b'needle\r\nsecond needle\r\n',
    'unended.txt': b'needle on a last line without a line feed',
    'long.txt': f'{_LONG_LINE}\n'.encode(),
    # An argument that strips the space before a line changes what is printed for the first two lines.
    'indented.txt': b'    needle after four spaces\n\tneedle after a tab\nno match\n',
    # The second line matches only under an argument that makes the search ignore case.
    'case.txt': b'needle in small letters\nNEEDLE in capitals\n',
}
# What the agent asks its own `rg` for in the shell, each as the arguments before what to search.
_SHELL_SEARCHES = {
    'lines': [_PATTERN],
    'files with a match': ['-l', _PATTERN],
    'count of lines': ['-c', _PATTERN],
    'matches alone': ['-o', _PATTERN],
    'replacement': ['-r', 'pin', _PATTERN],
    'count of matches': ['--count-matches', _PATTERN],
    'carriage return in the pattern': [r'needle\r?$'],
}
# Searches that ripgrep ends with an error and exit status 2, each as its pattern and the path it searches under
# the tree. The first fails with another message under ripgrep's other regex engine, the second is no error in
# multiline mode, and an argument can silence the message for a path ripgrep cannot open. A search that succeeds
# prints the same with and without each of those arguments.
_FAILING_SEARCHES = {
    'unclosed group in the pattern': ('(', '.'),
    'line feed in the pattern': (r'needle\n', '.'),
    'path that does not exist': (_PATTERN, 'absent'),
}
_RIPGREP_ERROR = 2


@pytest.fixture
def open_tree(tmp_path: pathlib.Path) -> pathlib.Path:
    """A tree in which the general config adds no file to what ripgrep searches by its defaults."""
    tree = tmp_path / 'open'
    for name, content in _OPEN_TREE.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(content)
    return tree


def _printed(config: pathlib.Path | None, arguments: Sequence[str], piped: bytes = b'') -> tuple[int, bytes, bytes]:
    """The exit status of `rg` and what it writes to its two outputs, under a config or with none in its environment.

    Args:
        config: The config the environment names, or None for an environment that names none.
        arguments: The arguments of `rg`. Without a path among them, `rg` searches its standard input.
        piped: What `rg` finds on its standard input, as at the end of a pipe.
    """
    rg = shutil.which('rg')
    assert rg is not None
    environment = {name: value for name, value in os.environ.items() if name != _VARIABLE}
    if config is not None:
        environment[_VARIABLE] = str(config)
    ran = subprocess.run([rg, *arguments], input=piped, env=environment, check=False, capture_output=True, timeout=30)  # noqa: S603
    return ran.returncode, ran.stdout, ran.stderr


def _over_the_tree(search: Sequence[str], tree: pathlib.Path) -> list[str]:
    # ripgrep prints files as its threads finish, so two runs compare byte for byte only under an order.
    return ['--sort=path', *search, '--', str(tree)]


def test_the_open_tree_holds_no_file_that_ripgrep_passes_over_by_its_defaults(open_tree: pathlib.Path) -> None:
    """The control for the test below: a file the general config added to a search would differ in every output."""
    status, printed, _ = _printed(None, _over_the_tree(['-l', _PATTERN], open_tree))

    assert status == 0
    assert set(printed.decode().splitlines()) == {str(open_tree / name) for name in _OPEN_TREE}


@pytest.mark.parametrize('search', _SHELL_SEARCHES.values(), ids=_SHELL_SEARCHES)
def test_the_general_config_changes_no_byte_of_what_ripgrep_prints_for_the_files_it_searches_without_it(
    open_tree: pathlib.Path, search: list[str]
) -> None:
    """The general config reaches the agent's own `rg`, whose output the agent pipes into other commands.

    So it may change which files are searched and nothing else. Over a tree where it adds no file, and over
    standard input, `rg` prints under it exactly what it prints with no config: the same bytes on both outputs
    and the same exit status. An argument that ended each line of `-l` in a carriage return would give the next
    command in a pipe a file name that ends in one.
    """
    over_the_tree = _over_the_tree(search, open_tree)
    piped = b''.join(_OPEN_TREE.values())

    without = _printed(None, over_the_tree)
    assert without[0] == 0, without
    assert without[1], 'the search prints nothing to compare'
    assert _printed(_GENERAL, over_the_tree) == without
    assert _printed(_GENERAL, search, piped) == _printed(None, search, piped)


@pytest.mark.parametrize(('pattern', 'searched'), _FAILING_SEARCHES.values(), ids=_FAILING_SEARCHES)
def test_the_general_config_changes_no_byte_of_what_ripgrep_prints_for_a_search_that_fails(
    open_tree: pathlib.Path, pattern: str, searched: str
) -> None:
    """A config can change how a search fails and leave every search that succeeds as it was.

    The agent reads ripgrep's message and its exit status to tell a search that failed from one that found
    nothing. So under the general config a failing search writes the same bytes to both outputs, and exits with
    the same status, as it does with no config.
    """
    failing = _over_the_tree([pattern], open_tree / searched)

    without = _printed(None, failing)
    assert without[0] == _RIPGREP_ERROR, without
    assert without[2], 'the search writes no message to compare'
    assert _printed(_GENERAL, failing) == without


def test_the_grep_tools_config_changes_what_ripgrep_prints_in_a_shell(open_tree: pathlib.Path) -> None:
    """Why the agent's own `rg` does not get the `grep` tool's config, and the control for the test above."""
    listed = _over_the_tree(['-l', _PATTERN], open_tree)

    assert _printed(_GREP_TOOL, [_PATTERN], b'needle\n')[1] != b'needle\n'
    assert _LONG_LINE_END.encode() not in _printed(_GREP_TOOL, [_PATTERN], f'{_LONG_LINE}\n'.encode())[1]
    assert _printed(_GREP_TOOL, listed)[1] == _printed(None, listed)[1].replace(b'\n', b'\r\n')
