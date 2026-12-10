"""GenCC submissions table: TSV parsing, HGNC-id keying, per-entity grouping, mechanism notes.

The recorded fixture is a submissions-export subset (tab-separated, with an embedded-newline
``submitted_as_notes`` field) spanning the GenCC tiers. Parsing is exercised from bytes; no
network.
"""

from __future__ import annotations

import csv
import io
import pathlib
from collections.abc import Sequence

import pytest

from themis.services.evidence.upstreams import gencc

_FIXTURE = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'gencc.tsv'

# The columns the parser requires; the real export carries 31.
_REQUIRED = [
    'gene_curie',
    'gene_symbol',
    'disease_title',
    'disease_curie',
    'moi_curie',
    'moi_title',
    'classification_title',
    'submitter_title',
    'submitted_as_date',
    'submitted_as_notes',
    'submitted_run_date',
]

_AD = 'HP:0000006'
_AR = 'HP:0000007'


def _tsv(header: Sequence[str], *rows: Sequence[str]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter='\t')
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _row(
    disease: str, moi: str, classification: str, submitter: str, notes: str = '', *, date: str = '2019-01-01 00:00:00'
) -> list[str]:
    entity = [f'label {disease}', disease, moi, 'a mode']
    return ['HGNC:9999', 'GENE', *entity, classification, submitter, date, notes, '2020-01-01']


def _table() -> gencc.GenCC:
    return gencc.GenCC.from_bytes(_FIXTURE.read_bytes())


def _entity(result: gencc.GenCCResult, disease_curie: str) -> gencc.Entity:
    return next(entity for entity in result.entities if entity.disease_curie == disease_curie)


def test_lookup_carries_the_source_stamp() -> None:
    lookup = _table().lookup('HGNC:1100')
    assert lookup.held is not None
    assert lookup.held.gene_symbol == 'BRCA1'
    assert lookup.source == 'GenCC'
    assert lookup.dataset_versions == ('2026-02-22',)  # newest submitted_run_date
    assert lookup.query == 'HGNC:1100'


def test_every_submission_lands_on_exactly_one_entity() -> None:
    result = _table().lookup('HGNC:1100').held
    assert result is not None
    rows = result.raw['rows']
    assert isinstance(rows, list)
    assert sum(len(entity.submissions) for entity in result.entities) == len(rows)
    keys = [(entity.disease_curie, entity.moi_curie) for entity in result.entities]
    assert len(set(keys)) == len(keys) > 1


def test_disagreeing_submitters_each_keep_their_own_classification() -> None:
    result = _table().lookup('HGNC:1100').held
    assert result is not None
    entity = _entity(result, 'MONDO:0011450')  # one submitter says Definitive, another Strong
    assert {s.classification for s in entity.submissions} == {'Definitive', 'Strong'}
    assert len({s.submitter for s in entity.submissions}) == len(entity.submissions)


def test_the_same_term_under_two_modes_is_two_entities() -> None:
    table = gencc.GenCC.from_bytes(
        _tsv(
            _REQUIRED,
            _row('MONDO:1', _AD, 'Definitive', 'Submitter X'),
            _row('MONDO:1', _AR, 'Limited', 'Submitter Y'),
        )
    )
    result = table.lookup('HGNC:9999').held
    assert result is not None
    assert {(e.disease_curie, e.moi_curie, e.submissions[0].classification) for e in result.entities} == {
        ('MONDO:1', _AD, 'Definitive'),
        ('MONDO:1', _AR, 'Limited'),
    }


def test_submissions_on_one_entity_stay_in_export_order_whatever_their_strength() -> None:
    table = gencc.GenCC.from_bytes(
        _tsv(
            _REQUIRED,
            _row('MONDO:1', _AD, 'Limited', 'Submitter X'),
            _row('MONDO:1', _AD, 'Definitive', 'Submitter Y'),
            _row('MONDO:1', _AD, 'Supportive', 'Submitter Z'),
        )
    )
    result = table.lookup('HGNC:9999').held
    assert result is not None
    [entity] = result.entities
    assert [(s.submitter, s.classification) for s in entity.submissions] == [
        ('Submitter X', 'Limited'),
        ('Submitter Y', 'Definitive'),
        ('Submitter Z', 'Supportive'),
    ]


