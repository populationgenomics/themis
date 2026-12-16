"""Checking that a pinned store is in place without opening it.

Opening a store (`stores.open_store`) checks its files and loads its key and interval tables in one step, and the
load takes seconds. A reader that has to know at its start that the store it pins is whole, and that opens it
later, runs `check_store` at its start: the checks the package makes of a store's files before it loads anything,
and none of the load.
"""

from __future__ import annotations

import base64
import pathlib
import posixpath

import google_crc32c
from google.cloud import storage
from weaver_data_provider import genome as genome_mod
from weaver_data_provider import store as store_mod

_GCS = 'gs://'


def check_store(path: str, genome: genome_mod.Genome, storage_client: storage.Client | None) -> None:
    """Check that the store at `path` is whole and on `genome`'s assembly, without loading its tables.

    Reads the manifest and holds every shard and both index files to the crc32c the manifest records for it. What
    the package finds only by reading the shards and the tables is left to the open, such as a record count that
    differs from the manifest's or a key table that is missing.

    Args:
        path: The store's directory or `gs://` prefix.
        genome: The opened genome the store's placements are read against.
        storage_client: The client a `gs://` store's checksums are read through; a local store needs none.

    Raises:
        FileNotFoundError: If the manifest of a local store, or a file a manifest names, is missing.
        ValueError: If a `gs://` store has no manifest, the manifest is of a format the package does not read,
            records no digest for an index file, or names a file outside the store's bucket, a file's crc32c
            differs from the one recorded, or the store and the genome are on different assemblies.
    """
    manifest = store_mod.read_manifest(path)
    if manifest.assembly != genome.assembly:
        raise ValueError(f'{path}: the store and the genome at {genome.root} are on different assemblies')
    index_files = {entry.path: entry for entry in manifest.index_files}
    if unrecorded := {store_mod.KEYS, store_mod.INTERVALS} - index_files.keys():
        raise ValueError(f'{path}: the manifest records no digest for {sorted(unrecorded)}')
    recorded = [(shard.path, shard.digest, shard.digest_algorithm) for shard in manifest.shards]
    recorded += [
        (name, index_files[name].digest, index_files[name].digest_algorithm)
        for name in (store_mod.KEYS, store_mod.INTERVALS)
    ]
    for relative, digest, algorithm in recorded:
        file = _joined(path, relative)
        if algorithm != 'crc32c':
            raise ValueError(f'{file}: cannot check a {algorithm} digest')
        if (found := crc32c_of(file, storage_client)) != digest:
            raise ValueError(f'{file}: crc32c {found}, the manifest records {digest}')


def crc32c_of(path: str, storage_client: storage.Client | None) -> str:
    """A file's crc32c as 8 hex characters: read from the object's metadata under `gs://`, computed for a local file.

    Raises:
        FileNotFoundError: If the file or object does not exist.
        ValueError: If a `gs://` path comes with no client, or the object records no crc32c.
    """
    if not path.startswith(_GCS):
        checksum = google_crc32c.Checksum()
        with pathlib.Path(path).open('rb') as file:
            while chunk := file.read(1 << 20):
                checksum.update(chunk)
        return checksum.digest().hex()
    if storage_client is None:
        raise ValueError(f'{path}: the checksum of an object is read through a storage client, and none was given')
    bucket, _, name = path.removeprefix(_GCS).partition('/')
    blob = storage_client.bucket(bucket).get_blob(name)
    if blob is None:
        raise FileNotFoundError(path)
    if blob.crc32c is None:
        raise ValueError(f'{path}: the object records no crc32c')
    return base64.b64decode(blob.crc32c).hex()


def _joined(root: str, relative: str) -> str:
    """`relative` under `root`, with `..` resolved.

    A manifest names its shards relative to the store, and a build may keep them beside it.

    Raises:
        ValueError: If `relative` is absolute, or climbs out of the bucket of a `gs://` root.
    """
    if relative.startswith('/') or '://' in relative:
        raise ValueError(f'{relative!r} is absolute; a store names its files relative to itself')
    if not root.startswith(_GCS):
        return posixpath.normpath(posixpath.join(root, relative))
    within = root.removeprefix(_GCS)
    joined = posixpath.normpath(posixpath.join(within, relative))
    if joined.split('/')[0] != within.split('/')[0]:
        raise ValueError(f'{root} joined with {relative!r} climbs out of the bucket')
    return _GCS + joined
