r"""Copy a finished table of Illumina's precomputed SpliceAI2 scores into a resources bucket, once it is checked.

A script in CPG's shared references repository makes the table from Illumina's files and writes it beside them.
This tool takes that table into an environment's resources bucket. A person runs it once for each environment,
with their own credentials: the reference-build Job's account cannot read the bucket that holds the table.

The source is the table's folder, as `themis/reference_data/spliceai2_scores.py` lays one out: 47 Parquet files
of scores, `genes.parquet` and `manifest.json`. The copy lands in the destination under
`reference-spliceai2-scores/illumina/2.0_GRCh38/<build id>/`. The build id is a digest of the manifest's bytes,
so one table gets the same prefix in dev and in prod.

Every check runs before anything is written, and one that fails stops the run with nothing in the destination:

- the manifest is a manifest of this release, assembly, cutoff and gene set;
- each of the 48 files is there and has the size and the MD5 that the manifest states;
- each file has the contract's columns and types, the rows that the manifest states, and no bloom filter on
  any column;
- in a score file every row is a variant on a strand of the file's chromosome and no two rows are the same
  variant on the same strand, `pos` never decreases from one row to the next, each row group has statistics for
  `pos` that follow on from the group before it, and no row group has more rows than the contract allows;
- no delta score is below the cutoff, every delta score and usage score is from 0 to 1, a site's four fields
  are empty together or not at all, an effect's empty rank is followed only by empty ranks, its delta scores do
  not increase from rank 0 to rank 2, and no SNV row has rank 0 of all four effects empty;
- `genes` has rows, every row is an interval on a strand, no interval is there twice, a symbol and an HGNC id are
  empty together, and as many rows lack both as the manifest states.

The checks read the table's data, so the tool downloads the manifest and each file once, an estimated 4.5 GB,
and deletes each file when it is checked. That takes a few minutes on a laptop. The copy itself moves no bytes
through the machine when both sides are buckets: Cloud Storage copies each object from its checked generation.
`provenance.json` is written first and says where the table came from. Every object is created under a
precondition that fails if the name is taken, and an object that is already there is kept only if it holds the
bytes that were checked. The manifest is written last, so a prefix without one is not a table. A run that
stopped is continued by running the same command again, from the same source. A run against a prefix that has
its manifest writes nothing.

Run from the repo root::

    uv run --group resources python -m tools.resources.spliceai2_table \
        --source gs://<bucket>/<folder of the table> --destination gs://cpg-themis-dev-resources

For prod the destination is `gs://cpg-themis-prod-resources`. `--dry-run` runs every check, prints the prefix
and writes nothing. A source or a destination may also be a local directory with the same layout. Auth is the
caller's own `gcloud` ADC.
"""

from __future__ import annotations

import abc
import argparse
import base64
import dataclasses
import hashlib
import os
import pathlib
import shutil
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import override

import duckdb
from google.api_core import exceptions as google_exceptions
from google.cloud import storage

from themis.reference_data import spliceai2_scores
from tools.resources import mirror

_PARQUET_CONTENT_TYPE = 'application/vnd.apache.parquet'
_JSON_CONTENT_TYPE = 'application/json'
# A copy of a large object within Cloud Storage returns a continuation token rather than completing.
_REWRITE_ATTEMPTS = 10_000
# Where a local destination holds a file until it has its name.
_STAGING = '.spliceai2-table-staging'


class TableError(Exception):
    """The source is not a table that the contract describes, or the destination is not in a state to take it."""


def _say(text: str) -> None:
    sys.stderr.write(f'{text}\n')
    sys.stderr.flush()


def _sql_string(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _md5(path: pathlib.Path) -> str:
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'md5').hexdigest()


def _hex(encoded: str | None) -> str | None:
    """A Cloud Storage checksum, which the API gives in base64, in hexadecimal."""
    return base64.b64decode(encoded).hex() if encoded else None


