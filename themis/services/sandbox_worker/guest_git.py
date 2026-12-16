"""The worker's own git commands against `/workspace`, every one run inside the guest.

The guest owns `/workspace`, `.git` included, so a `git` the trusted worker ran there would execute whatever
`core.hooksPath` or a clean filter pointed at, in the process holding the credential (sandbox-worker.md). So the
worker never runs git host-side against the working tree: hydration is a guest-side `git clone` over the
upload-pack hatch, and the teardown push is a guest-side `git push` over the receive-pack hatch, with a fetch over the
upload-pack hatch to tell what the store still lacks. A worker that lost its lease pushes no branch and
preserves what is unpublished under stranded refs (`GuestGit.strand_all`). The worker makes
no commits on the agent's behalf; its one commit is the `.gitignore` that seeds an otherwise empty repository, made
before the agent runs.

The mirror's sync and each command in the guest is a span in the session's trace (`tool_tracing`). A command's span
is named for its git subcommand and carries its exit status, never its arguments, which name the agent's branches.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Protocol

import postern

from themis.services.sandbox_worker import git_hatches, tool_tracing
from themis.sheaf.wire import protect

# htslib saves a copy of a remote file's index into a command's working directory, under the index's own name,
# which holds the file's. It writes the copy as `<name>.tmp_<...>` first, and a command that is ended in the
# middle leaves that. Python writes the bytecode of a module that a command imports from the workspace into a
# `__pycache__` beside the module. The file is read by git and by the agent, so it holds patterns alone.
GITIGNORE = 'scratch/\n__pycache__/\n*.bai\n*.crai\n*.csi\n*.tbi\n*.bai.tmp_*\n*.crai.tmp_*\n*.csi.tmp_*\n*.tbi.tmp_*\n'
_GITIGNORE_CODE = f'import pathlib\npathlib.Path(".gitignore").write_text({GITIGNORE!r})\n'
_REF_COMPONENT = re.compile(r'^[A-Za-z0-9_-]+$')

_logger = logging.getLogger(__name__)


def ref_component(text: str) -> str:
    """`text` as one component of a ref's name: every character outside letters, digits, `_` and `-` becomes `-`.

    Raises:
        ValueError: If `text` is empty.
    """
    if not text:
        raise ValueError('an empty text names no ref component')
    return re.sub(r'[^A-Za-z0-9_-]', '-', text)


class Guest(Protocol):
    """What this module needs of a sandbox: `postern.Sandbox`'s two entry points, cwd `/workspace`."""

    def run(self, argv: list[str], *, timeout: float = 60) -> postern.ProcResult: ...

    def run_python(self, code: str, *, timeout: float = 60) -> postern.ProcResult: ...


class GitError(RuntimeError):
    """A command the worker ran in the guest failed; the message carries its stderr."""


