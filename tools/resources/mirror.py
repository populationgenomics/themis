"""Mirror the pinned upstream reference data into the resources bucket, byte for byte.

``resources/reference.toml`` pins every upstream object by URL; this copies each into the
``reference/`` dataset of ``<project>-resources`` unchanged, and writes a provenance sidecar
beside it. Nothing is transformed — a bgzip recompression, an index, a subset is a derived
artifact for a later pass, written to its own prefix and citing the entry id it came from.

Run from the repo root, which ``python -m`` needs on ``sys.path`` to import ``tools``::

    uv run --group resources python -m tools.resources.mirror --project P [--dry-run]

Auth is the caller's own ``gcloud`` ADC.

What a re-run guarantees, precisely, because the sidecar is read as evidence later. An entry is
skipped only when the mirrored object is still there *and* its checksum — read back from GCS, not
taken from the sidecar's own claim — matches what provenance recorded for this URL. So corruption
or replacement on the bucket side is caught on the next run, cheaply and without re-downloading.

Caught, not repaired: the mirror never replaces an object, so what a reader was pinned to cannot
change under it. Anything at a destination the run cannot vouch for — a corrupted object, one
mirrored from a URL the manifest no longer pins, an object whose sidecar never landed because a run
stopped between the two writes — fails that entry, naming what to delete. The one exception is the
last case with a publisher digest: an object without a sidecar whose md5 is the publisher's is
adopted, its sidecar written, since its bytes are already proven. The exception stops at an entry
that pins a SHA-256: GCS reports no SHA-256 of an object, so its bytes are not proven, and the entry
fails like the rest.
What that does **not** catch is an upstream mutating a file it already versioned: detecting that
needs the bytes again, and a re-run does not fetch them. For an entry carrying the publisher's own
digest the recorded value is that digest, so the mirror is pinned to the publisher's truth; for an
entry without one the recorded value is whatever first arrived, and is trusted from then on.

An entry may pin a SHA-256 as well as or in place of an MD5, for a publisher that states one. The
bytes fetched are refused unless they have it, and the sidecar records it as the publisher's. The
MD5 beside it is the publisher's only where the manifest pins one; otherwise the sidecar marks it as
computed here, from the bytes that had the pinned SHA-256. GCS keeps no SHA-256 of an object, so
from then on the chain is the sidecar's: an object whose sidecar does not record the pinned SHA-256
is not what the manifest pins, and the object's MD5 is checked against the sidecar's as for any
entry.

Two transfer paths, because most of the bytes need neither downloading nor hashing. A ``gs://``
upstream is copied server-side, so the ~4 GB already published to GCS never touches this machine,
and GCS's own rewrite checksums cover the copy. An ``https://`` upstream is streamed to a
temporary file while being hashed, verified, then uploaded.

An object a person places (a ``[[placed]]`` set) is never fetched, because its publisher hands it only
to a signed-in account. For such an object the run does the part of its work that needs no fetch: it
checks that the object is in the bucket, reads its bytes back to take their SHA-256, compares that with
the pinned one, and writes the sidecar. A missing object fails, and so does one with other bytes; the
message says which file of the publisher's to place where. On a later run the object is skipped while
its sidecar records the pin and GCS still reports the checksum the sidecar holds, so its bytes are read
once.

The gene-disease refresh job's object store is deliberately not reused: it moves whole objects as
``bytes``, which is right for its dumps and wrong for a 900 MB assembly.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import enum
import hashlib
import json
import pathlib
import sys
import tempfile
import threading
import urllib.parse
from collections.abc import Iterator

import google.resumable_media
import requests
from google.api_core import exceptions as google_exceptions
from google.cloud import storage

from tools.resources import manifest

_BUCKET_SUFFIX = 'resources'
PROVENANCE_SUFFIX = '.provenance.json'
# Small enough that a download notices its pass was abandoned within seconds even from a slow publisher; a
# stalled one, within the read timeout.
_CHUNK = 1024 * 1024
_READ_TIMEOUT_SECONDS = 60
# A rewrite of a multi-gigabyte object returns a continuation token rather than completing, so the
# copy loops until GCS reports it done.
_REWRITE_ATTEMPTS = 10_000
# Entries in flight at once from one host — a publisher, or a source bucket. Most of a first run's time is a few
# slow publishers serving one file each, well under their link's rate, so each host has slots of its own and a
# slow one never queues behind another. A download in flight holds its file in scratch, memory on Cloud Run:
# at most this many times the largest file over HTTPS (about 1 GB) per publisher.
_PER_HOST = 3


# What a transfer to, from or within GCS raises when it does not complete: a refused request (a write to a name
# that exists, under a grant that cannot replace one), a download whose bytes fail their checksum, an upstream
# fetch that failed. Each fails the one item it was for.
TRANSFER_ERRORS = (google_exceptions.GoogleAPIError, google.resumable_media.DataCorruption, requests.RequestException)


class MirrorError(Exception):
    """An upstream did not match what the manifest pinned, or a transfer did not complete."""


class Status(enum.Enum):
    """What a mirror call did, kept apart from how it is reported."""

    SKIPPED = 'skip'
    MIRRORED = 'mirrored'
    ADOPTED = 'adopted'
    WOULD_MIRROR = 'would mirror'
    VERIFIED = 'verified'
    WOULD_VERIFY = 'would verify'


@dataclasses.dataclass(frozen=True)
class Outcome:
    """One entry's result, or one placed object's."""

    entry: manifest.Entry | manifest.PlacedObject
    status: Status
    size: int = 0


def _hex(encoded: str | None) -> str | None:
    """A GCS checksum — base64 in the API — as the hex every other digest here is written in."""
    return base64.b64decode(encoded).hex() if encoded else None


def object_digest(blob: storage.Blob) -> tuple[str, str] | None:
    """The stored object's checksum and which algorithm it is, or ``None`` if it is not there.

    GCS omits `md5Hash` for an object it composed, so crc32c is the fallback rather than an empty
    md5: a recorded digest has to name what it is, or a later comparison silently passes.
    """
    blob.reload()
    if digest := _hex(blob.md5_hash):
        return digest, 'md5'
    if digest := _hex(blob.crc32c):
        return digest, 'crc32c'
    return None


def _stored_provenance(bucket: storage.Bucket, name: str) -> dict[str, object] | None:
    blob = bucket.blob(name + PROVENANCE_SUFFIX)
    if not blob.exists():
        return None
    return json.loads(blob.download_as_bytes())


def _up_to_date(entry: manifest.Entry, stored: dict[str, object] | None, destination: storage.Blob) -> bool:
    """Whether the mirrored object still is what provenance says was put there for this URL."""
    if stored is None or stored.get('url') != entry.url:
        return False
    if entry.md5 is not None and stored.get('digest') != entry.md5:
        return False
    if entry.sha256 is not None and stored.get('sha256') != entry.sha256:
        return False
    if not destination.exists():
        return False
    actual = object_digest(destination)
    return actual is not None and (stored.get('digest'), stored.get('digest_algorithm')) == actual


@dataclasses.dataclass(frozen=True)
class Mirrored:
    """A mirrored object, as its provenance records it and as checked against what GCS holds.

    `generation` pins the object read: a download at that generation fails rather than returning
    bytes that replaced the ones checked.
    """

    entry: manifest.Entry
    name: str
    digest: str
    digest_algorithm: str
    generation: int

    def provenance(self) -> dict[str, str]:
        """What identifies the bytes: where they came from and their digest, the algorithm named."""
        return {'url': self.entry.url, 'digest': self.digest, 'digest_algorithm': self.digest_algorithm}

    def download(self, bucket: storage.Bucket, path: pathlib.Path) -> None:
        """The object's bytes, written to `path` and checked against its digest in transit.

        Raises:
            google.api_core.exceptions.PreconditionFailed: If the object was replaced since it was checked.
            google.resumable_media.DataCorruption: If the bytes that arrived do not match the digest.
        """
        bucket.blob(self.name).download_to_filename(
            str(path), checksum=self.digest_algorithm, if_generation_match=self.generation
        )


def mirrored(entry: manifest.Entry, *, dataset: str, bucket: storage.Bucket) -> Mirrored:
    """The mirrored object for `entry`, checked to be what the manifest pins and what provenance records.

    Raises:
        MirrorError: If the entry is not mirrored, was mirrored from another URL or against another
            pinned digest, or the stored object no longer has the digest its provenance records.
    """
    name = f'{dataset}/{entry.object}'
    stored = _stored_provenance(bucket, name)
    if stored is None:
        raise MirrorError(f'{entry.id}: not mirrored; no provenance at {name}{PROVENANCE_SUFFIX}')
    if stored.get('url') != entry.url:
        raise MirrorError(f'{entry.id}: mirrored from {stored.get("url")}, but the manifest pins {entry.url}')
    if entry.md5 is not None and stored.get('digest') != entry.md5:
        raise MirrorError(f'{entry.id}: provenance records {stored.get("digest")}, the manifest pins md5 {entry.md5}')
    if entry.sha256 is not None and stored.get('sha256') != entry.sha256:
        raise MirrorError(
            f'{entry.id}: provenance records sha256 {stored.get("sha256")}, the manifest pins {entry.sha256}'
        )
    blob = bucket.blob(name)
    if not blob.exists():
        raise MirrorError(f'{entry.id}: provenance exists but the object {name} does not')
    actual = object_digest(blob)
    recorded = (str(stored.get('digest')), str(stored.get('digest_algorithm')))
    if actual != recorded or blob.generation is None:
        raise MirrorError(f'{entry.id}: {name} has digest {actual}, its provenance records {recorded}')
    return Mirrored(
        entry=entry, name=name, digest=recorded[0], digest_algorithm=recorded[1], generation=blob.generation
    )


def _check(abandoned: threading.Event, url: str) -> None:
    if abandoned.is_set():
        raise MirrorError(f'{url}: abandoned')


@dataclasses.dataclass(frozen=True)
class _Download:
    """An upstream's bytes in a temporary file, with the digests and the size taken as they arrived."""

    path: pathlib.Path
    md5: str
    sha256: str
    size: int