@dataclasses.dataclass(frozen=True)
class _Stored:
    """An object as it is now: what pins a read of it, and the checksums that its store reports.

    Cloud Storage reports a CRC32C for every object and an MD5 only for one that was uploaded whole. A local
    file has its MD5 and no CRC32C.
    """

    url: str
    generation: int | None
    size: int
    md5: str | None
    crc32c: str | None

    def source_object(self) -> spliceai2_scores.SourceObject:
        digest, algorithm = (self.md5, 'md5') if self.md5 is not None else (self.crc32c, 'crc32c')
        if digest is None:
            raise TableError(f'{self.url}: its store reports no checksum for it')
        return spliceai2_scores.SourceObject(
            url=self.url, generation=self.generation, digest=digest, digest_algorithm=algorithm, size=self.size
        )


class Root(abc.ABC):
    """Objects under names: a Cloud Storage bucket or a prefix of one, or a local directory laid out as one."""

    @abc.abstractmethod
    def url(self, name: str) -> str:
        """Where the object `name` is, for a message or a provenance record."""

    @abc.abstractmethod
    def stat(self, name: str) -> _Stored | None:
        """The object `name` as it is now, or None if there is none."""

    @abc.abstractmethod
    def fetch(self, name: str, stored: _Stored, path: pathlib.Path) -> None:
        """Write the bytes of the object `name`, as `stored` pins it, to the file at `path`.

        Raises:
            google.api_core.exceptions.GoogleAPIError: If a read from Cloud Storage fails, as when the object
                is no longer at the generation `stored` records (the rest of `mirror.TRANSFER_ERRORS` too, as
                when the bytes that arrived fail the object's checksum).
        """

    @abc.abstractmethod
    def create(self, name: str, path: pathlib.Path, *, content_type: str) -> None:
        """Create the object `name` from the file at `path`, and do nothing if the name is taken."""

    @abc.abstractmethod
    def holds_any(self, prefix: str) -> bool:
        """Whether any object's name starts with `prefix`."""

    def copy_from(
        self, source: Root, source_name: str, stored: _Stored, name: str, *, md5: str, scratch: pathlib.Path
    ) -> None:
        """Create the object `name` as a copy of `source`'s object `source_name`; do nothing if the name is taken.

        Args:
            source: The root to copy from.
            source_name: The object's name in `source`.
            stored: The object as it was when it was checked, which pins the bytes that are copied.
            name: The name to create here.
            md5: The MD5 of the checked bytes.
            scratch: A directory for the bytes on their way, where they have to pass through this machine.

        Raises:
            TableError: If the object no longer holds the checked bytes, or the copy does not complete.
        """
        path = scratch / 'copied.parquet'
        try:
            source.fetch(source_name, stored, path)
            if _md5(path) != md5:
                raise TableError(f'{source.url(source_name)} changed after it was checked')
            self.create(name, path, content_type=_PARQUET_CONTENT_TYPE)
        finally:
            path.unlink(missing_ok=True)


class _BucketRoot(Root):
    def __init__(self, bucket: storage.Bucket, prefix: str) -> None:
        self._bucket = bucket
        self._prefix = f'{prefix.strip("/")}/' if prefix.strip('/') else ''

    def _blob(self, name: str, generation: int | None = None) -> storage.Blob:
        return self._bucket.blob(f'{self._prefix}{name}', generation=generation)

    @override
    def url(self, name: str) -> str:
        return f'gs://{self._bucket.name}/{self._prefix}{name}'

    @override
    def stat(self, name: str) -> _Stored | None:
        blob = self._bucket.get_blob(f'{self._prefix}{name}')
        if blob is None:
            return None
        if blob.generation is None or blob.size is None:
            raise TableError(f'{self.url(name)}: Cloud Storage reports no generation or size for it')
        return _Stored(
            url=self.url(name),
            generation=blob.generation,
            size=blob.size,
            md5=_hex(blob.md5_hash),
            crc32c=_hex(blob.crc32c),
        )

    @override
    def fetch(self, name: str, stored: _Stored, path: pathlib.Path) -> None:
        self._blob(name, stored.generation).download_to_filename(str(path), checksum='crc32c')

    @override
    def create(self, name: str, path: pathlib.Path, *, content_type: str) -> None:
        try:
            self._blob(name).upload_from_filename(
                str(path), content_type=content_type, checksum='md5', if_generation_match=0
            )
        except google_exceptions.PreconditionFailed:
            return

    @override
    def holds_any(self, prefix: str) -> bool:
        return any(True for _ in self._bucket.list_blobs(prefix=f'{self._prefix}{prefix}', max_results=1))

    @override
    def copy_from(
        self, source: Root, source_name: str, stored: _Stored, name: str, *, md5: str, scratch: pathlib.Path
    ) -> None:
        if not isinstance(source, _BucketRoot):
            super().copy_from(source, source_name, stored, name, md5=md5, scratch=scratch)
            return
        # Between two buckets Cloud Storage copies the checked generation itself, and no bytes come here.
        origin = source._blob(source_name, stored.generation)  # noqa: SLF001 - another root of this class
        target = self._blob(name)
        token = None
        try:
            for _ in range(_REWRITE_ATTEMPTS):
                token, _, _ = target.rewrite(origin, token=token, if_generation_match=0)
                if token is None:
                    return
        except google_exceptions.PreconditionFailed:
            return
        raise TableError(f'{self.url(name)}: the copy within Cloud Storage did not complete')


