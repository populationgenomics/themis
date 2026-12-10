"""The guest paths of a family's files, and the grammar every such path meets.

A guest path is the name under which the sandbox guest reads a file through the worker's file channel. It is
a path in form, and no file lies at it in the guest's file system. The layout is
`docs/design/family-data.md` §"The guest layout": a family is one directory under
`/data`, a file set's place in it follows from its kind alone, and every component of a path is built
from the registry's ids. The one exception is a file of a set of annotation tables, which lies in the
set's directory under its own file name. The kinds, the path-safe class, the form of a file name and the
grammar are the contract's (`schema/proto/themis/rpc/sample_metadata.proto`). The sample metadata service
builds every guest path through the functions here, and the sandbox worker checks each path it is handed
with `require_guest_path` before it serves a file under it. Code in the guest that finds a session's sets of
annotation tables among the guest paths the channel lists tells such a set's directory by
`annotation_tables_file_set_id`.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable

from themis.rpc import sample_metadata_pb2

# The name of the manifest among the files of a set of annotation tables.
MANIFEST_FILE_NAME = 'manifest.json'

MAX_GUEST_PATH_CHARS = 240
MAX_FILE_NAME_CHARS = 80

# The directory of the layout that every family's directory lies under.
ROOT = '/data'
_PATH_SAFE = re.compile(r'[A-Za-z0-9_-]{1,64}')
_FILE_NAME_FORM = r'[A-Za-z0-9_-]+(\.[a-z0-9]+)+'
_FILE_NAME = re.compile(_FILE_NAME_FORM)
_GUEST_PATH = re.compile(rf'/data/[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)?/{_FILE_NAME_FORM}')
# The contract's rule for a file name, as a refusal words it.
FILE_NAME_RULE = (
    f'at most {MAX_FILE_NAME_CHARS} characters, a stem of [A-Za-z0-9_-] and after it one or more extensions, '
    'each a dot and characters of [a-z0-9]'
)

# Each per-sample kind's file suffix and the suffix its index adds to the file's name.
_PER_SAMPLE_SUFFIXES = {
    sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS: ('.cram', '.crai'),
    sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF: ('.g.vcf.gz', '.tbi'),
    sample_metadata_pb2.FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS: ('.repeats.vcf.gz', '.tbi'),
}
# Each family-level indexed kind's name prefix, file suffix and index suffix.
_FAMILY_LEVEL_NAMES = {
    sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS: ('sv', '.vcf.gz', '.tbi'),
    sample_metadata_pb2.FILE_SET_KIND_COPY_NUMBER_CALLS: ('cnv', '.vcf.gz', '.tbi'),
}
_TABLES_DIRECTORY_PREFIX = 'annotation-tables-'

# The kinds made from one sample by definition, which lie in that sample's directory under its name.
PER_SAMPLE_KINDS = frozenset(_PER_SAMPLE_SUFFIXES)
# The kinds of one file and its index: every kind but annotation tables.
INDEXED_KINDS = PER_SAMPLE_KINDS | frozenset(_FAMILY_LEVEL_NAMES)


class NotPathSafeError(ValueError):
    """An id that would become a path component is not path-safe.

    Attributes:
        what: Which component it is: `family id`, `sample id` or `file set id`.
    """

    def __init__(self, what: str) -> None:
        super().__init__(f'the {what} is not path-safe: 1 to 64 characters of [A-Za-z0-9_-]')
        self.what = what


class FileNameError(ValueError):
    """A name is no file name of the contract, so no file lies under it. The message does not repeat the name."""

    def __init__(self) -> None:
        super().__init__(f'a file of a set of annotation tables has no file name of the contract: {FILE_NAME_RULE}')


class GuestPathError(ValueError):
    """A path is not a guest path of the contract's grammar. The message does not repeat the path."""


@dataclasses.dataclass(frozen=True)
class IndexedPaths:
    """The guest paths of a file and of its index, which lies beside it under the file's name plus a suffix."""

    file: str
    index: str


def is_path_safe(value: str) -> bool:
    """Whether `value` is 1 to 64 characters of `[A-Za-z0-9_-]`, the only form a path component takes."""
    return _PATH_SAFE.fullmatch(value) is not None


def is_file_name(name: str) -> bool:
    """Whether `name` is a file name of the contract, the only form the last segment of a guest path takes.

    A file name has at most `MAX_FILE_NAME_CHARS` characters: a stem of `[A-Za-z0-9_-]`, and after it one or
    more extensions, each a dot and characters of `[a-z0-9]`. So it holds no `/`, does not begin with a dot,
    and is neither `.` nor `..`.
    """
    return len(name) <= MAX_FILE_NAME_CHARS and _FILE_NAME.fullmatch(name) is not None


