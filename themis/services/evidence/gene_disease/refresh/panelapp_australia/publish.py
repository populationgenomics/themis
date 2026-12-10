"""Write a crawled snapshot to the resources bucket: two Parquet files, then the manifest.

DuckDB writes each table from its rows with the column types ``tables`` declares, so the types of a
file do not depend on the values of one crawl. Each row is checked against its table's columns first,
because DuckDB would cast a value of another type and write NULL for a column that a row lacks. The
three objects are created under the prefix of the snapshot's stamp, the manifest last, and each write
refuses a name that already holds other bytes.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import pathlib
import tempfile
from collections.abc import Mapping, Sequence

import duckdb

from themis.reference_data import panelapp_australia_snapshot
from themis.services.evidence.gene_disease.refresh import object_store
from themis.services.evidence.gene_disease.refresh.panelapp_australia import crawl, declared, tables

_PARQUET_CONTENT_TYPE = 'application/vnd.apache.parquet'
_JSON_CONTENT_TYPE = 'application/json'


@dataclasses.dataclass(frozen=True)
class Published:
    """The snapshot one run wrote, for the entrypoint to log.

    Attributes:
        prefix: The prefix of the snapshot's objects, ``panelapp-australia/<stamp>``.
        panel_count: The rows of ``panels.parquet``.
        entry_count: The rows of ``entries.parquet``.
        review_count: The reviews across all gene entries.
        unknown_review_count: The gene entries whose reviews are unknown.
    """

    prefix: str
    panel_count: int
    entry_count: int
    review_count: int
    unknown_review_count: int


async def publish(store: object_store.ReferenceObjectStore, snapshot: crawl.Snapshot) -> Published:
    """Create the snapshot's two Parquet files and then its manifest in ``store``.

    Args:
        store: The resources-bucket object store.
        snapshot: The crawled rows and counts.

    Returns:
        The prefix and counts of what was written.

    Raises:
        FileExistsError: If one of the three names holds other bytes than this call writes there,
            or an object whose bytes ``store`` cannot tell from them. No object is replaced, and
            the manifest is not written unless both files were.
        google.api_core.exceptions.GoogleAPICallError: From a ``GcsReferenceStore``, as its
            ``create`` raises it: GCS fails or refuses an upload, or the read of the checksum of an
            object that an upload found under its name.
        ValueError: If ``snapshot.crawled_at`` is not a whole second in UTC, or a row differs from
            its table's columns.
    """
    stamp = panelapp_australia_snapshot.stamp(snapshot.crawled_at)
    panels_object, entries_object = (
        panelapp_australia_snapshot.object_name(stamp, panelapp_australia_snapshot.table_file_name(table.name))
        for table in (tables.PANELS, tables.ENTRIES)
    )
    with tempfile.TemporaryDirectory() as scratch:
        directory = pathlib.Path(scratch)
        panels = await asyncio.to_thread(write_parquet, tables.PANELS, snapshot.panels, directory)
        entries = await asyncio.to_thread(write_parquet, tables.ENTRIES, snapshot.entries, directory)
        await store.create(panels_object, panels.read_bytes(), content_type=_PARQUET_CONTENT_TYPE)
        await store.create(entries_object, entries.read_bytes(), content_type=_PARQUET_CONTENT_TYPE)
    manifest = {
        'crawled_at': snapshot.crawled_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'source': crawl.BASE_URL,
        'panel_count': len(snapshot.panels),
        'entry_count': len(snapshot.entries),
        'review_count': snapshot.review_count,
        'gene_entries_with_unknown_reviews': snapshot.unknown_review_count,
        'panels_object': panels_object,
        'entries_object': entries_object,
    }
    await store.create(
        panelapp_australia_snapshot.object_name(stamp, panelapp_australia_snapshot.MANIFEST_FILE_NAME),
        json.dumps(manifest, indent=2).encode('utf-8'),
        content_type=_JSON_CONTENT_TYPE,
    )
    return Published(
        prefix=panelapp_australia_snapshot.prefix(stamp),
        panel_count=len(snapshot.panels),
        entry_count=len(snapshot.entries),
        review_count=snapshot.review_count,
        unknown_review_count=snapshot.unknown_review_count,
    )


def write_parquet(table: tables.Table, rows: Sequence[Mapping[str, object]], directory: pathlib.Path) -> pathlib.Path:
    """Write ``rows`` to ``<directory>/<table.name>.parquet`` with the table's declared column types.

    Each row is checked against the table's columns. The rows then go to a newline-delimited JSON
    file that DuckDB reads with every column's type given, so a null stays NULL and an empty array
    stays an empty list.

    Args:
        table: The table's declaration.
        rows: The rows, each with exactly the table's columns as keys.
        directory: An existing directory to write into.

    Returns:
        The path of the Parquet file.

    Raises:
        ValueError: If a row has a key that is not a column, lacks a column, holds null in a column
            that is not nullable, or holds a value of another type than the column's. The message
            gives the table, the row's index and the field.
        duckdb.Error: If DuckDB cannot read the rows as the table's columns.
        RuntimeError: If the file does not hold one row per element of ``rows``.
    """
    for index, row in enumerate(rows):
        try:
            declared.check_fields(row, table.columns)
        except declared.DeclarationError as e:
            raise ValueError(f'row {index} of the table {table.name}: {e}') from e
    records = directory / f'{table.name}.ndjson'
    with records.open('w', encoding='utf-8') as lines:
        for row in rows:
            lines.write(json.dumps(row))
            lines.write('\n')
    target = directory / panelapp_australia_snapshot.table_file_name(table.name)
    columns = ', '.join(
        f'{_sql_string(column.name)}: {_sql_string(declared.sql_type(column.type))}' for column in table.columns
    )
    with duckdb.connect() as engine:
        engine.execute(
            f'COPY (SELECT * FROM read_json({_sql_string(str(records))}, '  # noqa: S608 - literals quoted by _sql_string
            f"format = 'newline_delimited', columns = {{{columns}}})) "
            f'TO {_sql_string(str(target))} (FORMAT parquet, COMPRESSION zstd)'
        )
        ((written,),) = engine.execute(
            f'SELECT count(*) FROM read_parquet({_sql_string(str(target))})'  # noqa: S608 - literal quoted by _sql_string
        ).fetchall()
    records.unlink()
    if written != len(rows):
        raise RuntimeError(f'{target.name} holds {written} rows where {len(rows)} were written')
    return target


def _sql_string(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"