class _DirectoryRoot(Root):
    def __init__(self, directory: pathlib.Path) -> None:
        self._directory = directory

    @override
    def url(self, name: str) -> str:
        return str(self._directory / name)

    @override
    def stat(self, name: str) -> _Stored | None:
        path = self._directory / name
        if not path.is_file():
            return None
        return _Stored(url=self.url(name), generation=None, size=path.stat().st_size, md5=_md5(path), crc32c=None)

    @override
    def fetch(self, name: str, stored: _Stored, path: pathlib.Path) -> None:
        shutil.copyfile(self._directory / name, path)

    @override
    def create(self, name: str, path: pathlib.Path, *, content_type: str) -> None:
        del content_type
        target = self._directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        # Staged in a directory of its own, so a run that is killed leaves nothing under a table's prefix.
        staging = self._directory / _STAGING
        staging.mkdir(exist_ok=True)
        staged = staging / uuid.uuid4().hex
        try:
            shutil.copyfile(path, staged)
            # A link fails where the name is taken, and the file appears under its name whole or not at all.
            os.link(staged, target)
        except FileExistsError:
            return
        finally:
            staged.unlink(missing_ok=True)

    @override
    def holds_any(self, prefix: str) -> bool:
        return any(
            path.is_file() and path.relative_to(self._directory).as_posix().startswith(prefix)
            for path in self._directory.rglob('*')
        )


def open_root(text: str, client: Callable[[], storage.Client]) -> Root:
    """The root that `text` is: `gs://<bucket>` or `gs://<bucket>/<prefix>`, or a local directory."""
    if text.startswith('gs://'):
        bucket, _, prefix = text.removeprefix('gs://').partition('/')
        return _BucketRoot(client().bucket(bucket), prefix)
    return _DirectoryRoot(pathlib.Path(text).expanduser())


def _one(engine: duckdb.DuckDBPyConnection, statement: str) -> tuple[int, ...]:
    """The one row of counts that `statement` gives."""
    (row,) = engine.execute(statement).fetchall()
    return tuple(int(count or 0) for count in row)


def _refuse(url: str, counts: Sequence[int], faults: Sequence[str]) -> None:
    """Raise for the first of `faults` that `counts` holds any row of."""
    for count, fault in zip(counts, faults, strict=True):
        if count:
            raise TableError(f'{url}: {count:,} {fault}')


def _check_columns(
    engine: duckdb.DuckDBPyConnection, path: pathlib.Path, columns: Mapping[str, str], rows: int, url: str
) -> None:
    """Raise unless the Parquet file at `path` has exactly `columns`, each of its type, and `rows` rows.

    It may have no bloom filter either: a column chunk has one where its metadata in the file's footer states a
    `bloom_filter_offset`.
    """
    described = engine.execute(f'DESCRIBE SELECT * FROM read_parquet({_sql_string(str(path))})').fetchall()  # noqa: S608
    found = {name: kind for name, kind, *_ in described}
    if list(found.items()) != list(columns.items()):
        raise TableError(f'{url}: has the columns {found}, not {dict(columns)}')
    (held,) = _one(engine, f'SELECT count(*) FROM read_parquet({_sql_string(str(path))})')  # noqa: S608
    if held != rows:
        raise TableError(f'{url}: holds {held:,} rows where the manifest states {rows:,}')
    (filtered,) = _one(
        engine,
        f'SELECT count(*) FROM parquet_metadata({_sql_string(str(path))}) WHERE bloom_filter_offset IS NOT NULL',  # noqa: S608
    )
    if filtered:
        raise TableError(
            f'{url}: {filtered:,} column chunks carry a bloom filter, and a reader that filters on such a column '
            f'fetches a block of every row group; the producer has to write the file with `WRITE_BLOOM_FILTER false`'
        )


