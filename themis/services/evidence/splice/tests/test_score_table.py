"""The reader of the SpliceAI2 score table, on invented tables: what it reads has to be what the file holds.

`Splice.PredictSpliceAi2`'s own tests (`test_spliceai2.py`) read tables of a row or two. These read a file of
several row groups, where a look-up has to pick the right one, and read it through DuckDB as well, which is the
engine a session queries the same files with.
"""

from __future__ import annotations

import asyncio
import pathlib
import re
from collections.abc import Mapping, Sequence

import duckdb
import pyarrow as pa
import pytest
from google.cloud import storage
from pyarrow import parquet

from themis.reference_data import spliceai2_scores
from themis.services.evidence import errors
from themis.services.evidence.splice import score_table
from themis.services.evidence.splice.tests import spliceai2_sources
from themis.testing import spliceai2_table_files as table_files

_GENE = table_files.gene('ENSG90000000001', 'chr1', 1000, 3000, '+', symbol='TSTONE', hgnc_id='HGNC:9000001')
# DuckDB writes row groups of 2,048 rows for this size, so 6,000 rows make three.
_ROW_GROUP_ROWS = 2048
# Each site's four columns, in the order `_flat` states a site's fields: effect by effect and rank by rank.
_SITE_COLUMNS = tuple(
    spliceai2_scores.site_column(effect, field, rank)
    for effect in spliceai2_scores.EFFECTS
    for rank in spliceai2_scores.RANKS
    for field in (
        spliceai2_scores.DELTA_SCORE,
        spliceai2_scores.DIST,
        spliceai2_scores.REF_SCORE,
        spliceai2_scores.ALT_SCORE,
    )
)


def _many_rows() -> list[dict[str, object]]:
    """6,000 rows: three substitutions at each position from 1000 to 2999.

    The strand, the effect that holds sites and the number of its sites, one to three, vary from row to row.
    """
    rows: list[dict[str, object]] = []
    for index in range(6000):
        pos = 1000 + index // 3
        strongest = round(0.15 + (index % 80) / 100, 2)
        sites = [
            (strongest, index % 50 - 25, round((index % 7) / 10, 2), 0.5),
            (round(strongest - 0.05, 2), index % 50 + 40, 0.25, round((index % 9) / 10, 2)),
            (0.05, -(index % 50) - 40, 0.75, 0.7),
        ]
        rows.append(
            table_files.score(
                chrom='chr1',
                pos=pos,
                ref='A',
                alt='CGT'[index % 3],
                strand='+-'[pos % 2],
                **{spliceai2_scores.EFFECTS[index % 4]: sites[: index % 5 % 3 + 1]},
            )
        )
    return rows


def _flat(row: score_table.ScoreRow) -> tuple[object, ...]:
    """A row as a file's columns state it: the strand, then each effect's three ranks, an empty one as four None."""
    fields: list[object] = [{1: '+', -1: '-'}[row.strand]]
    for effect in spliceai2_scores.EFFECTS:
        sites = row.effects[effect]
        for site in sites:
            fields += [site.delta_score, site.dist, site.ref_score, site.alt_score]
        fields += [None] * 4 * (len(spliceai2_scores.RANKS) - len(sites))
    return tuple(fields)


def _rows(table: score_table.ScoreTable, variants: Sequence[tuple[int, str, str]]) -> list[list[tuple[object, ...]]]:
    async def run() -> list[list[tuple[object, ...]]]:
        return [
            [_flat(row) for row in await table.rows(spliceai2_scores.SNVS, 'chr1', pos, ref, alt)]
            for pos, ref, alt in variants
        ]

    return asyncio.run(run())


def _copy(tmp_path: pathlib.Path, snvs: Mapping[str, Sequence[Mapping[str, object]]]) -> str:
    return spliceai2_sources.write_table(tmp_path, snvs=snvs, genes=[_GENE], row_group_rows=_ROW_GROUP_ROWS)


def test_a_look_up_reads_what_duckdb_reads_from_the_same_file(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {'chr1': _many_rows()})
    file = tmp_path / prefix / 'snv' / 'chr1.parquet'
    footer = parquet.ParquetFile(file).metadata
    assert footer.num_row_groups == 3
    # The second column is `pos`: the first group ends at the position the second begins at.
    assert footer.row_group(0).column(1).statistics.max == footer.row_group(1).column(1).statistics.min == 1682
    # Every 97th position, the first and last of the file, and 1682, whose three rows lie in two row groups.
    variants = [(pos, 'A', alt) for pos in (*range(1000, 3000, 97), 1682, 2999) for alt in 'CGT']
    columns = ', '.join(('strand', *_SITE_COLUMNS))
    with duckdb.connect() as engine:
        through_duckdb = [
            engine.execute(
                f"SELECT {columns} FROM read_parquet('{file}') WHERE pos = ? AND ref = ? AND alt = ?",  # noqa: S608
                variant,
            ).fetchall()
            for variant in variants
        ]

    through_the_reader = _rows(score_table.open_table(str(tmp_path), prefix, None), variants)

    assert through_the_reader == through_duckdb
    assert all(len(rows) == 1 for rows in through_the_reader)


