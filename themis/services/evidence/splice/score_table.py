"""Reads the table of Illumina's precomputed SpliceAI2 scores from a resources bucket, one row group for a look-up.

The table's files, columns and what a row means are the contract's (`themis/reference_data/spliceai2_scores.py`).
A copy of it lies under a prefix of a resources bucket, or of a local directory laid out as one.

Opening a table reads its manifest and nothing else, so it costs the service's start one small object. A
chromosome's file is opened at its first look-up: its footer is read once and kept, with the range of `pos` in
each row group. A look-up then finds the row groups whose range holds the position, which is one group unless a
position's rows lie on a boundary, and reads each with one ranged request. The genes' file is read whole at its
first use. Concurrent first uses of one file share one load (`load_once`). A file that does not open, and a read
of a row group that fails, is a fault of the service, as any reference data that does not load is
(`reference_load`).

A file is read as a file object, through the storage client the image holds for a bucket. pyarrow asks such an
object for each range whole: the footer when a file is opened, and a row group's bytes, joined into one range,
when the group is read.
"""

from __future__ import annotations

import abc
import asyncio
import bisect
import contextlib
import dataclasses
import functools
import pathlib
import posixpath
from collections.abc import Callable, Iterator, Mapping
from typing import BinaryIO, cast, override

import pyarrow as pa
from google.api_core import exceptions as google_exceptions
from google.cloud import storage
from pyarrow import compute, parquet

from themis.common import load_once
from themis.reference_data import spliceai2_scores
from themis.services.evidence import reference_load

# A file of the table as the caller of a look-up that could not open it, and the log, read it.
_WHAT = 'a file of the SpliceAI2 score table'
# The same for the read of a look-up's rows from an opened file.
_ROWS = 'rows of the SpliceAI2 score table'
_STRANDS = dict(zip(spliceai2_scores.STRANDS, (1, -1), strict=True))
# The Arrow type of each column type the contract names.
_ARROW_TYPES = {'VARCHAR': pa.string(), 'INTEGER': pa.int32(), 'DOUBLE': pa.float64()}


@dataclasses.dataclass(frozen=True)
class Site:
    """One site of an effect that a row states, in the contract's words.

    Attributes:
        delta_score: How much the variant changes the site's score, at or above the table's cutoff.
        dist: The site's distance from the variant in bases.
        ref_score: The site's score with the reference allele.
        alt_score: The site's score with the alternate allele.
    """

    delta_score: float
    dist: int
    ref_score: float
    alt_score: float


@dataclasses.dataclass(frozen=True)
class ScoreRow:
    """One row of a score table: a variant's scores on one strand.

    Attributes:
        strand: The strand, +1 or -1.
        effects: For each of `spliceai2_scores.EFFECTS`, the sites the row holds, strongest first: at most
            three, and none where the delta score of the effect's strongest site is below the cutoff.
    """

    strand: int
    effects: Mapping[str, tuple[Site, ...]]


@dataclasses.dataclass(frozen=True)
class GeneInterval:
    """One row of `genes`: an interval that Illumina scored on a strand.

    Attributes:
        gene_id: The Ensembl gene id, without a version.
        strand: The strand, +1 or -1.
        start: The first position of the interval.
        end: Its last position.
        symbol: HGNC's symbol for the gene, or None where HGNC's set does not have the gene.
        hgnc_id: HGNC's id for it, None with the symbol.
    """

    gene_id: str
    strand: int
    start: int
    end: int
    symbol: str | None
    hgnc_id: str | None


class _Root(abc.ABC):
    """Where the files of a table lie."""

    @abc.abstractmethod
    def read(self, name: str) -> bytes:
        """The bytes of the file `name`. Blocking.

        Raises:
            FileNotFoundError: The root holds no such file.
        """

    @abc.abstractmethod
    def opener(self, name: str) -> Callable[[], contextlib.AbstractContextManager[BinaryIO]]:
        """What opens the file `name` for reads by range, each time from its start. Blocking.

        Raises:
            FileNotFoundError: The root holds no such file.
        """


class _Directory(_Root):
    def __init__(self, directory: pathlib.Path) -> None:
        self._directory = directory

    @override
    def read(self, name: str) -> bytes:
        return (self._directory / name).read_bytes()

    @override
    def opener(self, name: str) -> Callable[[], contextlib.AbstractContextManager[BinaryIO]]:
        path = self._directory / name
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return functools.partial(path.open, 'rb')


