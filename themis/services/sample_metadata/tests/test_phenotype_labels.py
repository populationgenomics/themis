"""What an answer carries for each kind of recorded phenotype term id. Every term is invented."""

from __future__ import annotations

import pytest

from themis.family_data import phenotype_terms
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import phenotype_labels

# 10 is current, with the alternative ids 11 (no term), 12 (replaced by 10) and 13 (no replacement). 20 is
# obsolete with no replacement. 50 is replaced by 12, which is obsolete itself.
_TABLE = phenotype_terms.Table(
    release='2026-01-02',
    terms={
        'XP:0000010': phenotype_terms.Term('Wobbly gait'),
        'XP:0000012': phenotype_terms.Term('obsolete Wobbly walk', obsolete=True, replaced_by='XP:0000010'),
        'XP:0000013': phenotype_terms.Term('obsolete Unsteady stride', obsolete=True),
        'XP:0000020': phenotype_terms.Term('obsolete Vague finding', obsolete=True),
        'XP:0000050': phenotype_terms.Term('obsolete Old finding', obsolete=True, replaced_by='XP:0000012'),
    },
    merged_into={'XP:0000011': 'XP:0000010', 'XP:0000012': 'XP:0000010', 'XP:0000013': 'XP:0000010'},
)
_LABELS = phenotype_labels.PhenotypeLabels(_TABLE)
_KNOWN = sorted({*_TABLE.terms, *_TABLE.merged_into})
_UNKNOWN = ['XP:9999999', 'xp:0000010', 'XP:0000010 ', 'not an id', '']
_RECORDED = [*_KNOWN, *_UNKNOWN]


def _replacement(answer: sample_metadata_pb2.PhenotypeTermLabel) -> tuple[str, str] | None:
    """The replacement an answer states, or None; the contract sets its id and its label together."""
    assert answer.HasField('replaced_by_term_id') == answer.HasField('replaced_by_label')
    if not answer.HasField('replaced_by_term_id'):
        return None
    return answer.replaced_by_term_id, answer.replaced_by_label


@pytest.mark.parametrize('recorded', _RECORDED)
def test_a_recorded_id_is_passed_on_as_recorded(recorded: str) -> None:
    assert _LABELS.label(recorded).term_id == recorded


def test_a_current_term_carries_its_label() -> None:
    answer = _LABELS.label('XP:0000010')
    assert (answer.label, answer.obsolete, _replacement(answer)) == ('Wobbly gait', False, None)


def test_an_alternative_id_carries_the_label_of_the_term_it_was_merged_into() -> None:
    answer = _LABELS.label('XP:0000011')
    assert (answer.label, answer.obsolete, _replacement(answer)) == ('Wobbly gait', False, None)


def test_an_obsolete_id_carries_its_own_label_and_its_replacement_s_id_and_label() -> None:
    answer = _LABELS.label('XP:0000012')
    assert (answer.label, answer.obsolete) == ('obsolete Wobbly walk', True)
    assert _replacement(answer) == ('XP:0000010', 'Wobbly gait')


def test_the_term_an_obsolete_id_was_merged_into_is_not_given_as_its_replacement() -> None:
    answer = _LABELS.label('XP:0000013')
    assert (answer.label, answer.obsolete, _replacement(answer)) == ('obsolete Unsteady stride', True, None)


def test_a_replacement_that_is_obsolete_itself_is_carried_with_its_own_label() -> None:
    assert _replacement(_LABELS.label('XP:0000050')) == ('XP:0000012', 'obsolete Wobbly walk')


def test_an_obsolete_id_the_release_does_not_replace_carries_no_replacement() -> None:
    answer = _LABELS.label('XP:0000020')
    assert (answer.label, answer.obsolete, _replacement(answer)) == ('obsolete Vague finding', True, None)


@pytest.mark.parametrize('recorded', _UNKNOWN)
def test_an_id_the_release_does_not_know_carries_no_label(recorded: str) -> None:
    answer = _LABELS.label(recorded)
    assert (answer.label, answer.obsolete, _replacement(answer)) == ('', False, None)


@pytest.mark.parametrize('recorded', _KNOWN)
def test_an_id_the_release_knows_carries_a_label(recorded: str) -> None:
    assert _LABELS.label(recorded).label


@pytest.mark.parametrize('recorded', _RECORDED)
def test_only_an_obsolete_answer_carries_a_replacement(recorded: str) -> None:
    answer = _LABELS.label(recorded)
    assert _replacement(answer) is None or answer.obsolete


def test_the_release_is_the_table_s() -> None:
    assert _LABELS.release == _TABLE.release


def test_labels_load_from_an_encoded_table() -> None:
    loaded = phenotype_labels.PhenotypeLabels.from_bytes(phenotype_terms.encode(_TABLE))
    assert loaded.release == _LABELS.release
    assert [loaded.label(recorded) for recorded in _RECORDED] == [_LABELS.label(recorded) for recorded in _RECORDED]


def test_bytes_that_are_no_term_table_are_refused() -> None:
    with pytest.raises(phenotype_terms.TableError):
        phenotype_labels.PhenotypeLabels.from_bytes(b'{}')
