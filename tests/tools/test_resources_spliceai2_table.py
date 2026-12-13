"""Tests for tools.resources.spliceai2_table: the command, run on an invented table into a local destination.

Every score, position, gene and symbol here is made up (`themis/testing/spliceai2_table_files.py`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import pathlib
import shutil
from collections.abc import Mapping, Sequence

import pyarrow as pa
import pytest
from google.api_core import exceptions as google_exceptions
from google.cloud import storage
from pyarrow import parquet

from themis.reference_data import spliceai2_scores
from themis.testing import spliceai2_table_files
from tools.resources import spliceai2_table

# What a test that asserts nothing about genes writes: one interval, with an HGNC gene.
_GENE = spliceai2_table_files.gene('ENSG90000000001', 'chr21', 50, 500, '+', symbol='TSTONE', hgnc_id='HGNC:9000001')
# A row that breaks no rule, for a file a test adds one broken row to.
_KEPT = spliceai2_table_files.score(
    chrom='chr21', pos=100, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
)


def _table(
    tmp_path: pathlib.Path,
    *,
    snvs: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    indels: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    genes: Sequence[Mapping[str, object]] = (_GENE,),
) -> pathlib.Path:
    directory = tmp_path / 'table'
    spliceai2_table_files.write_table(directory, snvs=snvs, indels=indels, genes=genes)
    return directory


def _run(source: pathlib.Path | str, destination: pathlib.Path | str, *arguments: str) -> None:
    spliceai2_table.main(['--source', str(source), '--destination', str(destination), *arguments])


def _copy(destination: pathlib.Path) -> pathlib.Path:
    (copy,) = (destination / spliceai2_scores.BUILDS_PREFIX).iterdir()
    return copy


def _files(directory: pathlib.Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes() for path in directory.rglob('*') if path.is_file()
    }


def _identity(path: pathlib.Path) -> tuple[int, int, bytes]:
    """What changes if a file is written again: its inode, the time of its last write, and its bytes."""
    return path.stat().st_ino, path.stat().st_mtime_ns, path.read_bytes()


def _restate(table: pathlib.Path, **changes: object) -> None:
    """Write the table's manifest again with `changes` to what it states."""
    stated = spliceai2_scores.parse_manifest((table / 'manifest.json').read_bytes())
    (table / 'manifest.json').write_bytes(spliceai2_scores.encode_manifest(dataclasses.replace(stated, **changes)))


def test_a_table_is_copied_unchanged_under_the_prefix_of_its_manifests_digest(tmp_path: pathlib.Path) -> None:
    table = _table(
        tmp_path,
        snvs={
            'chr21': [
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                ),
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='A', alt='G', strand='-', acceptor_loss=[(0.05, 17, 0.4, 0.35)]
                ),
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='T',
                    alt='G',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33), (0.31, 40, 0.1, 0.41), (0.05, -7, 0.5, 0.55)],
                    donor_loss=[(0.2, 3, 0.9, 0.7), (0.06, -90, 0.5, 0.44)],
                ),
            ],
            'chr22': [
                spliceai2_table_files.score(
                    chrom='chr22', pos=7, ref='C', alt='T', strand='+', acceptor_gain=[(0.12, 4, 0.03, 0.15)]
                )
            ],
        },
        indels={
            'chr21': [
                spliceai2_table_files.score(chrom='chr21', pos=100, ref='A', alt='ACC', strand='+'),
                spliceai2_table_files.score(
                    chrom='chr21', pos=105, ref='ATT', alt='A', strand='-', donor_loss=[(0.5, -1, 0.9, 0.4)]
                ),
            ]
        },
        genes=[
            spliceai2_table_files.gene(
                'ENSG90000000001', 'chr21', 50, 500, '+', symbol='TSTPLUS', hgnc_id='HGNC:9000001'
            ),
            spliceai2_table_files.gene('ENSG90000000002', 'chr21', 90, 300, '-'),
        ],
    )

    _run(table, tmp_path / 'destination')

    copy = _copy(tmp_path / 'destination')
    assert copy.name == hashlib.sha256((table / 'manifest.json').read_bytes()).hexdigest()[:16]
    copied = _files(copy)
    del copied['provenance.json']
    assert copied == _files(table)
    assert len(copied) == 49