class _Bucket(_Root):
    def __init__(self, bucket: storage.Bucket, prefix: str) -> None:
        self._bucket = bucket
        self._prefix = prefix

    def _blob(self, name: str) -> storage.Blob:
        object_name = posixpath.join(self._prefix, name)
        blob = self._bucket.get_blob(object_name)
        if blob is None:
            raise FileNotFoundError(f'gs://{self._bucket.name}/{object_name}')
        return blob

    @override
    def read(self, name: str) -> bytes:
        object_name = posixpath.join(self._prefix, name)
        try:
            return self._bucket.blob(object_name).download_as_bytes()
        except google_exceptions.NotFound as error:
            raise FileNotFoundError(f'gs://{self._bucket.name}/{object_name}') from error

    @override
    def opener(self, name: str) -> Callable[[], contextlib.AbstractContextManager[BinaryIO]]:
        # The blob knows its size and its generation from here on: a reader seeks without a request, and every
        # range is read from the generation whose footer is kept.
        blob = self._blob(name)

        @contextlib.contextmanager
        def opened() -> Iterator[BinaryIO]:
            # chunk_size is how far a reader reads ahead of a request; pyarrow asks for each range whole.
            with blob.open('rb', chunk_size=1) as reader:
                yield cast('BinaryIO', reader)

        return opened


def _root(root: str, prefix: str, storage_client: storage.Client | None) -> _Root:
    if not root.startswith('gs://'):
        return _Directory(pathlib.Path(root) / prefix)
    if storage_client is None:
        raise ValueError(f'{root} is a bucket, and no storage client was given to read it through')
    return _Bucket(storage_client.bucket(root.removeprefix('gs://').rstrip('/')), prefix)


@dataclasses.dataclass(frozen=True)
class _ScoreFile:
    """One chromosome's file of a score table, opened: its footer, and the range of `pos` in each row group."""

    name: str
    opener: Callable[[], contextlib.AbstractContextManager[BinaryIO]]
    metadata: parquet.FileMetaData
    groups: tuple[int, ...]  # the row groups that hold rows, in the file's order
    first: tuple[int, ...]  # the lowest `pos` of each of `groups`
    last: tuple[int, ...]  # the highest


