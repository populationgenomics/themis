"""The splice (`SPL_`) decision tree: the score trichotomy it enters on, and each cell's own bounds.

Three workflows can produce a splice tier — canonical splice (SM11), missense (SM6) and
intronic/synonymous (SM12) — and each colour path within them bounds `SPL_PRD`, `SPL_SPA` and the
two combine caps differently. The reference data carries only the union over all of them (`SPL_PRD`
[-1.0, 6.0], `SPL_PRD_SPA` [-3.0, 6.0]), so a canonical +6.0 NMD tier passes its validation on a
predicted-splice path whose NMD tier is +3.0. This module holds the cell structure
the reference does not encode; the workflow transcriptions `data.meta.CITED_DOCUMENTS` pins are its
authority, not the reference.

The flow axis has two members, not three. `CANONICAL` is SM11, entered only where the wild-type
dinucleotide is GT at +1,+2 or AG at -2,-1: disruption follows from the position, the NMD tier
starts at +6.0, and the splice assay can only walk the tier back. `PREDICTED` is SM6 and SM12, which
reach a splice effect through an in-silico prediction: the NMD tier starts at +3.0 and the assay
amplifies it. SM6 and SM12 agree in every bound below once the first two conflicts are resolved.

Framework conflicts resolved here:

  1. Orange (`SPL_PRD` + `SPL_SPA`) floor. SM12 §2c reads -1.0; SM11 §2c and SM6 (upper-orange
     step 2) read 0.0. -1.0 is used: a 0.0 floor erases the -1.0 alternate-in-frame-start tier the
     same path awards two steps earlier.
  2. Violet (`SPL_PRD` + `SPL_SPA`) + `SPL_FXN` ceiling. SM11 §5c and SM12 §5c read 0.0 (upper end
     capped at 0 for discordance risk); SM6's violet step 3 quotes the generic module's +9.0 while
     recording that its own diagram box reads 0.0. 0.0 is used.
  3. Blue (`SPL_PRD` + `SPL_SPA`) + `SPL_FXN` ceiling. SM11's diagram box reads +9.0 against its
     supplement's +8.0, and SM11's discrepancy note rules +8.0 authoritative, reading the +9.0 as a
     carry-over from the yellow/orange rows. SM12 §4c and SM6 (blue step 3) read +9.0. +8.0 is used
     on both flows: SM11 §4e and SM12 §4e cap the blue `SPL_` parent at +8.0 and SM6 (blue step 5)
     at 0.0, so no tree admits +9.0 as a blue *output*, and SM11's carry-over reading applies to the
     other two verbatim.

Two readings taken without a conflict entry, because one tree is softer rather than different: the
predicted flow's incomplete-assay award, where SM6 (yellow step 2) reads "+0 (reduce PRD to 0 /
reconsider evidence)" and SM12 §1c/§2c the softer "+0 (may need to reconsider PRD points)" — the
softer reading is scored, so an incomplete assay leaves `SPL_PRD` standing; and the violet middle
bucket, which SM11/SM12 §5b label "only low-level" where SM6 pairs it "low-level/substantial".

The entry to all of this is a splice-predictor score, and `entry_tier` bins it onto the trichotomy
the three flows state identically. The score is SpliceAI2's strongest delta score on the strand of
the gene under classification (`scores_from_spliceai2`), and the bounds are interim (`entry_tier`).
What the tier is not is the colour — every flow asks a second question about the predicted product, and that
answer selects the path — so the binning is the library's and the colour stays the analyst's.

Not modelled, and the caller's to make before choosing a label: the concordance diamond SM11 §1c/§2c
and SM12 §1c/§2c put ahead of the proportion question on the scaled colours ("are splicing data and
`SPL_PRD` concordant? NO -> reconsider evidence"). Only violet's contradicted reading is a value in
this module's vocabulary.

The violet `SPL_INF` bound is [-8.0, 0.0] on the strength of SM11 §5d, SM12 §5d and SM6 (violet step
4) alike: that path's informative-variant module scores B/LB only, and routes a P/LP variant of the
same predicted impact to a re-evaluation rather than to points. SM12's discrepancy note 2 concerns
whether the module applies on that path at all — §103 says informative variants are not considered,
against §117 and the diagram, which define it — and resolves itself in favour of applying it, so
nothing about the bound was left open.

Left on the union: the per-colour `SPL_` parent cap, against the `SPL_PFD` [-8.0, 10.0] the builder
bakes — that one needs the blue and violet parent ranges settled first, and the three trees do not
agree on either.
"""

