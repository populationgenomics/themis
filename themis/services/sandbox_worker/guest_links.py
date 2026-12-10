"""Whether every command on the guest's PATH resolves inside the guest: the image build's check on the guest root.

A launch binds some paths of the guest root, each at its own guest path, and the guest holds nothing else of the root
(sandbox-worker.md §"The guest's world is assembled at build time"). A command that is a symbolic link therefore runs
in the image and is `not found` in a session when its chain passes through a path no bind covers, as Debian's
`/usr/bin/awk -> /etc/alternatives/awk -> /usr/bin/gawk` does without `/etc/alternatives`. The build runs this module
over the finished root with the launch's own bound paths and PATH, and fails on any such command.

A launch requires some of its binds and makes the others only where the root has their source (bubblewrap's
`--ro-bind` and `--ro-bind-try`). A root that lacks a required one fails every launch, so the check fails on that too,
and on a PATH entry that is not a directory in the guest or that some user cannot search.

The build also names the commands the guest is meant to have, since a root that lacks a command altogether holds no
link that would fail. Each named command has to resolve in the guest to a file that every user can execute. A bare
name is searched for along the PATH as a shell searches, and an absolute guest path is taken as it stands. The
deployment chooses the user the guest runs as, so the search has to end at the same file for every user: an entry
that would end it for one user and not for another fails the check, whatever a later entry holds. A PATH entry that
some user cannot search is such an entry for every name, so the check fails on it once, as an entry of the PATH,
and a command is looked for in the other entries.

The build names the files the guest is meant to have in the same way, each by its absolute guest path. They are the
files that a program in the guest is pointed at. Some programs run without theirs when the path leads to nothing
they can read, so no session reports the loss, and the others fail in every session that needs the file. Each has to
resolve in the guest to a regular file that every user can read.

A user reaches a file only through directories that user can search, so every directory of the root that the path
to a named command or file passes through has to be one that every user can search. The check reads the root's
modes and runs nothing: it does not show that a command starts.

The guest is modelled as bubblewrap builds it. Each bind's source is resolved with `realpath` on the worker's file
system and the result is mounted, so a bound path is a mount in the guest even where the root holds a link there: the
guest's `/bin` shows the root's `usr/bin`, and its `/bin/..` is `/`. A link inside a mount is followed along guest
paths, and a bound path whose source resolves outside the root is a failure of its own, because that mount would show
the guest the worker's files.
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import os
import pathlib
import stat
from collections.abc import Collection, Mapping, Sequence

_GUEST_ROOT = pathlib.PurePosixPath('/')
# The kernel's bound on the links one path resolution follows, past which it answers ELOOP.
_MAX_LINKS = 40
# The endings of a link target the path type drops, each of which makes the kernel require a directory before it.
_DIRECTORY_ENDINGS = ('/', '/.')
# The deployment chooses the user a launch runs the guest as, which may or may not own the root's files.
_EXECUTABLE_BY_EVERY_USER = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
_READABLE_BY_EVERY_USER = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
# On a directory the execute bits are the permission to look a name up in it.
_SEARCHABLE_BY_EVERY_USER = _EXECUTABLE_BY_EVERY_USER
# The finding for a bare command name where the PATH leaves no entry to look for it in.
_NO_USABLE_PATH_ENTRY = "no entry of the guest's PATH is a directory that every user can search"


class UnreachableError(Exception):
    """A guest path that does not resolve inside the guest.

    The message names where its chain ends, and every link followed on the way with its target.
    """


class UserDependentError(UnreachableError):
    """A guest path that the root's modes open to some users and close to others.

    The deployment chooses the user a launch runs the guest as, so such a path resolves in one deployment and not
    in another. The message names the directory or the file whose mode decides it.
    """


def _require_searchable_by_every_user(searched: Mapping[pathlib.PurePosixPath, int]) -> None:
    """Hold the directories a walk looked a name up in to modes that let every user search them.

    Args:
        searched: Guest path of each directory, to its mode.

    Raises:
        UserDependentError: If some user cannot search one of them.
    """
    closed = [
        str(directory)
        for directory, mode in searched.items()
        if mode & _SEARCHABLE_BY_EVERY_USER != _SEARCHABLE_BY_EVERY_USER
    ]
    if closed:
        raise UserDependentError(f'{", ".join(closed)} cannot be searched by every user')


@dataclasses.dataclass(frozen=True)
class GuestView:
    """The guest root as a launch shows it to the guest: one mount at each bound path, and directories above them.

    Attributes:
        root: The guest root on this file system, at the path the launch binds from.
        bound: The absolute guest paths the launch binds from the root, each at its own path and none inside another.
    """

    root: pathlib.Path
    bound: tuple[pathlib.PurePosixPath, ...]

    def __post_init__(self) -> None:
        relative = [str(path) for path in self.bound if not path.is_absolute()]
        if relative:
            raise ValueError(f'bound paths are absolute guest paths: {relative}')
        nested = [
            f'{inner} in {outer}'
            for outer, inner in itertools.permutations(self.bound, 2)
            if inner.is_relative_to(outer)
        ]
        if nested:
            raise ValueError(f'bound paths lie inside one another: {nested}')

    def _in_root(self, path: pathlib.PurePosixPath) -> pathlib.Path:
        return self.root / path.relative_to(_GUEST_ROOT)

    def _bind_source(self, bound: pathlib.PurePosixPath) -> pathlib.Path:
        """What bubblewrap mounts at `bound`: the root's path of that name, every link in it followed here."""
        return pathlib.Path(os.path.realpath(self._in_root(bound)))

    def _is_outside_the_root(self, source: pathlib.Path) -> bool:
        return not source.is_relative_to(os.path.realpath(self.root))

    def sources_outside_the_root(self) -> dict[str, str]:
        """Every bound path whose bind the launch would take from outside the guest root.

        Returns:
            Guest path of each such bind, to where on this file system its source resolves.
        """
        sources = {bound: self._bind_source(bound) for bound in self.bound}
        return {str(bound): str(source) for bound, source in sources.items() if self._is_outside_the_root(source)}

    def absent_sources(self, required: Collection[pathlib.PurePosixPath]) -> dict[str, str]:
        """Every required bound path whose bind has no source in the root, which fails each launch.

        Args:
            required: The bound paths the launch fails without, where it skips any other the root lacks.

        Returns:
            Guest path of each such bind, to the path on this file system the launch would find nothing at.

        Raises:
            ValueError: If a required path is not a bound path.
        """
        unbound = [str(path) for path in required if path not in self.bound]
        if unbound:
            raise ValueError(f'required paths are bound paths: {unbound}')
        sources = {bound: self._bind_source(bound) for bound in required}
        return {str(bound): f'{source} does not exist' for bound, source in sources.items() if not source.exists()}

    def _read_from(self, path: pathlib.PurePosixPath) -> pathlib.Path | None:
        """Where on this file system the guest reads `path` from, or None when no mount holds it.

        Args:
            path: A guest path with no link above its last component.

        Raises:
            UnreachableError: If the mount that would hold it has its source outside the root, or has none.
        """
        bound = next((bound for bound in self.bound if path.is_relative_to(bound)), None)
        if bound is None:
            return None
        source = self._bind_source(bound)
        if self._is_outside_the_root(source):
            raise UnreachableError(f'{bound} is bound from {source}, outside the guest root')
        if not source.exists():
            raise UnreachableError(f'{bound} does not exist')
        return source / path.relative_to(bound)

    def _is_above_a_mount(self, path: pathlib.PurePosixPath) -> bool:
        # bubblewrap makes a mount's parent directories with the mount, and skips a bind whose source is absent.
        return any(bound.is_relative_to(path) and self._in_root(bound).exists() for bound in self.bound)

    def resolve(self, path: pathlib.PurePosixPath) -> pathlib.PurePosixPath:
        """Resolve a guest path as the guest's kernel would, following every link on the way.

        Each step is a guest path. Inside a mount it is read from the mount's source, and a link's target is read
        against the guest's file system, never this one: an absolute target restarts at the guest's `/`, and `..`
        at a bound path leads to that path's parent in the guest, wherever the root's link of that name points.

        Args:
            path: An absolute guest path.

        Returns:
            The link-free guest path it names.

        Raises:
            ValueError: If `path` is not absolute.
            UnreachableError: If the chain leaves what the launch binds, reaches a path the root lacks, passes
                through a file as though it were a directory, passes through a bound path whose source lies outside
                the root, or follows more links than the kernel would.
        """
        return self._resolve(path, {})

    def _resolve(
        self, path: pathlib.PurePosixPath, searched: dict[pathlib.PurePosixPath, int]
    ) -> pathlib.PurePosixPath:
        """Resolve as `resolve` does, and state in `searched` the mode of each directory of the root passed through."""
        if not path.is_absolute():
            raise ValueError(f'{path} is not an absolute guest path')
        links: dict[str, None] = {}
        try:
            return self._walk(path, links, searched)
        except UnreachableError as exc:
            if not links:
                raise
            raise UnreachableError(f'{exc}, following {", then ".join(links)}') from None

    def _walk(
        self, path: pathlib.PurePosixPath, links: dict[str, None], searched: dict[pathlib.PurePosixPath, int]
    ) -> pathlib.PurePosixPath:
        """Resolve an absolute guest path.

        Args:
            path: The path to resolve.
            links: Filled with each link followed, once, as `guest path -> target`.
            searched: Filled with each directory read from a mount in which the walk looked a name up, to its mode.
                A directory above the mounts is bubblewrap's own and is left out.
        """
        pending = list(reversed(path.parts[1:]))
        resolved = _GUEST_ROOT
        followed = 0
        while pending:
            part = pending.pop()
            if part == '.':
                continue
            if part == '..':
                resolved = resolved.parent
                continue
            step = resolved / part
            host = self._read_from(step)
            if host is None:
                if not self._is_above_a_mount(step):
                    raise UnreachableError(f'{step} is outside what the guest binds')
                resolved = step
                continue
            try:
                mode = host.lstat().st_mode
            except FileNotFoundError:
                raise UnreachableError(f'{step} does not exist') from None
            if stat.S_ISLNK(mode):
                followed += 1
                if followed > _MAX_LINKS:
                    raise UnreachableError(f'more than {_MAX_LINKS} links followed, the last at {step}')
                written = os.readlink(host)
                links[f'{step} -> {written}'] = None
                target = pathlib.PurePosixPath(written)
                if target.is_absolute():
                    resolved = _GUEST_ROOT
                if written.endswith(_DIRECTORY_ENDINGS):
                    pending.append('.')  # popped after the target's last part, which then has to be a directory
                pending.extend(reversed(target.parts[1:] if target.is_absolute() else target.parts))
                continue
            if pending and not stat.S_ISDIR(mode):
                raise UnreachableError(f'{step} is not a directory')
            if pending:
                searched[step] = mode
            resolved = step
        return resolved

    def _listed_from(self, directory: pathlib.PurePosixPath) -> pathlib.Path | None:
        """Where on this file system the guest lists a PATH entry from, or None for a directory above the mounts.

        Raises:
            UserDependentError: If some user cannot search the entry, or a directory of the root on the way to it.
            UnreachableError: If the entry does not resolve inside the guest, or resolves to a path that is not a
                directory.
        """
        searched: dict[pathlib.PurePosixPath, int] = {}
        try:
            resolved = self._resolve(directory, searched)
        except UnreachableError:
            _require_searchable_by_every_user(searched)  # filled as far as the walk got
            raise
        _require_searchable_by_every_user(searched)
        location = self._read_from(resolved)
        if location is None:
            return None
        mode = location.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise UnreachableError(f'{resolved} is not a directory')
        _require_searchable_by_every_user({resolved: mode})
        return location

    def unusable_path_entries(self, search_path: Sequence[pathlib.PurePosixPath]) -> dict[str, str]:
        """Every entry of the guest's PATH that is not a directory the guest has, or that some user cannot search.

        A shell passes over an entry it cannot search, and runs what the entry holds where it can. So an entry
        that the root's modes close to some users gives those users a different command from the rest, for any
        name the entry holds, and is a finding here whatever it holds.

        Args:
            search_path: The guest's PATH, one absolute guest directory per entry.

        Returns:
            Each such entry, to where its chain ends or to the directory that some user cannot search.

        Raises:
            ValueError: If a PATH entry is not absolute.
        """
        unusable: dict[str, str] = {}
        for directory in search_path:
            try:
                self._listed_from(directory)
            except UnreachableError as exc:
                unusable[str(directory)] = str(exc)
        return unusable

    def dangling_commands(self, search_path: Sequence[pathlib.PurePosixPath]) -> dict[str, str]:
        """Every link on the guest's PATH the guest cannot follow to its end.

        Args:
            search_path: The guest's PATH, one absolute guest directory per entry.

        Returns:
            Guest path of each such command, to where its chain ends and the links that lead there.

        Raises:
            ValueError: If a PATH entry is not absolute.
            UnreachableError: If a PATH entry is one of `unusable_path_entries`.
        """
        dangling: dict[str, str] = {}
        for directory in search_path:
            location = self._listed_from(directory)
            if location is None:  # a directory above the mounts, which holds their mount points and no link
                continue
            with os.scandir(location) as entries:
                links = sorted(entry.name for entry in entries if entry.is_symlink())
            for name in links:
                try:
                    self.resolve(directory / name)
                except UnreachableError as exc:
                    dangling[str(directory / name)] = str(exc)
        return dangling

    def _regular_file(self, path: pathlib.PurePosixPath) -> tuple[pathlib.PurePosixPath, int]:
        """Resolve a guest path to a regular file that every user can reach.

        Args:
            path: An absolute guest path.

        Returns:
            The link-free guest path of the file, and the file's mode.

        Raises:
            ValueError: If `path` is not absolute.
            UserDependentError: If the path passes through a directory of the root that some user cannot search,
                whether or not it then leads to a file.
            UnreachableError: If the path does not resolve inside the guest, or resolves to anything but a regular
                file.
        """
        searched: dict[pathlib.PurePosixPath, int] = {}
        try:
            resolved = self._resolve(path, searched)
        except UnreachableError:
            _require_searchable_by_every_user(searched)  # filled as far as the walk got
            raise
        _require_searchable_by_every_user(searched)
        location = self._read_from(resolved)
        mode = None if location is None else location.lstat().st_mode  # None: a directory above the mounts
        if mode is None or not stat.S_ISREG(mode):
            raise UnreachableError(f'{resolved} is not a file')
        return resolved, mode

    def _require_command(self, path: pathlib.PurePosixPath) -> None:
        """Hold a guest path to a regular file that every user can reach and execute.

        Raises:
            ValueError: If `path` is not absolute.
            UserDependentError: If some users can run the file and others cannot.
            UnreachableError: If no user can: the path leads to no regular file, or to one without an execute bit.
        """
        resolved, mode = self._regular_file(path)
        executable_by = mode & _EXECUTABLE_BY_EVERY_USER
        if not executable_by:
            raise UnreachableError(f'{resolved} is not executable by any user')
        if executable_by != _EXECUTABLE_BY_EVERY_USER:
            raise UserDependentError(f'{resolved} is executable by some users and not by others')

    def _why_not_every_user_runs(self, candidates: Sequence[pathlib.PurePosixPath]) -> str | None:
        """Search the candidates in order for the one file that every user's search ends at and can execute.

        Returns:
            None where there is one, and otherwise the finding at each candidate looked at.
        """
        findings: list[str] = []
        for candidate in candidates:
            try:
                self._require_command(candidate)
            except UserDependentError as exc:
                return '; '.join([*findings, str(exc)])
            except UnreachableError as exc:
                findings.append(str(exc))
            else:
                return None
        return '; '.join(findings)

    def missing_commands(
        self, commands: Sequence[pathlib.PurePosixPath], search_path: Sequence[pathlib.PurePosixPath]
    ) -> dict[str, str]:
        """Every command the guest is meant to have and cannot run as every user.

        A bare name is found as a shell finds it: in the first PATH entry that holds an executable file of that
        name. An entry is passed over where no user would find the command in it: it lacks the name, or holds a
        file of that name with no execute bit. Where the root's modes open a file to some users only, a shell
        would end its search there for those users and go on for the rest. The command is then missing at that
        entry, whatever a later entry holds. That is so at a file that only some users can execute, and at a link
        of that name that leads through a directory some user cannot search.

        The name is looked for in the entries the guest can use. An entry among `unusable_path_entries` is that
        method's finding, made once for the entry, and is left out of every command's search here. An absolute
        guest path is looked for at that path alone.

        Args:
            commands: Each command, as a bare name or as an absolute guest path.
            search_path: The guest's PATH, one absolute guest directory per entry.

        Returns:
            Each such command as it was given, to the finding at every path it was looked for.

        Raises:
            ValueError: If a command is neither a bare name nor an absolute path, or a PATH entry is not absolute.
        """
        malformed = [str(command) for command in commands if not command.is_absolute() and len(command.parts) != 1]
        if malformed:
            raise ValueError(f'commands are bare names or absolute guest paths: {malformed}')
        unusable = self.unusable_path_entries(search_path)
        usable = [directory for directory in search_path if str(directory) not in unusable]
        missing: dict[str, str] = {}
        for command in commands:
            candidates = [command] if command.is_absolute() else [directory / command for directory in usable]
            finding = self._why_not_every_user_runs(candidates) if candidates else _NO_USABLE_PATH_ENTRY
            if finding is not None:
                missing[str(command)] = finding
        return missing

    def missing_files(self, files: Sequence[pathlib.PurePosixPath]) -> dict[str, str]:
        """Every file the guest is meant to have and cannot read, whichever user it runs as.

        Args:
            files: Each file, as an absolute guest path.

        Returns:
            Each such file as it was given, to where its chain ends.

        Raises:
            ValueError: If a file is not an absolute guest path.
        """
        missing: dict[str, str] = {}
        for file in files:
            try:
                resolved, mode = self._regular_file(file)
            except UnreachableError as exc:
                missing[str(file)] = str(exc)
                continue
            if mode & _READABLE_BY_EVERY_USER != _READABLE_BY_EVERY_USER:
                missing[str(file)] = f'{resolved} is not readable by every user'
        return missing


