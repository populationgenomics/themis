"""From the model's scores of the two sequences to the three strongest sites of each effect.

The rules are those of `VariantAnnotator.forward` and `_extract_topk` in Illumina's `spliceai2` release 2.0,
for the first three of the sites it ranks, which are the three its published files keep.

The model scores each sequence on its own, so where the alleles differ in length the two sets of scores are
out of step after the variant. They are laid along one axis first: the longer allele's, each place counted
as its base's coordinate on the forward strand less the variant's position. A place the reference lacks, an
inserted base, has a reference score of 0 and counts as the last base of the reference allele. A place the
alternate sequence lacks, a deleted base, has an alternate score of 0. A place after the variant takes each
sequence's score of the same reference base, and counts as that base.

An effect's sites are the places whose score moves furthest in the effect's direction, the one that moves
furthest first. Illumina takes them with `torch.topk` over the places of that axis, so every place is a site
of its own: an inserted base and the last base of the reference allele count as one base, and both can be among
an effect's three. `torch.topk` leaves open in which order it returns equal places, and which of them it
returns where they are more than it has room for. Here, of places that move equally, the one nearest the
variant's position comes first, of two equally near the one below it, and of the places that count as one base
the one that comes first on the forward strand.
"""

from __future__ import annotations

import dataclasses

import numpy as np

from themis.services.spliceai2_model import model as model_mod

_DONOR_ROW, _ACCEPTOR_ROW = 0, 1
_GAIN, _LOSS = 1, -1
# How many sites of an effect Illumina's published files keep.
_SITES = 3


@dataclasses.dataclass(frozen=True)
class Site:
    """One site of one effect.

    Attributes:
        delta_score: How far the score moves in the effect's direction, as a 32-bit float.
        distance: The place, as its base's coordinate on the forward strand less the variant's position.
        reference_score: The place's score with the reference allele, as a 32-bit float.
        alternate_score: The place's score with the alternate allele, as a 32-bit float.
    """

    delta_score: float
    distance: int
    reference_score: float
    alternate_score: float


@dataclasses.dataclass(frozen=True)
class StrandEffects:
    """One strand's three strongest sites of each of the four effects, the strongest first."""

    donor_gain: tuple[Site, Site, Site]
    donor_loss: tuple[Site, Site, Site]
    acceptor_gain: tuple[Site, Site, Site]
    acceptor_loss: tuple[Site, Site, Site]


def require_scores(scores: np.ndarray, *, of: str) -> None:
    """Hold a set of the model's scores to what `model.SpliceSiteModel.site_scores` states of them.

    Args:
        scores: What the model returned.
        of: The sequence it scored, for the message.

    Raises:
        ValueError: The scores are not two rows of `model.SCORED_LENGTH`, or hold a value that is no number
            between 0 and 1.
    """
    shape = (2, model_mod.SCORED_LENGTH)
    if scores.shape != shape:
        raise ValueError(f'the model scored {of} in shape {scores.shape}, not {shape}')
    if not np.isfinite(scores).all():
        raise ValueError(f'the model scored a position of {of} with no number')
    if scores.min() < 0 or scores.max() > 1:
        raise ValueError(f'the model scored a position of {of} outside 0 to 1')


def strongest(
    reference: np.ndarray, alternate: np.ndarray, *, strand: int, reference_length: int, alternate_length: int
) -> StrandEffects:
    """The three strongest sites of each effect on one strand.

    Args:
        reference: The model's scores of the sequence with the reference allele, as
            `model.SpliceSiteModel.site_scores` returns them.
        alternate: Its scores of the sequence with the alternate allele.
        strand: +1 or -1, the strand both sequences were encoded for.
        reference_length: How many bases the reference allele has.
        alternate_length: How many bases the alternate allele has.

    Raises:
        ValueError: A set of scores is not of the shape the model returns, or holds a value that is no
            number between 0 and 1.
    """
    require_scores(reference, of='the sequence with the reference allele')
    require_scores(alternate, of='the sequence with the alternate allele')
    half = model_mod.SCORED_LENGTH // 2
    column = np.arange(model_mod.SCORED_LENGTH)
    # The model's output runs along the strand it scored, so on the minus strand it runs down the forward strand.
    place = half - 1 - column if strand == -1 else column - half
    in_reference = (place < reference_length) | (place >= alternate_length)
    in_alternate = (place < alternate_length) | (place >= reference_length)
    inserted, deleted = max(alternate_length - reference_length, 0), max(reference_length - alternate_length, 0)
    reference_base = np.where(in_reference, place - (place >= alternate_length) * inserted, reference_length - 1)
    alternate_base = np.where(in_alternate, place - (place >= reference_length) * deleted, alternate_length - 1)
    reference_column = half - 1 - reference_base if strand == -1 else reference_base + half
    alternate_column = half - 1 - alternate_base if strand == -1 else alternate_base + half
    reference_at = reference[:, reference_column] * in_reference
    alternate_at = alternate[:, alternate_column] * in_alternate

    def sites(row: int, direction: int) -> tuple[Site, Site, Site]:
        # Illumina negates a gain's difference for a loss, which makes an unmoved position's loss a negative zero.
        moved_from, moved_to = (reference_at, alternate_at) if direction == _GAIN else (alternate_at, reference_at)
        delta = moved_to[row] - moved_from[row]
        # The last key sorts first: the largest delta, then the tie rule. Both zeros compare equal.
        first, second, third = np.lexsort((place, reference_base, np.abs(reference_base), -delta))[:_SITES]

        def site(at: np.intp) -> Site:
            return Site(
                delta_score=float(delta[at]),
                distance=int(reference_base[at]),
                reference_score=float(reference_at[row, at]),
                alternate_score=float(alternate_at[row, at]),
            )

        return site(first), site(second), site(third)

    return StrandEffects(
        donor_gain=sites(_DONOR_ROW, _GAIN),
        donor_loss=sites(_DONOR_ROW, _LOSS),
        acceptor_gain=sites(_ACCEPTOR_ROW, _GAIN),
        acceptor_loss=sites(_ACCEPTOR_ROW, _LOSS),
    )