@contextlib.contextmanager
def _downloaded(url: str, abandoned: threading.Event) -> Iterator[_Download]:
    """The upstream streamed to a temporary file, with its digests and size; stops if `abandoned` is set.

    Transport compression is declined, because a body the server gzips would be stored decoded and
    silently stop being the bytes the publisher serves.
    """
    digest = hashlib.md5()  # noqa: S324 - matching the publisher's own checksum, not a security use
    sha256 = hashlib.sha256()
    size = 0
    with tempfile.TemporaryDirectory() as work:
        path = pathlib.Path(work) / 'payload'
        with requests.get(
            url, stream=True, timeout=(30, _READ_TIMEOUT_SECONDS), headers={'Accept-Encoding': 'identity'}
        ) as response:
            response.raise_for_status()
            with path.open('wb') as handle:
                for chunk in response.iter_content(chunk_size=_CHUNK):
                    _check(abandoned, url)
                    digest.update(chunk)
                    sha256.update(chunk)
                    size += len(chunk)
                    handle.write(chunk)
        yield _Download(path, digest.hexdigest(), sha256.hexdigest(), size)


def _copy_within_gcs(
    client: storage.Client, entry: manifest.Entry, destination: storage.Blob, abandoned: threading.Event
) -> None:
    """Server-side copy of a ``gs://`` upstream; the bytes never reach this machine. Stops if `abandoned` is set."""
    parsed = urllib.parse.urlparse(entry.url)
    source = client.bucket(parsed.netloc).blob(parsed.path.lstrip('/'))
    token = None
    for _ in range(_REWRITE_ATTEMPTS):
        _check(abandoned, entry.url)
        token, _, _ = destination.rewrite(source, token=token, if_generation_match=0)
        if token is None:
            return
    raise MirrorError(f'{entry.id}: rewrite did not complete')


