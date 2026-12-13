"""An invented table of SpliceAI2 scores, written straight into the layout of the contract, for tests.

`write_table` lays out the folder that `tools/resources/spliceai2_table.py` copies from: a Parquet file for every
chromosome of each score table, the genes' file and the manifest. Each file is written from the rows a test gives,
in their order and with no rule applied, so a test can write a file that breaks the contract. Every value is made
up: no row, gene or score is Illumina's or HGNC's.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from collections.abc import Mapping, Sequence

import duckdb

from themis.reference_data import spliceai2_scores

# A site's four fields: delta score, distance, reference usage, alternate usage.
Site = tuple[float | None, int | None, float | None, float | None]
_NO_SITE: Site = (None, None, None, None)


def score(
    *,
    chrom: str,
    pos: int,
    ref: str,
    alt: str,
    strand: str,
    donor_gain: Sequence[Site] = (),
    donor_loss: Sequence[Site] = (),
    acceptor_gain: Sequence[Site] = (),
    acceptor_loss: Sequence[Site] = (),
) -> dict[str, object]:
    """One row of a score table.

    Each effect takes its sites in the order of their ranks, rank 0 first. A rank that is not given has its
    four fields empty.

    Raises:
        ValueError: An effect is given more sites than a row has ranks.
    """
    row: dict[str, object] = {'chrom': chrom, 'pos': pos, 'ref': ref, 'alt': alt, 'strand': strand}
    effects = {
        'donor_gain': donor_gain,
        'donor_loss': donor_loss,
        'acceptor_gain': acceptor_gain,
        'acceptor_loss': acceptor_loss,
    }
    for effect, sites in effects.items():
        if len(sites) > len(spliceai2_scores.RANKS):
            raise ValueError(f'{effect} is given {len(sites)} sites, and a row has {len(spliceai2_scores.RANKS)} ranks')
        ranked = [*sites, *[_NO_SITE] * (len(spliceai2_scores.RANKS) - len(sites))]
        for rank, (delta_score, dist, ref_score, alt_score) in zip(spliceai2_scores.RANKS, ranked, strict=True):
            row |= {
                f'{effect}_delta_score_{rank}': delta_score,
                f'{effect}_dist_{rank}': dist,
                f'{effect}_ref_score_{rank}': ref_score,
                f'{effect}_alt_score_{rank}': alt_score,
            }
    return row


def gene(
    gene_id: str,
    chrom: str,
    gene_start: int | None,
    gene_end: int | None,
    strand: str,
    *,
    symbol: str | None = None,
    hgnc_id: str | None = None,
) -> dict[str, object]:
    """One row of the genes' table."""
    return {
        'gene_id': gene_id,
        'chrom': chrom,
        'gene_start': gene_start,
        'gene_end': gene_end,
        'strand': strand,
        'symbol': symbol,
        'hgnc_id': hgnc_id,
    }


def _engine() -> duckdb.DuckDBPyConnection:
    """An engine that writes a file's rows in the order it reads them. Opening one costs more than a small file."""
    engine = duckdb.connect()
    engine.execute('SET threads = 1')
    return engine