def _search_path(value: str) -> tuple[pathlib.PurePosixPath, ...]:
    return tuple(pathlib.PurePosixPath(entry) for entry in value.split(':'))


def parser() -> argparse.ArgumentParser:
    """The command line the image build hands this module."""
    arguments = argparse.ArgumentParser(
        description=(
            "Fail on a command on the guest's PATH the guest cannot resolve, and on a named command or file it lacks."
        )
    )
    arguments.add_argument('--root', required=True, type=pathlib.Path, help='the guest root on this file system')
    arguments.add_argument('--path', required=True, type=_search_path, help="the guest's PATH, colon-separated")
    arguments.add_argument(
        '--required',
        required=True,
        nargs='+',
        type=pathlib.PurePosixPath,
        metavar='BOUND',
        help='a guest path the launch binds from the root and fails without',
    )
    arguments.add_argument(
        '--if-present',
        default=(),
        nargs='+',
        type=pathlib.PurePosixPath,
        metavar='BOUND',
        help='a guest path the launch binds from the root where the root has it',
    )
    arguments.add_argument(
        '--commands',
        required=True,
        nargs='+',
        type=pathlib.PurePosixPath,
        metavar='COMMAND',
        help='a command the guest is meant to have: a name to find on its PATH, or an absolute guest path',
    )
    arguments.add_argument(
        '--files',
        default=(),
        nargs='+',
        type=pathlib.PurePosixPath,
        metavar='FILE',
        help='a file the guest is meant to have, which every user can read: an absolute guest path',
    )
    return arguments