def _digest_source(entry: manifest.Entry, sha256: str | None) -> str:
    """What the sidecar's `digest` is: the publisher's own, or one taken here, and from which bytes.

    Only `publisher` says the publisher states this digest. `computed-over-pinned-sha256` is a digest
    taken here from bytes that had the SHA-256 the manifest pins, so the mirror is still pinned to the
    upstream. `first-fetch` is a digest of whatever first arrived, which pins the mirror to itself.
    """
    if entry.md5 is not None:
        return 'publisher'
    return 'first-fetch' if sha256 is None else 'computed-over-pinned-sha256'


def _provenance(entry: manifest.Entry, *, digest: str, algorithm: str, sha256: str | None, size: int) -> bytes:
    record: dict[str, object] = {
        'entry': entry.id,
        'url': entry.url,
        'digest': digest,
        'digest_algorithm': algorithm,
        'digest_source': _digest_source(entry, sha256),
        'size': size,
        'licence': entry.licence,
        'mirrored_at': dt.datetime.now(dt.UTC).isoformat(),
    }
    if sha256 is not None:
        record |= {'sha256': sha256, 'sha256_source': 'publisher'}
    return json.dumps(record, indent=1, sort_keys=True).encode()


def mirror(
    entry: manifest.Entry,
    *,
    dataset: str,
    bucket: storage.Bucket,
    client: storage.Client,
    dry_run: bool,
    abandoned: threading.Event,
) -> Outcome:
    """Mirror one entry, unless `abandoned` is set before its transfer ends.

    Raises:
        MirrorError: If the upstream's digest is not the one the manifest pinned, a copy did not
            complete, or the transfer was abandoned.
    """
    name = f'{dataset}/{entry.object}'
    destination = bucket.blob(name)
    stored = _stored_provenance(bucket, name)
    if _up_to_date(entry, stored, destination):
        return Outcome(entry, Status.SKIPPED)
    # An object's MD5 is GCS's to report; its SHA-256 is not, so an entry that pins one is never adopted.
    adoptable = stored is None and entry.md5 is not None and entry.sha256 is None and destination.exists()
    if adoptable and object_digest(destination) == (entry.md5, 'md5'):
        if not dry_run:
            _write_provenance(
                bucket, name, entry, digest=str(entry.md5), algorithm='md5', sha256=None, size=destination.size or 0
            )
        return Outcome(entry, Status.ADOPTED, destination.size or 0)
    if stored is not None or destination.exists():
        raise MirrorError(
            f'{entry.id}: gs://{bucket.name}/{name} or its sidecar is there but is not what the manifest pins, and the '
            f'mirror never replaces an object; delete both to mirror it again'
        )
    if dry_run:
        return Outcome(entry, Status.WOULD_MIRROR)

    if entry.is_gcs:
        _copy_within_gcs(client, entry, destination, abandoned)
        stored = object_digest(destination)
        if stored is None:
            raise MirrorError(f'{entry.id}: GCS reported no checksum for the copy, so nothing can be pinned')
        digest, algorithm = stored
        sha256 = None
        size = destination.size or 0
    else:
        with _downloaded(entry.url, abandoned) as download:
            if entry.md5 is not None and download.md5 != entry.md5:
                raise MirrorError(f'{entry.id}: expected md5 {entry.md5}, upstream served {download.md5}')
            if entry.sha256 is not None and download.sha256 != entry.sha256:
                raise MirrorError(f'{entry.id}: expected sha256 {entry.sha256}, upstream served {download.sha256}')
            _check(abandoned, entry.url)
            # `checksum='md5'` makes GCS reject the object server-side when the bytes that arrived
            # are not the bytes that were sent; the default verifies nothing, so a truncated upload
            # would land and get a sidecar asserting a digest the stored object does not have.
            destination.upload_from_filename(str(download.path), checksum='md5', if_generation_match=0)
        digest, algorithm, size = download.md5, 'md5', download.size
        sha256 = entry.sha256
    _write_provenance(bucket, name, entry, digest=digest, algorithm=algorithm, sha256=sha256, size=size)
    return Outcome(entry, Status.MIRRORED, size)