def test_the_copy_states_where_it_was_copied_from(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)

    _run(table, tmp_path / 'destination')

    manifest = (table / 'manifest.json').read_bytes()
    stated = spliceai2_scores.parse_provenance((_copy(tmp_path / 'destination') / 'provenance.json').read_bytes())
    assert stated == spliceai2_scores.Provenance(
        source=str(table),
        manifest=spliceai2_scores.SourceObject(
            url=str(table / 'manifest.json'),
            generation=None,
            digest=hashlib.md5(manifest).hexdigest(),  # noqa: S324
            digest_algorithm='md5',
            size=len(manifest),
        ),
    )


def test_one_table_gets_the_same_prefix_in_two_destinations(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)

    _run(table, tmp_path / 'first')
    _run(table, tmp_path / 'second')

    assert _copy(tmp_path / 'first').name == _copy(tmp_path / 'second').name


def test_a_file_with_another_checksum_than_the_manifest_states_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    stated = spliceai2_scores.parse_manifest((table / 'manifest.json').read_bytes())
    wrong = dataclasses.replace(stated.snvs['chr21'], md5='0123456789abcdef0123456789abcdef')
    _restate(table, snvs={**stated.snvs, 'chr21': wrong})

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: has the size and MD5'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_file_with_another_number_of_rows_than_the_manifest_states_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    stated = spliceai2_scores.parse_manifest((table / 'manifest.json').read_bytes())
    _restate(table, snvs={**stated.snvs, 'chr21': dataclasses.replace(stated.snvs['chr21'], rows=3)})

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: holds 1 rows where the manifest states 3'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_table_that_lacks_a_file_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    (table / 'indel/chr7.parquet').unlink()

    with pytest.raises(SystemExit, match=r'indel/chr7\.parquet is missing'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


@pytest.mark.parametrize(
    ('rows', 'refusal'),
    [
        (
            [
                spliceai2_table_files.score(
                    chrom='chr21', pos=101, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                ),
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                ),
            ],
            '1 rows have a lower `pos` than the row before them',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33)],
                    donor_loss=[(0.04, 9, 0.21, 0.25)],
                ),
            ],
            '1 rows hold a delta score below the cutoff',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21', pos=101, ref='A', alt='C', strand='+', donor_gain=[(0.31, None, 0.02, 0.33)]
                ),
            ],
            "1 rows hold some of a site's four fields and lack the others",
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21', pos=101, ref='A', alt='C', strand='+', donor_gain=[(None, None, None, 0.33)]
                ),
            ],
            "1 rows hold some of a site's four fields and lack the others",
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33), (0.2, 40, 0.5, 0.7), (0.1, 7, None, 0.6)],
                ),
            ],
            "1 rows hold some of a site's four fields and lack the others",
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33), (0.04, 40, 0.21, 0.25)],
                ),
            ],
            '1 rows hold a delta score below the cutoff',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    acceptor_loss=[(0.31, -2, 0.33, 0.02), (None, None, None, None), (0.2, 40, 0.7, 0.5)],
                ),
            ],
            '1 rows hold a site of an effect at a rank after an empty one',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33)],
                    acceptor_gain=[(None, None, None, None), (0.2, 40, 0.5, 0.7)],
                ),
            ],
            '1 rows hold a site of an effect at a rank after an empty one',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_gain=[(0.31, -2, 0.02, 0.33), (0.32, 40, 0.5, 0.82)],
                ),
            ],
            '1 rows hold an effect whose delta scores increase with the rank',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21',
                    pos=101,
                    ref='A',
                    alt='C',
                    strand='+',
                    donor_loss=[(0.31, -2, 0.33, 0.02), (0.2, 40, 0.7, 0.5), (0.25, 7, 0.6, 0.35)],
                ),
            ],
            '1 rows hold an effect whose delta scores increase with the rank',
        ),
        (
            [_KEPT, spliceai2_table_files.score(chrom='chr21', pos=101, ref='A', alt='C', strand='+')],
            '1 rows of SNVs hold no site at all',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr22', pos=101, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                ),
            ],
            '1 rows are not a variant on a strand of chr21',
        ),
        (
            [
                _KEPT,
                spliceai2_table_files.score(
                    chrom='chr21', pos=101, ref='A', alt='C', strand='?', donor_gain=[(0.31, -2, 0.02, 0.33)]
                ),
            ],
            '1 rows are not a variant on a strand of chr21',
        ),
    ],
    ids=[
        'a position lower than the one before',
        'a delta score below the cutoff',
        'a score without its distance',
        'a usage score without its delta score',
        'a third site without a usage score',
        'a second site below the cutoff',
        'a third site after an empty second',
        'a second site after an empty first',
        'a second site stronger than the first',
        'a third site stronger than the second',
        'an SNV with no site',
        'a row of another chromosome',
        'a strand that is neither',
    ],
)
def test_a_score_file_that_breaks_a_rule_of_the_contract_stops_the_copy(
    tmp_path: pathlib.Path, rows: list[dict[str, object]], refusal: str
) -> None:
    table = _table(tmp_path, snvs={'chr21': rows})

    with pytest.raises(SystemExit, match=f'snv/chr21\\.parquet: {refusal}'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


@pytest.mark.parametrize(
    ('rows', 'refusal'),
    [
        (
            [
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='A', alt='C', strand='+', donor_gain=[(7.5, -2, 0.02, 0.33)]
                )
            ],
            '1 rows hold a score that is not from 0 to 1',
        ),
        (
            [
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, -0.2, 0.33)]
                )
            ],
            '1 rows hold a score that is not from 0 to 1',
        ),
        (
            [
                spliceai2_table_files.score(
                    chrom='chr21', pos=0, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                )
            ],
            '1 rows are not a variant on a strand of chr21',
        ),
        (
            [
                spliceai2_table_files.score(
                    chrom='chr21', pos=100, ref='', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
                )
            ],
            '1 rows are not a variant on a strand of chr21',
        ),
        ([_KEPT, _KEPT], '1 rows state a variant on a strand that another row states'),
    ],
    ids=['a delta score above 1', 'a usage score below 0', 'a position of 0', 'an empty allele', 'a row twice'],
)
def test_a_score_file_with_a_value_that_the_contract_rules_out_stops_the_copy(
    tmp_path: pathlib.Path, rows: list[dict[str, object]], refusal: str
) -> None:
    table = _table(tmp_path, snvs={'chr21': rows})

    with pytest.raises(SystemExit, match=f'snv/chr21\\.parquet: {refusal}'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_score_file_without_statistics_for_its_row_groups_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    kinds = {'VARCHAR': pa.string(), 'INTEGER': pa.int32(), 'DOUBLE': pa.float64()}
    schema = pa.schema([(name, kinds[kind]) for name, kind in spliceai2_scores.SCORE_COLUMN_TYPES.items()])
    parquet.write_table(
        pa.Table.from_pylist([_KEPT], schema=schema), table / 'snv/chr21.parquet', write_statistics=False
    )
    spliceai2_table_files.state(table)

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: 1 row groups have no statistics for `pos`'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_an_indel_row_with_no_site_is_part_of_the_table(tmp_path: pathlib.Path) -> None:
    table = _table(
        tmp_path,
        indels={'chr21': [spliceai2_table_files.score(chrom='chr21', pos=100, ref='A', alt='ACC', strand='+')]},
    )

    _run(table, tmp_path / 'destination')

    copy = _copy(tmp_path / 'destination')
    assert (copy / 'indel/chr21.parquet').read_bytes() == (table / 'indel/chr21.parquet').read_bytes()
    assert (copy / 'manifest.json').exists()


def test_a_score_file_with_a_row_group_larger_than_the_contract_allows_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    rows = [
        spliceai2_table_files.score(chrom='chr22', pos=1000 + number, ref='A', alt='AC', strand='+')
        for number in range(30_000)
    ]
    spliceai2_table_files.write_parquet(
        table / 'indel/chr22.parquet', rows, spliceai2_scores.SCORE_COLUMN_TYPES, row_group_rows=100_000
    )
    spliceai2_table_files.state(table)

    with pytest.raises(SystemExit, match=r'indel/chr22\.parquet: 1 row groups hold more than 25,000 rows'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_score_file_with_bloom_filters_stops_the_copy(tmp_path: pathlib.Path) -> None:
    # DuckDB writes a bloom filter for a column it encodes with a dictionary, which takes more than a few rows.
    rows = [
        spliceai2_table_files.score(
            chrom='chr21', pos=100 + number, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
        )
        for number in range(100)
    ]
    table = _table(tmp_path, snvs={'chr21': rows})
    spliceai2_table_files.write_parquet(
        table / 'snv/chr21.parquet', rows, spliceai2_scores.SCORE_COLUMN_TYPES, bloom_filters=True
    )
    spliceai2_table_files.state(table)

    with pytest.raises(
        SystemExit, match=r'snv/chr21\.parquet: \d+ column chunks carry a bloom filter.*WRITE_BLOOM_FILTER false'
    ):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_table_of_as_many_rows_without_bloom_filters_is_copied(tmp_path: pathlib.Path) -> None:
    rows = [
        spliceai2_table_files.score(
            chrom='chr21', pos=100 + number, ref='A', alt='C', strand='+', donor_gain=[(0.31, -2, 0.02, 0.33)]
        )
        for number in range(100)
    ]
    table = _table(tmp_path, snvs={'chr21': rows})

    _run(table, tmp_path / 'destination')

    copied = _copy(tmp_path / 'destination') / 'snv/chr21.parquet'
    assert copied.read_bytes() == (table / 'snv/chr21.parquet').read_bytes()


def test_a_genes_file_with_bloom_filters_stops_the_copy(tmp_path: pathlib.Path) -> None:
    genes = [
        spliceai2_table_files.gene(
            f'ENSG900000001{number:02d}',
            'chr21',
            50 + number,
            500,
            '+',
            symbol=f'TST{number}',
            hgnc_id=f'HGNC:90001{number:02d}',
        )
        for number in range(100)
    ]
    table = _table(tmp_path, genes=genes)
    spliceai2_table_files.write_parquet(
        table / 'genes.parquet', genes, spliceai2_scores.GENE_COLUMN_TYPES, bloom_filters=True
    )
    spliceai2_table_files.state(table)

    with pytest.raises(SystemExit, match=r'genes\.parquet: \d+ column chunks carry a bloom filter'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_table_of_another_recipe_number_is_copied(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    _restate(table, recipe=2)

    _run(table, tmp_path / 'destination')

    copied = spliceai2_scores.parse_manifest((_copy(tmp_path / 'destination') / 'manifest.json').read_bytes())
    assert copied.recipe == 2


def test_a_score_file_with_a_column_of_another_type_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    spliceai2_table_files.write_parquet(
        table / 'snv/chr21.parquet', [_KEPT], {**spliceai2_scores.SCORE_COLUMN_TYPES, 'pos': 'BIGINT'}
    )
    spliceai2_table_files.state(table)

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: has the columns'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_file_that_is_not_parquet_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    (table / 'snv/chr21.parquet').write_bytes(b'cut short')
    stated = spliceai2_scores.parse_manifest((table / 'manifest.json').read_bytes())
    cut = spliceai2_scores.TableFile(rows=0, size=9, md5=hashlib.md5(b'cut short').hexdigest())  # noqa: S324
    _restate(table, snvs={**stated.snvs, 'chr21': cut})

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: not a Parquet file'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


@pytest.mark.parametrize(
    ('genes', 'refusal'),
    [
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 500, 50, '+')],
            '1 rows are not a gene with an interval',
        ),
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 50, None, '+')],
            '1 rows are not a gene with an interval',
        ),
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 50, 500, '?')],
            '1 rows are not a gene with an interval',
        ),
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 50, 500, '+', symbol='TSTONE')],
            '1 rows hold a symbol without an HGNC id',
        ),
        ([_GENE, _GENE], '1 rows state an interval that another row states'),
    ],
    ids=[
        'an interval that ends before it starts',
        'no end',
        'no strand',
        'a symbol without an id',
        'an interval twice',
    ],
)
def test_a_genes_file_that_breaks_a_rule_of_the_contract_stops_the_copy(
    tmp_path: pathlib.Path, genes: list[dict[str, object]], refusal: str
) -> None:
    table = _table(tmp_path, genes=genes)

    with pytest.raises(SystemExit, match=f'genes\\.parquet: {refusal}'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


@pytest.mark.parametrize(
    ('genes', 'refusal'),
    [
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 0, 500, '+')],
            '1 rows are not a gene with an interval',
        ),
        ([spliceai2_table_files.gene('', 'chr21', 50, 500, '+')], '1 rows are not a gene with an interval'),
        (
            [spliceai2_table_files.gene('ENSG90000000001', 'chr21', 50, 500, '+', symbol='', hgnc_id='')],
            '1 rows are not a gene with an interval',
        ),
        ([], 'holds no gene'),
    ],
    ids=['an interval that starts at 0', 'an empty gene id', 'an empty symbol and id', 'no gene'],
)
def test_a_genes_file_with_a_value_that_the_contract_rules_out_stops_the_copy(
    tmp_path: pathlib.Path, genes: list[dict[str, object]], refusal: str
) -> None:
    table = _table(tmp_path, genes=genes)

    with pytest.raises(SystemExit, match=f'genes\\.parquet: {refusal}'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_manifest_that_counts_other_genes_without_hgnc_than_the_file_has_stops_the_copy(
    tmp_path: pathlib.Path,
) -> None:
    table = _table(tmp_path, genes=[_GENE, spliceai2_table_files.gene('ENSG90000000002', 'chr21', 90, 300, '-')])
    _restate(table, genes_without_hgnc=0)

    with pytest.raises(SystemExit, match=r'genes\.parquet: 1 rows have no HGNC gene where the manifest states 0'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_folder_without_a_manifest_is_no_table(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    (table / 'manifest.json').unlink()

    with pytest.raises(SystemExit, match='holds no finished table'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_manifest_the_contract_refuses_stops_the_copy(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    (table / 'manifest.json').write_bytes(b'{"release": "2.0"}')

    with pytest.raises(SystemExit, match=r'manifest\.json lacks the fields'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def test_a_table_cut_at_another_score_is_not_copied(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    _restate(table, score_cutoff=0.1)

    with pytest.raises(SystemExit, match='states the release, assembly, cutoff and gene set'):
        _run(table, tmp_path / 'destination')

    assert not (tmp_path / 'destination').exists()


def _interrupted(tmp_path: pathlib.Path, table: pathlib.Path, *, missing: str) -> pathlib.Path:
    """Copy `table`, then take away the manifest and the file `missing`, as a run that stopped leaves a prefix."""
    _run(table, tmp_path / 'destination')
    copy = _copy(tmp_path / 'destination')
    (copy / 'manifest.json').unlink()
    (copy / missing).unlink()
    return copy


def test_a_later_run_copies_what_is_missing_and_keeps_what_is_there(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    copy = _interrupted(tmp_path, table, missing='snv/chr22.parquet')
    begun = {path: _identity(path) for path in copy.rglob('*') if path.is_file()}

    _run(table, tmp_path / 'destination')

    assert {path: _identity(path) for path in begun} == begun
    assert (copy / 'snv/chr22.parquet').read_bytes() == (table / 'snv/chr22.parquet').read_bytes()
    assert (copy / 'manifest.json').read_bytes() == (table / 'manifest.json').read_bytes()
    assert len(begun) == 48


def test_a_later_run_that_would_overwrite_a_file_is_refused(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    copy = _interrupted(tmp_path, table, missing='snv/chr21.parquet')
    other = bytes(reversed((table / 'snv/chr21.parquet').read_bytes()))
    (copy / 'snv/chr21.parquet').write_bytes(other)

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet holds other bytes than .*nothing is overwritten'):
        _run(table, tmp_path / 'destination')

    assert (copy / 'snv/chr21.parquet').read_bytes() == other
    assert not (copy / 'manifest.json').exists()


def test_a_later_run_from_another_source_is_refused(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    copy = _interrupted(tmp_path, table, missing='snv/chr22.parquet')
    shutil.copytree(table, tmp_path / 'moved')

    with pytest.raises(SystemExit, match='was begun from'):
        _run(tmp_path / 'moved', tmp_path / 'destination')

    assert not (copy / 'snv/chr22.parquet').exists()
    assert not (copy / 'manifest.json').exists()


def test_a_prefix_whose_provenance_is_malformed_is_refused(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    copy = _interrupted(tmp_path, table, missing='snv/chr22.parquet')
    (copy / 'provenance.json').write_bytes(b'{}')

    with pytest.raises(SystemExit, match=r'provenance\.json lacks the fields'):
        _run(table, tmp_path / 'destination')

    assert not (copy / 'snv/chr22.parquet').exists()
    assert not (copy / 'manifest.json').exists()


def test_a_run_against_a_complete_copy_writes_nothing(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    _run(table, tmp_path / 'destination')
    copy = _copy(tmp_path / 'destination')
    complete = {path: _identity(path) for path in copy.rglob('*') if path.is_file()}

    _run(table, tmp_path / 'destination')

    assert {path: _identity(path) for path in copy.rglob('*') if path.is_file()} == complete
    assert len(complete) == 50


def test_a_prefix_that_holds_objects_and_no_provenance_is_refused(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)
    copy = _interrupted(tmp_path, table, missing='provenance.json')

    with pytest.raises(SystemExit, match='holds objects but no provenance'):
        _run(table, tmp_path / 'destination')

    assert not (copy / 'provenance.json').exists()
    assert not (copy / 'manifest.json').exists()


def test_a_dry_run_checks_the_table_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path)

    _run(table, tmp_path / 'destination', '--dry-run')

    assert not (tmp_path / 'destination').exists()


def test_a_dry_run_on_a_table_that_breaks_the_contract_fails(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT, _KEPT]})

    with pytest.raises(SystemExit, match='another row states'):
        _run(table, tmp_path / 'destination', '--dry-run')

    assert not (tmp_path / 'destination').exists()


def test_a_dry_run_checks_a_table_whose_copy_is_complete(tmp_path: pathlib.Path) -> None:
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    _run(table, tmp_path / 'destination')
    (table / 'snv/chr21.parquet').write_bytes((table / 'snv/chr22.parquet').read_bytes())

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: has the size and MD5'):
        _run(table, tmp_path / 'destination', '--dry-run')


_CHECKED_MD5 = hashlib.md5(b'checked').hexdigest()  # noqa: S324 - a checksum of test bytes


def _no_client() -> storage.Client:
    raise AssertionError('a local root needs no client')


def _file(tmp_path: pathlib.Path, name: str, data: bytes) -> pathlib.Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_a_directory_root_creates_no_file_under_a_name_that_is_taken(tmp_path: pathlib.Path) -> None:
    root = spliceai2_table.open_root(str(tmp_path / 'root'), _no_client)
    root.create('a/name', _file(tmp_path, 'first', b'first'), content_type='text/plain')

    root.create('a/name', _file(tmp_path, 'second', b'second'), content_type='text/plain')

    assert _files(tmp_path / 'root') == {'a/name': b'first'}


def test_a_directory_root_copies_no_file_that_changed_after_it_was_checked(tmp_path: pathlib.Path) -> None:
    source = spliceai2_table.open_root(str(tmp_path / 'source'), _no_client)
    source.create('a/name', _file(tmp_path, 'checked', b'checked'), content_type='text/plain')
    checked = source.stat('a/name')
    assert checked is not None
    (tmp_path / 'source/a/name').write_bytes(b'changed')
    destination = spliceai2_table.open_root(str(tmp_path / 'destination'), _no_client)

    with pytest.raises(spliceai2_table.TableError, match='changed after it was checked'):
        destination.copy_from(
            source,
            'a/name',
            checked,
            'a/copy',
            md5=_CHECKED_MD5,
            scratch=tmp_path,
        )

    assert destination.stat('a/copy') is None


def test_a_bucket_root_creates_no_object_under_a_name_that_is_taken(
    gcs_bucket: storage.Bucket, gcs_client: storage.Client, tmp_path: pathlib.Path
) -> None:
    root = spliceai2_table.open_root(f'gs://{gcs_bucket.name}/under', lambda: gcs_client)
    root.create('a/name', _file(tmp_path, 'first', b'first'), content_type='text/plain')

    root.create('a/name', _file(tmp_path, 'second', b'second'), content_type='text/plain')

    assert gcs_bucket.blob('under/a/name').download_as_bytes() == b'first'


def test_a_bucket_root_copies_the_generation_that_was_checked_and_no_later_one(
    gcs_bucket: storage.Bucket, gcs_client: storage.Client, tmp_path: pathlib.Path
) -> None:
    root = spliceai2_table.open_root(f'gs://{gcs_bucket.name}', lambda: gcs_client)
    root.create('checked', _file(tmp_path, 'checked', b'checked'), content_type='text/plain')
    checked = root.stat('checked')
    assert checked is not None
    gcs_bucket.blob('checked').upload_from_string(b'replaced')

    with pytest.raises(google_exceptions.NotFound):
        root.copy_from(root, 'checked', checked, 'copy', md5=_CHECKED_MD5, scratch=tmp_path)

    assert root.stat('copy') is None


def test_a_bucket_root_fetches_the_generation_that_was_checked_and_no_later_one(
    gcs_bucket: storage.Bucket, gcs_client: storage.Client, tmp_path: pathlib.Path
) -> None:
    root = spliceai2_table.open_root(f'gs://{gcs_bucket.name}', lambda: gcs_client)
    root.create('checked', _file(tmp_path, 'checked', b'checked'), content_type='text/plain')
    checked = root.stat('checked')
    assert checked is not None
    gcs_bucket.blob('checked').upload_from_string(b'replaced')

    with pytest.raises(google_exceptions.NotFound):
        root.fetch('checked', checked, tmp_path / 'fetched')


def _upload(bucket: storage.Bucket, directory: pathlib.Path, *, under: str) -> None:
    for name, data in _files(directory).items():
        bucket.blob(f'{under}{name}').upload_from_string(data)


def _in_bucket(bucket: storage.Bucket) -> dict[str, storage.Blob]:
    """Every object of the one copy in `bucket`, by its file name."""
    blobs = list(bucket.list_blobs(prefix=f'{spliceai2_scores.BUILDS_PREFIX}/'))
    (build_id,) = {blob.name.split('/')[3] for blob in blobs}
    return {blob.name.removeprefix(f'{spliceai2_scores.prefix(build_id)}/'): blob for blob in blobs}


def test_a_table_in_a_bucket_is_copied_into_a_bucket(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    _upload(gcs_bucket, table, under='made/table/')
    manifest = gcs_bucket.get_blob('made/table/manifest.json')
    assert manifest is not None

    _run(f'gs://{gcs_bucket.name}/made/table', f'gs://{gcs_bucket.name}')

    copied = _in_bucket(gcs_bucket)
    assert sorted(copied) == sorted(spliceai2_scores.file_names())
    assert copied['snv/chr21.parquet'].download_as_bytes() == (table / 'snv/chr21.parquet').read_bytes()
    assert copied['manifest.json'].download_as_bytes() == (table / 'manifest.json').read_bytes()
    stated = spliceai2_scores.parse_provenance(copied['provenance.json'].download_as_bytes())
    assert (stated.source, stated.manifest.url, stated.manifest.generation) == (
        f'gs://{gcs_bucket.name}/made/table/',
        f'gs://{gcs_bucket.name}/made/table/manifest.json',
        manifest.generation,
    )


def test_a_later_run_into_a_bucket_replaces_no_object(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    _upload(gcs_bucket, table, under='made/table/')
    _run(f'gs://{gcs_bucket.name}/made/table', f'gs://{gcs_bucket.name}')
    complete = _in_bucket(gcs_bucket)
    complete['manifest.json'].delete()
    complete['snv/chr22.parquet'].delete()
    begun = {name: blob.generation for name, blob in _in_bucket(gcs_bucket).items()}

    _run(f'gs://{gcs_bucket.name}/made/table', f'gs://{gcs_bucket.name}')

    again = {name: blob.generation for name, blob in _in_bucket(gcs_bucket).items()}
    assert {name: again[name] for name in begun} == begun
    assert sorted(again) == sorted(spliceai2_scores.file_names())
    assert len(begun) == 48


def test_a_file_in_a_bucket_with_another_checksum_than_the_manifest_states_stops_the_copy(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    table = _table(tmp_path, snvs={'chr21': [_KEPT]})
    _upload(gcs_bucket, table, under='made/table/')
    gcs_bucket.blob('made/table/snv/chr21.parquet').upload_from_string((table / 'snv/chr22.parquet').read_bytes())

    with pytest.raises(SystemExit, match=r'snv/chr21\.parquet: has the size and MD5'):
        _run(f'gs://{gcs_bucket.name}/made/table', f'gs://{gcs_bucket.name}')

    assert list(gcs_bucket.list_blobs(prefix=f'{spliceai2_scores.DATASET}/')) == []
