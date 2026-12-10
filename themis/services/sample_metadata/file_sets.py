"""A family's file sets: which of the registry's records are offered, checked against the contract's rules.

The one implementation of the selection and of the rules `schema/proto/themis/rpc/sample_metadata.proto`
states for a file set, over the port's records and so the same whichever adapter answered. A record made
from any sample outside the family is left out before any rule is checked. A record that breaks a rule is
a fault in the registry, raised and never dropped or truncated, because a session that silently lacks a
file reads as a family without that data. The rules here are a file set's own, its sample ids included,
and the bounds on a family's file sets and their files; a rule about a family's members belongs to the
family's description and is not checked here. The rules come in two layers. `family_file_set_records`
holds a family's file sets to every rule but those on their files, which is what an answer that lists the
sets without their files is held to. `family_file_sets` adds the rules on the files of every set, and
`sample_reads` those on the files of one. The form of a storage location is stated here too
(`object_name`). A set of annotation tables is held to it, since each of its files is named from its
location. So are the two locations `sample_reads` answers, and the servicer holds every file it answers
to the worker to it. The two locations `sample_reads` answers are held to one rule more, because a browser
reads them through a URL (`_PLAIN_SEGMENTS_RULE`).
"""

from __future__ import annotations

import collections
import dataclasses
import re
from collections.abc import Sequence

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod

MAX_FILE_SETS_PER_FAMILY = 128
MAX_SAMPLES_PER_FILE_SET = 64
MAX_FILES_PER_FILE_SET = 16
MAX_STORAGE_URI_BYTES = 512

_PATH_SAFE_RULE = 'path-safe, 1 to 64 characters of [A-Za-z0-9_-]'
# The contract's rule for a storage location, as a fault words it.
STORAGE_URI_RULE = f'<scheme>://<storage>/<object> of at most {MAX_STORAGE_URI_BYTES} bytes'
# The storage's name runs to the first `/`, and the object's name is the rest verbatim.
_STORAGE_URI = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://[^/]+/(?P<object>.+)', re.DOTALL)
# A URL carries an object's name in its path, where `.` and `..` are steps and not names: a name with such
# a segment is read from a URL as another object, which can lie in another storage.
_PLAIN_SEGMENTS_RULE = 'an object name with no empty, "." or ".." segment between its slashes'
_STEP_SEGMENTS = frozenset({'', '.', '..'})


class RegistryFaultError(Exception):
    """The registry's records break a rule of the contract.

    The message names the family, sample, kind or record at fault by an id only where that id is
    path-safe, and a file of a record by its key on the same condition. It repeats no value that failed a
    check and no storage location.
    """


@dataclasses.dataclass(frozen=True)
class File:
    """One file of a file set: where the guest sees it, and where it lies in the dataset's storage."""

    guest_path: str
    storage_uri: str


@dataclasses.dataclass(frozen=True)
class FileSet:
    """One registry record that is a file set of a family: its kind, the samples it was made from and its files."""

    file_set_id: str
    kind: sample_metadata_pb2.FileSetKind
    sample_ids: tuple[str, ...]
    files: tuple[File, ...]


def object_name(storage_uri: str) -> str | None:
    """The name of the object that a storage location names, verbatim.

    Returns:
        The object's name, or `None` where `storage_uri` is not `<scheme>://<storage>/<object>` of at most
        `MAX_STORAGE_URI_BYTES` bytes, the form the contract states for a storage location.
    """
    try:
        size = len(storage_uri.encode('utf-8'))
    except UnicodeEncodeError:
        return None
    if size > MAX_STORAGE_URI_BYTES:
        return None
    located = _STORAGE_URI.fullmatch(storage_uri)
    return None if located is None else located['object']