def _write_provenance(
    bucket: storage.Bucket,
    name: str,
    entry: manifest.Entry,
    *,
    digest: str,
    algorithm: str,
    sha256: str | None,
    size: int,
) -> None:
    """Write the sidecar. `sha256` is the pinned SHA-256 the fetched bytes were checked to have, if any was pinned."""
    bucket.blob(name + PROVENANCE_SUFFIX).upload_from_string(
        _provenance(entry, digest=digest, algorithm=algorithm, sha256=sha256, size=size),
        content_type='application/json',
        if_generation_match=0,
    )


class _Sha256Sink:
    """A file to write to that keeps only the SHA-256 and the count of what it is given."""

    def __init__(self) -> None:
        self._sha256 = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes) -> int:
        self._sha256.update(data)
        self.size += len(data)
        return len(data)

    def hexdigest(self) -> str:
        return self._sha256.hexdigest()


def _placed_as_recorded(placed: manifest.PlacedObject, stored: dict[str, object], destination: storage.Blob) -> bool:
    """Whether the sidecar records this pin and the object still has the checksum the sidecar holds."""
    pin = {
        'sha256': placed.sha256,
        'publisher': placed.publisher,
        'revision': placed.revision,
        'published_as': placed.published_as,
    }
    if any(stored.get(key) != value for key, value in pin.items()) or not destination.exists():
        return False
    actual = object_digest(destination)
    return actual is not None and (stored.get('digest'), stored.get('digest_algorithm')) == actual