def per_sample_paths(kind: sample_metadata_pb2.FileSetKind, *, family_id: str, sample_id: str) -> IndexedPaths:
    """Where the file set of a per-sample kind lies: in the sample's directory, named by the sample.

    Args:
        kind: One of `PER_SAMPLE_KINDS`.
        family_id: The family the sample belongs to.
        sample_id: The one sample the set was made from.

    Raises:
        NotPathSafeError: `family_id` or `sample_id` is not path-safe.
        ValueError: `kind` is not a per-sample kind.
    """
    if kind not in _PER_SAMPLE_SUFFIXES:
        raise ValueError(f'kind {kind} is not a per-sample kind')
    suffix, index_suffix = _PER_SAMPLE_SUFFIXES[kind]
    directory = f'{_family_directory(family_id)}/{_component("sample id", sample_id)}'
    file = f'{directory}/{sample_id}{suffix}'
    return IndexedPaths(file=file, index=f'{file}{index_suffix}')


def family_level_paths(kind: sample_metadata_pb2.FileSetKind, *, family_id: str, file_set_id: str) -> IndexedPaths:
    """Where an indexed file set of a family-level kind lies: in the family's directory, named by kind and id.

    Args:
        kind: Structural-variant calls or copy-number calls.
        family_id: The family whose file set it is.
        file_set_id: The registry's id for the set's record.

    Raises:
        NotPathSafeError: `family_id` or `file_set_id` is not path-safe.
        ValueError: `kind` is a per-sample kind or annotation tables.
    """
    if kind not in _FAMILY_LEVEL_NAMES:
        raise ValueError(f'kind {kind} is not a family-level kind of one file and its index')
    prefix, suffix, index_suffix = _FAMILY_LEVEL_NAMES[kind]
    file = f'{_family_directory(family_id)}/{prefix}-{_component("file set id", file_set_id)}{suffix}'
    return IndexedPaths(file=file, index=f'{file}{index_suffix}')


def annotation_tables_paths(*, family_id: str, file_set_id: str, file_names: Iterable[str]) -> dict[str, str]:
    """Where each file of a set of annotation tables lies: in the set's own directory, under its own file name.

    Args:
        family_id: The family whose file set it is.
        file_set_id: The registry's id for the set's record.
        file_names: The name of each file of the set: the last segment of the name its object has in storage.
            The manifest is the file named `MANIFEST_FILE_NAME`.

    Returns:
        The guest path of each name's file.

    Raises:
        NotPathSafeError: `family_id` or `file_set_id` is not path-safe.
        FileNameError: A name is no file name of the contract (`is_file_name`).
        ValueError: A name is given twice, so two files would share a path.
    """
    set_id = _component('file set id', file_set_id)
    directory = f'{_family_directory(family_id)}/{_TABLES_DIRECTORY_PREFIX}{set_id}'
    paths: dict[str, str] = {}
    for name in file_names:
        if not is_file_name(name):
            raise FileNameError
        if name in paths:
            raise ValueError('a set of annotation tables holds one file of each name, and a name is given twice')
        paths[name] = f'{directory}/{name}'
    return paths


def annotation_tables_file_set_id(directory_name: str) -> str | None:
    """Which set of annotation tables a directory of that name holds, where it lies in a family's directory.

    The inverse of the directory `annotation_tables_paths` gives a set, for code that finds a session's sets
    among its guest paths.

    Args:
        directory_name: The component of a guest path that follows the family's directory, where the path has
            one before its file name.

    Returns:
        The file set's id, or `None` where the layout gives no set of annotation tables a directory of that name.
    """
    if not directory_name.startswith(_TABLES_DIRECTORY_PREFIX):
        return None
    file_set_id = directory_name.removeprefix(_TABLES_DIRECTORY_PREFIX)
    return file_set_id if is_path_safe(file_set_id) else None


def require_guest_path(path: str) -> None:
    """Check `path` against the contract's grammar for a guest path.

    Raises:
        GuestPathError: `path` is longer than `MAX_GUEST_PATH_CHARS` characters, or is not a plain path under
            `/data` of a family's directory, at most one directory below it, and a file with an extension.
    """
    if len(path) > MAX_GUEST_PATH_CHARS:
        raise GuestPathError(f'a guest path has at most {MAX_GUEST_PATH_CHARS} characters')
    if _GUEST_PATH.fullmatch(path) is None:
        raise GuestPathError(f'a guest path is a plain path to a file under {ROOT}/<family id>/')


def _family_directory(family_id: str) -> str:
    return f'{ROOT}/{_component("family id", family_id)}'


def _component(what: str, value: str) -> str:
    if not is_path_safe(value):
        raise NotPathSafeError(what)
    return value