from __future__ import annotations

import dataclasses
import decimal
import enum
from collections.abc import Mapping, Sequence

from themis.rpc import splice_pb2
from themis.svcv4 import exact, provenance, reference, scoring

_ZERO = decimal.Decimal(0)


class SpliceFlow(enum.Enum):
    """Which workflow produced the splice tier, and so which direction the splice assay runs."""

    CANONICAL = 'canonical'
    PREDICTED = 'predicted'


class SpliceColour(enum.Enum):
    """The colour path the splice-predictor score and the predicted consequence select."""

    YELLOW = 'yellow'  # splice likely, frameshift and NMD predicted
    ORANGE = 'orange'  # splice likely, NMD not predicted; upper and lower orange share every bound
    BLUE = 'blue'  # splice impact uncertain
    VIOLET = 'violet'  # splice impact unlikely; SM12 names this path lilac


class Proportion(enum.Enum):
    """The proportion of alternative transcripts an RNA splice assay shows (yellow/orange/violet).

    SM6's violet step 2 pairs "low-level/substantial" against the same 0.0 award SM11/SM12 give
    "only low-level", which is what lets the violet path reuse these three labels.
    """

    NEAR_TO_COMPLETE = 'near to complete'
    SUBSTANTIAL = 'substantial'
    INCOMPLETE = 'incomplete'


class AssayStrength(enum.Enum):
    """How strongly a splice assay evidences a disruptive effect; the blue path scores this directly."""

    CLEAR_DISRUPTION = 'clear evidence of a disruptive splice effect'
    SOME_DISRUPTION = 'some evidence of a disruptive splice effect'
    UNCONVINCING = 'unconvincing evidence of a splice effect'
    SOME_NO_EFFECT = 'some evidence of no splice effect'
    CONVINCING_NO_EFFECT = 'convincing evidence of no splice effect'


class ReconsiderEvidenceError(Exception):
    """The assay contradicts the colour path: the routing is wrong and must be redone, not scored."""


def _check_total(covered: frozenset[Proportion] | frozenset[AssayStrength], vocabulary: type[enum.Enum]) -> None:
    """Fail loud on an assay rule that leaves one of its vocabulary's readings unscored."""
    missing = set(vocabulary) - set(covered)
    if missing:
        raise ValueError(f'assay rule scores no outcome for {sorted(m.name for m in missing)}')


@dataclasses.dataclass(frozen=True)
class ScaledAssay:
    """`SPL_SPA` is a fraction of the matrix-adjusted *positive* `SPL_PRD` (yellow, orange).

    The fractions are signed by flow: canonical reduces the tier, predicted amplifies it. Taking the
    fraction of the negative alternate-in-frame-start tier would put `SPL_SPA` outside its own
    declared range on both flows, which is what fixes the base to `max(adjusted, 0)`.
    """

    factors: Mapping[Proportion, decimal.Decimal]

    def __post_init__(self) -> None:
        _check_total(frozenset(self.factors), Proportion)


@dataclasses.dataclass(frozen=True)
class FixedAssay:
    """`SPL_SPA` is a fixed award per proportion label (violet); `reconsider` labels are terminal."""

    points: Mapping[Proportion, decimal.Decimal]
    reconsider: frozenset[Proportion]

    def __post_init__(self) -> None:
        _check_total(frozenset(self.points) | self.reconsider, Proportion)


