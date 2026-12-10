"""Gene-disease records: assembling them from the curation tables.

`entities` turns the ClinGen and GenCC lookups into one list of `CuratedEntity`, one element per
(source, MONDO term, the source's own mode term), holding each assertion the source states for it.
Nothing is reduced, nothing is matched against a disease and no classification is read as a gate
level: the term and the mode term are kept verbatim, every assertion keeps its own classification and
date, and which of them bears on the entity being classified is the analyst's call
(docs/design/evidence-interfaces.md).
"""

from __future__ import annotations

from collections.abc import Iterable

from themis.rpc import gene_disease_pb2
from themis.services.evidence.upstreams import clingen_validity, gencc, reference_table


def _mode_term(term: str, *, source: str, mondo_id: str) -> str:
    """A source's mode term, held to being stated.

    Raises:
        ValueError: If the term is blank. The record's mode is the analyst's to read off it, and a
            blank one describes no entity.
    """
    if not term.strip():
        raise ValueError(f'{source} states no mode of inheritance for its {mondo_id} assertion')
    return term


def _clingen_entities(
    source: str, held: clingen_validity.ClinGenValidityResult
) -> Iterable[gene_disease_pb2.CuratedEntity]:
    """ClinGen's curations grouped onto the records they are, in first-seen order.

    ClinGen files one row per curation and can state one (term, mode) more than once; each row stays
    an assertion of its own.
    """
    grouped: dict[tuple[str, str], gene_disease_pb2.CuratedEntity] = {}
    for curation in held.curations:
        key = (curation.mondo_id, curation.moi)
        if key not in grouped:
            grouped[key] = gene_disease_pb2.CuratedEntity(
                source=source,
                disease_label=curation.disease_label,
                mondo_id=curation.mondo_id,
                inheritance_term=_mode_term(curation.moi, source=source, mondo_id=curation.mondo_id),
            )
        grouped[key].assertions.append(
            gene_disease_pb2.ValidityAssertion(
                validity_classification=curation.classification, assertion_date=curation.classification_date
            )
        )
    return grouped.values()


def _gencc_entity(source: str, entity: gencc.Entity) -> gene_disease_pb2.CuratedEntity:
    return gene_disease_pb2.CuratedEntity(
        source=source,
        disease_label=entity.disease_title,
        mondo_id=entity.disease_curie,
        inheritance_term=_mode_term(entity.moi_title, source=source, mondo_id=entity.disease_curie),
        assertions=[
            gene_disease_pb2.ValidityAssertion(
                submitter=submission.submitter,
                validity_classification=submission.classification,
                assertion_date=submission.submitted_as_date,
                mechanism_note=submission.mechanism_note,
            )
            for submission in entity.submissions
        ],
        mechanism_statements=[
            gene_disease_pb2.MechanismStatement(
                source=source, context=entity.disease_title, text=submission.mechanism_note
            )
            for submission in entity.submissions
            if submission.mechanism_note.strip()
        ],
    )


def entities(
    validity: reference_table.Lookup[clingen_validity.ClinGenValidityResult],
    harmonised: reference_table.Lookup[gencc.GenCCResult],
) -> list[gene_disease_pb2.CuratedEntity]:
    """Every curated record the two tables carry for one gene, ClinGen's first.

    Args:
        validity: The gene's ClinGen validity lookup, holding nothing where ClinGen does not carry the gene.
        harmonised: The gene's GenCC lookup, holding nothing where GenCC does not carry the gene.

    Returns:
        One element per (source, MONDO term, the source's mode term), each with every assertion its
        source states for it, unreduced. GenCC's entities arrive grouped on the HPO mode curie, its
        mode's identity, and stay as grouped.

    Raises:
        ValueError: If a source states an assertion with no mode term.
    """
    curated: list[gene_disease_pb2.CuratedEntity] = []
    if validity.held is not None:
        curated.extend(_clingen_entities(validity.source, validity.held))
    if harmonised.held is not None:
        curated.extend(_gencc_entity(harmonised.source, entity) for entity in harmonised.held.entities)
    return curated
