"""The record a run leaves: one widget asset of one payload type, at one path of the working document's repository.

A scenario names the path its record lives at and the type it holds. `decode` is the one reading of a record's
bytes: what the file carries, and whether the working document would draw it. `final` reads the record at the
final revision of a collected run's clone. It returns `NotHeld` for a run that left no record, and it raises for a
clone it cannot read, so a damaged clone never passes for a run that left nothing.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import subprocess
import typing
from collections.abc import Set as AbstractSet

from google.protobuf import descriptor, message

from themis.widgets import asset

# The working document's branch (docs/design/workbench-workspace.md), as the clone names it.
FINAL_REVISION = 'refs/remotes/origin/main'

_BLOB = 'blob'
# The mode of a tree entry that is a regular file begins with this; a symbolic link's and a submodule's do not.
_REGULAR_FILE = '100'
# The exit code of `git show-ref --exists`, which git has from 2.43, for a reference that is not there; 1 is one it
# cannot read.
_NO_SUCH_REFERENCE = 2
# The exit code of `git config --get` for a key that is not set.
_UNSET = 1


class RecordError(Exception):
    """The bytes at a record's path are not that record: no widget asset this build reads, or one of another type."""


class RepositoryError(Exception):
    """A directory cannot be read as a run's collected clone: it is no repository's top, or git fails on it."""


@dataclasses.dataclass(frozen=True)
class Held[RecordT: message.Message]:
    """The record the final revision `commit` holds.

    `fault` says why the working document does not draw the file, such as a rule the record breaks; None for a
    file it draws.
    """

    commit: str
    record: RecordT
    fault: str | None


@dataclasses.dataclass(frozen=True)
class NotHeld:
    """A run that left no record: it pushed no commit to main, so `commit` is None, or `commit` holds no such file."""

    commit: str | None


def decode[RecordT: message.Message](data: bytes, record_type: type[RecordT], where: str) -> tuple[RecordT, str | None]:
    """The `record_type` payload that the widget asset `data` carries, and why the file is not drawn, if it is not.

    The payload is read without its validation rules, because a run interrupted mid-edit can leave a record that
    breaks them, and its reader is still shown it. The second value is what the asset module says against the
    file as an asset the working document draws: a rule the payload breaks, or another encoding than the one
    assets are written in. It is None for a file that is drawn.

    Args:
        data: The file's bytes.
        record_type: The payload type the file is to hold.
        where: What names the file in an error, such as its path.

    Raises:
        RecordError: If the bytes are no widget asset this build reads, or carry another type.
    """
    try:
        payload = asset.parse(data)
    except asset.AssetError as e:
        raise RecordError(f'{where} does not decode as a widget asset: {e}') from e
    if not isinstance(payload, record_type):
        found = 'no widget asset' if payload is None else payload.DESCRIPTOR.full_name
        raise RecordError(f'{where} holds {found}, not the {record_type.DESCRIPTOR.full_name} asset expected there')
    try:
        asset.decode(data)
    except asset.AssetError as e:
        return payload, str(e)
    return payload, None


def rules_fault(record: message.Message, *, apart_from: AbstractSet[str] = frozenset()) -> str | None:
    """What the asset module says against `record` by the rules of its own type; None for a record that keeps them.

    With every rule asked, the words are those of `decode`'s second value for a file whose payload breaks a rule
    and that is otherwise an asset as the working document draws one, because the asset module reads a file's
    encoding before the rules of its payload. A second value of `decode` that is not this one is therefore said
    against the file, whatever the rules of its payload say.

    Args:
        record: The record to hold to the rules of its type.
        apart_from: The ids of rules that are not asked, as `asset.rules_fault` takes them. Left empty, every rule
            is asked.

    Raises:
        TypeError: If `record` is of no widget payload type, so the asset module has no rules to hold it to.
    """
    if not asset.is_payload_type(typing.cast('descriptor.Descriptor', record.DESCRIPTOR)):
        raise TypeError(f'{record.DESCRIPTOR.full_name} is no widget payload type')
    return asset.rules_fault(record, apart_from=apart_from)