@dataclasses.dataclass(frozen=True)
class StrengthAssay:
    """`SPL_SPA` scores the assay's own strength rather than a proportion of `SPL_PRD` (blue)."""

    points: Mapping[AssayStrength, decimal.Decimal]

    def __post_init__(self) -> None:
        _check_total(frozenset(self.points), AssayStrength)


AssayRule = ScaledAssay | FixedAssay | StrengthAssay


@dataclasses.dataclass(frozen=True)
class SpliceCell:
    """One flow x colour cell of the splice trees: what it admits and how its assay scores.

    Attributes:
        prd: The initial `SPL_PRD` tier range, pre-matrix.
        spa: The `SPL_SPA` range. Nothing validates against it directly — `spa_bounds` derives the
            operative bound from `assay` — so it stands as an independent transcription of the same
            fact, and the tests hold the two to each other.
        prd_plus_spa: The cap on the first combine layer.
        fxn: The `SPL_FXN` code range, which the violet path bounds below the generic module's.
        plus_fxn: The cap on the second combine layer, `(SPL_PRD + SPL_SPA) + SPL_FXN`.
        inf: The `SPL_INF` range; the violet path's module scores B/LB only, so it cannot go
            positive there.
        scaling: Which matrix axes scale positive `SPL_PRD` on this path.
        assay: How an analyst's splice-assay judgement becomes `SPL_SPA` points.
    """

    prd: reference.CapRange
    spa: reference.CapRange
    prd_plus_spa: reference.CapRange
    fxn: reference.CapRange
    plus_fxn: reference.CapRange
    inf: reference.CapRange
    scaling: scoring.Scaling
    assay: AssayRule


def _range(low: str, high: str) -> reference.CapRange:
    return reference.CapRange(low=decimal.Decimal(low), high=decimal.Decimal(high))


_CANONICAL_SCALED = ScaledAssay(
    factors={
        Proportion.NEAR_TO_COMPLETE: decimal.Decimal('0'),
        Proportion.SUBSTANTIAL: decimal.Decimal('-0.25'),
        Proportion.INCOMPLETE: decimal.Decimal('-1'),
    }
)

_PREDICTED_SCALED = ScaledAssay(
    factors={
        Proportion.NEAR_TO_COMPLETE: decimal.Decimal('1'),
        Proportion.SUBSTANTIAL: decimal.Decimal('0.5'),
        Proportion.INCOMPLETE: decimal.Decimal('0'),
    }
)

_STRENGTH = StrengthAssay(
    points={
        AssayStrength.CLEAR_DISRUPTION: decimal.Decimal('2'),
        AssayStrength.SOME_DISRUPTION: decimal.Decimal('1'),
        AssayStrength.UNCONVINCING: decimal.Decimal('0'),
        AssayStrength.SOME_NO_EFFECT: decimal.Decimal('-1'),
        AssayStrength.CONVINCING_NO_EFFECT: decimal.Decimal('-2'),
    }
)

_VIOLET_FIXED = FixedAssay(
    points={Proportion.SUBSTANTIAL: _ZERO, Proportion.INCOMPLETE: decimal.Decimal('-2')},
    reconsider=frozenset({Proportion.NEAR_TO_COMPLETE}),
)