class GuestGit:
    """The Analysis repository as the guest sees it: cloned from, and pushed to, the hatches."""

    def __init__(
        self,
        guest: Guest,
        hatches: git_hatches.GitHatches,
        *,
        fetch_url: str,
        push_url: str,
        hydrate_timeout: float,
        teardown_timeout: float,
        execution: str,
    ) -> None:
        """Bind the guest to its repository.

        Args:
            guest: The sandbox; its cwd is the working tree.
            hatches: The mirror's two doors, synced before the clone so the store is read once
                in the worker's own thread and a store fault surfaces here rather than as a git
                error the guest reported.
            fetch_url: The guest's `ext::` URL for the upload-pack hatch.
            push_url: The guest's `ext::` URL for the receive-pack hatch.
            hydrate_timeout: Seconds one guest command of the restore may take; the restore runs before
                the worker takes the lease, so this bounds how long a start can last.
            teardown_timeout: Seconds one guest command of the teardown may take; a push's wall time
                includes the hook's pack upload to the store.
            execution: Names this execution in its stranded refs, as one component of a ref's name
                (`ref_component`). A session has many executions, and two of them can strand one branch at
                tips that neither descends from.

        Raises:
            ValueError: If `execution` cannot be a ref name component.
        """
        if not _REF_COMPONENT.match(execution):
            raise ValueError(f'execution {execution!r} cannot name a ref')
        self._guest = guest
        self._hatches = hatches
        self._fetch_url = fetch_url
        self._push_url = push_url
        self._hydrate_timeout = hydrate_timeout
        self._teardown_timeout = teardown_timeout
        self._execution = execution

    def hydrate(self) -> None:
        """Clone the repository into the guest's `/workspace`, seeding an empty one with its first commit.

        Fail-closed: the repository is the deliverable, so any failure propagates and the execution does
        not serve. The working tree has to be empty — the clone runs before anything else lands in it.

        Raises:
            SheafError: If the store cannot be read, or names a pack it no longer holds.
            GitError: If a guest command fails; the message carries git's stderr.
        """
        timeout = self._hydrate_timeout
        with tool_tracing.step('sandbox.sync_mirror') as span:
            snapshot = self._hatches.sync()
            span.set_attribute(tool_tracing.REFS_COUNT, len(snapshot.refs))
        self._git('clone', self._fetch_url, '.', timeout=timeout)
        self._git('remote', 'set-url', '--push', 'origin', self._push_url, timeout=timeout)
        # Decided from the clone, not the snapshot: the clone's own sync may have picked up another
        # session's first commit in between.
        if not self._launch('rev-parse', '-q', '--verify', 'HEAD', timeout=timeout).ok:
            self._first_commit(timeout)
        _logger.info('hydrated /workspace (%d refs)', len(snapshot.refs))

    def _first_commit(self, timeout: float) -> None:
        with tool_tracing.step('git.write_gitignore') as span:
            written = self._guest.run_python(_GITIGNORE_CODE, timeout=timeout)
            span.set_attribute(tool_tracing.EXIT_CODE, written.returncode)
            if not written.ok:
                raise GitError(f'writing .gitignore in the guest failed: {written.stderr.strip()}')
        self._git('add', '.gitignore', timeout=timeout)
        message = 'Ignore scratch, Python bytecode caches and genome index files (.bai, .crai, .csi, .tbi)'
        self._git('commit', '-q', '-m', message, timeout=timeout)
        self._git('push', '-q', 'origin', 'HEAD', timeout=timeout)

    def push_all(self, session_id: str, *, held: Callable[[], bool]) -> None:
        """Publish every branch; what the store refuses is preserved under `refs/stranded/<session-id>/<execution>/`.

        The hook refuses a push whole, so after a refused `--all` each branch with unpublished commits
        is pushed on its own first — one refused sibling must not demote a clean branch — and only a
        branch refused on its own is stranded, as is a detached HEAD with unpublished commits (as
        `HEAD`). Creating a stranded ref is always allowed, so a stranded tip lands whenever the store is
        reachable and its commits pass the hook's checks on what a new commit may carry. A branch that
        merely fell behind holds nothing the store lacks and leaves no ref.

        The caller holds the writer lease when it calls this. A push of several commands can outlast a lease that
        is not renewed meanwhile, so `held` is asked before each further push of a branch, and a branch is
        stranded without that push once the lease is known to be gone.

        Args:
            session_id: Names the stranded refs, so a later session can find this one's work.
            held: Whether the worker still knows of no loss of its lease.

        Raises:
            ValueError: If `session_id` cannot be a ref name component.
            GitError: If the fetch that tells what the store lacks fails, or a tip is refused both as
                itself and stranded; that tip's unpublished work is then lost.
        """
        if not _REF_COMPONENT.match(session_id):
            raise ValueError(f'session id {session_id!r} cannot name a ref')
        timeout = self._teardown_timeout
        pushed = self._launch('push', 'origin', '--all', timeout=timeout)
        if pushed.ok:
            _logger.info('teardown push: %s', pushed.stderr.strip())
        else:
            _logger.warning('teardown push refused: %s', pushed.stderr.strip())
        fetched = self._launch('fetch', '-q', 'origin', timeout=timeout)
        if not fetched.ok:
            raise GitError(f'cannot tell what the store lacks, so nothing is stranded: {fetched.stderr.strip()}')
        lost = []
        for tip in self._unpublished_tips(timeout):
            if tip == 'HEAD':
                # Last, and re-checked: a branch push above may just have landed the commit it sits on.
                if not self._unpublished(tip, timeout):
                    continue
            elif held():
                alone = self._launch('push', '-q', 'origin', f'{tip}:{tip}', timeout=timeout)
                if alone.ok:
                    _logger.info('%s landed on its own', tip)
                    continue
                _logger.warning('%s refused on its own: %s', tip, alone.stderr.strip())
            if not self._strand(tip, session_id, timeout):
                lost.append(tip)
        if lost:
            raise GitError(f'unpublished work on {lost} was refused twice and is lost with this session')

    def strand_all(self, session_id: str) -> None:
        """Preserve every tip with unpublished commits under `refs/stranded/<session-id>/<execution>/`, and push none.

        For a worker that no longer holds the writer lease, or cannot tell whether it does: another worker may
        have restored the workspace from the repository's branches, so this one must not move them. A stranded
        ref is a new ref, which a later session can merge. The rule binds the commands that the worker asks
        for. They run in the guest, where a hook or a remote that the agent configured can push a branch of its
        own accord, as the agent's own commands can during a run, and the mirror's hook admits such a push by
        its own rules.

        Args:
            session_id: Names the stranded refs.

        Raises:
            ValueError: If `session_id` cannot be a ref name component.
            GitError: If the fetch that tells what the store lacks fails, or a tip could not be stranded; that
                tip's unpublished work is then lost.
        """
        if not _REF_COMPONENT.match(session_id):
            raise ValueError(f'session id {session_id!r} cannot name a ref')
        timeout = self._teardown_timeout
        fetched = self._launch('fetch', '-q', 'origin', timeout=timeout)
        if not fetched.ok:
            raise GitError(f'cannot tell what the store lacks, so nothing is stranded: {fetched.stderr.strip()}')
        lost = [tip for tip in self._unpublished_tips(timeout) if not self._strand(tip, session_id, timeout)]
        if lost:
            raise GitError(f'unpublished work on {lost} could not be stranded and is lost with this session')

    def _strand(self, tip: str, session_id: str, timeout: float) -> bool:
        """Push `tip` to its stranded ref, and say whether it landed."""
        stranded = f'{protect.STRANDED_NAMESPACE}/{session_id}/{self._execution}'
        name = tip.removeprefix('refs/heads/')
        result = self._launch('push', 'origin', f'{tip}:{stranded}/{name}', timeout=timeout)
        if result.ok:
            _logger.warning('unpublished %s preserved as %s/%s', tip, stranded, name)
        else:
            _logger.error('unpublished %s could not be stranded: %s', tip, result.stderr.strip())
        return result.ok

    def _unpublished_tips(self, timeout: float) -> list[str]:
        """Every local branch, then `HEAD` when detached, whose history origin does not have."""
        branches = self._git('for-each-ref', '--format=%(refname)', 'refs/heads/', timeout=timeout).stdout.split()
        detached = not self._launch('symbolic-ref', '-q', 'HEAD', timeout=timeout).ok
        return [tip for tip in [*branches, *(['HEAD'] if detached else [])] if self._unpublished(tip, timeout)]

    def _unpublished(self, tip: str, timeout: float) -> bool:
        return bool(self._git('rev-list', '-n', '1', tip, '--not', '--remotes=origin', timeout=timeout).stdout.strip())

    def _launch(self, subcommand: str, *args: str, timeout: float, check: bool = False) -> postern.ProcResult:
        """Run one git command in the guest, as a span named for `subcommand` that carries its exit status.

        A command that exits non-zero is an answer where the caller asked a question, an empty repository's
        missing ``HEAD``, say, so its span is marked failed only under ``check``.

        Raises:
            GitError: Under ``check``, if the command fails; the message carries git's stderr.
        """
        with tool_tracing.step(f'git.{subcommand}') as span:
            result = self._guest.run(['git', subcommand, *args], timeout=timeout)
            span.set_attribute(tool_tracing.EXIT_CODE, result.returncode)
            if check and not result.ok:
                raise GitError(f'git {" ".join((subcommand, *args))} failed in the guest: {result.stderr.strip()}')
            return result

    def _git(self, subcommand: str, *args: str, timeout: float) -> postern.ProcResult:
        return self._launch(subcommand, *args, timeout=timeout, check=True)