class ScoreTable:
    """One copy of the table, read from where it lies."""

    def __init__(self, root: _Root, prefix: str, manifest: spliceai2_scores.Manifest) -> None:
        self._root = root
        self.prefix = prefix
        self.manifest = manifest
        self._stated = {
            spliceai2_scores.GENES_FILE_NAME: manifest.genes,
            **{spliceai2_scores.SNVS.file_name(chromosome): file for chromosome, file in manifest.snvs.items()},
            **{spliceai2_scores.INDELS.file_name(chromosome): file for chromosome, file in manifest.indels.items()},
        }
        self._score_files = load_once.LoadOnce(reference_load.reported(_WHAT, self._open_score_file, named=str))
        self._genes = load_once.LoadOnce(reference_load.reported(_WHAT, self._read_genes, named=str))

    async def rows(
        self, table: spliceai2_scores.ScoreTable, chromosome: str, pos: int, ref: str, alt: str
    ) -> list[ScoreRow]:
        """The rows of `table` for the variant as written, one for each strand that has a row.

        Args:
            table: `spliceai2_scores.SNVS` or `spliceai2_scores.INDELS`.
            chromosome: The chromosome as the table names it, `chr7`.
            pos: The position of the first base of `ref`, counted from 1.
            ref: The reference allele, as a row would write it.
            alt: The alternate allele, as a row would write it.

        Raises:
            errors.ReferenceDataUnavailableError: The chromosome's file did not open: the copy lacks it, or it is
                not the one the manifest states and the contract describes, with other columns, another number of
                rows or a row group without statistics for `pos`. Or the read of a row group failed: the bucket's
                request did, or the file has gone since it was opened. The next look-up opens or reads again.
            ValueError: `table` has no file for `chromosome`, or the file holds two rows for the variant on one
                strand, or a site that has some of its four fields empty, has a delta score below the cutoff,
                follows an empty rank or has a higher delta score than the rank before it.
        """
        file = await self._score_files.get(table.file_name(chromosome))
        # The file is in the order of `pos`, so the groups that can hold it are the run from the first group that
        # reaches it to the last that starts at or before it.
        candidates = file.groups[bisect.bisect_left(file.last, pos) : bisect.bisect_right(file.first, pos)]
        found = await asyncio.gather(
            *(asyncio.to_thread(_matching_rows, file, group, pos, ref, alt) for group in candidates)
        )
        rows = [_score_row(row, file.name) for group in found for row in group]
        strands = [row.strand for row in rows]
        if len(set(strands)) != len(strands):
            raise ValueError(f'{file.name}: more than one row for {chromosome}-{pos}-{ref}-{alt} on one strand')
        return rows

    async def genes_at(self, chromosome: str, pos: int) -> list[GeneInterval]:
        """The intervals of `genes` on `chromosome` that hold `pos`, on either strand.

        Raises:
            errors.ReferenceDataUnavailableError: The genes' file did not open: the copy lacks it, or it is not one
                the contract describes. The next look-up reads it again.
        """
        genes = await self._genes.get(spliceai2_scores.GENES_FILE_NAME)
        return [gene for gene in genes.get(chromosome, ()) if gene.start <= pos <= gene.end]

    def _open_score_file(self, name: str) -> _ScoreFile:
        opener = self._root.opener(name)
        with opener() as source:
            metadata = parquet.ParquetFile(source).metadata
        _require_columns(metadata.schema.to_arrow_schema(), spliceai2_scores.SCORE_COLUMN_TYPES, name)
        self._require_stated_rows(name, metadata.num_rows)
        column = spliceai2_scores.SCORE_COLUMNS.index(spliceai2_scores.POS)
        groups: list[int] = []
        first: list[int] = []
        last: list[int] = []
        for index in range(metadata.num_row_groups):
            group = metadata.row_group(index)
            if not group.num_rows:
                continue
            statistics = group.column(column).statistics
            if statistics is None or not statistics.has_min_max:
                raise ValueError(f'{name}: row group {index} has no statistics for {spliceai2_scores.POS}')
            if last and statistics.min < last[-1]:
                raise ValueError(f'{name}: row group {index} starts before the group ahead of it ends')
            groups.append(index)
            first.append(statistics.min)
            last.append(statistics.max)
        return _ScoreFile(name, opener, metadata, tuple(groups), tuple(first), tuple(last))

    def _require_stated_rows(self, name: str, rows: int) -> None:
        """Hold a file to the row count the manifest states: a file that is not the copied one has another."""
        if rows != self._stated[name].rows:
            raise ValueError(f'{name}: holds {rows:,} rows where the manifest states {self._stated[name].rows:,}')

    def _read_genes(self, name: str) -> Mapping[str, tuple[GeneInterval, ...]]:
        with self._root.opener(name)() as source:
            table = parquet.read_table(source)
        _require_columns(table.schema, spliceai2_scores.GENE_COLUMN_TYPES, name)
        self._require_stated_rows(name, table.num_rows)
        genes: dict[str, list[GeneInterval]] = {}
        for row in table.to_pylist():
            genes.setdefault(_text(row, spliceai2_scores.CHROM, name), []).append(
                GeneInterval(
                    gene_id=_text(row, spliceai2_scores.GENE_ID, name),
                    strand=_strand(row, name),
                    start=_integer(row, spliceai2_scores.GENE_START, name),
                    end=_integer(row, spliceai2_scores.GENE_END, name),
                    symbol=_optional_text(row, spliceai2_scores.SYMBOL, name),
                    hgnc_id=_optional_text(row, spliceai2_scores.HGNC_ID, name),
                )
            )
        return {chromosome: tuple(intervals) for chromosome, intervals in genes.items()}


def open_table(root: str, prefix: str, storage_client: storage.Client | None) -> ScoreTable:
    """Open the copy of the table under `prefix` of `root`, reading its manifest and nothing else. Blocking.

    Args:
        root: A resources bucket as `gs://<bucket>`, or a local directory laid out as one.
        prefix: The copy's prefix, as `spliceai2_scores.prefix` forms one.
        storage_client: The client a `gs://` root is read through; a local root is read through none.

    Raises:
        FileNotFoundError: The prefix holds no manifest, so no finished copy lies there.
        ValueError: The manifest is not one the contract describes, is not the one the prefix is named for, or
            states another release, assembly, cutoff or gene set than the contract's.
    """
    files = _root(root, prefix, storage_client)
    location = posixpath.join(root, prefix)
    data = files.read(spliceai2_scores.MANIFEST_FILE_NAME)
    manifest = spliceai2_scores.parse_manifest(data)
    build_id = spliceai2_scores.build_id(data)
    if prefix != spliceai2_scores.prefix(build_id):
        raise ValueError(
            f'{location}: the manifest there is of the build {build_id}, which belongs under '
            f'{spliceai2_scores.prefix(build_id)}'
        )
    stated = (manifest.release, manifest.assembly, manifest.score_cutoff, manifest.gene_set)
    contract = (
        spliceai2_scores.RELEASE,
        spliceai2_scores.ASSEMBLY,
        spliceai2_scores.SCORE_CUTOFF,
        spliceai2_scores.GENE_SET,
    )
    if stated != contract:
        raise ValueError(
            f'{location}: the manifest states the release, assembly, cutoff and gene set {stated}, not {contract}'
        )
    return ScoreTable(files, prefix, manifest)


