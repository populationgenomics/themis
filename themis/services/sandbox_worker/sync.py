"""Restore ``/workspace`` from the Analysis repository, and push it back at teardown (sandbox-worker.md).

``/workspace`` is the Analysis repository, and the agent's: restore is a guest-side clone (`guest_git`), the agent
commits and pushes as it sees fit, and the worker's part at teardown is one guest-side push of every branch, so a
commit the agent made and forgot to push survives. The working document is an ordinary file in that repository,
committed and pushed like anything else; the worker keeps no copy of it. Restore is fail-closed: the repository is the
deliverable, so a clone that fails fails the spawn.

Between the clone and the session the worker clears what the clone put at ``skills`` unless it is a directory: the SDK
writes there as the worker. It then makes ``scratch``, the directory the agent is told it has for the length of the
run, and hands it to the guest's uid: the clone needs an empty tree, so the directory cannot be made before it, and
git tracks no empty directory, so no clone brings it. Both names are direct children of the workspace root, a host
path the worker chose, so ``lstat``, ``unlink``, ``mkdir`` and ``chown`` on them never follow a symlink the guest
planted there: none follows the final component as the worker calls it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import stat

from themis.services.sandbox_worker import guest_git, tool_tracing

# Where the SDK downloads the session agent's skills, each spawn.
_SKILLS_DIRNAME = 'skills'
# The directory `guest_git.GITIGNORE` keeps out of the repository and the agent's instructions name.
_SCRATCH_DIRNAME = 'scratch'

_logger = logging.getLogger(__name__)


class WorkspaceSync:
    """Owns the repository's guest-side restore into ``/workspace`` and its teardown push."""

    def __init__(
        self, *, workspace: pathlib.Path, repository: guest_git.GuestGit, guest_owner: tuple[int, int] | None
    ) -> None:
        """Bind the workspace to its repository.

        Args:
            workspace: The host directory bound at ``/workspace``.
            repository: The Analysis repository as the guest sees it.
            guest_owner: The host ``(uid, gid)`` the guest's files are owned by, which a directory the worker
                makes for the guest is handed to. ``None`` when the guest runs as the worker's own.
        """
        self._workspace = workspace
        self._repository = repository
        self._guest_owner = guest_owner

    async def restore(self) -> None:
        """Clone the repository into ``/workspace``, clear a non-directory at ``skills``, and make ``scratch``.

        Raises:
            SheafError: If the repository's store cannot be read or is corrupt.
            guest_git.GitError: If a guest git command fails.
            OSError: If ``scratch`` cannot be made or handed to the guest.
        """
        with tool_tracing.step('sandbox.restore'):
            await asyncio.to_thread(self._repository.hydrate)
            self._clear_non_directory(_SKILLS_DIRNAME)
            self._make_scratch()

    def _clear_non_directory(self, name: str) -> None:
        """Remove what the clone put at ``name``, a direct child of the root, unless it is a directory.

        A symlink the agent committed there would redirect what is later written under that name: the SDK
        resolves ``skills`` before it writes there as the worker. So anything but a directory is cleared rather
        than left to be followed, and it is handled without following it.
        """
        path = self._workspace / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return
        if stat.S_ISDIR(mode):
            return
        _logger.warning('the clone put a non-directory at %s; removing it', name)
        path.unlink()

    def _make_scratch(self) -> None:
        """Make ``scratch`` a directory the guest can write, whatever the clone left at that name.

        The hook refuses a push that touches ``scratch``, so a clone brings nothing there unless the hook was
        bypassed. A directory it did bring is the guest's already and is left as it is.
        """
        self._clear_non_directory(_SCRATCH_DIRNAME)
        path = self._workspace / _SCRATCH_DIRNAME
        try:
            path.mkdir()
        except FileExistsError:
            return
        if self._guest_owner is not None:
            uid, gid = self._guest_owner
            os.chown(path, uid, gid, follow_symlinks=False)

    async def teardown(self, session_id: str) -> None:
        """The session's last word: push what the agent committed and left unpushed.

        Args:
            session_id: Names the stranded refs should the push be refused (`guest_git.GuestGit.push_all`).

        Raises:
            guest_git.GitError: If neither the push nor the stranded fallback lands.
        """
        with tool_tracing.step('sandbox.teardown'):
            await asyncio.to_thread(self._repository.push_all, session_id)
