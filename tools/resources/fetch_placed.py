"""Copy a set of placed objects out of the resources bucket into a directory, checked against their pins.

A `[[placed]]` set of ``resources/reference.toml`` names objects that a person puts in the bucket, each with
the SHA-256 its publisher states. This copies one set's objects into a directory under the names the
manifest gives them, and compares the SHA-256 of each copy with the pinned one. The deploy runs it before
it builds the images, so an image that holds such objects holds the bytes the manifest pins
(docs/design/deployment.md)::

    uv run --group resources python -m tools.resources.fetch_placed --project P --set ID --into DIRECTORY

A missing object, or one whose bytes do not have the pinned digest, fails the run with a message that says
which file of the publisher's to place where. An object that is missing, unreadable or wrong does not stop
the next one from being tried, so one run names each of them, and no copy that failed is left in the
directory.

Auth is the caller's own ADC.
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import sys
from collections.abc import Sequence

from google.api_core import exceptions as google_exceptions
from google.cloud import storage

from tools.resources import manifest, mirror

_CHUNK = 1024 * 1024


def _sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(placed: manifest.PlacedObject, *, dataset: str, bucket: storage.Bucket, directory: pathlib.Path) -> None:
    """Copy one placed object to `directory` under its name, and keep the copy only if it has the pinned SHA-256.

    Raises:
        mirror.MirrorError: If the object is missing from the bucket, its read does not complete, or its bytes
            have another SHA-256.
    """
    name = f'{dataset}/{placed.object}'
    address = f'gs://{bucket.name}/{name}'
    path = directory / placed.name
    try:
        bucket.blob(name).download_to_filename(str(path))
    except BaseException as e:
        # The client creates the file before it asks for the object, and a read that stops leaves a part of it.
        path.unlink(missing_ok=True)
        if isinstance(e, google_exceptions.NotFound):
            raise mirror.MirrorError(f'{placed.id}: {address} is missing; {placed.how_to_place(address)}') from e
        if isinstance(e, mirror.TRANSFER_ERRORS):
            raise mirror.MirrorError(f'{placed.id}: {address} could not be read: {e}') from e
        raise
    actual = _sha256(path)
    if actual != placed.sha256:
        path.unlink()
        raise mirror.MirrorError(
            f'{placed.id}: {address} has SHA-256 {actual}, and the manifest pins another; delete it, then '
            f'{placed.how_to_place(address)}'
        )


def fetch_set(
    placed_set: manifest.PlacedSet, *, dataset: str, bucket: storage.Bucket, directory: pathlib.Path
) -> list[str]:
    """Copy every object of a set into `directory`, reporting each on stderr; return what failed, one message each."""
    failures = []
    for placed in placed_set.objects:
        try:
            fetch(placed, dataset=dataset, bucket=bucket, directory=directory)
        except mirror.MirrorError as error:
            failures.append(str(error))
            continue
        print(f'  fetched  {placed.id}  sha256 {placed.sha256}', file=sys.stderr)
    return failures


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--manifest', type=pathlib.Path, default=manifest.MANIFEST, help='the reference manifest')
    parser.add_argument('--project', required=True, help='GCP project owning the resources bucket')
    parser.add_argument('--set', required=True, dest='set_id', metavar='ID', help='the placed set to copy')
    parser.add_argument('--into', required=True, type=pathlib.Path, help='an existing directory to copy into')
    args = parser.parse_args(argv)

    pinned = manifest.load(args.manifest)
    try:
        placed_set = pinned.placed_set(args.set_id)
    except manifest.ManifestError as error:
        raise SystemExit(f'error: {error}') from error
    if not args.into.is_dir():
        raise SystemExit(f'error: {args.into} is not a directory')
    client = storage.Client(project=args.project)
    failures = fetch_set(
        placed_set, dataset=pinned.dataset, bucket=mirror.resources_bucket(client, args.project), directory=args.into
    )
    if failures:
        for failure in failures:
            # A GitHub Actions run shows an `::error::` line on its summary page.
            print(f'::error::{failure}', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
