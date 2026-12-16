"""The checks every file passes before the worker serves it.

See family-data.md §"The worker checks every file". The sample metadata service states, for each file, where it
lies in storage and its guest path, which is the name the guest reads it under. `checked_files` turns that answer
into the session's file map, or fails on the first file that breaks a rule: all of a session's files are served, or
none. For each file that passes, the map holds the generation of the object that storage held when it was asked,
and every read of the execution is of that generation (`file_channel`).

Storage is asked about an object only once its file has passed the checks that need no storage, so no object
outside the storage of the session's Project is asked about. `pinned` is the part that asks storage, for objects
of any bucket. The files of the reference data pass it too (`reference_data`), and `listed` is how a resource of
the reference data looks for its objects.
"""

from __future__ import annotations

import contextlib
import enum
import functools
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent import futures

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sandbox_worker import dataset_storage, object_storage

_NOT_PLAIN = frozenset({'', '.', '..'})
# How many requests to storage the checks make side by side. A session may have two thousand files.
REQUESTS_AT_ONCE = 8


class Check(enum.Enum):
    """The rules a file has to meet, each named as a failure names it."""

    GUEST_PATH = "its guest path has the contract's form"
    DISTINCT_GUEST_PATH = 'no two files have the same guest path'
    PROJECT_STORAGE = "it lies in the storage of the session's Project"
    PLAIN_OBJECT_NAME = 'its object name is a plain path'
    STORED = 'it exists in that storage as an object'


class FileCheckError(Exception):
    """A file failed a check, which a fresh execution would meet again.

    The message names the check and the file set, by its id where the id is path-safe, and the file by its guest
    path once that passed its own check. It never holds a storage location.

    Attributes:
        check: The rule the file broke.
    """

    def __init__(self, check: Check, file_set_id: str, guest_path: str | None, detail: str) -> None:
        file_set = (
            f'file set {file_set_id!r}' if guest_paths.is_path_safe(file_set_id) else 'a file set with no path-safe id'
        )
        file = 'a file' if guest_path is None else f'the file at {guest_path}'
        super().__init__(f'{file} of {file_set} fails the check that {check.value}: {detail}')
        self.check = check


class NoSuchObjectError(Exception):
    """Storage holds no object under one of the names it was asked about.

    Attributes:
        position: Which of the objects it is, counted from 0 in the order they were given.
    """

    def __init__(self, position: int) -> None:
        super().__init__(f'storage holds no object under name {position} of those asked about')
        self.position = position


def checked_files(
    file_sets: Iterable[sample_metadata_pb2.FileSetLocations],
    *,
    storage: dataset_storage.Storage,
    reads: object_storage.CloudStorage,
    deadline: float,
) -> dict[str, object_storage.PinnedObject]:
    """Check every file of `file_sets` and return the file map: each guest path with its object, pinned.

    Args:
        file_sets: The sample metadata service's answer for the session.
        storage: The storage of the session's Project, which every file has to lie in.
        reads: Asks that storage about each object.
        deadline: The `time.monotonic()` reading by which the checks have to be done.

    Raises:
        FileCheckError: A file breaks a rule.
        object_storage.StorageRefusedError: Storage refuses the worker's account.
        object_storage.StorageFaultError: Storage could not answer for a file.
        TimeoutError: The checks ran past `deadline`.
    """
    placed: dict[str, tuple[str, str]] = {}
    for file_set in file_sets:
        for file in file_set.files:
            try:
                guest_paths.require_guest_path(file.guest_path)
            except guest_paths.GuestPathError as error:
                raise FileCheckError(Check.GUEST_PATH, file_set.file_set_id, None, str(error)) from error
            if file.guest_path in placed:
                raise FileCheckError(
                    Check.DISTINCT_GUEST_PATH, file_set.file_set_id, file.guest_path, 'another file has that path'
                )
            placed[file.guest_path] = (file_set.file_set_id, _object_name(file, file_set.file_set_id, storage))
    try:
        objects = pinned(reads, [(storage.name, name) for _, name in placed.values()], deadline=deadline)
    except NoSuchObjectError as error:
        guest_path = list(placed)[error.position]
        raise FileCheckError(
            Check.STORED, placed[guest_path][0], guest_path, 'the storage holds no such object'
        ) from error
    return dict(zip(placed, objects, strict=True))