def family_file_set_records(family_id: str, family: backend_mod.FamilyRecords) -> list[backend_mod.FileRecord]:
    """The records that are one family's file sets: those made only from its own samples, their files unchecked.

    Args:
        family_id: The registry's id for the family, which the caller has checked to be path-safe.
        family: The family's samples and records, as the port answered.

    Returns:
        Each offered record, in the port's order. Its id, its kind and its sample ids meet the contract's
        rules, and its files are as the port answered them.

    Raises:
        RegistryFaultError: The family has more file sets than the contract allows, a sample has two file
            sets of one per-sample kind, or a record's id or sample ids break a rule the contract states.
    """
    offered = [
        record for record in family.records if record.sample_ids and family.sample_ids.issuperset(record.sample_ids)
    ]
    if len(offered) > MAX_FILE_SETS_PER_FAMILY:
        raise RegistryFaultError(
            f'family {family_id!r} has {len(offered)} file sets; a family has at most {MAX_FILE_SETS_PER_FAMILY}'
        )
    for record in offered:
        _require_valid_samples(_where(family_id, record), record)
    _require_one_set_per_sample_and_kind(family_id, offered)
    return offered


def family_file_sets(family_id: str, family: backend_mod.FamilyRecords) -> list[FileSet]:
    """The file sets of one family: its records made only from its own samples, each with its guest paths.

    Args:
        family_id: The registry's id for the family, which the caller has checked to be path-safe.
        family: The family's samples and records, as the port answered.

    Returns:
        One file set for each offered record, in the port's order.

    Raises:
        RegistryFaultError: As `family_file_set_records`, or the name of a file breaks a rule the contract
            states.
        guest_paths.NotPathSafeError: `family_id` is not path-safe.
    """
    return [
        FileSet(
            file_set_id=record.record_id,
            kind=record.kind,
            sample_ids=record.sample_ids,
            files=_files(_where(family_id, record), family_id, record),
        )
        for record in family_file_set_records(family_id, family)
    ]


def sample_reads(family_id: str, family: backend_mod.FamilyRecords, sample_id: str) -> backend_mod.IndexedFile | None:
    """Where the aligned reads of one sample and their index lie in the dataset's storage.

    Args:
        family_id: The registry's id for the family, which the caller has checked to be path-safe.
        family: The family's samples and records, as the port answered.
        sample_id: The sample asked about.

    Returns:
        The two locations, each of the contract's form and with an object name of plain segments, or `None`
        where the family has no file set of aligned reads made from the sample, as it has none for a
        sample that is not its own.

    Raises:
        RegistryFaultError: As `family_file_set_records`, or a location of the sample's set is not of the
            contract's form, or its object name holds an empty, `.` or `..` segment. No other set's files
            are checked.
    """
    for record in family_file_set_records(family_id, family):
        files = record.files
        # `FileRecord` holds an `IndexedFile` for this kind, so the last test only narrows the type.
        if (
            record.kind != sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS
            or record.sample_ids != (sample_id,)
            or not isinstance(files, backend_mod.IndexedFile)
        ):
            continue
        for what, storage_uri in (('reads', files.file_uri), ('index', files.index_uri)):
            name = object_name(storage_uri)
            if name is None:
                raise RegistryFaultError(
                    f'{_where(family_id, record)}: the storage location registered for its {what} is not '
                    f'{STORAGE_URI_RULE}'
                )
            if not _STEP_SEGMENTS.isdisjoint(name.split('/')):
                raise RegistryFaultError(
                    f'{_where(family_id, record)}: the storage location registered for its {what} does not '
                    f'have {_PLAIN_SEGMENTS_RULE}'
                )
        return files
    return None


def _where(family_id: str, record: backend_mod.FileRecord) -> str:
    """The words a fault names `record` by, the record's id held to the contract's rule.

    Raises:
        RegistryFaultError: The record's id is not path-safe.
    """
    kind = sample_metadata_pb2.FileSetKind.Name(record.kind)
    if not guest_paths.is_path_safe(record.record_id):
        raise RegistryFaultError(
            f'family {family_id!r}: a record of kind {kind} has an id that is not {_PATH_SAFE_RULE}'
        )
    return f'record {record.record_id!r} of kind {kind} in family {family_id!r}'


def _require_valid_samples(where: str, record: backend_mod.FileRecord) -> None:
    count = len(record.sample_ids)
    if count > MAX_SAMPLES_PER_FILE_SET:
        raise RegistryFaultError(
            f'{where}: made from {count} samples; a file set is made from at most {MAX_SAMPLES_PER_FILE_SET}'
        )
    if len(set(record.sample_ids)) != count:
        raise RegistryFaultError(f'{where}: lists a sample more than once')
    if not all(guest_paths.is_path_safe(sample_id) for sample_id in record.sample_ids):
        raise RegistryFaultError(f'{where}: a sample it was made from has an id that is not {_PATH_SAFE_RULE}')
    if record.kind in guest_paths.PER_SAMPLE_KINDS and count != 1:
        raise RegistryFaultError(f'{where}: made from {count} samples; a file set of this kind is made from one')