def test_a_submission_keeps_the_date_its_submitter_states_in_the_form_it_is_written() -> None:
    table = gencc.GenCC.from_bytes(
        _tsv(
            _REQUIRED,
            _row('MONDO:1', _AD, 'Limited', 'Submitter X', date='2018-03-30 13:31:56'),
            _row('MONDO:1', _AD, 'Definitive', 'Submitter Y', date='2024-08-29T00:00:00.000000Z'),
            _row('MONDO:1', _AD, 'Supportive', 'Submitter Z', date='2021-09-14'),
        )
    )
    result = table.lookup('HGNC:9999').held
    assert result is not None
    [entity] = result.entities
    assert [(s.submitter, s.submitted_as_date) for s in entity.submissions] == [
        ('Submitter X', '2018-03-30 13:31:56'),
        ('Submitter Y', '2024-08-29T00:00:00.000000Z'),
        ('Submitter Z', '2021-09-14'),
    ]


def test_mechanism_notes_ride_with_the_submission_that_carries_them() -> None:
    result = _table().lookup('HGNC:1100').held
    assert result is not None
    entity = _entity(result, 'MONDO:0700268')
    noted = [s for s in entity.submissions if s.mechanism_note]
    assert noted
    assert any('loss-of-function' in s.mechanism_note for s in noted)
    assert any('\n' in s.mechanism_note for s in noted)  # embedded-newline TSV field
    # An entity whose submitters filed no note carries none, rather than borrowing another entity's.
    assert not any(s.mechanism_note for s in _entity(result, 'MONDO:0054748').submissions)


def test_absent_gene_holds_nothing() -> None:
    assert _table().lookup('HGNC:404040').held is None


def test_case_insensitive() -> None:
    result = _table().lookup('hgnc:1100').held
    assert result is not None
    assert result.gene_symbol == 'BRCA1'
    assert _entity(result, 'MONDO:0011450').submissions


@pytest.mark.parametrize(
    'dropped', ['gene_symbol', 'classification_title', 'moi_curie', 'moi_title', 'submitted_as_date']
)
def test_missing_required_column_raises_value_error(dropped: str) -> None:
    header = [col for col in _REQUIRED if col != dropped]
    row = [
        value for col, value in zip(_REQUIRED, _row('MONDO:1', _AD, 'Definitive', 'X'), strict=True) if col != dropped
    ]
    with pytest.raises(ValueError, match='missing columns'):
        gencc.GenCC.from_bytes(_tsv(header, row))


def test_empty_export_raises_value_error() -> None:
    with pytest.raises(ValueError, match='no submission rows'):
        gencc.GenCC.from_bytes(_tsv(_REQUIRED))


@pytest.mark.parametrize('symbol', ['', ' '])
def test_a_submission_recording_no_gene_symbol_fails_the_load(symbol: str) -> None:
    # Where the HGNC set lacks the gene's id, DescribeGene names the gene from this column.
    row = dict(zip(_REQUIRED, _row('MONDO:1', _AD, 'Definitive', 'Ambry'), strict=True))
    row['gene_symbol'] = symbol
    with pytest.raises(ValueError, match='no gene symbol for HGNC:9999'):
        gencc.GenCC.from_bytes(_tsv(_REQUIRED, list(row.values())))


@pytest.mark.parametrize('run_date', ['', ' '])
def test_an_export_whose_submissions_state_no_run_date_fails_the_load(run_date: str) -> None:
    # The newest run date is the release that every answer of DescribeGene states for GenCC.
    row = dict(zip(_REQUIRED, _row('MONDO:1', _AD, 'Definitive', 'Ambry'), strict=True))
    row['submitted_run_date'] = run_date
    with pytest.raises(ValueError, match='states no submitted_run_date on any submission'):
        gencc.GenCC.from_bytes(_tsv(_REQUIRED, list(row.values())))


def test_unknown_classification_raises_value_error() -> None:
    table = gencc.GenCC.from_bytes(_tsv(_REQUIRED, _row('MONDO:1', _AD, 'Bogus', 'Ambry')))
    with pytest.raises(ValueError, match='unknown gene-disease validity classification'):
        table.lookup('HGNC:9999')