def _check_scores(path: pathlib.Path, table: spliceai2_scores.ScoreTable, chromosome: str, rows: int, url: str) -> None:
    """Raise unless the file at `path` is the file of `table` for `chromosome` that the contract describes.

    Raises:
        TableError: If the file is not Parquet, or breaks one of the contract's rules for a score table's file.
    """
    file = _sql_string(str(path))
    cutoff = f'{spliceai2_scores.SCORE_CUTOFF!r}::DOUBLE'
    strands = ', '.join(_sql_string(strand) for strand in spliceai2_scores.STRANDS)
    column = spliceai2_scores.site_column
    sites = [(effect, rank) for effect in spliceai2_scores.EFFECTS for rank in spliceai2_scores.RANKS]
    # Each site of a rank after the strongest, as its delta score and the delta score of the rank before it.
    successive = [
        (column(effect, spliceai2_scores.DELTA_SCORE, rank - 1), column(effect, spliceai2_scores.DELTA_SCORE, rank))
        for effect, rank in sites
        if rank
    ]
    below = ' OR '.join(f'{column(effect, spliceai2_scores.DELTA_SCORE, rank)} < {cutoff}' for effect, rank in sites)
    # NaN sorts above every number in DuckDB, so `> 1` is true of it too.
    improbable = ' OR '.join(
        f'{column(effect, field, rank)} < 0 OR {column(effect, field, rank)} > 1'
        for effect, rank in sites
        for field in spliceai2_scores.SITE_FIELDS
        if field != spliceai2_scores.DIST
    )
    partial = ' OR '.join(
        f'({column(effect, spliceai2_scores.DELTA_SCORE, rank)} IS NULL) <> ({column(effect, field, rank)} IS NULL)'
        for effect, rank in sites
        for field in spliceai2_scores.SITE_FIELDS
        if field != spliceai2_scores.DELTA_SCORE
    )
    after_empty = ' OR '.join(f'({before} IS NULL AND {delta} IS NOT NULL)' for before, delta in successive)
    increasing = ' OR '.join(f'{delta} > {before}' for before, delta in successive)
    strongest = [column(effect, spliceai2_scores.DELTA_SCORE, 0) for effect in spliceai2_scores.EFFECTS]
    empty = ' AND '.join(f'{delta} IS NULL' for delta in strongest) if table is spliceai2_scores.SNVS else 'false'
    try:
        with duckdb.connect() as engine:
            _check_columns(engine, path, spliceai2_scores.SCORE_COLUMN_TYPES, rows, url)
            counts = _one(
                engine,
                f'SELECT count(*) FILTER (WHERE chrom IS DISTINCT FROM {_sql_string(chromosome)} OR pos IS NULL '  # noqa: S608
                f"OR pos < 1 OR ref IS NULL OR ref = '' OR alt IS NULL OR alt = '' OR strand IS NULL "
                f'OR strand NOT IN ({strands})), '
                f'count(*) FILTER (WHERE {below}), count(*) FILTER (WHERE {improbable}), '
                f'count(*) FILTER (WHERE {partial}), count(*) FILTER (WHERE {after_empty}), '
                f'count(*) FILTER (WHERE {increasing}), count(*) FILTER (WHERE {empty}), '
                f'count(*) - count(DISTINCT (pos, ref, alt, strand)) FROM read_parquet({file})',
            )
            _refuse(
                url,
                counts,
                (
                    f'rows are not a variant on a strand of {chromosome}',
                    'rows hold a delta score below the cutoff',
                    'rows hold a score that is not from 0 to 1',
                    "rows hold some of a site's four fields and lack the others",
                    'rows hold a site of an effect at a rank after an empty one',
                    'rows hold an effect whose delta scores increase with the rank',
                    'rows of SNVs hold no site at all',
                    'rows state a variant on a strand that another row states',
                ),
            )
            # `file_row_number` counts a file's rows from its first to its last, whatever order a scan returns.
            unsorted = _one(
                engine,
                'SELECT count(*) FROM (SELECT pos, lag(pos) OVER (ORDER BY file_row_number) AS previous '  # noqa: S608
                f'FROM read_parquet({file}, file_row_number = true)) WHERE pos < previous',
            )
            groups = _one(
                engine,
                f'SELECT count(*) FILTER (WHERE rows > {spliceai2_scores.MAX_ROW_GROUP_ROWS}), '  # noqa: S608
                'count(*) FILTER (WHERE lowest IS NULL OR highest IS NULL), '
                'count(*) FILTER (WHERE lowest > highest OR lowest < before) '
                'FROM (SELECT row_group_num_rows AS rows, stats_min_value::INTEGER AS lowest, '
                'stats_max_value::INTEGER AS highest, '
                'lag(stats_max_value::INTEGER) OVER (ORDER BY row_group_id) AS before '
                f"FROM parquet_metadata({file}) WHERE path_in_schema = 'pos')",
            )
            _refuse(
                url,
                (*unsorted, *groups),
                (
                    'rows have a lower `pos` than the row before them',
                    f'row groups hold more than {spliceai2_scores.MAX_ROW_GROUP_ROWS:,} rows',
                    'row groups have no statistics for `pos`',
                    'row groups have statistics for `pos` that do not follow on from the group before',
                ),
            )
    except duckdb.Error as error:
        raise TableError(f'{url}: not a Parquet file of a score table: {error}') from error


