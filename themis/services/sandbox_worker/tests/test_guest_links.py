"""The build's check on the guest's commands, over guest roots assembled under `tmp_path`.

Each root is a small usrmerge tree: `/usr/bin` holding one real command, `/bin` and `/lib` links into `/usr`, and
whatever links the case turns on. A launch is stood for by the paths it binds, so the same root is judged with and
without a bind, and a bound path that is a link in the root is judged as the mount it is in the guest.
"""

from __future__ import annotations

import pathlib
from collections.abc import Sequence

import pytest

from themis.services.sandbox_worker import guest_links

# What a launch binds of the root's system directories: the one it fails without, and those it binds where present.
_REQUIRED = ('/usr',)
_IF_PRESENT = ('/bin', '/lib')
_SYSTEM = (*_REQUIRED, *_IF_PRESENT)
_ALTERNATIVES = '/etc/alternatives'
_PATH = (pathlib.PurePosixPath('/usr/local/bin'), pathlib.PurePosixPath('/usr/bin'), pathlib.PurePosixPath('/bin'))
_COMMAND = pathlib.PurePosixPath('/usr/bin/command')


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A guest root whose executable files are `/usr/bin/engine` and `/usr/local/bin/real`."""
    root = tmp_path / 'root'
    for directory in ('usr/bin', 'usr/local/bin', 'usr/lib/engine', 'usr/share/tool', 'etc/alternatives', 'opt/tool'):
        (root / directory).mkdir(parents=True)
    for link in ('bin', 'lib'):
        (root / link).symlink_to(f'usr/{link}')
    for file in (
        'usr/bin/engine',
        'usr/local/bin/real',
        'usr/lib/engine/run',
        'usr/share/tool/run',
        'opt/tool/run',
        'etc/gitconfig',
    ):
        (root / file).write_text('', 'utf-8')
    for command in ('usr/bin/engine', 'usr/local/bin/real'):
        (root / command).chmod(0o755)
    return root


def _view(root: pathlib.Path, *bound: str) -> guest_links.GuestView:
    return guest_links.GuestView(root, tuple(pathlib.PurePosixPath(path) for path in bound))


def _link(root: pathlib.Path, guest_path: str, target: str) -> None:
    (root / guest_path.lstrip('/')).symlink_to(target)


def _following(reason: str, *links: tuple[str, str]) -> str:
    """A finding as the check words it: where the chain ends, then each link followed, as (guest path, target)."""
    return f'{reason}, following {", then ".join(f"{path} -> {target}" for path, target in links)}'


@pytest.mark.parametrize(
    ('target', 'resolved'),
    [
        pytest.param('/usr/bin/engine', '/usr/bin/engine', id='direct'),
        pytest.param('engine', '/usr/bin/engine', id='relative'),
        pytest.param('../lib/engine/run', '/usr/lib/engine/run', id='relative-climbing'),
        pytest.param('/bin/engine', '/bin/engine', id='through-another-mount'),
        pytest.param('/../usr/bin/engine', '/usr/bin/engine', id='above-the-root-is-the-root'),
    ],
)
def test_a_link_that_stays_inside_the_bound_paths_resolves(root: pathlib.Path, target: str, resolved: str) -> None:
    _link(root, str(_COMMAND), target)
    view = _view(root, *_SYSTEM)

    assert view.resolve(_COMMAND) == pathlib.PurePosixPath(resolved)
    assert view.dangling_commands(_PATH) == {}


def test_a_bound_path_the_root_holds_as_a_link_is_a_mount_in_the_guest(root: pathlib.Path) -> None:
    """The guest's `/bin` shows the root's `usr/bin`, and its parent is `/`, not the `/usr` the root's link names."""
    view = _view(root, *_SYSTEM)

    assert view.resolve(pathlib.PurePosixPath('/bin/engine')) == pathlib.PurePosixPath('/bin/engine')
    assert view.resolve(pathlib.PurePosixPath('/bin/..')) == pathlib.PurePosixPath('/')
    assert view.resolve(pathlib.PurePosixPath('/bin/../usr/bin/..')) == pathlib.PurePosixPath('/usr')


