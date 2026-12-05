"""The curators' validity vocabulary, and the gate level each classification reads as."""

from __future__ import annotations

import typing
from collections.abc import Callable

import pytest

from themis.rpc import gene_disease_pb2
from themis.svcv4 import gene_disease_validity, reference, scoring


@pytest.mark.parametrize(
    ('classification', 'level'),
    [
        ('Definitive', gene_disease_pb2.GATE_LEVEL_DEFINITIVE),
        ('Strong', gene_disease_pb2.GATE_LEVEL_STRONG),
        ('Moderate', gene_disease_pb2.GATE_LEVEL_MODERATE),
        ('Limited', gene_disease_pb2.GATE_LEVEL_LIMITED),
        ('Disputed', gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED),
        ('Refuted', gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED),
        ('No Known Disease Relationship', gene_disease_pb2.GATE_LEVEL_LESS_THAN_LIMITED),
    ],
)
def test_a_classification_on_the_clingen_scale_reads_as_its_gate_level(
    classification: str, level: gene_disease_pb2.GateLevel
) -> None:
    assert gene_disease_validity.gate_level(classification) == level


@pytest.mark.parametrize(('clingen', 'gencc'), [('Disputed', 'Disputed Evidence'), ('Refuted', 'Refuted Evidence')])
def test_the_two_spellings_of_a_contradicted_tier_gate_alike(clingen: str, gencc: str) -> None:
    assert gene_disease_validity.gate_level(clingen) == gene_disease_validity.gate_level(gencc)


def test_supportive_is_in_the_vocabulary_and_has_no_gate_level() -> None:
    # GenCC's word is not a level of the framework the gate's table is keyed by, so the lookup has no
    # answer for it. It is still a published classification, and so not the error an unknown word is.
    gene_disease_validity.validate('Supportive')
    assert gene_disease_validity.gate_level('Supportive') is None


def test_every_mapped_level_is_one_the_reference_gates(ref: reference.Reference) -> None:
    # The map and the gate table are edited independently, so the library holds itself to the join.
    gene_disease_validity.check_gate_levels(ref)


@pytest.mark.parametrize('classification', ['Limited', 'Disputed', 'Refuted Evidence', 'No Known Disease Relationship'])
def test_a_classification_below_moderate_caps_a_likely_pathogenic(
    ref: reference.Reference, classification: str
) -> None:
    # `No Known Disease Relationship` is the one the enum names no member after and a caller could not map by eye.
    level = gene_disease_validity.gate_level(classification)
    assert level is not None
    assert scoring.apply_gate(ref, 'LP', level).capped


@pytest.mark.parametrize('lookup', [gene_disease_validity.validate, gene_disease_validity.gate_level])
def test_a_classification_outside_the_vocabulary_raises(lookup: Callable[[str], object]) -> None:
    with pytest.raises(ValueError, match='unknown gene-disease validity classification'):
        lookup('Probably Fine')


def test_a_level_the_reference_does_not_gate_is_refused(ref: reference.Reference) -> None:
    dropped = gene_disease_pb2.GATE_LEVEL_LIMITED
    stale = reference.Reference(**{**vars(ref), 'gate': {k: v for k, v in ref.gate.items() if k != dropped}})
    with pytest.raises(reference.ReferenceDataError, match='GATE_LEVEL_LIMITED'):
        gene_disease_validity.check_gate_levels(stale)


def _record(*classifications: str) -> gene_disease_pb2.CuratedEntity:
    return gene_disease_pb2.CuratedEntity(
        source='GenCC',
        mondo_id='MONDO:0000001',
        inheritance_term='Autosomal dominant',
        assertions=[
            gene_disease_pb2.ValidityAssertion(submitter=f'Submitter {index}', validity_classification=classification)
            for index, classification in enumerate(classifications)
        ],
    )


def _curation(classification: str) -> gene_disease_validity.Curation:
    record = _record(classification)
    return gene_disease_validity.Curation(record, record.assertions[0])


def test_a_curated_level_is_the_one_its_curation_s_classification_reads_as() -> None:
    record = _record('Definitive', 'Disputed Evidence')
    relied_on = gene_disease_validity.CuratedLevel(gene_disease_validity.Curation(record, record.assertions[1]))
    assert gene_disease_validity.gate_level_of(relied_on) == gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED


def test_a_curated_level_has_nothing_to_look_up_for_supportive() -> None:
    with pytest.raises(ValueError, match=r"no row for 'Supportive'.*`StatedLevel` takes the level"):
        gene_disease_validity.CuratedLevel(_curation('Supportive'))


@pytest.mark.parametrize(
    ('classification', 'stated'),
    [
        ('Supportive', gene_disease_pb2.GATE_LEVEL_LIMITED),  # the table has no row
        ('Limited', gene_disease_pb2.GATE_LEVEL_MODERATE),  # a departure from the row
    ],
)
def test_a_stated_level_beside_a_curation_is_the_level_stated(
    classification: str, stated: gene_disease_pb2.GateLevel
) -> None:
    validity = gene_disease_validity.StatedLevel(stated, _curation(classification))
    assert gene_disease_validity.gate_level_of(validity) == stated


def test_a_stated_level_needs_no_curation() -> None:
    validity = gene_disease_validity.StatedLevel(gene_disease_pb2.GATE_LEVEL_MODERATE)
    assert gene_disease_validity.gate_level_of(validity) == gene_disease_pb2.GATE_LEVEL_MODERATE


def test_stating_the_level_the_table_gives_the_curation_is_refused() -> None:
    with pytest.raises(ValueError, match='`CuratedLevel` looks that level up'):
        gene_disease_validity.StatedLevel(gene_disease_pb2.GATE_LEVEL_DEFINITIVE, _curation('Definitive'))


def test_an_assertion_given_with_a_record_that_does_not_hold_it_is_refused() -> None:
    with pytest.raises(ValueError, match="'Definitive' is not one of the assertions of the GenCC record"):
        gene_disease_validity.Curation(_record('Limited'), _record('Definitive').assertions[0])


def test_a_curation_classified_outside_the_vocabulary_is_refused() -> None:
    with pytest.raises(ValueError, match='unknown gene-disease validity classification'):
        _curation('Probably Fine')


@pytest.mark.parametrize('bare', [gene_disease_pb2.GATE_LEVEL_DEFINITIVE, 'Definitive', None])
def test_a_bare_level_is_no_validity(bare: object) -> None:
    with pytest.raises(ValueError, match=r'`gene_disease_validity\.CuratedLevel` or a'):
        gene_disease_validity.gate_level_of(typing.cast('gene_disease_validity.Validity', bare))


@pytest.mark.parametrize(
    ('record', 'assertion'),
    [
        (_record('Definitive').assertions[0], _record('Definitive')),  # swapped
        (_record('Definitive'), 'Definitive'),
        (None, _record('Definitive').assertions[0]),
    ],
    ids=['swapped', 'a classification word', 'no record'],
)
def test_a_curation_is_a_record_and_one_of_its_assertions(record: object, assertion: object) -> None:
    with pytest.raises(ValueError, match='takes a `CuratedEntity` and one of its `assertions`, in that order'):
        gene_disease_validity.Curation(
            typing.cast('gene_disease_pb2.CuratedEntity', record),
            typing.cast('gene_disease_pb2.ValidityAssertion', assertion),
        )


@pytest.mark.parametrize('given', [None, _record('Definitive'), gene_disease_pb2.GATE_LEVEL_DEFINITIVE])
def test_a_curated_level_takes_a_curation(given: object) -> None:
    with pytest.raises(ValueError, match='`CuratedLevel` takes the `Curation` relied on; got a'):
        gene_disease_validity.CuratedLevel(typing.cast('gene_disease_validity.Curation', given))


@pytest.mark.parametrize(
    'level', [gene_disease_pb2.GATE_LEVEL_UNSPECIFIED, None, 'Moderate', True, 3.0, 7, _curation('Limited')]
)
def test_a_stated_level_is_a_level_of_the_gate(level: object) -> None:
    with pytest.raises(ValueError, match='a stated gate level is one of'):
        gene_disease_validity.StatedLevel(typing.cast('gene_disease_pb2.GateLevel', level))


def test_a_stated_level_takes_a_curation_or_none() -> None:
    with pytest.raises(ValueError, match='`StatedLevel` takes the `Curation` relied on, or none; got a CuratedEntity'):
        gene_disease_validity.StatedLevel(
            gene_disease_pb2.GATE_LEVEL_MODERATE, typing.cast('gene_disease_validity.Curation', _record('Limited'))
        )