def _check_genes(path: pathlib.Path, rows: int, without_hgnc: int, url: str) -> None:
    """Raise unless the file at `path` is the genes' file that the contract describes.

    Raises:
        TableError: If the file is not Parquet, breaks one of the contract's rules for `genes`, or has another
            number of rows without an HGNC gene than `without_hgnc`.
    """
    file = _sql_string(str(path))
    strands = ', '.join(_sql_string(strand) for strand in spliceai2_scores.STRANDS)
    try:
        with duckdb.connect() as engine:
            _check_columns(engine, path, spliceai2_scores.GENE_COLUMN_TYPES, rows, url)
            malformed, half_named, repeated, unnamed = _one(
                engine,
                "SELECT count(*) FILTER (WHERE gene_id IS NULL OR gene_id = '' OR chrom IS NULL OR chrom = '' "  # noqa: S608
                "OR symbol = '' OR hgnc_id = '' OR gene_start IS NULL "
                f'OR gene_end IS NULL OR gene_start < 1 OR gene_end < gene_start OR strand IS NULL '
                f'OR strand NOT IN ({strands})), '
                'count(*) FILTER (WHERE (symbol IS NULL) <> (hgnc_id IS NULL)), '
                'count(*) - count(DISTINCT (gene_id, chrom, gene_start, gene_end, strand)), '
                f'count(*) FILTER (WHERE hgnc_id IS NULL) FROM read_parquet({file})',
            )
    except duckdb.Error as error:
        raise TableError(f'{url}: not a Parquet file of the genes: {error}') from error
    if not rows:
        raise TableError(f'{url}: holds no gene')
    _refuse(
        url,
        (malformed, half_named, repeated),
        (
            'rows are not a gene with an interval on a strand',
            'rows hold a symbol without an HGNC id, or an HGNC id without a symbol',
            'rows state an interval that another row states',
        ),
    )
    if unnamed != without_hgnc:
        raise TableError(f'{url}: {unnamed:,} rows have no HGNC gene where the manifest states {without_hgnc:,}')


@dataclasses.dataclass(frozen=True)
class _File:
    """One Parquet file of a table: its name, what the manifest states of it, and the check of its content."""

    name: str
    stated: spliceai2_scores.TableFile
    check: Callable[[pathlib.Path, str], None]