def test_a_relative_link_is_judged_at_each_guest_path_it_is_reached_by(root: pathlib.Path) -> None:
    """One file under two mounts: `..` from `/usr/bin` is `/usr`, and from `/bin` it is `/`, which has no `share`."""
    _link(root, '/usr/bin/tool', '../share/tool/run')
    view = _view(root, *_SYSTEM)

    assert view.resolve(pathlib.PurePosixPath('/usr/bin/tool')) == pathlib.PurePosixPath('/usr/share/tool/run')
    assert view.dangling_commands(_PATH) == {
        '/bin/tool': _following('/share is outside what the guest binds', ('/bin/tool', '../share/tool/run'))
    }


def test_a_link_that_climbs_above_a_bound_path_resolves_where_the_guest_has_the_rest(root: pathlib.Path) -> None:
    """Followed along the root's own `bin -> usr/bin`, this target would be `/usr/etc/alternatives/engine`."""
    _link(root, '/usr/bin/alt', f'/bin/..{_ALTERNATIVES}/engine')
    _link(root, f'{_ALTERNATIVES}/engine', '/usr/bin/engine')
    view = _view(root, *_SYSTEM, _ALTERNATIVES)

    assert view.resolve(pathlib.PurePosixPath('/usr/bin/alt')) == pathlib.PurePosixPath('/usr/bin/engine')
    assert view.dangling_commands(_PATH) == {}


def test_a_chain_through_the_alternatives_directory_resolves_only_where_the_launch_binds_it(
    root: pathlib.Path,
) -> None:
    """The root holds every link of the chain in both cases; the guest holds them only under the bind."""
    _link(root, '/usr/bin/awk', f'{_ALTERNATIVES}/awk')
    _link(root, f'{_ALTERNATIVES}/awk', '/usr/bin/engine')

    assert _view(root, *_SYSTEM, _ALTERNATIVES).dangling_commands(_PATH) == {}
    # Another bind under /etc makes /etc a directory of the guest's, so the chain ends one step further in.
    reason = f'{_ALTERNATIVES} is outside what the guest binds'
    assert _view(root, *_SYSTEM, '/etc/gitconfig').dangling_commands(_PATH) == {
        command: _following(reason, (command, f'{_ALTERNATIVES}/awk')) for command in ('/usr/bin/awk', '/bin/awk')
    }


def test_a_finding_names_every_link_of_the_chain_once(root: pathlib.Path) -> None:
    """The link to fix may be any of them: here the last, which the command's own target does not show."""
    _link(root, '/usr/bin/awk', f'{_ALTERNATIVES}/awk')
    _link(root, f'{_ALTERNATIVES}/awk', '/usr/bin/absent')
    _link(root, '/usr/bin/one', 'other')
    _link(root, '/usr/bin/other', 'one')
    view = _view(root, *_SYSTEM, _ALTERNATIVES)

    dangling = view.dangling_commands((pathlib.PurePosixPath('/usr/bin'),))

    assert dangling['/usr/bin/awk'] == _following(
        '/usr/bin/absent does not exist',
        ('/usr/bin/awk', f'{_ALTERNATIVES}/awk'),
        (f'{_ALTERNATIVES}/awk', '/usr/bin/absent'),
    )
    # A loop crosses its two links until the kernel's bound, and the finding still lists two.
    assert dangling['/usr/bin/one'].endswith(', following /usr/bin/one -> other, then /usr/bin/other -> one')


@pytest.mark.parametrize(
    ('target', 'reason'),
    [
        pytest.param('/opt/tool/run', '/opt is outside what the guest binds', id='leaves-the-bound-paths'),
        pytest.param('../../opt/tool/run', '/opt is outside what the guest binds', id='climbs-out-of-the-bound-paths'),
        # The root's own `bin -> usr/bin` would lead this one to `/usr/local/bin/real`, which the root holds.
        pytest.param(
            '/bin/../local/bin/real', '/local is outside what the guest binds', id='climbs-above-a-bound-path'
        ),
        pytest.param('/usr/bin/absent', '/usr/bin/absent does not exist', id='missing-target'),
        pytest.param('/usr/lib/absent/run', '/usr/lib/absent does not exist', id='missing-directory'),
        pytest.param('/usr/bin/engine/run', '/usr/bin/engine is not a directory', id='through-a-file'),
        pytest.param('/lib64/loader', '/lib64 does not exist', id='through-a-bound-path-the-root-lacks'),
    ],
)
def test_a_link_whose_chain_ends_outside_the_guest_is_dangling(root: pathlib.Path, target: str, reason: str) -> None:
    _link(root, str(_COMMAND), target)
    view = _view(root, *_SYSTEM, '/lib64', _ALTERNATIVES)

    with pytest.raises(guest_links.UnreachableError, match=reason):
        view.resolve(_COMMAND)
    assert view.dangling_commands(_PATH) == {
        command: _following(reason, (command, target)) for command in ('/usr/bin/command', '/bin/command')
    }