def final[RecordT: message.Message](
    repository: pathlib.Path, path: str, record_type: type[RecordT]
) -> Held[RecordT] | NotHeld:
    """The record at `path` in the final revision of the run's clone `repository`, or that the run left none.

    `repository` is the clone's own top directory, the one holding its `.git`. A directory inside a work tree is
    not read as the repository around it.

    A run left none in two cases only, and each is told apart from damage as far as this goes:

    - The clone's own configuration names an origin, and there is no reference `refs/remotes/origin/main`: the run
      pushed no commit. A reference that is there and cannot be read, such as a file holding no object id, is
      damage. A reference lost from a truncated `packed-refs` reads as absent.
    - The reference names a commit, or a tag of one, whose tree git reads and which has no entry at `path`. A
      commit, a tree or a file that the object store has lost is damage.

    Raises:
        RecordError: If the tree's entry at `path` is not a regular file holding a `record_type` asset: a
            directory, a symbolic link or a submodule, or a file that is another asset or none.
        RepositoryError: If `repository` is not a repository's top directory, git cannot be run or cannot read the
            reference, the commit, its tree or the file, or the clone has neither the reference nor an origin.
    """
    if _git(repository, 'show-ref', '--exists', FINAL_REVISION, unless=_NO_SUCH_REFERENCE) is None:
        # Removing a clone's origin deletes the branches under it, which would read as a run that pushed nothing.
        if _git(repository, 'config', '--local', '--get', 'remote.origin.url', unless=_UNSET) is None:
            raise RepositoryError(
                f'{repository} has no {FINAL_REVISION} and no origin, so it is not a clone as the clone tool leaves '
                'one, and whether its run pushed a commit cannot be told'
            )
        return NotHeld(commit=None)
    commit = _git(repository, 'rev-parse', '--verify', f'{FINAL_REVISION}^{{commit}}').decode('ascii').strip()
    entry = _git(repository, 'ls-tree', '-z', '--full-tree', commit, '--', path)
    if not entry:
        return NotHeld(commit=commit)
    mode, kind, object_id = entry.partition(b'\t')[0].decode('ascii').split()
    if kind != _BLOB or not mode.startswith(_REGULAR_FILE):
        raise RecordError(f'{path} at {commit} is a {kind} of mode {mode}, not a regular file')
    record, fault = decode(_git(repository, 'cat-file', _BLOB, object_id), record_type, f'{path} at {commit}')
    return Held(commit=commit, record=record, fault=fault)


@typing.overload
def _git(repository: pathlib.Path, *args: str) -> bytes: ...
@typing.overload
def _git(repository: pathlib.Path, *args: str, unless: int) -> bytes | None: ...
def _git(repository: pathlib.Path, *args: str, unless: int | None = None) -> bytes | None:
    """The stdout of git run on the repository whose top directory is `repository`, or None for the code `unless`.

    Raises:
        RepositoryError: If git cannot be run, or exits with any other code than 0.
    """
    # The repository is named outright and every GIT_ variable dropped, so git neither searches the directories
    # above for one nor takes one, or its settings, from the caller's environment.
    environment = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv; the path is the round's own clone
            ['git', f'--git-dir={repository / ".git"}', *args],  # noqa: S607 — git as installed
            capture_output=True,
            check=False,
            env=environment,
        )
    except OSError as e:
        raise RepositoryError(f'git cannot be run to read {repository}: {e}') from e
    if result.returncode == 0:
        return result.stdout
    if result.returncode == unless:
        return None
    raise RepositoryError(
        f'`git {" ".join(args)}` on {repository} exited with code {result.returncode}: '
        f'{result.stderr.decode("utf-8", "replace").strip()}'
    )
