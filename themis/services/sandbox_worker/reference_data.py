"""The reference data every session's guest reads, whatever the session's data scope.

See family-data.md §"Reference data is served to every session". Reference data is what the guest's tools need
and no family and no Project owns: the registry records none of it, so a data scope neither includes nor excludes
it. The deployment holds it as objects of its resources bucket, each resource's in a directory that the resource
declares, and the guest reads each resource under a directory of its own below `GUEST_ROOT`, through the file
channel. `checked_files` holds a resource to both directories, so no resource serves another object of the bucket
or takes a name outside its own.

A `Resource` is one kind of such data. When an execution starts, the worker asks storage whether its account can
read the bucket (`require_readable`). It then asks each resource it serves (`session_files.REFERENCE_DATA`) which
files it has, and `checked_files` checks every one and returns them for the session's file map, each at the
generation the bucket holds. A resource is told nothing about the session, so its files cannot depend on the
session's data scope or on anything else the session carries. A resource may have no file, and the map then holds
nothing of it.

The deployment's own jobs write the objects and the deployment grants the worker the bucket, so no session's
records can be wrong about either. Every failure to read reference data is therefore the deployment's fault: it is
raised as `ReferenceFaultError`, a fault that leaves the work item for a fresh spawn, and never a verdict.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Protocol

from themis.family_data import guest_paths
from themis.services.sandbox_worker import file_channel, file_checks, object_storage

# The guest directory all reference data lies under, each resource in a directory named by its id. It lies outside
# `/data`, where any path-safe family id may name a directory.
GUEST_ROOT = '/reference'
_BUCKET_REFUSES = (
    'the resources bucket refuses the sandbox account, or does not exist under the name the deployment hands the worker'
)


class ReferenceFaultError(Exception):
    """The resources bucket does not hold reference data as the worker can serve it.

    The message is for the worker's log. Where an object is at fault it names the object, which the deployment's
    own records name too.
    """


@dataclasses.dataclass(frozen=True)
class ReferenceFile:
    """One file of a resource.

    Attributes:
        object_name: The name of the file's object in the resources bucket, a plain path in the directory the
            resource declares.
        guest_path: The name the guest reads the file under: the resource's directory below `GUEST_ROOT`, and
            after it one or more segments of letters, digits, `.`, `_` and `-`, none of them `.` or `..`.
    """

    object_name: str
    guest_path: str


class Resource(Protocol):
    """One kind of reference data: objects of one directory of the resources bucket, served under `GUEST_ROOT/<id>/`.

    `checked_files` is what holds an implementation to the two directories and to the form of a file's names.
    """

    @property
    def id(self) -> str:
        """The name of the resource's guest directory, one path-safe segment, which also names it in a fault."""
        ...

    @property
    def directory(self) -> str:
        """The directory of the resources bucket that every object of the resource lies under.

        It is the prefix of their names, without a slash at either end.
        """
        ...

    def files(self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float) -> Sequence[ReferenceFile]:
        """The files the resource has, the same for every session, which may be none.

        Args:
            bucket: The deployment's resources bucket.
            reads: Asks the bucket, for a resource that has to look for its objects.
            deadline: The `time.monotonic()` reading by which the checks of all reference data have to be done.

        Raises:
            ReferenceFaultError: The bucket lacks what the resource has to find there.
        """
        ...


def require_readable(reads: object_storage.CloudStorage, bucket: str, *, deadline: float) -> None:
    """Pass when the resources bucket `bucket` exists and admits the worker's account, as `reads` finds by `deadline`.

    The start asks this before `checked_files`, under a bound of its own: where the session's scope lists no family
    it is the worker's first request to storage, which waits for the account's token and for a connection as well.

    Raises:
        ReferenceFaultError: The bucket refuses the sandbox account, or does not exist under its name.
        object_storage.StorageFaultError: Storage could not answer.
        TimeoutError: It had not answered by `deadline`.
    """
    try:
        file_checks.require_readable(reads, bucket, deadline=deadline)
    except object_storage.StorageRefusedError as error:
        raise ReferenceFaultError(_BUCKET_REFUSES) from error