def _files(manifest: spliceai2_scores.Manifest) -> list[_File]:
    """The Parquet files of the table that `manifest` states, the genes' first."""

    def genes(path: pathlib.Path, url: str) -> None:
        _check_genes(path, manifest.genes.rows, manifest.genes_without_hgnc, url)

    def scores(table: spliceai2_scores.ScoreTable, chromosome: str, rows: int) -> Callable[[pathlib.Path, str], None]:
        return lambda path, url: _check_scores(path, table, chromosome, rows, url)

    files = [_File(spliceai2_scores.GENES_FILE_NAME, manifest.genes, genes)]
    for table, stated in ((spliceai2_scores.SNVS, manifest.snvs), (spliceai2_scores.INDELS, manifest.indels)):
        files += [
            _File(table.file_name(chromosome), stated[chromosome], scores(table, chromosome, stated[chromosome].rows))
            for chromosome in table.chromosomes
        ]
    return files


def _read_manifest(source: Root, scratch: pathlib.Path) -> tuple[_Stored, bytes, spliceai2_scores.Manifest]:
    """The source's manifest: the object, its bytes and what it states.

    Raises:
        TableError: If the source has no manifest, it is malformed, or it states another release, assembly,
            cutoff or gene set than the contract's.
    """
    name = spliceai2_scores.MANIFEST_FILE_NAME
    stored = source.stat(name)
    if stored is None:
        raise TableError(f'{source.url(name)} is missing: the folder holds no finished table')
    source.fetch(name, stored, scratch / name)
    data = (scratch / name).read_bytes()
    try:
        manifest = spliceai2_scores.parse_manifest(data)
    except ValueError as error:
        raise TableError(f'{source.url(name)}: {error}') from error
    stated = (manifest.release, manifest.assembly, manifest.score_cutoff, manifest.gene_set)
    contract = (
        spliceai2_scores.RELEASE,
        spliceai2_scores.ASSEMBLY,
        spliceai2_scores.SCORE_CUTOFF,
        spliceai2_scores.GENE_SET,
    )
    if stated != contract:
        raise TableError(
            f'{source.url(name)}: states the release, assembly, cutoff and gene set {stated}, not {contract}'
        )
    return stored, data, manifest


def _checked(source: Root, file: _File, scratch: pathlib.Path) -> _Stored:
    """Fetch one file of the source, check it against the manifest and the contract, and return what was checked.

    Raises:
        TableError: If the file is missing, has another size or MD5 than the manifest states, or its content
            breaks the contract.
    """
    url = source.url(file.name)
    stored = source.stat(file.name)
    if stored is None:
        raise TableError(f'{url} is missing')
    path = scratch / 'table.parquet'
    try:
        source.fetch(file.name, stored, path)
        found = (path.stat().st_size, _md5(path))
        if found != (file.stated.size, file.stated.md5):
            raise TableError(
                f'{url}: has the size and MD5 {found} where the manifest states {(file.stated.size, file.stated.md5)}'
            )
        file.check(path, url)
    finally:
        path.unlink(missing_ok=True)
    return stored


def _same_bytes(there: _Stored, checked: _Stored, md5: str) -> bool:
    """Whether the object `there` holds the bytes of the checked object, whose MD5 is `md5`."""
    if there.size != checked.size:
        return False
    if there.md5 is not None:
        return there.md5 == md5
    if there.crc32c is None or checked.crc32c is None:
        raise TableError(f'{there.url}: its store reports no checksum to compare with {checked.url}')
    return there.crc32c == checked.crc32c


def _begin(destination: Root, prefix: str, provenance: spliceai2_scores.Provenance, scratch: pathlib.Path) -> None:
    """Write the copy's provenance, unless an earlier run from the same source wrote it.

    Raises:
        TableError: If the prefix holds objects without a provenance, or a provenance that is malformed or states
            another source than this run's.
    """
    name = f'{prefix}/{spliceai2_scores.PROVENANCE_FILE_NAME}'
    path = scratch / spliceai2_scores.PROVENANCE_FILE_NAME
    if destination.stat(name) is None:
        if destination.holds_any(f'{prefix}/'):
            raise TableError(f'{destination.url(prefix)} holds objects but no provenance; delete them to copy')
        path.write_bytes(spliceai2_scores.encode_provenance(provenance))
        destination.create(name, path, content_type=_JSON_CONTENT_TYPE)
    stored = destination.stat(name)
    if stored is None:
        raise TableError(f'{destination.url(name)} was deleted while the run went on')
    destination.fetch(name, stored, path)
    try:
        begun = spliceai2_scores.parse_provenance(path.read_bytes())
    except ValueError as error:
        raise TableError(f'{destination.url(name)}: {error}') from error
    if begun != provenance:
        raise TableError(
            f'{destination.url(prefix)} was begun from {begun.manifest}, and this run reads {provenance.manifest}; '
            f'continue it from that source, or delete the prefix'
        )


