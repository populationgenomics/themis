"""Tests for the workspace sync orchestration: restore and the teardown push."""

from __future__ import annotations

import asyncio
import json
import pathlib

import pytest

from themis.clients.auth.tests import fixture_session
from themis.services.sandbox_worker import guest_git, sync
from themis.services.sandbox_worker.tests import conftest, fakes
from themis.sheaf.wire import protect

MAIN = 'refs/heads/main'
SESSION = 'sesn_01ABC'


def _sync(
    analysis: conftest.Analysis, root: pathlib.Path, guest_owner: tuple[int, int] | None = None
) -> tuple[sync.WorkspaceSync, fakes.HostGitSandbox]:
    root.mkdir(exist_ok=True)
    guest = fakes.HostGitSandbox(root)
    repository = guest_git.GuestGit(
        guest,
        analysis.hatches,
        fetch_url=fakes.HostGitSandbox.url(analysis.upload_pack),
        push_url=fakes.HostGitSandbox.url(analysis.receive_pack),
        hydrate_timeout=60,
        teardown_timeout=60,
    )
    return sync.WorkspaceSync(workspace=root, repository=repository, guest_owner=guest_owner), guest


def _commit_and_push(guest: fakes.HostGitSandbox, *paths: str, force: bool = False) -> None:
    assert guest.run(['git', 'add', *(['-f'] if force else []), *paths]).ok
    assert guest.run(['git', 'commit', '-q', '-m', 'work']).ok
    pushed = guest.run(['git', 'push', '-q', 'origin', 'HEAD'])
    assert pushed.ok, pushed.stderr


def test_restore_clones_the_repository(analysis: conftest.Analysis, tmp_path: pathlib.Path) -> None:
    workspace_sync, guest = _sync(analysis, tmp_path / 'ws')

    asyncio.run(workspace_sync.restore())

    assert (guest.workspace / '.gitignore').read_text() == guest_git.GITIGNORE
    assert MAIN in analysis.store.read().refs
    # The hook finds the session token by the path in the sync state, never in the state itself.
    state = json.loads(analysis.hatches.mirror.sync_state_path.read_text('utf-8'))
    assert fixture_session.GOOD_TOKEN not in state['store'].values()
    assert state['store']['token_file'] == str(analysis.remote.token_file)


def test_restore_removes_a_non_directory_the_clone_left_at_skills(
    analysis: conftest.Analysis, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The hook refuses a push touching `skills`, so only a hook bypass could commit one; the restore still clears
    # it, since the SDK resolves that name before it writes there as the worker.
    monkeypatch.setattr(analysis.hatches, 'protection', protect.Protection.unprotected())
    workspace_sync, guest = _sync(analysis, tmp_path / 'seed')
    asyncio.run(workspace_sync.restore())
    (guest.workspace / 'skills').symlink_to('/etc')
    _commit_and_push(guest, 'skills', force=True)

    later, later_guest = _sync(analysis, tmp_path / 'later')
    asyncio.run(later.restore())

    assert not (later_guest.workspace / 'skills').exists()
    assert not (later_guest.workspace / 'skills').is_symlink()


def _record_chown(monkeypatch: pytest.MonkeyPatch) -> dict[pathlib.Path, tuple[int, int]]:
    """Stand in for ``chown``, which only root may call for another uid: the owner each path was handed to."""
    owners: dict[pathlib.Path, tuple[int, int]] = {}

    def chown(path: pathlib.Path, uid: int, gid: int, *, follow_symlinks: bool) -> None:
        assert not follow_symlinks
        assert not path.is_symlink()
        owners[path] = (uid, gid)

    monkeypatch.setattr(sync.os, 'chown', chown)
    return owners


@pytest.mark.parametrize('guest_owner', [None, (61000, 61001)], ids=['the guest runs as the worker', 'a mapped uid'])
def test_restore_makes_the_scratch_directory_the_agent_is_told_it_has(
    analysis: conftest.Analysis,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    guest_owner: tuple[int, int] | None,
) -> None:
    owners = _record_chown(monkeypatch)
    # Once for the repository's first clone, which seeds it, and once for a clone of what that pushed.
    for name in ('first', 'later'):
        workspace_sync, guest = _sync(analysis, tmp_path / name, guest_owner)
        asyncio.run(workspace_sync.restore())

        scratch = guest.workspace / 'scratch'
        assert scratch.is_dir()
        assert not scratch.is_symlink()
        # The guest writes there as its own uid, so under a mapping the worker's directory is handed to it.
        assert owners.get(scratch) == guest_owner
        assert guest.run(['git', 'status', '--porcelain']).stdout == ''


def test_restore_replaces_a_non_directory_the_clone_left_at_scratch(
    analysis: conftest.Analysis, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As for `skills`, only a hook bypass could commit one. Left there, the worker would hand the guest whatever
    # the link names, or the agent's first `cd` would fail on a file.
    monkeypatch.setattr(analysis.hatches, 'protection', protect.Protection.unprotected())
    owners = _record_chown(monkeypatch)
    workspace_sync, guest = _sync(analysis, tmp_path / 'seed')
    asyncio.run(workspace_sync.restore())
    (guest.workspace / 'scratch').rmdir()
    (guest.workspace / 'scratch').symlink_to('/etc')
    _commit_and_push(guest, 'scratch', force=True)

    later, later_guest = _sync(analysis, tmp_path / 'later', (61000, 61001))
    asyncio.run(later.restore())

    scratch = later_guest.workspace / 'scratch'
    assert scratch.is_dir()
    assert not scratch.is_symlink()
    assert owners == {scratch: (61000, 61001)}


def test_restore_leaves_a_directory_the_clone_brought_at_scratch_to_the_guest(
    analysis: conftest.Analysis, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(analysis.hatches, 'protection', protect.Protection.unprotected())
    owners = _record_chown(monkeypatch)
    workspace_sync, guest = _sync(analysis, tmp_path / 'seed')
    asyncio.run(workspace_sync.restore())
    (guest.workspace / 'scratch' / 'kept.txt').write_text('committed')
    _commit_and_push(guest, 'scratch/kept.txt', force=True)

    later, later_guest = _sync(analysis, tmp_path / 'later', (61000, 61001))
    asyncio.run(later.restore())

    # The clone ran as the guest, so the directory and what it holds are the guest's already.
    assert (later_guest.workspace / 'scratch' / 'kept.txt').read_text() == 'committed'
    assert owners == {}


def test_teardown_pushes_unpushed_commits(analysis: conftest.Analysis, tmp_path: pathlib.Path) -> None:
    workspace_sync, guest = _sync(analysis, tmp_path / 'ws')
    asyncio.run(workspace_sync.restore())
    (guest.workspace / 'notes.md').write_text('committed, not pushed')
    assert guest.run(['git', 'add', 'notes.md']).ok
    assert guest.run(['git', 'commit', '-q', '-m', 'notes']).ok
    tip = guest.run(['git', 'rev-parse', 'HEAD']).stdout.strip()

    asyncio.run(workspace_sync.teardown(SESSION))

    assert analysis.store.read().refs[MAIN] == tip