def checked_files(
    resources: Sequence[Resource], *, bucket: str, reads: object_storage.CloudStorage, deadline: float
) -> dict[str, object_storage.PinnedObject]:
    """Ask each of `resources` for its files, and return each for a session's file map, checked and pinned.

    Args:
        resources: The resources to serve, each with an id of its own.
        bucket: The deployment's resources bucket, which `require_readable` has passed.
        reads: Asks the bucket about each object, and is handed to each resource.
        deadline: The `time.monotonic()` reading by which the resources have to have answered and the checks have
            to be done.

    Returns:
        Each file's guest path with its object, at the generation the bucket holds.

    Raises:
        ReferenceFaultError: The bucket refuses the sandbox account, it holds no object under a file's name, or
            a resource reports what it lacks.
        ValueError: A resource's id is not one path-safe segment, two resources share an id, or a resource names
            a file whose object lies outside the directory of the bucket that the resource declares or has no
            plain name, whose guest path is not the resource's guest directory followed by plain segments, or
            whose guest path another file has. The message names the resource by its id.
        object_storage.StorageFaultError: Storage could not answer.
        TimeoutError: The checks ran past `deadline`.
    """
    ids = [resource.id for resource in resources]
    # An id with a slash would name a directory inside another resource's.
    if not all(guest_paths.is_path_safe(resource_id) for resource_id in ids):
        raise ValueError(f'an id of a resource of reference data is not one path-safe segment: {sorted(ids)}')
    if len(set(ids)) != len(ids):
        raise ValueError(f'two resources of reference data share an id, and so a guest directory: {sorted(ids)}')
    try:
        files = [
            (resource.id, file)
            for resource in resources
            for file in _own(resource, resource.files(bucket=bucket, reads=reads, deadline=deadline))
        ]
        return _pinned(files, bucket=bucket, reads=reads, deadline=deadline)
    except object_storage.StorageRefusedError as error:
        raise ReferenceFaultError(_BUCKET_REFUSES) from error


def _own(resource: Resource, files: Sequence[ReferenceFile]) -> Sequence[ReferenceFile]:
    """`files`, once each lies in the two directories of `resource` under a plain name, and none shares a guest path.

    Raises:
        ValueError: An object lies outside the resource's directory of the bucket or its name is no plain path, a
            guest path is not the resource's guest directory followed by plain segments, or two files have the
            same guest path.
    """
    for file in files:
        _require_own_object(resource, file.object_name)
        _require_own_guest_path(resource, file.guest_path)
    paths = [file.guest_path for file in files]
    if len(set(paths)) != len(paths):
        raise ValueError(f'reference data {resource.id!r} names two files under one guest path')
    return files


def _require_own_object(resource: Resource, object_name: str) -> None:
    """Pass when `object_name` is a plain path in the directory of the bucket that `resource` declares.

    Raises:
        ValueError: It is not.
    """
    directory = f'{resource.directory}/'
    if not object_name.startswith(directory):
        raise ValueError(
            f'reference data {resource.id!r} names the object {object_name!r}, outside its directory {directory} '
            'of the resources bucket'
        )
    if not file_checks.is_plain_path(object_name):
        raise ValueError(
            f'reference data {resource.id!r} names the object {object_name!r}, whose name has an empty, "." or '
            '".." segment, or a NUL'
        )


def _require_own_guest_path(resource: Resource, guest_path: str) -> None:
    """Pass when `guest_path` is the guest directory of `resource` followed by one or more plain segments.

    A plain segment is one the file channel takes in a name (`file_channel.is_name`) that is neither `.` nor `..`.

    Raises:
        ValueError: It is not.
    """
    directory = f'{GUEST_ROOT}/{resource.id}/'
    if not guest_path.startswith(directory) or guest_path == directory:
        raise ValueError(
            f'reference data {resource.id!r} names a file at {guest_path!r}, outside its guest directory {directory}'
        )
    if not file_channel.is_name(guest_path) or not file_checks.is_plain_path(guest_path.removeprefix(directory)):
        raise ValueError(
            f'reference data {resource.id!r} names a file at {guest_path!r}, which is not {directory} followed by '
            'plain segments: one or more of letters, digits, ".", "_" and "-" each, and none of them "." or ".."'
        )


def _pinned(
    files: Sequence[tuple[str, ReferenceFile]], *, bucket: str, reads: object_storage.CloudStorage, deadline: float
) -> dict[str, object_storage.PinnedObject]:
    """Each of `files`, a resource's id and one of its files, by its guest path at the generation `bucket` holds.

    Raises:
        ReferenceFaultError: The bucket holds no object under a file's name.
        object_storage.StorageRefusedError: Storage refuses the worker's account.
        object_storage.StorageFaultError: Storage could not answer.
        TimeoutError: Storage had not answered for all of them by `deadline`.
    """
    try:
        pinned = file_checks.pinned(reads, [(bucket, file.object_name) for _, file in files], deadline=deadline)
    except file_checks.NoSuchObjectError as error:
        resource_id, file = files[error.position]
        raise ReferenceFaultError(
            f'{file.object_name} of reference data {resource_id!r}, in the resources bucket, fails the check that '
            f'{file_checks.Check.STORED.value}'
        ) from error
    return {file.guest_path: object_ for (_, file), object_ in zip(files, pinned, strict=True)}