def verify_placed(placed: manifest.PlacedObject, *, dataset: str, bucket: storage.Bucket, dry_run: bool) -> Outcome:
    """Check that a placed object is in the bucket with the pinned SHA-256, and write its sidecar.

    Raises:
        MirrorError: If the object is missing, its bytes do not have the pinned SHA-256, GCS reports no
            checksum of it, or a sidecar is there that does not record this pin for these bytes.
    """
    name = f'{dataset}/{placed.object}'
    address = f'gs://{bucket.name}/{name}'
    destination = bucket.blob(name)
    stored = _stored_provenance(bucket, name)
    if stored is not None:
        if _placed_as_recorded(placed, stored, destination):
            return Outcome(placed, Status.SKIPPED)
        raise MirrorError(
            f'{placed.id}: {address} has a sidecar that records another pin, or another checksum than the object '
            f'has, or the object is gone, and the mirror never replaces an object; delete the sidecar and run '
            f'again. If the object is not the pinned file, delete it too and {placed.how_to_place(address)}'
        )
    if not destination.exists():
        raise MirrorError(f'{placed.id}: {address} is missing; {placed.how_to_place(address)}')
    recorded = object_digest(destination)
    if recorded is None or destination.generation is None:
        raise MirrorError(f'{placed.id}: GCS reports no checksum of {address}, so nothing can be recorded for it')
    read = _Sha256Sink()
    # At the generation whose checksum was read: bytes that replaced it fail the read.
    destination.download_to_file(read, if_generation_match=destination.generation)
    if read.hexdigest() != placed.sha256:
        raise MirrorError(
            f'{placed.id}: {address} has SHA-256 {read.hexdigest()}, and the manifest pins another; delete it, '
            f'then {placed.how_to_place(address)}'
        )
    if dry_run:
        return Outcome(placed, Status.WOULD_VERIFY, read.size)
    digest, algorithm = recorded
    record = {
        'entry': placed.id,
        'publisher': placed.publisher,
        'revision': placed.revision,
        'published_as': placed.published_as,
        'sha256': placed.sha256,
        'sha256_source': 'publisher',
        'digest': digest,
        'digest_algorithm': algorithm,
        'digest_source': 'computed-over-pinned-sha256',
        'size': read.size,
        'licence': placed.licence,
        'verified_at': dt.datetime.now(dt.UTC).isoformat(),
    }
    bucket.blob(name + PROVENANCE_SUFFIX).upload_from_string(
        json.dumps(record, indent=1, sort_keys=True).encode(), content_type='application/json', if_generation_match=0
    )
    return Outcome(placed, Status.VERIFIED, read.size)


def verify_all_placed(
    placed: list[manifest.PlacedObject], *, dataset: str, bucket: storage.Bucket, dry_run: bool
) -> list[str]:
    """Check every placed object, reporting each on stderr; return the ids of those that failed, in order."""
    print(f'{len(placed)} placed objects in gs://{bucket.name}/{dataset}/', file=sys.stderr)
    failed = []
    for one in placed:
        try:
            outcome = verify_placed(one, dataset=dataset, bucket=bucket, dry_run=dry_run)
        except (MirrorError, *TRANSFER_ERRORS) as error:
            sys.stderr.write(f'  FAILED        {one.id}: {error}\n')
            failed.append(one.id)
            continue
        sys.stderr.write(f'{_report(outcome)}\n')
    return failed


def _report(outcome: Outcome) -> str:
    if outcome.status in (Status.MIRRORED, Status.ADOPTED, Status.VERIFIED):
        return f'  {outcome.status.value:<12}  {outcome.entry.id}  {outcome.size / 1e6:.1f} MB'
    return f'  {outcome.status.value:<12}  {outcome.entry.id}'


def resources_bucket(client: storage.Client, project: str) -> storage.Bucket:
    """The project's resources bucket, the one the mirror and everything derived from it live in."""
    return client.bucket(f'{project}-{_BUCKET_SUFFIX}')


