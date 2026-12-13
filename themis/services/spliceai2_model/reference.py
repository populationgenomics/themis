"""The reference sequence: bases read by range from a FASTA file, placed by the file's `.fai` index.

A FASTA file writes a chromosome's bases in lines of one width, and its index states for each chromosome
how many bases it has, the byte its first base lies at, the bases in a line and the bytes in a line. So
the bytes that hold a run of bases follow from the index, and one read of that range returns the run,
with the line ends inside it. The index is read once, when the genome is opened.

The file is an object in Cloud Storage or a file on disk (`GcsObject`, `LocalFile`). A read of an
object is given `REQUEST_TIMEOUT_SECONDS` to connect and that long again between the bytes it
receives, and no attempt begins later than `READ_BUDGET_SECONDS` after the first one began.
"""

from __future__ import annotations

import abc
import dataclasses
import pathlib
import re
from collections.abc import Collection, Mapping
from typing import override

import google.resumable_media
import requests
from google.api_core import exceptions as api_exceptions
from google.auth import exceptions as auth_exceptions
from google.cloud import storage
from google.cloud.storage import retry as storage_retry

from themis.services.spliceai2_model import backend

REQUEST_TIMEOUT_SECONDS = 10
READ_BUDGET_SECONDS = 20
# The longest pause between two attempts, so the budget goes to attempts and not to one long pause.
_MAX_PAUSE_SECONDS = 2
# An attempt that begins as the budget ends may wait once to connect and once more on a read that stalls.
SLOWEST_READ_SECONDS = READ_BUDGET_SECONDS + 2 * REQUEST_TIMEOUT_SECONDS

_GCS_URI = re.compile(r'gs://(?P<bucket>[^/]+)/(?P<name>.+)')
_INDEX_COLUMNS = 5
# What a read of an object raises when it does not complete: an answer that is no success or no attempt within the
# budget, no credential for the request, bytes that fail their checksum, a request that is not retried.
_OBJECT_READ_ERRORS = (
    api_exceptions.GoogleAPIError,
    auth_exceptions.GoogleAuthError,
    google.resumable_media.DataCorruption,
    requests.RequestException,
)


def parse_gcs_uri(uri: str) -> tuple[str, str]:
    """The bucket and the object name of a `gs://<bucket>/<object>` URI.

    Raises:
        ValueError: `uri` is not of that form.
    """
    named = _GCS_URI.fullmatch(uri)
    if named is None:
        raise ValueError(f'{uri!r} is not a gs://<bucket>/<object> URI')
    return named['bucket'], named['name']


class RangedFile(abc.ABC):
    """A file that is read whole or by a range of its bytes."""

    @property
    @abc.abstractmethod
    def uri(self) -> str:
        """The file's address: a `gs://` URI, or a path."""

    @abc.abstractmethod
    def read_all(self) -> bytes:
        """Every byte of the file.

        Raises:
            backend.ReferenceUnreadableError: The read did not complete.
        """

    @abc.abstractmethod
    def read_range(self, first: int, last: int) -> bytes:
        """The bytes from index `first` to index `last`, both included, or as many of them as the file has.

        Raises:
            backend.ReferenceUnreadableError: The read did not complete.
        """


class LocalFile(RangedFile):
    """A file on disk."""

    def __init__(self, path: pathlib.Path) -> None:
        self._path = path

    @property
    @override
    def uri(self) -> str:
        return str(self._path)

    @override
    def read_all(self) -> bytes:
        try:
            return self._path.read_bytes()
        except OSError as e:
            raise backend.ReferenceUnreadableError(f'{self.uri}: the read ended in {type(e).__name__}') from e

    @override
    def read_range(self, first: int, last: int) -> bytes:
        try:
            with self._path.open('rb') as file:
                file.seek(first)
                return file.read(last - first + 1)
        except OSError as e:
            raise backend.ReferenceUnreadableError(f'{self.uri}: the read ended in {type(e).__name__}') from e


class GcsObject(RangedFile):
    """An object in Cloud Storage, read through a client the caller owns."""

    def __init__(self, client: storage.Client, uri: str) -> None:
        """Name the object. Nothing is read.

        Raises:
            ValueError: `uri` is not `gs://<bucket>/<object>`.
        """
        bucket, name = parse_gcs_uri(uri)
        self._uri = uri
        self._blob = client.bucket(bucket).blob(name)

    @property
    @override
    def uri(self) -> str:
        return self._uri

    @override
    def read_all(self) -> bytes:
        return self._read(start=None, end=None)

    @override
    def read_range(self, first: int, last: int) -> bytes:
        return self._read(start=first, end=last)

    def _read(self, *, start: int | None, end: int | None) -> bytes:
        # The client's own retry of a download bounds the pauses between attempts, not the time they take.
        within_budget = storage_retry.DEFAULT_RETRY.with_delay(maximum=_MAX_PAUSE_SECONDS).with_timeout(
            READ_BUDGET_SECONDS
        )
        try:
            # The client is unannotated, so pyright reads `retry` as its default's type; None turns its retry off.
            return within_budget(self._blob.download_as_bytes)(
                start=start,
                end=end,
                timeout=REQUEST_TIMEOUT_SECONDS,
                retry=None,  # pyright: ignore[reportArgumentType]
            )
        except _OBJECT_READ_ERRORS as e:
            raise backend.ReferenceUnreadableError(f'{self.uri}: the read ended in {_error_kind(e)}') from e