def _files(where: str, family_id: str, record: backend_mod.FileRecord) -> tuple[File, ...]:
    files = record.files
    if isinstance(files, backend_mod.TableFiles):
        return _table_files(where, family_id, record.record_id, files)
    if record.kind in guest_paths.PER_SAMPLE_KINDS:
        (sample_id,) = record.sample_ids
        paths = guest_paths.per_sample_paths(record.kind, family_id=family_id, sample_id=sample_id)
    else:
        paths = guest_paths.family_level_paths(record.kind, family_id=family_id, file_set_id=record.record_id)
    return (File(paths.file, files.file_uri), File(paths.index, files.index_uri))


def _table_files(where: str, family_id: str, record_id: str, files: backend_mod.TableFiles) -> tuple[File, ...]:
    """The files of a set of annotation tables, each at its own file name in the set's directory.

    A file's name is the last segment of its object's name, so it is read only from a storage location of
    the contract's form.

    Raises:
        RegistryFaultError: The set holds more files than a file set may, the registry states no storage
            location for a file or one that is not of the contract's form, a file's object has no file name
            of the contract, two files have the same name, or no file is the manifest.
    """
    uris = files.uri_by_key
    if len(uris) > MAX_FILES_PER_FILE_SET:
        raise RegistryFaultError(f'{where}: holds {len(uris)} files; a file set holds at most {MAX_FILES_PER_FILE_SET}')
    key_of_name: dict[str, str] = {}
    for key, uri in uris.items():
        if not uri:
            raise RegistryFaultError(
                f'{where}: the registry states no storage location under {_key(key)}, as when it holds further '
                'keys there and no file'
            )
        in_storage = object_name(uri)
        if in_storage is None:
            raise RegistryFaultError(
                f'{where}: the storage location registered for {_file_under(key)} is not {STORAGE_URI_RULE}'
            )
        name = in_storage.rpartition('/')[2]
        if not guest_paths.is_file_name(name):
            raise RegistryFaultError(
                f'{where}: the object registered for {_file_under(key)} has no file name of the contract, which '
                f'is {guest_paths.FILE_NAME_RULE}'
            )
        if name in key_of_name:
            raise RegistryFaultError(
                f'{where}: the objects registered for {_file_under(key_of_name[name])} and for {_file_under(key)} '
                'have the same file name; a set holds one file of each name'
            )
        key_of_name[name] = key
    if guest_paths.MANIFEST_FILE_NAME not in key_of_name:
        raise RegistryFaultError(f'{where}: holds no file named {guest_paths.MANIFEST_FILE_NAME!r}')
    paths = guest_paths.annotation_tables_paths(family_id=family_id, file_set_id=record_id, file_names=key_of_name)
    return tuple(File(paths[name], uris[key]) for name, key in key_of_name.items())


def _file_under(key: str) -> str:
    """A file of a record as a fault names it: by the key the record holds it under."""
    return f'the file under {_key(key)}'


def _key(key: str) -> str:
    """A key of a record as a fault names it, which repeats the key only where it is path-safe."""
    return f'the key {key!r}' if guest_paths.is_path_safe(key) else 'a key that is not path-safe'


def _require_one_set_per_sample_and_kind(family_id: str, offered: Sequence[backend_mod.FileRecord]) -> None:
    record_ids: dict[tuple[sample_metadata_pb2.FileSetKind, str], list[str]] = collections.defaultdict(list)
    for record in offered:
        if record.kind in guest_paths.PER_SAMPLE_KINDS:
            (sample_id,) = record.sample_ids
            record_ids[record.kind, sample_id].append(record.record_id)
    for (kind, sample_id), ids in record_ids.items():
        if len(ids) > 1:
            raise RegistryFaultError(
                f'sample {sample_id!r} of family {family_id!r} has {len(ids)} active file sets of kind '
                f'{sample_metadata_pb2.FileSetKind.Name(kind)}, records {ids[0]!r} and {ids[1]!r}; '
                'a sample has at most one'
            )