class _Pass:
    """One pass over the entries: the slots each host has, and whether the pass is abandoned.

    A pass is abandoned on the way out for an exception no entry absorbs — SIGTERM, a bug — and its
    transfers stop rather than running on, since the interpreter waits for every worker thread before it
    exits: a download at its next chunk, a copy within GCS before its next rewrite call, and an entry not
    yet begun before it begins. A write already begun is let finish, its sidecar with it, rather than
    leave an object without one.
    """

    def __init__(self) -> None:
        self.abandoned = threading.Event()
        self._slots: dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()

    def slot(self, entry: manifest.Entry) -> threading.Semaphore:
        host = urllib.parse.urlparse(entry.url).netloc
        with self._lock:
            return self._slots.setdefault(host, threading.Semaphore(_PER_HOST))


def _mirror_one(
    entry: manifest.Entry, *, dataset: str, bucket: storage.Bucket, client: storage.Client, dry_run: bool, run: _Pass
) -> bool:
    """Mirror one entry once its host has a slot, reporting it on stderr in a single write; return whether it failed."""
    with run.slot(entry):
        try:
            _check(run.abandoned, entry.url)
            outcome = mirror(
                entry, dataset=dataset, bucket=bucket, client=client, dry_run=dry_run, abandoned=run.abandoned
            )
        except (MirrorError, *TRANSFER_ERRORS) as error:
            sys.stderr.write(f'  FAILED        {entry.id}: {error}\n')
            return True
    sys.stderr.write(f'{_report(outcome)}\n')
    return False


def mirror_all(
    entries: list[manifest.Entry], *, dataset: str, bucket: storage.Bucket, client: storage.Client, dry_run: bool
) -> list[str]:
    """Mirror every entry, several at once, reporting each on stderr; return the ids of those that failed, in order.

    One entry's failure does not abandon the rest: a transfer of this size is worth resuming from
    what landed, and the caller still learns that something did not.
    """
    print(f'{len(entries)} entries -> gs://{bucket.name}/{dataset}/', file=sys.stderr)
    run = _Pass()
    # A thread per entry, most of them waiting on their host's slots.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(len(entries), 1))
    try:
        futures = [
            (
                entry.id,
                pool.submit(
                    _mirror_one, entry, dataset=dataset, bucket=bucket, client=client, dry_run=dry_run, run=run
                ),
            )
            for entry in entries
        ]
        # Whichever entry raises what it cannot absorb, the pass is abandoned then, not when its turn comes.
        done, _ = concurrent.futures.wait(
            [future for _, future in futures], return_when=concurrent.futures.FIRST_EXCEPTION
        )
        for future in done:
            if (error := future.exception()) is not None:
                raise error
        return [entry_id for entry_id, future in futures if future.result()]
    except Exception:
        # Wait out the writes already begun, so nothing of this attempt is still writing once the job marks
        # it finished; abandoned, the rest stop within a read timeout.
        run.abandoned.set()
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    except BaseException:
        # SIGTERM: SIGKILL follows within seconds, sooner than a write in progress would end, and waiting
        # would cost the attempt its finished marker. Its writes end with the process instead.
        run.abandoned.set()
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project', required=True, help='GCP project owning the resources bucket')
    parser.add_argument('--dry-run', action='store_true', help='report what would transfer, write nothing')
    parser.add_argument(
        '--only',
        action='append',
        metavar='ID',
        help=('an assembly, table or placed-set id (`ncbi-grch38`), or one object within it (`ncbi-grch38/genome`)'),
    )
    args = parser.parse_args()

    pinned = manifest.load()
    entries = pinned.entries
    placed = pinned.placed_objects
    if args.only:
        wanted = set(args.only)
        entries = [entry for entry in entries if entry.id in wanted or entry.id.split('/')[0] in wanted]
        placed = [one for one in placed if one.id in wanted or one.id.split('/')[0] in wanted]
        chosen = {item.id for item in (*entries, *placed)}
        if unknown := wanted - chosen - {chosen_id.split('/')[0] for chosen_id in chosen}:
            parser.error(f'no such assembly, table, placed set or object: {sorted(unknown)}')

    client = storage.Client(project=args.project)
    bucket = resources_bucket(client, args.project)
    failed = mirror_all(entries, dataset=pinned.dataset, bucket=bucket, client=client, dry_run=args.dry_run)
    failed += verify_all_placed(placed, dataset=pinned.dataset, bucket=bucket, dry_run=args.dry_run)
    if failed:
        print(f'{len(failed)} of {len(entries) + len(placed)} failed: {", ".join(failed)}', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