def _object_name(file: sample_metadata_pb2.FileLocation, file_set_id: str, storage: dataset_storage.Storage) -> str:
    """The name of `file`'s object in `storage`.

    Raises:
        FileCheckError: The file lies outside the storage, or its object name is no plain path.
    """
    prefix = f'{storage.uri}/'
    if not file.storage_uri.startswith(prefix):
        raise FileCheckError(
            Check.PROJECT_STORAGE, file_set_id, file.guest_path, 'the registry points it at another storage'
        )
    name = file.storage_uri.removeprefix(prefix)
    if not is_plain_path(name):
        raise FileCheckError(
            Check.PLAIN_OBJECT_NAME, file_set_id, file.guest_path, 'it has an empty, "." or ".." segment, or a NUL'
        )
    return name


def is_plain_path(path: str) -> bool:
    """Whether `path` is a plain relative path: it holds no NUL, and none of its segments is empty, `.` or `..`."""
    return '\x00' not in path and _NOT_PLAIN.isdisjoint(path.split('/'))


def require_readable(reads: object_storage.CloudStorage, bucket: str, *, deadline: float) -> None:
    """Pass when `bucket` exists and admits the worker's account, as `reads` finds by `deadline`.

    Raises:
        object_storage.StorageRefusedError: Storage refuses the account, or holds no bucket under the name.
        object_storage.StorageFaultError: Storage could not answer.
        TimeoutError: It had not answered by `deadline`.
    """
    with _made([functools.partial(reads.require_readable, bucket)]) as (request,):
        _answer(request, deadline)


def listed(
    reads: object_storage.CloudStorage, bucket: str, *, prefix: str, glob: str, limit: int, deadline: float
) -> list[str]:
    """The names of the objects of `bucket` under `prefix` that `glob` matches, as `reads` lists them by `deadline`.

    Raises:
        object_storage.ListingTooLongError: More than `limit` objects match, or storage did not end the listing.
        object_storage.StorageRefusedError: Storage refuses the account, or holds no bucket under the name.
        object_storage.StorageFaultError: Storage could not answer.
        TimeoutError: The listing was not done by `deadline`. It asks for no further page.
    """
    listing = functools.partial(reads.names, bucket, prefix=prefix, glob=glob, limit=limit, deadline=deadline)
    with _made([listing]) as (request,):
        return _answer(request, deadline)


def pinned(
    reads: object_storage.CloudStorage, objects: Sequence[tuple[str, str]], *, deadline: float
) -> list[object_storage.PinnedObject]:
    """Each of `objects`, a bucket and an object's name, at the generation storage holds of it now.

    Raises:
        NoSuchObjectError: Storage holds no object under one of the names.
        object_storage.StorageRefusedError: Storage refuses the worker's account.
        object_storage.StorageFaultError: Storage could not answer for an object.
        TimeoutError: Storage had not answered for all of them by `deadline`.
    """
    answers: list[object_storage.PinnedObject] = []
    with _made([functools.partial(reads.pin, bucket, name) for bucket, name in objects]) as requests:
        for position, request in enumerate(requests):
            try:
                answers.append(_answer(request, deadline))
            except object_storage.ObjectNotFoundError as error:
                raise NoSuchObjectError(position) from error
    return answers


@contextlib.contextmanager
def _made[T](requests: Sequence[Callable[[], T]]) -> Iterator[list[futures.Future[T]]]:
    """Make `requests` a few at a time, in their order; a request not yet made when the block ends is not made."""
    pool = futures.ThreadPoolExecutor(max_workers=REQUESTS_AT_ONCE, thread_name_prefix='storage-request')
    try:
        yield [pool.submit(request) for request in requests]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _answer[T](request: futures.Future[T], deadline: float) -> T:
    """What `request` returned, or what it raised.

    Raises:
        TimeoutError: It had not returned by `deadline`. It then ends at its own bound.
    """
    late = 'a request to storage had no answer by the deadline of the checks'
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(late)
    try:
        return request.result(timeout=remaining)
    except TimeoutError:
        raise TimeoutError(late) from None