_CELLS: Mapping[tuple[SpliceFlow, SpliceColour], SpliceCell] = {
    (SpliceFlow.CANONICAL, SpliceColour.YELLOW): SpliceCell(
        prd=_range('6', '6'),
        spa=_range('-6', '0'),
        prd_plus_spa=_range('0', '6'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '9'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.MECHANISM_AND_EXON,
        assay=_CANONICAL_SCALED,
    ),
    (SpliceFlow.CANONICAL, SpliceColour.ORANGE): SpliceCell(
        prd=_range('-1', '6'),
        spa=_range('-6', '0'),
        prd_plus_spa=_range('-1', '6'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '9'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.MECHANISM_AND_EXON,
        assay=_CANONICAL_SCALED,
    ),
    (SpliceFlow.CANONICAL, SpliceColour.BLUE): SpliceCell(
        prd=_range('0', '0'),
        spa=_range('-2', '2'),
        prd_plus_spa=_range('-2', '2'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '8'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.NONE,
        assay=_STRENGTH,
    ),
    (SpliceFlow.CANONICAL, SpliceColour.VIOLET): SpliceCell(
        prd=_range('-1', '-1'),
        spa=_range('-2', '0'),
        prd_plus_spa=_range('-3', '0'),
        fxn=_range('-8', '0'),
        plus_fxn=_range('-8', '0'),
        inf=_range('-8', '0'),
        scaling=scoring.Scaling.NONE,
        assay=_VIOLET_FIXED,
    ),
    (SpliceFlow.PREDICTED, SpliceColour.YELLOW): SpliceCell(
        prd=_range('3', '3'),
        spa=_range('0', '3'),
        prd_plus_spa=_range('0', '6'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '9'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.MECHANISM_AND_EXON,
        assay=_PREDICTED_SCALED,
    ),
    (SpliceFlow.PREDICTED, SpliceColour.ORANGE): SpliceCell(
        prd=_range('-1', '3'),
        spa=_range('0', '3'),
        prd_plus_spa=_range('-1', '6'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '9'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.MECHANISM_AND_EXON,
        assay=_PREDICTED_SCALED,
    ),
    (SpliceFlow.PREDICTED, SpliceColour.BLUE): SpliceCell(
        prd=_range('0', '0'),
        spa=_range('-2', '2'),
        prd_plus_spa=_range('-2', '2'),
        fxn=_range('-8', '8'),
        plus_fxn=_range('-8', '8'),
        inf=_range('-8', '8'),
        scaling=scoring.Scaling.NONE,
        assay=_STRENGTH,
    ),
    (SpliceFlow.PREDICTED, SpliceColour.VIOLET): SpliceCell(
        prd=_range('-1', '-1'),
        spa=_range('-2', '0'),
        prd_plus_spa=_range('-3', '0'),
        fxn=_range('-8', '0'),
        plus_fxn=_range('-8', '0'),
        inf=_range('-8', '0'),
        scaling=scoring.Scaling.NONE,
        assay=_VIOLET_FIXED,
    ),
}


def cell_for(flow: SpliceFlow, colour: SpliceColour) -> SpliceCell:
    """Return the decision-tree cell for one flow x colour path.

    Raises:
        ValueError: If the table has no such cell.
    """
    try:
        return _CELLS[(flow, colour)]
    except KeyError as e:
        raise ValueError(f'no splice cell for the {flow.value} {colour.value} path') from e


def spa_bounds(cell: SpliceCell, adjusted_prd: decimal.Decimal) -> reference.CapRange:
    """The interval the readings of this cell's assay span at `adjusted_prd`.

    The span, not the set: a caller holding a measured proportion the three labels do not name needs
    to be able to pass it, so the bound is what the strongest reading awards, not the readings
    themselves. On the scaled paths it tightens with the matrix, which is what a raw `SPL_SPA` value
    has to be checked against — the cell's own SPA range is the span at the cell's largest tier, so
    it would still admit a proportion taken off the pre-matrix tier the caller passed. On the fixed
    and strength paths, where the assay does not scale `SPL_PRD`, it is the cell's SPA range.
    """
    rule = cell.assay
    if isinstance(rule, ScaledAssay):
        reachable = [factor * max(adjusted_prd, _ZERO) for factor in rule.factors.values()]
    else:
        reachable = list(rule.points.values())
    return reference.CapRange(low=min(reachable), high=max(reachable))


def _as_proportion(judgement: Proportion | AssayStrength) -> Proportion:
    if not isinstance(judgement, Proportion):
        raise ValueError(f'this path scores the proportion of alternative transcripts, not {judgement!r}')
    return judgement


def spa_points(
    cell: SpliceCell, judgement: Proportion | AssayStrength, adjusted_prd: decimal.Decimal
) -> decimal.Decimal:
    """Turn an analyst's splice-assay judgement into `SPL_SPA` points for one cell.

    Args:
        cell: The flow x colour cell the path is on.
        judgement: The assay reading in the cell's own vocabulary — a `Proportion` on the scaled
            (yellow, orange) and violet paths, an `AssayStrength` on blue.
        adjusted_prd: The matrix-adjusted `SPL_PRD`; the scaled paths take a fraction of its
            positive part, the others ignore it.

    Returns:
        The `SPL_SPA` points.

    Raises:
        ValueError: If `judgement` is not in the cell's vocabulary.
        ReconsiderEvidenceError: If the reading contradicts the colour path (a violet path whose assay
            shows a near-to-complete aberrant product).
    """
    rule = cell.assay
    if isinstance(rule, StrengthAssay):
        if not isinstance(judgement, AssayStrength):
            raise ValueError(f"this path scores the splice assay's own strength, not {judgement!r}")
        return rule.points[judgement]
    proportion = _as_proportion(judgement)
    if isinstance(rule, FixedAssay):
        if proportion in rule.reconsider:
            raise ReconsiderEvidenceError(
                f'a {proportion.value} aberrant product contradicts a splice-unlikely path; re-choose the path'
            )
        return rule.points[proportion]
    return rule.factors[proportion] * max(adjusted_prd, _ZERO)


class EntryTier(enum.Enum):
    """The trichotomy a splice-predictor score falls in, at the entry to the colour paths.

    The tier is not the colour. Every splice flow puts a second question after this one — what the
    predicted product is, and whether it is frameshifting and NMD-triggering — and that answer, with
    this tier, selects the colour. So the library bins the score and the analyst picks the path.
    """

    LIKELY = 'likely'  # a splice effect is likely
    UNCERTAIN = 'uncertain'  # the prediction settles nothing either way
    UNLIKELY = 'unlikely'  # a splice effect is unlikely


# Interim bins for a SpliceAI2 delta score: docs/design/svcv4-interpretations.md.
_INDETERMINATE = (decimal.Decimal('0.05'), decimal.Decimal('0.1'))

_HUNDREDTH = decimal.Decimal('0.01')
_STRAND_NAMES = {1: 'plus', -1: 'minus'}
# How many sites of an effect a `Splice.PredictSpliceAi2` answer lists at most, and a computed answer always.
_LISTED_SITES = 3


def _tier(score: decimal.Decimal) -> EntryTier:
    low, high = _INDETERMINATE
    if score > high:
        return EntryTier.LIKELY
    if score >= low:
        return EntryTier.UNCERTAIN
    return EntryTier.UNLIKELY


@dataclasses.dataclass(frozen=True)
class BelowCutoff:
    """An effect that a precomputed answer lists no site for: every site is below its `score_cutoff`."""


Effect = decimal.Decimal | BelowCutoff
"""The delta score of an effect's strongest site, or the statement that it lies below a precomputed cutoff."""


@dataclasses.dataclass(frozen=True)
class StrandScores:
    """Each effect's strongest delta score on one strand, as a `Splice.PredictSpliceAi2` answer states it.

    Attributes:
        strand: +1 or -1.
        cutoff: A precomputed answer's `score_cutoff`. None for a computed answer, which has no cutoff.
        releases: The releases behind the answer.
    """

    strand: int
    cutoff: decimal.Decimal | None
    donor_gain: Effect
    donor_loss: Effect
    acceptor_gain: Effect
    acceptor_loss: Effect
    releases: tuple[provenance.Release, ...] = ()

    def __post_init__(self) -> None:
        if self.strand not in _STRAND_NAMES:
            raise ValueError(f'a strand is +1 or -1, not {self.strand!r}')
        if self.cutoff is not None and not _ZERO < self.cutoff <= 1:
            raise ValueError(f'a score cutoff of {self.cutoff} is outside the (0, 1] a cutoff can lie in')
        for kind, effect in self._effects():
            if isinstance(effect, BelowCutoff):
                if self.cutoff is None:
                    raise ValueError(f'the {kind} is stated as below a cutoff, and a computed answer has none')
                continue
            if not _ZERO <= effect <= 1:
                raise ValueError(f'a {kind} delta score of {effect} is outside the [0, 1] the scores are stated on')
            if effect != effect.quantize(_HUNDREDTH):
                raise ValueError(
                    f'a {kind} delta score of {effect} has more than the two decimals a score is stated to'
                )
            if self.cutoff is not None and effect < self.cutoff:
                raise ValueError(
                    f"a precomputed {kind} delta score of {effect} is below the answer's cutoff of {self.cutoff}, "
                    'and a precomputed answer states no number below its cutoff'
                )

    def _effects(self) -> tuple[tuple[str, Effect], ...]:
        return (
            ('donor gain', self.donor_gain),
            ('donor loss', self.donor_loss),
            ('acceptor gain', self.acceptor_gain),
            ('acceptor loss', self.acceptor_loss),
        )

    @property
    def strongest(self) -> Effect:
        """The strongest of the four effects, which is the score the tier is read off.

        `BelowCutoff` where the answer states all four as below its cutoff.
        """
        numbers = [effect for _, effect in self._effects() if isinstance(effect, decimal.Decimal)]
        return max(numbers) if numbers else BelowCutoff()

    @property
    def derivation(self) -> str:
        """The strand, the answer's source and the four delta scores, as the trail shows them."""
        source = 'computed by the model' if self.cutoff is None else 'precomputed'
        stated = ', '.join(
            f'{kind} {f"below {self.cutoff}" if isinstance(effect, BelowCutoff) else effect}'
            for kind, effect in self._effects()
        )
        return f'SpliceAI2 on the {_STRAND_NAMES[self.strand]} strand ({source}): {stated}'


def scores_from_spliceai2(response: splice_pb2.PredictSpliceAi2Response, *, strand: int) -> StrandScores:
    """Read the delta scores on one strand off a `Splice.PredictSpliceAi2` response.

    Args:
        response: The rpc's answer.
        strand: The strand of the gene under classification, +1 or -1, as
            `Transcript.GetStructure` states the transcript's `strand`.

    Returns:
        The `StrandScores` of that strand.

    Raises:
        ValueError: If the answer has no entry for `strand`, since another strand's entry is never
            read in its place, or if the answer is malformed.
    """
    if strand not in _STRAND_NAMES:
        raise ValueError(f'a strand is +1 or -1, not {strand!r}')
    releases = provenance.releases_of(response.provenance)
    answer = response.WhichOneof('answer')
    if answer == 'precomputed':
        precomputed = _entry_for(response.precomputed.strands, strand)
        return StrandScores(
            strand=strand,
            cutoff=exact.decimal_of(response.precomputed.score_cutoff, what="the answer's score cutoff"),
            donor_gain=_precomputed_effect(precomputed.donor_gain, kind='donor gain'),
            donor_loss=_precomputed_effect(precomputed.donor_loss, kind='donor loss'),
            acceptor_gain=_precomputed_effect(precomputed.acceptor_gain, kind='acceptor gain'),
            acceptor_loss=_precomputed_effect(precomputed.acceptor_loss, kind='acceptor loss'),
            releases=releases,
        )
    if answer == 'computed':
        computed = _entry_for(response.computed.strands, strand)
        return StrandScores(
            strand=strand,
            cutoff=None,
            donor_gain=_computed_effect(computed.donor_gain, kind='donor gain'),
            donor_loss=_computed_effect(computed.donor_loss, kind='donor loss'),
            acceptor_gain=_computed_effect(computed.acceptor_gain, kind='acceptor gain'),
            acceptor_loss=_computed_effect(computed.acceptor_loss, kind='acceptor loss'),
            releases=releases,
        )
    raise ValueError('the response holds neither precomputed nor computed scores')


def _entry_for[Entry: (splice_pb2.PrecomputedStrand, splice_pb2.ComputedStrand)](
    entries: Sequence[Entry], strand: int
) -> Entry:
    """The answer's one entry for `strand`."""
    stated = [entry.strand for entry in entries]
    unknown = sorted(set(stated) - set(_STRAND_NAMES))
    if unknown:
        raise ValueError(f'the answer holds an entry for strand {unknown[0]}, and a strand is +1 or -1')
    repeated = sorted(name for value, name in _STRAND_NAMES.items() if stated.count(value) > 1)
    if repeated:
        raise ValueError(f'the answer holds more than one entry for the {repeated[0]} strand')
    matching = [entry for entry in entries if entry.strand == strand]
    if not matching:
        scored = ' and '.join(f'the {_STRAND_NAMES[entry.strand]} strand' for entry in entries) or 'no strand'
        raise ValueError(
            f'the answer has no scores for the {_STRAND_NAMES[strand]} strand: it scores {scored}. '
            "Another strand's scores are not read in its place."
        )
    return matching[0]


def _precomputed_effect(sites: Sequence[splice_pb2.SpliceAi2Site], *, kind: str) -> Effect:
    if not sites:
        return BelowCutoff()
    if len(sites) > _LISTED_SITES:
        raise ValueError(f'the precomputed answer lists {len(sites)} sites for the {kind}, more than {_LISTED_SITES}')
    return _strongest_delta(sites, kind=kind)


def _computed_effect(sites: Sequence[splice_pb2.SpliceAi2Site], *, kind: str) -> decimal.Decimal:
    if not sites:
        raise ValueError(f'the computed answer states no {kind}')
    if len(sites) != _LISTED_SITES:
        raise ValueError(
            f'the computed answer lists {len(sites)} sites for the {kind}, and a computed answer lists {_LISTED_SITES}'
        )
    return _strongest_delta(sites, kind=kind)


def _strongest_delta(sites: Sequence[splice_pb2.SpliceAi2Site], *, kind: str) -> decimal.Decimal:
    """The delta score of the first of an effect's sites, which an answer lists strongest first."""
    deltas = [exact.decimal_of(site.delta_score, what=f'the {kind} delta score') for site in sites]
    if deltas[0] != max(deltas):
        raise ValueError(f'the answer does not list the sites of the {kind} strongest first: {deltas}')
    return deltas[0]


def entry_tier(scores: StrandScores) -> EntryTier:
    """Bin one strand's SpliceAI2 scores onto the trichotomy the flows enter on.

    The strongest of the four delta scores decides, at whatever distance its effect lies: likely
    above 0.1, uncertain from 0.05 to 0.1 with both ends included, unlikely below 0.05. Four effects
    below a cutoff of 0.05 or less are unlikely.

    The bounds are interim, and the SVI has endorsed neither. The trees state theirs for SpliceAI,
    0.2 and 0.1. Illumina equates SpliceAI 0.2 with SpliceAI2 0.1 and states no equivalent of 0.1,
    so 0.05 extrapolates that halving.

    The flows' second limb stays the analyst's: a high score whose predicted consequence is
    ambiguous reads as uncertain rather than likely, which can only move a `LIKELY` down.

    Args:
        scores: One strand's scores (`scores_from_spliceai2`).

    Returns:
        The tier.

    Raises:
        ValueError: If all four effects are below a cutoff that is above 0.05, which leaves no
            number to bin.
    """
    strongest = scores.strongest
    if isinstance(strongest, decimal.Decimal):
        return _tier(strongest)
    low, _ = _INDETERMINATE
    if scores.cutoff is None or scores.cutoff > low:
        raise ValueError(
            f"all four effects are below the answer's cutoff of {scores.cutoff}, which is above the {low} "
            'the uncertain band starts at, so the answer has no number that says which side of it they lie on'
        )
    return EntryTier.UNLIKELY