def _write(
    engine: duckdb.DuckDBPyConnection,
    path: pathlib.Path,
    rows: Sequence[Mapping[str, object]],
    columns: Mapping[str, str],
    row_group_rows: int,
    *,
    bloom_filters: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    records = path.with_suffix('.ndjson')
    records.write_text(''.join(f'{json.dumps(row)}\n' for row in rows), 'utf-8')
    types = ', '.join(f"'{name}': '{kind}'" for name, kind in columns.items())
    engine.execute(
        f"COPY (SELECT * FROM read_json('{records}', format = 'newline_delimited', columns = {{{types}}})) "  # noqa: S608 - test paths
        f"TO '{path}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {row_group_rows}, "
        f'WRITE_BLOOM_FILTER {str(bloom_filters).lower()})'
    )
    records.unlink()


def write_parquet(
    path: pathlib.Path,
    rows: Sequence[Mapping[str, object]],
    columns: Mapping[str, str],
    *,
    row_group_rows: int = 20_000,
    bloom_filters: bool = False,
) -> None:
    """Write `rows` to a Parquet file at `path`, in their order, with `columns` as the columns' types.

    The file has no bloom filter, as the contract wants, unless `bloom_filters` asks for DuckDB's default.
    """
    with _engine() as engine:
        _write(engine, path, rows, columns, row_group_rows, bloom_filters=bloom_filters)


def _source_object(name: str) -> spliceai2_scores.SourceObject:
    return spliceai2_scores.SourceObject(
        url=f'gs://invented-bucket/release/GRCh38/{name}',
        generation=1700000000000000 + len(name),
        digest=hashlib.md5(name.encode()).hexdigest(),  # noqa: S324 - an invented checksum
        digest_algorithm='md5',
        size=1000 + len(name),
    )


def _table_file(engine: duckdb.DuckDBPyConnection, path: pathlib.Path) -> spliceai2_scores.TableFile:
    data = path.read_bytes()
    ((rows,),) = engine.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchall()  # noqa: S608 - test paths
    return spliceai2_scores.TableFile(rows=rows, size=len(data), md5=hashlib.md5(data).hexdigest())  # noqa: S324


def state(directory: pathlib.Path) -> spliceai2_scores.Manifest:
    """Write the manifest that states the Parquet files of the table in `directory` as they are; return it."""
    with _engine() as engine:
        ((without_hgnc,),) = engine.execute(
            f"SELECT count(*) FROM read_parquet('{directory / 'genes.parquet'}') WHERE hgnc_id IS NULL"  # noqa: S608
        ).fetchall()
        manifest = spliceai2_scores.Manifest(
            release='2.0',
            assembly='GRCh38',
            score_cutoff=0.05,
            gene_set='GENCODE v48',
            recipe=1,
            sources={name: _source_object(name) for name in spliceai2_scores.source_names()},
            hgnc_release='2026-01-02',
            hgnc=_source_object('hgnc_complete_set.tsv'),
            snvs={
                chromosome: _table_file(engine, directory / spliceai2_scores.SNVS.file_name(chromosome))
                for chromosome in spliceai2_scores.SNVS.chromosomes
            },
            indels={
                chromosome: _table_file(engine, directory / spliceai2_scores.INDELS.file_name(chromosome))
                for chromosome in spliceai2_scores.INDELS.chromosomes
            },
            genes=_table_file(engine, directory / 'genes.parquet'),
            genes_without_hgnc=without_hgnc,
        )
    (directory / 'manifest.json').write_bytes(spliceai2_scores.encode_manifest(manifest))
    return manifest


def write_table(
    directory: pathlib.Path,
    *,
    snvs: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    indels: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    genes: Sequence[Mapping[str, object]],
    row_group_rows: int = 20_000,
) -> None:
    """Write a whole table into `directory`: every score file, the genes' file and the manifest.

    Args:
        directory: The table's folder.
        snvs: The rows of the file of `snvs` for each chromosome that has any; every other file has none.
        indels: The same for `indels`.
        genes: The rows of `genes`.
        row_group_rows: How many rows the engine is asked to put into a row group.
    """
    rows = {spliceai2_scores.SNVS: snvs or {}, spliceai2_scores.INDELS: indels or {}}
    with _engine() as engine:
        for table in spliceai2_scores.SCORE_TABLES:
            for chromosome in table.chromosomes:
                _write(
                    engine,
                    directory / table.file_name(chromosome),
                    rows[table].get(chromosome, ()),
                    spliceai2_scores.SCORE_COLUMN_TYPES,
                    row_group_rows,
                )
        _write(engine, directory / 'genes.parquet', genes, spliceai2_scores.GENE_COLUMN_TYPES, row_group_rows)
    state(directory)
