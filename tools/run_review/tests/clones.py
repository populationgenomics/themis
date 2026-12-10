"""A git repository standing in for a run's collected clone, and the widget assets a run commits to it."""

from __future__ import annotations

import pathlib
import subprocess
from collections.abc import Callable

from google.protobuf import any_pb2, message

from themis.widgets.models import checklist_pb2
from tools.run_review import widget_record

# Field 1000 with a varint payload: what a newer writer's field reads as to these stubs.
UNKNOWN_FIELD = bytes([0xC0, 0x3E, 0x01])


def git(repository: pathlib.Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ['git', '-C', str(repository), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def init(directory: pathlib.Path) -> pathlib.Path:
    """Make `directory` a clone whose run pushed nothing: an origin, as the clone tool leaves one, and no branch."""
    directory.mkdir(parents=True, exist_ok=True)
    git(directory, 'init', '-q', '-b', 'main')
    git(directory, 'config', 'user.email', 'agent@example.org')
    git(directory, 'config', 'user.name', 'agent')
    git(directory, 'remote', 'add', 'origin', 'http://127.0.0.1:1/stopped')
    return directory


def commit(clone: pathlib.Path, path: str, payload: bytes) -> None:
    """Commit `payload` at `path`, and move `main` under `origin/` to it, as the clone tool leaves a run's branch."""
    (clone / path).parent.mkdir(parents=True, exist_ok=True)
    (clone / path).write_bytes(payload)
    git(clone, 'add', path)
    git(clone, 'commit', '-q', '-m', 'revision')
    git(clone, 'update-ref', widget_record.FINAL_REVISION, 'HEAD')


def left_by_a_run(path: str, record: bytes | None) -> Callable[[pathlib.Path], None]:
    """What makes a directory the clone of a run that left a working document, and `record` at `path` unless None."""

    def fill(directory: pathlib.Path) -> None:
        init(directory)
        commit(directory, 'working_document.md', b'# draft\n')
        if record is not None:
            commit(directory, path, record)

    return fill


def head(clone: pathlib.Path) -> str:
    return git(clone, 'rev-parse', 'HEAD').strip()


def lose_object(clone: pathlib.Path, revision: str) -> None:
    """Delete the object `revision` names from the clone's store, as a damaged clone has lost it."""
    object_id = git(clone, 'rev-parse', revision).strip()
    (clone / '.git' / 'objects' / object_id[:2] / object_id[2:]).unlink()


def asset(payload: message.Message) -> bytes:
    """`payload` as the worker stores a widget asset: wrapped in an Any, its validation rules unchecked."""
    wrapped = any_pb2.Any()
    wrapped.Pack(payload)
    return wrapped.SerializeToString()


def checklist_asset() -> bytes:
    """A checklist that keeps its rules, as an asset: a widget of another type than a scenario's record."""
    return asset(checklist_pb2.Checklist(items=[checklist_pb2.Checklist.Item(id='item-1', label='An item')]))