def _listed(findings: dict[str, str]) -> str:
    return '\n'.join(f'  {path}: {finding}' for path, finding in findings.items())


def main(argv: Sequence[str] | None = None) -> None:
    args = parser().parse_args(argv)
    view = GuestView(args.root, (*args.required, *args.if_present))
    outside = view.sources_outside_the_root()
    if outside:
        raise SystemExit(f'bound paths the launch would take from outside the guest root:\n{_listed(outside)}')
    absent = view.absent_sources(args.required)
    if absent:
        raise SystemExit(f'bound paths the launch requires and the guest root lacks:\n{_listed(absent)}')
    unusable = view.unusable_path_entries(args.path)
    if unusable:
        raise SystemExit(
            f"entries of the guest's PATH that are not directories every user can search in the guest:\n"
            f'{_listed(unusable)}'
        )
    dangling = view.dangling_commands(args.path)
    if dangling:
        raise SystemExit(f"commands on the guest's PATH that do not resolve in the guest:\n{_listed(dangling)}")
    missing = view.missing_commands(args.commands, args.path)
    if missing:
        raise SystemExit(f'commands the guest is meant to have and cannot run:\n{_listed(missing)}')
    unread = view.missing_files(args.files)
    if unread:
        raise SystemExit(f'files the guest is meant to have and cannot read:\n{_listed(unread)}')


if __name__ == '__main__':
    main()