def test_a_variant_the_file_has_no_row_for_has_no_rows(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {'chr1': _many_rows()})

    # A position past the file's last, an allele its position has no row for, and a chromosome whose file is empty.
    async def run() -> list[list[score_table.ScoreRow]]:
        table = score_table.open_table(str(tmp_path), prefix, None)
        return [
            await table.rows(spliceai2_scores.SNVS, 'chr1', 3000, 'A', 'C'),
            await table.rows(spliceai2_scores.SNVS, 'chr1', 1500, 'A', 'A'),
            await table.rows(spliceai2_scores.SNVS, 'chr2', 1500, 'A', 'C'),
        ]

    assert asyncio.run(run()) == [[], [], []]


_ROW = table_files.score(chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)])
_ARROW_TYPES = {'VARCHAR': pa.string(), 'INTEGER': pa.int32(), 'DOUBLE': pa.float64()}


def _looked_up(tmp_path: pathlib.Path, prefix: str) -> list[score_table.ScoreRow]:
    """What a look-up of `_ROW`'s variant finds in the copy under `prefix`."""

    async def run() -> list[score_table.ScoreRow]:
        table = score_table.open_table(str(tmp_path), prefix, None)
        return await table.rows(spliceai2_scores.SNVS, 'chr1', 1250, 'T', 'C')

    return asyncio.run(run())


def _rewrite(file: pathlib.Path, types: Mapping[str, pa.DataType], *, write_statistics: bool = True) -> None:
    """Write `_ROW` alone to `file` with pyarrow, each column with the type `types` gives it."""
    schema = pa.schema([(name, types[name]) for name in spliceai2_scores.SCORE_COLUMNS])
    parquet.write_table(pa.Table.from_pylist([_ROW], schema=schema), file, write_statistics=write_statistics)


def _contract_types() -> dict[str, pa.DataType]:
    return {name: _ARROW_TYPES[kind] for name, kind in spliceai2_scores.SCORE_COLUMN_TYPES.items()}


def test_a_file_whose_row_groups_state_no_range_of_positions_is_refused(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {'chr1': [_ROW]})
    _rewrite(tmp_path / prefix / 'snv' / 'chr1.parquet', _contract_types(), write_statistics=False)

    with pytest.raises(errors.ReferenceDataUnavailableError) as refused:
        _looked_up(tmp_path, prefix)
    assert isinstance(refused.value.__cause__, ValueError)
    assert 'row group 0 has no statistics for pos' in str(refused.value.__cause__)


def test_a_file_with_a_column_of_another_type_than_the_contracts_is_refused(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {'chr1': [_ROW]})
    _rewrite(tmp_path / prefix / 'snv' / 'chr1.parquet', _contract_types() | {'donor_loss_delta_score_0': pa.float32()})

    with pytest.raises(errors.ReferenceDataUnavailableError) as refused:
        _looked_up(tmp_path, prefix)
    assert isinstance(refused.value.__cause__, ValueError)
    assert re.search(
        r"snv/chr1\.parquet: has the columns .*'donor_loss_delta_score_0': DataType\(float\)",
        str(refused.value.__cause__),
    )


def test_a_file_with_another_number_of_rows_than_the_manifest_states_is_refused(tmp_path: pathlib.Path) -> None:
    """An empty file under a chromosome's name would answer every substitution there as below the cutoff."""
    prefix = _copy(tmp_path, {'chr1': [_ROW]})
    empty = tmp_path / prefix / 'snv' / 'chr2.parquet'
    (tmp_path / prefix / 'snv' / 'chr1.parquet').write_bytes(empty.read_bytes())

    with pytest.raises(errors.ReferenceDataUnavailableError) as refused:
        _looked_up(tmp_path, prefix)
    assert isinstance(refused.value.__cause__, ValueError)
    assert 'snv/chr1.parquet: holds 0 rows where the manifest states 1' in str(refused.value.__cause__)


def test_two_rows_for_a_variant_on_one_strand_are_refused(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {'chr1': [_ROW, _ROW]})

    with pytest.raises(ValueError, match='more than one row for chr1-1250-T-C on one strand'):
        _looked_up(tmp_path, prefix)


def test_a_row_states_each_effect_s_sites_in_the_order_of_their_ranks(tmp_path: pathlib.Path) -> None:
    row = table_files.score(
        chrom='chr1',
        pos=1250,
        ref='T',
        alt='C',
        strand='+',
        donor_loss=[(0.62, -3, 0.71, 0.09), (0.62, 118, 0.9, 0.28), (0.07, -40, 0.3, 0.23)],
        acceptor_gain=[(0.11, 25, 0.02, 0.13)],
    )
    prefix = _copy(tmp_path, {'chr1': [row]})

    (found,) = _looked_up(tmp_path, prefix)

    assert found.effects == {
        'donor_gain': (),
        'donor_loss': (
            score_table.Site(delta_score=0.62, dist=-3, ref_score=0.71, alt_score=0.09),
            score_table.Site(delta_score=0.62, dist=118, ref_score=0.9, alt_score=0.28),
            score_table.Site(delta_score=0.07, dist=-40, ref_score=0.3, alt_score=0.23),
        ),
        'acceptor_gain': (score_table.Site(delta_score=0.11, dist=25, ref_score=0.02, alt_score=0.13),),
        'acceptor_loss': (),
    }