def _take(source: Root, destination: Root, file: _File, checked: _Stored, name: str, scratch: pathlib.Path) -> str:
    """Have the checked file in the destination under `name`; return whether it was `kept` or `copied`.

    Raises:
        TableError: If the name holds other bytes than the checked file's, before the copy or after it.
    """
    there = destination.stat(name)
    outcome = 'kept'
    if there is None:
        outcome = 'copied'
        destination.copy_from(source, file.name, checked, name, md5=file.stated.md5, scratch=scratch)
        there = destination.stat(name)
    if there is None or not _same_bytes(there, checked, file.stated.md5):
        raise TableError(
            f'{destination.url(name)} holds other bytes than {source.url(file.name)}, and nothing is overwritten'
        )
    return outcome


def copy(source: Root, destination: Root, *, dry_run: bool) -> None:
    """Check the table in `source` and copy it under its prefix in `destination`.

    Args:
        source: The table's folder.
        destination: The resources bucket, or a directory laid out as one.
        dry_run: Run the checks and report the prefix, and write nothing.

    Raises:
        TableError: If the table fails a check, or the destination's prefix holds what is not this table.
    """
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch = pathlib.Path(scratch_name)
        manifest_object, manifest_bytes, manifest = _read_manifest(source, scratch)
        prefix = spliceai2_scores.prefix(spliceai2_scores.build_id(manifest_bytes))
        manifest_name = f'{prefix}/{spliceai2_scores.MANIFEST_FILE_NAME}'
        _say(f'table        {source.url("")}')
        _say(f'copy         {destination.url(prefix)}')
        manifest_md5 = hashlib.md5(manifest_bytes).hexdigest()  # noqa: S324 - a checksum, not a security use
        there = destination.stat(manifest_name)
        if there is not None and not _same_bytes(there, manifest_object, manifest_md5):
            raise TableError(f'{destination.url(manifest_name)} is not the manifest of this table')
        if there is not None and not dry_run:
            _say('complete: the manifest is there, nothing to do')
            return
        files = _files(manifest)
        checked = {}
        for file in files:
            checked[file.name] = _checked(source, file, scratch)
            _say(f'  checked   {file.name}  {file.stated.rows:,} rows')
        if dry_run:
            _say(f'every check passed; nothing was written, and the copy is {"complete" if there else "not complete"}')
            return
        provenance = spliceai2_scores.Provenance(source=source.url(''), manifest=manifest_object.source_object())
        _begin(destination, prefix, provenance, scratch)
        for file in files:
            outcome = _take(source, destination, file, checked[file.name], f'{prefix}/{file.name}', scratch)
            _say(f'  {outcome:<8}  {file.name}')
        destination.create(
            manifest_name, scratch / spliceai2_scores.MANIFEST_FILE_NAME, content_type=_JSON_CONTENT_TYPE
        )
        there = destination.stat(manifest_name)
        if there is None or not _same_bytes(there, manifest_object, manifest_md5):
            raise TableError(f'{destination.url(manifest_name)} is not the manifest of this table')
        _say(f'complete: {sum(file.stated.rows for file in files):,} rows in {len(files)} files')


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        '--source', required=True, help="the table's folder: gs://<bucket>/<path>, or a local directory"
    )
    parser.add_argument(
        '--destination',
        required=True,
        help='the resources bucket as gs://<bucket>, or a local directory laid out as one',
    )
    parser.add_argument('--dry-run', action='store_true', help='run the checks, print the prefix, write nothing')
    args = parser.parse_args(argv)
    clients: list[storage.Client] = []

    def client() -> storage.Client:
        if not clients:
            clients.append(storage.Client())
        return clients[0]

    try:
        copy(open_root(args.source, client), open_root(args.destination, client), dry_run=args.dry_run)
    except (TableError, *mirror.TRANSFER_ERRORS) as error:
        raise SystemExit(f'not copied: {error}') from error


if __name__ == '__main__':
    main()