def _error_kind(error: Exception) -> str:
    """An error's class, with the status of the answer where the error is one. Its text may quote the request."""
    if isinstance(error, api_exceptions.RetryError):
        cause = 'no error' if error.cause is None else _error_kind(error.cause)
        return f'no attempt completing within {READ_BUDGET_SECONDS} s, the last ending in {cause}'
    if isinstance(error, api_exceptions.GoogleAPICallError) and error.code is not None:
        return f'{type(error).__name__} (HTTP {int(error.code)})'
    return type(error).__name__


@dataclasses.dataclass(frozen=True)
class Contig:
    """One sequence of a FASTA file, as the file's index places it.

    Attributes:
        length: How many bases it has.
        offset: The index of the byte its first base lies at.
        line_bases: The bases in each of its lines but the last.
        line_width: The bytes in each of those lines, the line end included.
    """

    length: int
    offset: int
    line_bases: int
    line_width: int


def parse_index(text: str) -> dict[str, Contig]:
    """The contigs a `.fai` index places, by name.

    Raises:
        ValueError: A line is not a name and four whole numbers separated by tabs, places a contig with
            no base in a line or a line narrower than its bases, or names a contig a second time.
    """
    contigs: dict[str, Contig] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        columns = line.split('\t')
        if len(columns) < _INDEX_COLUMNS:
            raise ValueError(f'line {number} of the index has {len(columns)} columns, not {_INDEX_COLUMNS}')
        name = columns[0]
        try:
            contig = Contig(*(int(column) for column in columns[1:_INDEX_COLUMNS]))
        except ValueError as e:
            raise ValueError(f'line {number} of the index holds a column that is no whole number') from e
        if contig.length < 0 or contig.offset < 0 or contig.line_bases < 1 or contig.line_width <= contig.line_bases:
            raise ValueError(f'line {number} of the index places no lines of bases')
        if name in contigs:
            raise ValueError(f'line {number} of the index names {name!r} a second time')
        contigs[name] = contig
    return contigs


class ReferenceGenome:
    """A FASTA file's bases, read by range."""

    def __init__(self, fasta: RangedFile, contigs: Mapping[str, Contig]) -> None:
        self._fasta = fasta
        self._contigs = dict(contigs)

    @classmethod
    def opened(cls, fasta: RangedFile, index: RangedFile, chromosomes: Collection[str]) -> ReferenceGenome:
        """The genome of `fasta`, its index read once from `index`.

        Args:
            fasta: The FASTA file, which is not read here.
            index: The file's `.fai` index.
            chromosomes: The names every call may ask for.

        Raises:
            backend.ReferenceUnreadableError: The index could not be read.
            ValueError: The index is no `.fai` index, or lacks one of `chromosomes`.
        """
        try:
            text = index.read_all().decode('ascii')
        except UnicodeDecodeError as e:
            raise ValueError(f'{index.uri} holds a byte that is not ASCII') from e
        try:
            contigs = parse_index(text)
        except ValueError as e:
            raise ValueError(f'{index.uri}: {e}') from e
        missing = sorted(set(chromosomes) - contigs.keys())
        if missing:
            raise ValueError(f'{index.uri} places no {", ".join(missing)}')
        return cls(fasta, contigs)

    @property
    def uri(self) -> str:
        """The FASTA file's address."""
        return self._fasta.uri

    def length(self, chromosome: str) -> int:
        """How many bases a chromosome that the index places has."""
        return self._contigs[chromosome].length

    def bases(self, chromosome: str, start: int, length: int) -> str:
        """A run of a chromosome's bases, in the case the file holds them, by one read of the file.

        Args:
            chromosome: A name the index places.
            start: The first base's index on the chromosome, counted from 0.
            length: How many bases, at least one.

        Raises:
            backend.WindowOffChromosomeError: The run begins before the chromosome's first base or ends
                after its last. Nothing is read.
            backend.ReferenceUnreadableError: The read did not complete, or returned other than the
                bases the index places there.
        """
        contig = self._contigs[chromosome]
        if start < 0 or start + length > contig.length:
            raise backend.WindowOffChromosomeError(
                f'the bases the model reads around the position reach past an end of {chromosome}, '
                f'which has {contig.length:,} bases'
            )
        first, last = (_byte_of(contig, index) for index in (start, start + length - 1))
        held = self._fasta.read_range(first, last).replace(b'\n', b'').replace(b'\r', b'')
        if len(held) != length:
            raise backend.ReferenceUnreadableError(
                f'{self.uri} holds {len(held)} bases where its index places {length} of {chromosome}'
            )
        try:
            return held.decode('ascii')
        except UnicodeDecodeError as e:
            raise backend.ReferenceUnreadableError(f'{self.uri} holds a byte that is not ASCII') from e


def _byte_of(contig: Contig, index: int) -> int:
    """The index in the file of the byte that holds a contig's base."""
    return contig.offset + index // contig.line_bases * contig.line_width + index % contig.line_bases