def test_a_site_with_some_of_its_four_fields_empty_is_refused(tmp_path: pathlib.Path) -> None:
    without_a_distance = table_files.score(
        chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09), (0.3, None, 0.5, 0.2)]
    )
    prefix = _copy(tmp_path, {'chr1': [without_a_distance]})

    with pytest.raises(ValueError, match=r'states rank 1 of donor_loss as .* with some of its four fields empty'):
        _looked_up(tmp_path, prefix)


def test_a_site_below_the_cutoff_is_refused(tmp_path: pathlib.Path) -> None:
    below = table_files.score(
        chrom='chr1',
        pos=1250,
        ref='T',
        alt='C',
        strand='+',
        donor_loss=[(0.62, -3, 0.71, 0.09), (0.04, 118, 0.5, 0.46)],
    )
    prefix = _copy(tmp_path, {'chr1': [below]})

    with pytest.raises(
        ValueError, match=r'holds rank 1 of donor_loss with the delta score 0\.04, below the cutoff 0\.05'
    ):
        _looked_up(tmp_path, prefix)


def test_a_site_after_an_empty_rank_is_refused(tmp_path: pathlib.Path) -> None:
    with_a_gap = table_files.score(
        chrom='chr1',
        pos=1250,
        ref='T',
        alt='C',
        strand='+',
        donor_loss=[(0.62, -3, 0.71, 0.09), (None, None, None, None), (0.3, 118, 0.5, 0.2)],
    )
    prefix = _copy(tmp_path, {'chr1': [with_a_gap]})

    with pytest.raises(ValueError, match='holds rank 2 of donor_loss after an empty rank'):
        _looked_up(tmp_path, prefix)


def test_a_site_stronger_than_the_rank_before_it_is_refused(tmp_path: pathlib.Path) -> None:
    out_of_order = table_files.score(
        chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.3, 118, 0.5, 0.2), (0.62, -3, 0.71, 0.09)]
    )
    prefix = _copy(tmp_path, {'chr1': [out_of_order]})

    with pytest.raises(ValueError, match=r'holds rank 1 of donor_loss with the delta score 0\.62, above the 0\.3'):
        _looked_up(tmp_path, prefix)


def test_a_table_has_no_file_of_insertions_and_deletions_for_chry(tmp_path: pathlib.Path) -> None:
    prefix = _copy(tmp_path, {})

    async def run() -> None:
        table = score_table.open_table(str(tmp_path), prefix, None)
        await table.rows(spliceai2_scores.INDELS, 'chrY', 20, 'A', 'AC')

    with pytest.raises(ValueError, match="no file for 'chrY'"):
        asyncio.run(run())


def test_a_copy_in_a_bucket_is_read_as_one_in_a_directory_is(
    tmp_path: pathlib.Path, gcs_client: storage.Client, gcs_bucket: storage.Bucket
) -> None:
    prefix = _copy(tmp_path, {'chr1': _many_rows()})
    for name in ('manifest.json', 'genes.parquet', 'snv/chr1.parquet'):
        gcs_bucket.blob(f'{prefix}/{name}').upload_from_filename(str(tmp_path / prefix / name))
    variants = [(1000, 'A', 'C'), (1682, 'A', 'T'), (1683, 'A', 'C'), (2999, 'A', 'T')]

    async def from_the_bucket() -> tuple[list[list[tuple[object, ...]]], list[score_table.GeneInterval]]:
        table = score_table.open_table(f'gs://{gcs_bucket.name}', prefix, gcs_client)
        rows = [
            [_flat(row) for row in await table.rows(spliceai2_scores.SNVS, 'chr1', pos, ref, alt)]
            for pos, ref, alt in variants
        ]
        return rows, await table.genes_at('chr1', 1500)

    rows, genes = asyncio.run(from_the_bucket())

    assert rows == _rows(score_table.open_table(str(tmp_path), prefix, None), variants)
    assert all(len(found) == 1 for found in rows)
    assert genes == [
        score_table.GeneInterval(
            gene_id='ENSG90000000001', strand=1, start=1000, end=3000, symbol='TSTONE', hgnc_id='HGNC:9000001'
        )
    ]


def test_a_bucket_without_a_manifest_under_the_prefix_holds_no_table(
    gcs_client: storage.Client, gcs_bucket: storage.Bucket
) -> None:
    prefix = spliceai2_scores.prefix('0123456789abcdef')

    with pytest.raises(FileNotFoundError, match=r'reference-spliceai2-scores/.*/manifest\.json'):
        score_table.open_table(f'gs://{gcs_bucket.name}', prefix, gcs_client)
