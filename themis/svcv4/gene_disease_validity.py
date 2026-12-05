"""Gene-disease validity: the curators' classifications, the gate level each reads as, and the input that names one.

SM18 states the gate and the mechanism precondition against the ClinGen gene-disease validity
framework's *levels*, which the contract spells as `themis.rpc.gene_disease_pb2.GateLevel`: what
`reference.Reference.gate` is keyed by, and what a classification record states. The curators publish
*classifications*, and `GeneDisease.DescribeGene` returns each assertion's classification as its source
writes it, with no level. The two vocabularies are not the same set: ClinGen's `No Known Disease
Relationship`, `Disputed` and `Refuted`, and GenCC's `Supportive`, `Disputed Evidence` and `Refuted
Evidence`, are classifications the enum names no member after.

This module holds the one mapping between them. A classification on ClinGen's scale has a row.
GenCC's `Supportive` is in the vocabulary and has none: it is not a level of ClinGen's framework,
and the gate's table is keyed by those levels alone. A classification outside the vocabulary raises
here rather than being gated by a guess.

The builders and the classification widget take the gate level as a `CuratedLevel` or a `StatedLevel`.
A `CuratedLevel` names the `DescribeGene` assertion relied on, and its level is the one this mapping
gives the assertion's classification. A `StatedLevel` is a level the caller states: it relies on no
curation, on one classified `Supportive`, or on one whose row the level departs from. The model composes
these untyped in code mode, so each refuses at construction a value of another type::

    from themis.svcv4 import gene_disease_validity

    relied_on = gene_disease_validity.Curation(record, assertion)   # a CuratedEntity and one of its assertions
    validity = gene_disease_validity.CuratedLevel(relied_on)
    validity = gene_disease_validity.StatedLevel(gene_disease_pb2.GATE_LEVEL_LIMITED, relied_on)
    validity = gene_disease_validity.StatedLevel(gene_disease_pb2.GATE_LEVEL_MODERATE)   # no curation
"""

from __future__ import annotations

import dataclasses

from themis.rpc import gene_disease_pb2
from themis.svcv4 import reference

# Each classification the curators publish, under every spelling, with the gate level it reads as.
# GenCC spells the two contradicted ones with an ` Evidence` suffix, which is the same classification.
GATE_LEVELS: dict[str, gene_disease_pb2.GateLevel] = {
    'Definitive': gene_disease_pb2.GATE_LEVEL_DEFINITIVE,
    'Strong': gene_disease_pb2.GATE_LEVEL_STRONG,
    'Moderate': gene_disease_pb2.GATE_LEVEL_MODERATE,
    'Limited': gene_disease_pb2.GATE_LEVEL_LIMITED,
    'Disputed': gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED,
    'Disputed Evidence': gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED,
    'Refuted': gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED,
    'Refuted Evidence': gene_disease_pb2.GATE_LEVEL_DISPUTED_OR_REFUTED,
    'No Known Disease Relationship': gene_disease_pb2.GATE_LEVEL_LESS_THAN_LIMITED,
}

# The classifications the curators publish that the gate's table has no row for.
WITHOUT_GATE_LEVEL = frozenset({'Supportive'})

CLASSIFICATIONS = frozenset(GATE_LEVELS) | WITHOUT_GATE_LEVEL

# Every level the enum names; `GATE_LEVEL_UNSPECIFIED` is the absence of one.
_LEVELS = frozenset(gene_disease_pb2.GateLevel.values()) - {gene_disease_pb2.GATE_LEVEL_UNSPECIFIED}


def validate(classification: str) -> None:
    """Hold a curator's classification to the vocabulary this module knows.

    Args:
        classification: A ClinGen or GenCC classification, as the curator spells it.

    Raises:
        ValueError: If the classification is outside that vocabulary.
    """
    if classification not in CLASSIFICATIONS:
        raise ValueError(
            f'unknown gene-disease validity classification {classification!r}; the curated vocabulary '
            f'is {sorted(CLASSIFICATIONS)}'
        )


def gate_level(classification: str) -> gene_disease_pb2.GateLevel | None:
    """The gate level a curator's classification reads as (SM18), where the gate's table has a row for it.

    Args:
        classification: A ClinGen or GenCC classification, as the curator spells it.

    Returns:
        The `GateLevel`, a key of `reference.Reference.gate`. None for GenCC's `Supportive`, which the
        table has no row for.

    Raises:
        ValueError: If the classification is outside the curated vocabulary — a curator's scale has
            moved, which must surface rather than read as a classification without a level.
    """
    validate(classification)
    return GATE_LEVELS.get(classification)


