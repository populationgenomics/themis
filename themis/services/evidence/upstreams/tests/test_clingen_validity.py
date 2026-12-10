"""ClinGen gene-validity table: preamble parsing, HGNC-id keying, and per-entity curations.

The recorded fixture is a real gene-validity download trimmed to genes that span the classification
tiers (BRCA1 plus single- and mixed-tier genes). Parsing is exercised from bytes; no network.
"""

from __future__ import annotations

import csv
import io
import pathlib

import pytest

from themis.services.evidence.upstreams import clingen_validity
from themis.svcv4 import gene_disease_validity

_FIXTURE = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'clingen_validity.csv'


def _csv(*data_rows: list[str]) -> bytes:
    header = [
        'GENE SYMBOL', 'GENE ID (HGNC)', 'DISEASE LABEL', 'DISEASE ID (MONDO)', 'MOI',
        'SOP', 'CLASSIFICATION', 'ONLINE REPORT', 'CLASSIFICATION DATE', 'GCEP',
    ]  # fmt: skip
    rule = ['+++'] * len(header)
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(['CLINGEN GENE DISEASE VALIDITY CURATIONS'])
    writer.writerow(['FILE CREATED: 2026-07-24'])
    writer.writerow(['WEBPAGE: https://search.clinicalgenome.org/kb/gene-validity'])
    writer.writerow(rule)
    writer.writerow(header)
    writer.writerow(rule)
    writer.writerows(data_rows)
    return buffer.getvalue().encode()


def _table() -> clingen_validity.ClinGenValidity:
    return clingen_validity.ClinGenValidity.from_bytes(_FIXTURE.read_bytes())


def test_lookup_carries_the_source_stamp() -> None:
    lookup = _table().lookup('HGNC:1100')  # BRCA1
    assert lookup.held is not None
    assert lookup.held.gene_symbol == 'BRCA1'
    assert lookup.source == 'ClinGen Gene Validity'
    assert lookup.dataset_versions == ('2026-07-24',)
    assert lookup.query == 'HGNC:1100'


def test_lookup_is_case_insensitive() -> None:
    result = _table().lookup('hgnc:1100').held
    assert result is not None
    assert result.gene_symbol == 'BRCA1'
    assert {(c.mondo_id, c.moi) for c in result.curations} == {('MONDO:0700268', 'AD'), ('MONDO:0054748', 'AR')}


@pytest.mark.parametrize(
    ('hgnc_id', 'expected'),
    [
        (
            'HGNC:1100',
            {('MONDO:0700268', 'AD', 'Definitive'), ('MONDO:0054748', 'AR', 'Definitive')},
        ),
        (
            'HGNC:47',
            {('MONDO:0013783', 'AD', 'Limited'), ('MONDO:0014169', 'AD', 'Moderate')},
        ),
        (
            'HGNC:20091',
            {('MONDO:0016575', 'AR', 'Disputed'), ('MONDO:0004983', 'AR', 'Limited')},
        ),
        (
            'HGNC:143',
            {
                ('MONDO:0005045', 'AD', 'Definitive'),
                ('MONDO:0016587', 'AD', 'No Known Disease Relationship'),
                ('MONDO:0013261', 'AD', 'Moderate'),
            },
        ),
        (
            'HGNC:118',
            {
                ('MONDO:0044970', 'AD', 'Strong'),
                ('MONDO:0044970', 'AR', 'Definitive'),
                ('MONDO:0014571', 'SD', 'Definitive'),
            },
        ),
    ],
)
def test_every_curated_row_is_returned_as_its_own_entity(hgnc_id: str, expected: set[tuple[str, str, str]]) -> None:
    # Each row is a (term, mode) ClinGen curates; a lookup that dropped or merged one would answer a
    # gene whose entities it had already chosen among.
    result = _table().lookup(hgnc_id).held
    assert result is not None
    assert {(c.mondo_id, c.moi, c.classification) for c in result.curations} == expected


def test_a_curation_carries_the_entity_key_and_a_gateable_classification() -> None:
    result = _table().lookup('HGNC:1100').held
    assert result is not None
    # BRCA1 is curated for two entities differing in both term and mode; neither shadows the other.
    assert len({(c.mondo_id, c.moi) for c in result.curations}) == len(result.curations) > 1
    for curation in result.curations:
        assert curation.mondo_id.startswith('MONDO:')
        assert curation.disease_label
        assert gene_disease_validity.gate_level(curation.classification)


def test_a_curation_keeps_the_classification_date_clingen_states() -> None:
    result = _table().lookup('HGNC:47').held  # ABCB6
    assert result is not None
    assert {(c.mondo_id, c.classification_date) for c in result.curations} >= {
        ('MONDO:0013783', '2024-04-26T18:00:00.000Z')
    }


def test_a_gene_curated_at_several_tiers_keeps_them_all() -> None:
    result = _table().lookup('HGNC:143').held  # ACTC1: Definitive + Moderate + No Known Disease Relationship
    assert result is not None
    assert len({c.classification for c in result.curations}) > 1


def test_the_same_term_curated_under_two_modes_stays_two_entities() -> None:
    result = _table().lookup('HGNC:118').held  # ACO2: mitochondrial disease curated AD and AR
    assert result is not None
    by_term: dict[str, set[str]] = {}
    for curation in result.curations:
        by_term.setdefault(curation.mondo_id, set()).add(curation.moi)
    assert any(len(modes) > 1 for modes in by_term.values())


def test_absent_gene_holds_nothing() -> None:
    assert _table().lookup('HGNC:404040').held is None


def test_a_malformed_download_names_gene_validity() -> None:
    with pytest.raises(ValueError, match='gene-validity download line 7 has 2 fields where the header has 10'):
        clingen_validity.ClinGenValidity.from_bytes(_csv(['', 'HGNC:1']))


def test_unknown_classification_raises_value_error() -> None:
    body = _csv(['TEST', 'HGNC:1', 'disease', 'MONDO:1', 'AD', 'SOP1', 'Bogus', 'url', 'date', 'gcep'])
    table = clingen_validity.ClinGenValidity.from_bytes(body)
    with pytest.raises(ValueError, match='unknown gene-disease validity classification'):
        table.lookup('HGNC:1')