@pytest.mark.parametrize('ending', ['/', '/.'])
def test_a_link_target_that_ends_as_a_directory_resolves_only_at_one(root: pathlib.Path, ending: str) -> None:
    """The kernel answers ENOTDIR for `engine/` and `engine/.` at a file, and the path type drops both endings."""
    _link(root, '/usr/bin/at-a-directory', f'../lib/engine{ending}')
    _link(root, '/usr/bin/at-a-file', f'engine{ending}')

    assert _view(root, *_SYSTEM).dangling_commands((pathlib.PurePosixPath('/usr/bin'),)) == {
        '/usr/bin/at-a-file': _following(
            '/usr/bin/engine is not a directory', ('/usr/bin/at-a-file', f'engine{ending}')
        )
    }


def test_a_bind_the_root_lacks_makes_no_directory_above_it(root: pathlib.Path) -> None:
    _link(root, str(_COMMAND), '/var/../usr/bin/engine')

    with pytest.raises(guest_links.UnreachableError, match='/var is outside what the guest binds'):
        _view(root, *_SYSTEM, '/var/absent').resolve(_COMMAND)


@pytest.mark.parametrize(
    'target',
    [
        pytest.param('{outside}', id='absolute'),
        pytest.param('{outside}/absent', id='absolute-and-absent-here'),
        pytest.param('../worker/usr/lib64', id='relative-climbing-out-of-the-root'),
    ],
)
def test_a_bound_path_whose_source_leaves_the_root_is_a_failure_of_its_own(
    root: pathlib.Path, tmp_path: pathlib.Path, target: str
) -> None:
    """The launch would mount what the link names on the worker's file system, so the guest would see that."""
    outside = tmp_path / 'worker' / 'usr' / 'lib64'
    outside.mkdir(parents=True)
    (outside / 'loader').write_text('', 'utf-8')
    _link(root, '/lib64', target.format(outside=outside))
    _link(root, str(_COMMAND), '/lib64/loader')
    view = _view(root, *_SYSTEM, '/lib64')

    assert set(view.sources_outside_the_root()) == {'/lib64'}
    with pytest.raises(guest_links.UnreachableError, match=r'/lib64 is bound from .*, outside the guest root'):
        view.resolve(_COMMAND)
    with pytest.raises(SystemExit, match='outside the guest root:\n  /lib64: '):
        guest_links.main(_argv(root, if_present=(*_IF_PRESENT, '/lib64')))


def test_a_bound_path_whose_source_stays_in_the_root_is_no_failure(root: pathlib.Path) -> None:
    assert _view(root, *_SYSTEM, '/lib64', _ALTERNATIVES).sources_outside_the_root() == {}