def _require_columns(schema: pa.Schema, columns: Mapping[str, str], name: str) -> None:
    held = dict(zip(schema.names, schema.types, strict=True))
    stated = {column: _ARROW_TYPES[kind] for column, kind in columns.items()}
    if list(held.items()) != list(stated.items()):
        raise ValueError(f'{name}: has the columns {held}, not {stated}')


def _matching_rows(file: _ScoreFile, group: int, pos: int, ref: str, alt: str) -> list[dict[str, object]]:
    """The rows of one row group that are the variant as written. Blocking: one ranged read.

    Raises:
        errors.ReferenceDataUnavailableError: The read failed.
    """
    with reference_load.reading(_ROWS, f'{file.name}, row group {group}'), file.opener() as source:
        rows = parquet.ParquetFile(source, metadata=file.metadata, pre_buffer=True).read_row_group(group)
    matching = (
        (compute.field(spliceai2_scores.POS) == pos)
        & (compute.field(spliceai2_scores.REF) == ref)
        & (compute.field(spliceai2_scores.ALT) == alt)
    )
    return rows.filter(matching).to_pylist()


def _score_row(row: Mapping[str, object], name: str) -> ScoreRow:
    return ScoreRow(
        strand=_strand(row, name),
        effects={effect: _sites(row, effect, name) for effect in spliceai2_scores.EFFECTS},
    )


def _sites(row: Mapping[str, object], effect: str, name: str) -> tuple[Site, ...]:
    """The sites a row holds of `effect`, in the order of their ranks.

    Raises:
        ValueError: A site has some of its four fields empty, has a delta score below the table's cutoff, follows
            an empty rank, or has a higher delta score than the rank before it.
    """
    sites: list[Site] = []
    for rank in spliceai2_scores.RANKS:
        fields = {
            field: row[spliceai2_scores.site_column(effect, field, rank)] for field in spliceai2_scores.SITE_FIELDS
        }
        if all(value is None for value in fields.values()):
            continue
        delta_score, dist = fields[spliceai2_scores.DELTA_SCORE], fields[spliceai2_scores.DIST]
        ref_score, alt_score = fields[spliceai2_scores.REF_SCORE], fields[spliceai2_scores.ALT_SCORE]
        if (
            not isinstance(delta_score, float)
            or not isinstance(dist, int)
            or not isinstance(ref_score, float)
            or not isinstance(alt_score, float)
        ):
            raise ValueError(
                f'{name}: a row states rank {rank} of {effect} as {fields}, with some of its four fields empty'
            )
        if delta_score < spliceai2_scores.SCORE_CUTOFF:
            raise ValueError(
                f'{name}: a row holds rank {rank} of {effect} with the delta score {delta_score}, below the cutoff '
                f'{spliceai2_scores.SCORE_CUTOFF}'
            )
        if len(sites) != rank:
            raise ValueError(f'{name}: a row holds rank {rank} of {effect} after an empty rank')
        if sites and delta_score > sites[-1].delta_score:
            raise ValueError(
                f'{name}: a row holds rank {rank} of {effect} with the delta score {delta_score}, above the '
                f'{sites[-1].delta_score} of the rank before it'
            )
        sites.append(Site(delta_score=delta_score, dist=dist, ref_score=ref_score, alt_score=alt_score))
    return tuple(sites)


def _strand(row: Mapping[str, object], name: str) -> int:
    strand = row[spliceai2_scores.STRAND]
    if not isinstance(strand, str) or strand not in _STRANDS:
        raise ValueError(f'{name}: a row is on the strand {strand!r}, not one of {sorted(_STRANDS)}')
    return _STRANDS[strand]


def _text(row: Mapping[str, object], column: str, name: str) -> str:
    value = row[column]
    if not isinstance(value, str) or not value:
        raise ValueError(f'{name}: a row has {value!r} as its {column}')
    return value


def _optional_text(row: Mapping[str, object], column: str, name: str) -> str | None:
    return None if row[column] is None else _text(row, column, name)


def _integer(row: Mapping[str, object], column: str, name: str) -> int:
    value = row[column]
    if not isinstance(value, int):
        raise ValueError(f'{name}: a row has {value!r} as its {column}')
    return value
