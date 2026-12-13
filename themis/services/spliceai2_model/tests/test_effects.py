"""The three strongest sites of each effect, picked from scores written by hand.

A set of scores is two rows of 65,536 columns, donor then acceptor, in the direction the strand is read.
On the plus strand the base `d` after the variant's position is column `32768 + d`, and on the minus
strand column `32767 - d`. Every score is 0 but those a test sets.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from themis.services.spliceai2_model import effects

_DONOR, _ACCEPTOR = 0, 1
_COLUMNS = 65_536


def _scores(set_to: dict[tuple[int, int], float]) -> np.ndarray:
    """Scores of 0, but for each (row, column) given."""
    scores = np.zeros((2, _COLUMNS), dtype=np.float32)
    for at, score in set_to.items():
        scores[at] = score
    return scores


def _strongest(
    reference: dict[tuple[int, int], float],
    alternate: dict[tuple[int, int], float],
    *,
    strand: int = 1,
    reference_length: int = 1,
    alternate_length: int = 1,
) -> effects.StrandEffects:
    return effects.strongest(
        _scores(reference),
        _scores(alternate),
        strand=strand,
        reference_length=reference_length,
        alternate_length=alternate_length,
    )


@pytest.mark.parametrize(
    ('strand', 'column', 'distance'),
    [
        (1, 32_768, 0),
        (1, 32_773, 5),
        (1, 32_763, -5),
        (1, 0, -32_768),
        (1, 65_535, 32_767),
        (-1, 32_767, 0),
        (-1, 32_762, 5),
        (-1, 32_772, -5),
        (-1, 0, 32_767),
        (-1, 65_535, -32_768),
    ],
)
def test_a_distance_is_the_base_s_forward_coordinate_less_the_variant_s_on_both_strands(
    strand: int, column: int, distance: int
) -> None:
    found = _strongest({}, {(_DONOR, column): 0.75}, strand=strand)
    assert found.donor_gain[0] == effects.Site(
        delta_score=0.75, distance=distance, reference_score=0, alternate_score=0.75
    )


def test_each_effect_is_read_from_its_own_row_and_direction() -> None:
    found = _strongest(
        {(_DONOR, 32_770): 0.75, (_ACCEPTOR, 32_780): 0.5},
        {(_DONOR, 32_760): 0.25, (_ACCEPTOR, 32_790): 1.0},
    )
    assert (found.donor_gain[0], found.donor_loss[0], found.acceptor_gain[0], found.acceptor_loss[0]) == (
        effects.Site(delta_score=0.25, distance=-8, reference_score=0, alternate_score=0.25),
        effects.Site(delta_score=0.75, distance=2, reference_score=0.75, alternate_score=0),
        effects.Site(delta_score=1.0, distance=22, reference_score=0, alternate_score=1.0),
        effects.Site(delta_score=0.5, distance=12, reference_score=0.5, alternate_score=0),
    )


def test_an_effect_s_sites_are_the_three_largest_moves_the_largest_first() -> None:
    found = _strongest(
        {(_ACCEPTOR, 32_800): 0.75},
        {(_ACCEPTOR, 32_700): 0.125, (_ACCEPTOR, 32_778): 0.5, (_ACCEPTOR, 32_800): 1.0, (_ACCEPTOR, 33_000): 0.75},
    )
    assert found.acceptor_gain == (
        effects.Site(delta_score=0.75, distance=232, reference_score=0, alternate_score=0.75),
        effects.Site(delta_score=0.5, distance=10, reference_score=0, alternate_score=0.5),
        effects.Site(delta_score=0.25, distance=32, reference_score=0.75, alternate_score=1.0),
    )


def test_an_effect_that_one_position_moves_in_has_unmoved_positions_next_to_the_variant_as_its_other_sites() -> None:
    found = _strongest({}, {(_DONOR, 32_773): 0.75})
    assert found.donor_gain == (
        effects.Site(delta_score=0.75, distance=5, reference_score=0, alternate_score=0.75),
        effects.Site(delta_score=0, distance=0, reference_score=0, alternate_score=0),
        effects.Site(delta_score=0, distance=-1, reference_score=0, alternate_score=0),
    )


def test_the_strongest_site_is_the_largest_move_and_not_the_largest_score() -> None:
    found = _strongest(
        {(_DONOR, 32_770): 0.75, (_DONOR, 32_780): 0.0},
        {(_DONOR, 32_770): 1.0, (_DONOR, 32_780): 0.5},
    )
    assert found.donor_gain[0] == effects.Site(delta_score=0.5, distance=12, reference_score=0, alternate_score=0.5)


def test_an_effect_no_position_moves_in_has_a_delta_of_positive_zero_at_and_next_to_the_variant() -> None:
    loss = _strongest({}, {(_DONOR, 32_770): 0.75}).donor_loss
    assert loss == (
        effects.Site(delta_score=0, distance=0, reference_score=0, alternate_score=0),
        effects.Site(delta_score=0, distance=-1, reference_score=0, alternate_score=0),
        effects.Site(delta_score=0, distance=1, reference_score=0, alternate_score=0),
    )
    assert [math.copysign(1, site.delta_score) for site in loss] == [1, 1, 1]


def test_an_effect_every_position_moves_against_has_three_negative_deltas() -> None:
    # Every donor score rises by 0.25, so each of the strongest donor losses is a loss of -0.25.
    reference, alternate = np.zeros((2, _COLUMNS), dtype=np.float32), np.zeros((2, _COLUMNS), dtype=np.float32)
    alternate[_DONOR] = 0.25
    found = effects.strongest(reference, alternate, strand=1, reference_length=1, alternate_length=1)
    assert found.donor_loss == (
        effects.Site(delta_score=-0.25, distance=0, reference_score=0, alternate_score=0.25),
        effects.Site(delta_score=-0.25, distance=-1, reference_score=0, alternate_score=0.25),
        effects.Site(delta_score=-0.25, distance=1, reference_score=0, alternate_score=0.25),
    )


@pytest.mark.parametrize(
    ('tied_distances', 'chosen'),
    [
        pytest.param((-3, 2), 2, id='the-nearer'),
        pytest.param((3, -2), -2, id='the-nearer-below'),
        pytest.param((-2, 2), -2, id='of-two-equally-near-the-one-below'),
        pytest.param((-7, 0, 7), 0, id='the-variant-s-own-position'),
    ],
)
@pytest.mark.parametrize('strand', [1, -1])
def test_of_positions_that_move_equally_the_one_nearest_the_variant_is_the_strongest(
    strand: int, tied_distances: tuple[int, ...], chosen: int
) -> None:
    columns = [32_768 + distance if strand == 1 else 32_767 - distance for distance in tied_distances]
    found = _strongest({}, dict.fromkeys(((_ACCEPTOR, column) for column in columns), 0.5), strand=strand)
    assert found.acceptor_gain[0].distance == chosen


@pytest.mark.parametrize('strand', [1, -1])
def test_of_four_positions_that_move_equally_the_three_nearest_are_the_sites_the_nearest_first(strand: int) -> None:
    columns = [32_768 + distance if strand == 1 else 32_767 - distance for distance in (-7, 3, -3, 10)]
    found = _strongest({}, dict.fromkeys(((_ACCEPTOR, column) for column in columns), 0.5), strand=strand)
    assert [(site.delta_score, site.distance) for site in found.acceptor_gain] == [(0.5, -3), (0.5, 3), (0.5, -7)]


def test_a_larger_move_comes_before_a_nearer_one() -> None:
    found = _strongest({}, {(_DONOR, 32_769): 0.25, (_DONOR, 32_900): 0.5})
    assert [(site.delta_score, site.distance) for site in found.donor_gain[:2]] == [(0.5, 132), (0.25, 1)]


def test_an_inserted_base_has_a_reference_score_of_zero_and_counts_as_the_last_reference_base() -> None:
    # C>CGT: the alternate's bases 1 and 2 are inserted. The reference's score at its base 0 is not theirs.
    found = _strongest(
        {(_DONOR, 32_768): 0.25},
        {(_DONOR, 32_768): 0.25, (_DONOR, 32_769): 0.75},
        reference_length=1,
        alternate_length=3,
    )
    assert found.donor_gain[0] == effects.Site(delta_score=0.75, distance=0, reference_score=0, alternate_score=0.75)


@pytest.mark.parametrize(
    ('strand', 'reference_column', 'alternate_column'), [(1, 32_771, 32_773), (-1, 32_764, 32_762)]
)
def test_a_base_after_an_insertion_pairs_the_two_sequences_scores_of_it_and_counts_on_the_reference(
    strand: int, reference_column: int, alternate_column: int
) -> None:
    # Two bases are inserted, so the reference's base 3 is the alternate's base 5.
    found = _strongest(
        {(_DONOR, reference_column): 0.25},
        {(_DONOR, alternate_column): 0.75},
        strand=strand,
        reference_length=1,
        alternate_length=3,
    )
    assert found.donor_gain[0] == effects.Site(delta_score=0.5, distance=3, reference_score=0.25, alternate_score=0.75)
    assert found.donor_loss[0].delta_score == 0


@pytest.mark.parametrize(('strand', 'anchor', 'inserted'), [(1, 32_768, 32_769), (-1, 32_767, 32_766)])
def test_of_the_anchor_and_an_inserted_base_that_move_equally_the_anchor_is_the_strongest(
    strand: int, anchor: int, inserted: int
) -> None:
    # Both count as distance 0. The anchor comes first on the forward strand, on either strand.
    found = _strongest(
        {(_DONOR, anchor): 0.25},
        {(_DONOR, anchor): 0.75, (_DONOR, inserted): 0.5},
        strand=strand,
        reference_length=1,
        alternate_length=2,
    )
    assert found.donor_gain[0] == effects.Site(delta_score=0.5, distance=0, reference_score=0.25, alternate_score=0.75)


@pytest.mark.parametrize(('strand', 'anchor', 'inserted'), [(1, 32_768, 32_769), (-1, 32_767, 32_766)])
def test_the_anchor_and_an_inserted_base_are_two_sites_at_one_distance(strand: int, anchor: int, inserted: int) -> None:
    found = _strongest(
        {(_DONOR, anchor): 0.25},
        {(_DONOR, anchor): 1.0, (_DONOR, inserted): 0.5},
        strand=strand,
        reference_length=1,
        alternate_length=2,
    )
    assert found.donor_gain[:2] == (
        effects.Site(delta_score=0.75, distance=0, reference_score=0.25, alternate_score=1.0),
        effects.Site(delta_score=0.5, distance=0, reference_score=0, alternate_score=0.5),
    )


def test_a_deleted_base_has_an_alternate_score_of_zero() -> None:
    # CGT>C: the reference's bases 1 and 2 are deleted. The alternate's score at its base 1 is the next base's.
    found = _strongest(
        {(_DONOR, 32_769): 0.75},
        {(_DONOR, 32_769): 0.75},
        reference_length=3,
        alternate_length=1,
    )
    assert found.donor_loss[0] == effects.Site(delta_score=0.75, distance=1, reference_score=0.75, alternate_score=0)


@pytest.mark.parametrize(
    ('strand', 'reference_column', 'alternate_column'), [(1, 32_773, 32_771), (-1, 32_762, 32_764)]
)
def test_a_base_after_a_deletion_pairs_the_two_sequences_scores_of_it_and_counts_on_the_reference(
    strand: int, reference_column: int, alternate_column: int
) -> None:
    # Two bases are deleted, so the reference's base 5 is the alternate's base 3.
    found = _strongest(
        {(_ACCEPTOR, reference_column): 0.75},
        {(_ACCEPTOR, alternate_column): 0.25},
        strand=strand,
        reference_length=3,
        alternate_length=1,
    )
    assert found.acceptor_loss[0] == effects.Site(
        delta_score=0.5, distance=5, reference_score=0.75, alternate_score=0.25
    )
    assert found.acceptor_gain[0].delta_score == 0


def test_alleles_of_two_and_four_bases_insert_two_after_the_reference_allele_s_last_base() -> None:
    # The alternate's bases 2 and 3 are inserted and count as the reference's base 1; its base 4 is the reference's 2.
    found = _strongest(
        {},
        {(_DONOR, 32_771): 0.75, (_ACCEPTOR, 32_772): 0.5},
        reference_length=2,
        alternate_length=4,
    )
    assert found.donor_gain[0] == effects.Site(delta_score=0.75, distance=1, reference_score=0, alternate_score=0.75)
    assert found.acceptor_gain[0] == effects.Site(delta_score=0.5, distance=2, reference_score=0, alternate_score=0.5)


def test_a_delta_is_the_difference_of_the_two_scores_in_32_bits() -> None:
    found = _strongest({(_DONOR, 32_768): 0.1}, {(_DONOR, 32_768): 0.7})
    reference_score, alternate_score = np.float32(0.1), np.float32(0.7)
    assert found.donor_gain[0] == effects.Site(
        delta_score=float(alternate_score - reference_score),
        distance=0,
        reference_score=float(reference_score),
        alternate_score=float(alternate_score),
    )


@pytest.mark.parametrize('shape', [(2, 65_535), (1, 65_536), (65_536,)])
def test_scores_of_another_shape_than_the_model_s_are_refused(shape: tuple[int, ...]) -> None:
    with pytest.raises(ValueError, match='in shape'):
        effects.strongest(
            np.zeros(shape, dtype=np.float32),
            np.zeros((2, _COLUMNS), dtype=np.float32),
            strand=1,
            reference_length=1,
            alternate_length=1,
        )


@pytest.mark.parametrize('no_number', [np.nan, np.inf])
def test_a_score_that_is_no_number_is_refused(no_number: float) -> None:
    with pytest.raises(ValueError, match='with no number'):
        _strongest({}, {(_ACCEPTOR, 40_000): no_number})


@pytest.mark.parametrize('out_of_range', [1.5, -0.25])
def test_a_score_outside_zero_to_one_is_refused(out_of_range: float) -> None:
    with pytest.raises(ValueError, match='outside 0 to 1'):
        _strongest({(_DONOR, 40_000): out_of_range}, {})