@dataclasses.dataclass(frozen=True)
class Curation:
    """One assertion of gene-disease validity with the record that states it, both as `DescribeGene`'s messages.

    Attributes:
        record: The `CuratedEntity`: its source, its disease term and its mode term.
        assertion: One of the record's `assertions`: its classification, and for GenCC its submitter.

    Raises:
        ValueError: If the two are not a `CuratedEntity` and a `ValidityAssertion`, the assertion equals none
            of the record's, or its classification is outside the curated vocabulary.
    """

    record: gene_disease_pb2.CuratedEntity
    assertion: gene_disease_pb2.ValidityAssertion

    def __post_init__(self) -> None:
        if not isinstance(self.record, gene_disease_pb2.CuratedEntity) or not isinstance(
            self.assertion, gene_disease_pb2.ValidityAssertion
        ):
            raise ValueError(
                'a `Curation` takes a `CuratedEntity` and one of its `assertions`, in that order; got a '
                f'{type(self.record).__name__} and a {type(self.assertion).__name__}'
            )
        if self.assertion not in self.record.assertions:
            raise ValueError(
                f'the assertion {self.classification!r} is not one of the assertions of the {self.record.source} '
                f'record on {self.record.mondo_id} it is given with'
            )
        validate(self.classification)

    @property
    def classification(self) -> str:
        """The assertion's classification, as its source writes it."""
        return self.assertion.validity_classification


@dataclasses.dataclass(frozen=True)
class CuratedLevel:
    """The gate level of the curation relied on, looked up from the curation's classification.

    Attributes:
        curation: The assertion relied on for the entity's gene-disease validity.

    Raises:
        ValueError: If `curation` is no `Curation`, or the gate's table has no row for its classification,
            which is GenCC's `Supportive`.
    """

    curation: Curation

    def __post_init__(self) -> None:
        if not isinstance(self.curation, Curation):
            raise ValueError(f'`CuratedLevel` takes the `Curation` relied on; got a {type(self.curation).__name__}')
        if gate_level(self.curation.classification) is None:
            raise ValueError(
                f"the gate's table has no row for {self.curation.classification!r}, so `CuratedLevel` has no level "
                'to look up; `StatedLevel` takes the level together with the curation'
            )

    @property
    def gate_level(self) -> gene_disease_pb2.GateLevel:
        """The level the gate's table gives the curation's classification."""
        return GATE_LEVELS[self.curation.classification]


@dataclasses.dataclass(frozen=True)
class StatedLevel:
    """A gate level the caller states, where it is not the level the gate's table gives what the caller relies on.

    A classification record marks the level as the agent's and carries the agent's reason for it.

    Attributes:
        gate_level: The level.
        curation: The assertion relied on, where there is one: an assertion whose classification the gate's
            table has no row for (GenCC's `Supportive`), or one whose row the level departs from. None where
            no curation is relied on.

    Raises:
        ValueError: If `gate_level` is no level of `GateLevel`, `curation` is neither a `Curation` nor None, or
            the level is the one the gate's table gives the curation's classification, which `CuratedLevel`
            looks up.
    """

    gate_level: gene_disease_pb2.GateLevel
    curation: Curation | None = None

    def __post_init__(self) -> None:
        # bool, float and Decimal equal a level; `type(...) is int` is what tells a `GateLevel` value from them
        if type(self.gate_level) is not int or self.gate_level not in _LEVELS:
            names = [gene_disease_pb2.GateLevel.Name(level) for level in sorted(_LEVELS)]
            raise ValueError(f'a stated gate level is one of {names}; got {reference.gate_level_name(self.gate_level)}')
        if self.curation is not None and not isinstance(self.curation, Curation):
            raise ValueError(
                f'`StatedLevel` takes the `Curation` relied on, or none; got a {type(self.curation).__name__}'
            )
        if self.curation is not None and gate_level(self.curation.classification) == self.gate_level:
            raise ValueError(
                f"the gate's table reads {self.curation.classification!r} as "
                f'{reference.gate_level_name(self.gate_level)}, the level stated: `CuratedLevel` looks that level '
                'up, and `StatedLevel` is for a level the table does not give'
            )


type Validity = CuratedLevel | StatedLevel
"""Where a gate level comes from: the curation relied on, or the caller's statement."""


def gate_level_of(validity: Validity) -> gene_disease_pb2.GateLevel:
    """The gate level a `validity` input yields: the one looked up from its curation, or the one stated.

    Args:
        validity: The `CuratedLevel` or `StatedLevel` a builder was handed.

    Raises:
        ValueError: If `validity` is neither.
    """
    if not isinstance(validity, CuratedLevel | StatedLevel):
        raise ValueError(
            'the gene-disease validity is a `gene_disease_validity.CuratedLevel` or a '
            f'`gene_disease_validity.StatedLevel`, got a {type(validity).__name__}'
        )
    return validity.gate_level


def check_gate_levels(ref: reference.Reference) -> None:
    """Fail loud if a classification maps onto a level the loaded reference does not gate.

    `scoring.apply_gate` raises at run time on a level the reference does not carry; this is the
    join between the two tables, which are edited independently — the reference transcribes the
    framework, this module the curators' vocabularies — and is what the library's tests hold.

    Args:
        ref: The loaded reference.

    Raises:
        reference.ReferenceDataError: If any mapped level is absent from `ref.gate`.
    """
    unknown = sorted({reference.gate_level_name(level) for level in GATE_LEVELS.values() if level not in ref.gate})
    if unknown:
        carried = [reference.gate_level_name(level) for level in sorted(ref.gate)]
        raise reference.ReferenceDataError(
            f'gene-disease validity classifications map onto gate level(s) {unknown}, which the '
            f'reference does not carry; its levels are {carried}'
        )