def test_an_absolute_target_is_read_under_the_root_and_not_this_file_system(
    root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    here = tmp_path / 'present-on-this-file-system'
    here.write_text('', 'utf-8')
    _link(root, str(_COMMAND), str(here))

    # Bound whole, so only the root lacking the file can make the link dangle.
    assert set(_view(root, '/').dangling_commands(_PATH)) == {'/usr/bin/command', '/bin/command'}


def test_a_loop_is_dangling(root: pathlib.Path) -> None:
    _link(root, '/usr/bin/one', '/usr/bin/other')
    _link(root, '/usr/bin/other', 'one')

    dangling = _view(root, *_SYSTEM).dangling_commands((pathlib.PurePosixPath('/usr/bin'),))

    assert set(dangling) == {'/usr/bin/one', '/usr/bin/other'}
    assert all('links followed' in reason for reason in dangling.values())


def test_a_link_crossed_twice_in_one_chain_is_not_a_loop(root: pathlib.Path) -> None:
    _link(root, '/usr/bin/first', '/bin/second')
    _link(root, '/usr/bin/second', '/bin/engine')

    # Bound whole, so `/bin` is a link the guest follows and not a mount.
    assert _view(root, '/').resolve(pathlib.PurePosixPath('/bin/first')) == pathlib.PurePosixPath('/usr/bin/engine')


def test_a_path_directory_above_the_mounts_holds_no_command(root: pathlib.Path) -> None:
    _link(root, '/etc/stray', '/opt/tool/run')

    assert _view(root, *_SYSTEM, _ALTERNATIVES).dangling_commands((pathlib.PurePosixPath('/etc'),)) == {}


def test_a_relative_path_is_refused(root: pathlib.Path) -> None:
    with pytest.raises(ValueError, match='not an absolute guest path'):
        _view(root, *_SYSTEM).resolve(pathlib.PurePosixPath('usr/bin/engine'))
    with pytest.raises(ValueError, match='bound paths are absolute'):
        _view(root, 'usr')


@pytest.mark.parametrize('bound', [('/usr', '/usr/bin'), ('/usr/bin', '/usr'), ('/', '/usr'), ('/usr', '/usr')])
def test_bound_paths_inside_one_another_are_refused(root: pathlib.Path, bound: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match='inside one another'):
        _view(root, *bound)


def _argv(
    root: pathlib.Path,
    *,
    required: Sequence[str] = _REQUIRED,
    if_present: Sequence[str] = _IF_PRESENT,
    search_path: Sequence[str] = tuple(str(directory) for directory in _PATH),
    commands: Sequence[str] = ('engine',),
    files: Sequence[str] = (),
) -> list[str]:
    bound = ['--required', *required, '--if-present', *if_present]
    named = ['--commands', *commands, *(['--files', *files] if files else [])]
    return ['--root', str(root), '--path', ':'.join(search_path), *bound, *named]


def test_the_command_fails_naming_each_dangling_command_and_where_its_chain_ends(root: pathlib.Path) -> None:
    _link(root, '/usr/bin/awk', f'{_ALTERNATIVES}/awk')
    _link(root, f'{_ALTERNATIVES}/awk', '/usr/bin/engine')

    with pytest.raises(SystemExit) as failure:
        guest_links.main(_argv(root))

    _, *findings = str(failure.value).splitlines()
    reason = '/etc is outside what the guest binds'
    assert set(findings) == {
        f'  {command}: {_following(reason, (command, f"{_ALTERNATIVES}/awk"))}'
        for command in ('/usr/bin/awk', '/bin/awk')
    }
    guest_links.main(_argv(root, required=(*_REQUIRED, _ALTERNATIVES)))


def test_the_command_fails_on_a_required_bound_path_the_root_lacks(root: pathlib.Path) -> None:
    """No command links through the directory, so nothing dangles, and each launch would fail at the bind."""
    (root / 'etc/alternatives').rmdir()

    with pytest.raises(SystemExit, match=rf'guest root lacks:\n  {_ALTERNATIVES}: \S+{_ALTERNATIVES} does not exist$'):
        guest_links.main(_argv(root, required=(*_REQUIRED, _ALTERNATIVES)))
    guest_links.main(_argv(root, if_present=(*_IF_PRESENT, _ALTERNATIVES)))


def test_a_required_bound_path_that_is_a_link_to_nothing_has_no_source(root: pathlib.Path) -> None:
    _link(root, '/lib64', 'usr/lib64')
    view = _view(root, *_SYSTEM, '/lib64', _ALTERNATIVES)
    required = [pathlib.PurePosixPath(path) for path in ('/usr', '/lib64', _ALTERNATIVES)]

    assert set(view.absent_sources(required)) == {'/lib64'}


def test_a_required_path_that_is_not_bound_is_refused(root: pathlib.Path) -> None:
    with pytest.raises(ValueError, match='required paths are bound paths'):
        _view(root, *_SYSTEM).absent_sources([pathlib.PurePosixPath(_ALTERNATIVES)])


@pytest.mark.parametrize(
    ('entry', 'finding'),
    [
        pytest.param('/usr/games', '/usr/games does not exist', id='absent'),
        pytest.param('/usr/bin/engine', '/usr/bin/engine is not a directory', id='a-file'),
        pytest.param(
            '/usr/local/tools',
            _following('/opt is outside what the guest binds', ('/usr/local/tools', '/opt/tool')),
            id='a-link-that-leaves-the-bound-paths',
        ),
    ],
)
def test_the_command_fails_naming_a_path_entry_that_is_not_a_directory_in_the_guest(
    root: pathlib.Path, entry: str, finding: str
) -> None:
    _link(root, '/usr/local/tools', '/opt/tool')
    search_path = ('/usr/bin', entry)

    with pytest.raises(SystemExit) as failure:
        guest_links.main(_argv(root, search_path=search_path))

    heading, *findings = str(failure.value).splitlines()
    assert 'PATH' in heading
    assert findings == [f'  {entry}: {finding}']
    with pytest.raises(guest_links.UnreachableError, match=finding):
        _view(root, *_SYSTEM).dangling_commands([pathlib.PurePosixPath(directory) for directory in search_path])


def _missing(view: guest_links.GuestView, *commands: str) -> dict[str, str]:
    return view.missing_commands([pathlib.PurePosixPath(command) for command in commands], _PATH)


def _file(root: pathlib.Path, guest_path: str, mode: int) -> None:
    path = root / guest_path.lstrip('/')
    path.write_text('', 'utf-8')
    path.chmod(mode)


def test_a_command_the_guest_has_is_found_by_its_name_and_at_its_path(root: pathlib.Path) -> None:
    assert _missing(_view(root, *_SYSTEM), 'engine', 'real', '/usr/bin/engine', '/bin/engine') == {}


def test_a_command_no_path_entry_holds_is_missing_and_the_finding_names_each_place_looked(root: pathlib.Path) -> None:
    assert _missing(_view(root, *_SYSTEM), 'engine', 'absent', '/usr/bin/absent') == {
        'absent': '/usr/local/bin/absent does not exist; /usr/bin/absent does not exist; /bin/absent does not exist',
        '/usr/bin/absent': '/usr/bin/absent does not exist',
    }


@pytest.mark.parametrize('mode', [0o644, 0o600, 0o000])
def test_a_file_without_an_execute_bit_is_no_command_and_the_name_is_looked_for_past_it(
    root: pathlib.Path, mode: int
) -> None:
    """No user's shell runs such a file, so every user's search goes on to the next PATH entry."""
    _file(root, '/usr/bin/tool', mode)
    view = _view(root, *_SYSTEM)
    finding = 'is not executable by any user'

    assert _missing(view, 'tool', '/usr/bin/tool') == {
        'tool': f'/usr/local/bin/tool does not exist; /usr/bin/tool {finding}; /bin/tool {finding}',
        '/usr/bin/tool': f'/usr/bin/tool {finding}',
    }
    (root / 'usr/bin/tool').chmod(0o755)
    assert _missing(view, 'tool', '/usr/bin/tool') == {}


@pytest.mark.parametrize('mode', [0o700, 0o750, 0o754, 0o645])
def test_a_file_that_only_some_users_can_execute_is_no_command_and_the_name_is_not_looked_for_past_it(
    root: pathlib.Path, mode: int
) -> None:
    """The guest runs as the user the deployment names, who may own the root's files or be any other user.

    The shell of a user who can execute the file runs it, and any other user's shell goes on to a later PATH entry.
    So the check stops at the file, and does not report `/bin/tool`, the same file at the next entry.
    """
    _file(root, '/usr/bin/tool', mode)
    view = _view(root, *_SYSTEM)
    finding = '/usr/bin/tool is executable by some users and not by others'

    assert _missing(view, 'tool', '/usr/bin/tool') == {
        'tool': f'/usr/local/bin/tool does not exist; {finding}',
        '/usr/bin/tool': finding,
    }
    (root / 'usr/bin/tool').chmod(0o755)
    assert _missing(view, 'tool', '/usr/bin/tool') == {}


@pytest.mark.parametrize('directory', ['/usr/lib/engine', '/etc'], ids=['in-a-mount', 'above-the-mounts'])
def test_a_directory_is_no_command(root: pathlib.Path, directory: str) -> None:
    view = _view(root, *_SYSTEM, _ALTERNATIVES)

    assert _missing(view, directory) == {directory: f'{directory} is not a file'}


def test_a_name_is_found_in_a_later_path_entry_past_a_file_that_no_user_can_execute(root: pathlib.Path) -> None:
    _file(root, '/usr/local/bin/engine', 0o644)
    view = _view(root, *_SYSTEM)

    assert _missing(view, 'engine') == {}
    assert set(_missing(view, '/usr/local/bin/engine')) == {'/usr/local/bin/engine'}


@pytest.mark.parametrize('mode', [0o700, 0o750, 0o754, 0o645])
def test_a_name_is_not_found_in_a_later_path_entry_past_a_file_that_only_some_users_can_execute(
    root: pathlib.Path, mode: int
) -> None:
    """`/usr/bin/engine` is a command for every user, and only the users shut out of the earlier file would run it."""
    _file(root, '/usr/local/bin/engine', mode)
    view = _view(root, *_SYSTEM)

    assert _missing(view, 'engine') == {'engine': '/usr/local/bin/engine is executable by some users and not by others'}
    (root / 'usr/local/bin/engine').chmod(0o755)
    assert _missing(view, 'engine') == {}


@pytest.mark.parametrize('mode', [0o700, 0o750, 0o754, 0o745])
@pytest.mark.parametrize('closed', ['/usr/local/bin', '/usr/local'], ids=['the-entry', 'a-directory-above-it'])
@pytest.mark.parametrize('holds_the_name', [True, False])
def test_a_path_entry_that_some_user_cannot_search_is_unusable_and_a_name_is_looked_for_in_the_other_entries(
    root: pathlib.Path, mode: int, closed: str, holds_the_name: bool
) -> None:
    """A user who can search the entry runs what it holds, and any other user's shell passes the entry over.

    That is so for every name, so the finding is the entry's and no command's: a command is looked for in the
    entries that are left, and is missing where only the closed entry holds it.
    """
    if holds_the_name:
        _file(root, '/usr/local/bin/engine', 0o755)
    (root / closed.lstrip('/')).chmod(mode)
    view = _view(root, *_SYSTEM)
    finding = f'{closed} cannot be searched by every user'

    assert view.unusable_path_entries(_PATH) == {'/usr/local/bin': finding}
    assert _missing(view, 'engine', 'real') == {'real': '/usr/bin/real does not exist; /bin/real does not exist'}
    with pytest.raises(guest_links.UserDependentError, match=finding):
        view.dangling_commands(_PATH)
    (root / closed.lstrip('/')).chmod(0o755)
    assert view.unusable_path_entries(_PATH) == {}
    assert _missing(view, 'engine', 'real') == {}


def test_a_name_is_missing_where_no_path_entry_is_left_to_look_in(root: pathlib.Path) -> None:
    (root / 'usr/local/bin').chmod(0o700)
    view = _view(root, *_SYSTEM)
    entries = (pathlib.PurePosixPath('/usr/local/bin'), pathlib.PurePosixPath('/usr/games'))

    missing = view.missing_commands([pathlib.PurePosixPath('real'), pathlib.PurePosixPath('/usr/bin/engine')], entries)

    assert set(view.unusable_path_entries(entries)) == {'/usr/local/bin', '/usr/games'}
    assert missing == {'real': "no entry of the guest's PATH is a directory that every user can search"}
    (root / 'usr/local/bin').chmod(0o755)


def test_a_name_is_not_found_in_a_later_path_entry_past_a_link_into_a_directory_that_some_user_cannot_search(
    root: pathlib.Path,
) -> None:
    (root / 'usr/lib/engine/run').chmod(0o755)
    _link(root, '/usr/local/bin/engine', '../../lib/engine/run')
    view = _view(root, *_SYSTEM)
    assert _missing(view, 'engine') == {}

    (root / 'usr/lib/engine').chmod(0o700)

    assert _missing(view, 'engine') == {'engine': '/usr/lib/engine cannot be searched by every user'}


def test_the_command_fails_naming_once_the_path_entry_that_some_user_cannot_search(root: pathlib.Path) -> None:
    """One line for the entry, however many commands the check is given and whether or not the entry holds them."""
    (root / 'usr/local/bin').chmod(0o750)

    with pytest.raises(SystemExit) as failure:
        guest_links.main(_argv(root, commands=('real', 'engine', 'absent')))

    heading, *findings = str(failure.value).splitlines()
    assert 'PATH' in heading
    assert findings == ['  /usr/local/bin: /usr/local/bin cannot be searched by every user']
    (root / 'usr/local/bin').chmod(0o755)


def test_a_command_linked_through_the_alternatives_directory_is_missing_where_no_bind_covers_it(
    root: pathlib.Path,
) -> None:
    _link(root, '/usr/bin/awk', f'{_ALTERNATIVES}/awk')
    _link(root, f'{_ALTERNATIVES}/awk', '/usr/bin/engine')

    assert _missing(_view(root, *_SYSTEM, _ALTERNATIVES), 'awk') == {}
    reason = '/etc is outside what the guest binds'
    looked = [
        '/usr/local/bin/awk does not exist',
        *(_following(reason, (command, f'{_ALTERNATIVES}/awk')) for command in ('/usr/bin/awk', '/bin/awk')),
    ]
    assert _missing(_view(root, *_SYSTEM), 'awk') == {'awk': '; '.join(looked)}


@pytest.mark.parametrize('command', ['bin/engine', '../bin/engine', ''])
def test_a_command_that_is_neither_a_name_nor_an_absolute_path_is_refused(root: pathlib.Path, command: str) -> None:
    with pytest.raises(ValueError, match='bare names or absolute guest paths'):
        _missing(_view(root, *_SYSTEM), command)


def test_the_command_fails_naming_each_command_the_guest_cannot_run(root: pathlib.Path) -> None:
    with pytest.raises(SystemExit) as failure:
        guest_links.main(_argv(root, commands=('engine', 'absent', '/usr/bin/time', 'real')))

    heading, *findings = str(failure.value).splitlines()
    assert 'meant to have' in heading
    assert [finding.split(': ')[0] for finding in findings] == ['  absent', '  /usr/bin/time']
    assert findings[1] == '  /usr/bin/time: /usr/bin/time does not exist'
    guest_links.main(_argv(root, commands=('engine', 'real')))


def test_the_command_line_is_refused_without_the_commands_to_look_for(root: pathlib.Path) -> None:
    argv = _argv(root)

    with pytest.raises(SystemExit):
        guest_links.parser().parse_args(argv[: argv.index('--commands')])
    assert guest_links.parser().parse_args(argv).commands == [pathlib.PurePosixPath('engine')]


def _unread(view: guest_links.GuestView, *files: str) -> dict[str, str]:
    return view.missing_files([pathlib.PurePosixPath(file) for file in files])


def test_a_file_every_user_can_read_is_found_at_its_path_and_through_a_link(root: pathlib.Path) -> None:
    _link(root, '/usr/share/tool/linked', '../../lib/engine/run')

    assert _unread(_view(root, *_SYSTEM), '/usr/share/tool/run', '/usr/share/tool/linked', '/lib/engine/run') == {}


def test_a_file_the_root_lacks_or_no_bind_covers_is_missing_and_the_finding_names_where_its_chain_ends(
    root: pathlib.Path,
) -> None:
    _link(root, '/usr/share/tool/linked', '/opt/tool/run')
    outside = '/opt is outside what the guest binds'

    assert _unread(_view(root, *_SYSTEM), '/usr/share/tool/absent', '/opt/tool/run', '/usr/share/tool/linked') == {
        '/usr/share/tool/absent': '/usr/share/tool/absent does not exist',
        '/opt/tool/run': outside,
        '/usr/share/tool/linked': _following(outside, ('/usr/share/tool/linked', '/opt/tool/run')),
    }


def test_a_file_under_a_directory_the_launch_binds_one_file_of_is_found_only_where_it_is_that_file(
    root: pathlib.Path,
) -> None:
    (root / 'etc/other').write_text('', 'utf-8')

    assert _unread(_view(root, *_SYSTEM), '/etc/gitconfig') == {
        '/etc/gitconfig': '/etc is outside what the guest binds'
    }
    assert _unread(_view(root, *_SYSTEM, '/etc/gitconfig'), '/etc/gitconfig', '/etc/other') == {
        '/etc/other': '/etc/other is outside what the guest binds'
    }


@pytest.mark.parametrize('mode', [0o600, 0o640, 0o244, 0o000])
def test_a_file_that_some_user_cannot_read_is_missing(root: pathlib.Path, mode: int) -> None:
    """The guest runs as the user the deployment names, who may own the root's files or be any other user."""
    _file(root, '/usr/share/tool/config', mode)
    view = _view(root, *_SYSTEM)

    assert _unread(view, '/usr/share/tool/config') == {
        '/usr/share/tool/config': '/usr/share/tool/config is not readable by every user'
    }
    (root / 'usr/share/tool/config').chmod(0o644)
    assert _unread(view, '/usr/share/tool/config') == {}


@pytest.mark.parametrize('mode', [0o700, 0o750, 0o754, 0o745])
def test_a_file_under_a_directory_that_some_user_cannot_search_is_missing(root: pathlib.Path, mode: int) -> None:
    """A file's own mode says nothing of the directories above it, and the guest's user needs to search each."""
    _file(root, '/usr/share/tool/config', 0o644)
    (root / 'usr/share/tool').chmod(mode)
    view = _view(root, *_SYSTEM)

    assert _unread(view, '/usr/share/tool/config') == {
        '/usr/share/tool/config': '/usr/share/tool cannot be searched by every user'
    }
    (root / 'usr/share/tool').chmod(0o711)
    assert _unread(view, '/usr/share/tool/config') == {}


def test_a_bound_directory_that_some_user_cannot_search_hides_every_file_and_command_under_it(
    root: pathlib.Path,
) -> None:
    (root / 'usr').chmod(0o750)
    view = _view(root, *_SYSTEM)
    finding = '/usr cannot be searched by every user'

    assert _unread(view, '/usr/share/tool/run') == {'/usr/share/tool/run': finding}
    assert _missing(view, '/usr/bin/engine') == {'/usr/bin/engine': finding}
    (root / 'usr').chmod(0o755)
    assert _unread(view, '/usr/share/tool/run') == {}
    assert _missing(view, '/usr/bin/engine') == {}


def test_a_file_reached_through_a_link_needs_the_directory_of_the_link_and_of_its_target_searchable(
    root: pathlib.Path,
) -> None:
    _link(root, '/usr/share/tool/linked', '../../lib/engine/run')
    view = _view(root, *_SYSTEM)
    (root / 'usr/lib/engine').chmod(0o700)

    assert _unread(view, '/usr/share/tool/linked') == {
        '/usr/share/tool/linked': '/usr/lib/engine cannot be searched by every user'
    }
    (root / 'usr/lib/engine').chmod(0o755)
    (root / 'usr/share/tool').chmod(0o700)
    assert _unread(view, '/usr/share/tool/linked', '/usr/lib/engine/run') == {
        '/usr/share/tool/linked': '/usr/share/tool cannot be searched by every user'
    }


def test_a_directory_above_the_mounts_is_not_read_for_its_mode(root: pathlib.Path) -> None:
    """The directories above a bound file are made by bubblewrap, so the root's own modes there say nothing."""
    (root / 'etc').chmod(0o700)

    assert _unread(_view(root, *_SYSTEM, '/etc/gitconfig'), '/etc/gitconfig') == {}


@pytest.mark.parametrize('directory', ['/usr/share/tool', '/etc'], ids=['in-a-mount', 'above-the-mounts'])
def test_a_directory_is_no_file(root: pathlib.Path, directory: str) -> None:
    view = _view(root, *_SYSTEM, _ALTERNATIVES)

    assert _unread(view, directory) == {directory: f'{directory} is not a file'}


def test_a_file_named_by_a_relative_path_is_refused(root: pathlib.Path) -> None:
    with pytest.raises(ValueError, match='not an absolute guest path'):
        _unread(_view(root, *_SYSTEM), 'usr/share/tool/run')


def test_the_command_fails_naming_each_file_the_guest_cannot_read(root: pathlib.Path) -> None:
    _file(root, '/usr/share/tool/private', 0o600)
    files = ('/usr/share/tool/run', '/usr/share/tool/absent', '/usr/share/tool/private')

    with pytest.raises(SystemExit) as failure:
        guest_links.main(_argv(root, files=files))

    heading, *findings = str(failure.value).splitlines()
    assert 'files the guest is meant to have' in heading
    assert findings == [
        '  /usr/share/tool/absent: /usr/share/tool/absent does not exist',
        '  /usr/share/tool/private: /usr/share/tool/private is not readable by every user',
    ]
    guest_links.main(_argv(root, files=files[:1]))
    guest_links.main(_argv(root))
