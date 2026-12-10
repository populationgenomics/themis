"""ClinGen Gene-Disease Validity: the gene's curated disease entities.

The gene-validity CSV is parsed once from the reference-bucket dump and indexed by HGNC id.
``lookup`` returns every curation the gene carries, one per row, plus the rows verbatim for ``raw``,
at the release the table was parsed from. It selects nothing: which curated entity a presentation
belongs to is the analyst's call, made against the whole list.
"""

from __future__ import annotations

import dataclasses

from themis.services.evidence.upstreams import _clingen_download, reference_table
from themis.svcv4 import gene_disease_validity

SOURCE = 'ClinGen Gene Validity'

_SYMBOL_COL = 'GENE SYMBOL'
_HGNC_COL = 'GENE ID (HGNC)'
_DISEASE_LABEL_COL = 'DISEASE LABEL'
_DISEASE_ID_COL = 'DISEASE ID (MONDO)'
_MOI_COL = 'MOI'
_CLASSIFICATION_COL = 'CLASSIFICATION'
_CLASSIFICATION_DATE_COL = 'CLASSIFICATION DATE'


@dataclasses.dataclass(frozen=True)
class Curation:
    """One ClinGen curation: a gene-disease entity and the strength ClinGen assigns it.

    Attributes:
        disease_label: ClinGen's own label for the entity, one alias of ``mondo_id``.
        mondo_id: The MONDO term curated — the entity's identity, which the label is not.
        moi: ClinGen's mode-of-inheritance code (``AD``, ``AR``, ``XL``, ``SD``, ``MT``, ``UD``).
        classification: The validity classification, in ClinGen's own vocabulary.
        classification_date: ClinGen's ``CLASSIFICATION DATE`` for the curation, verbatim.
    """

    disease_label: str
    mondo_id: str
    moi: str
    classification: str
    classification_date: str


@dataclasses.dataclass(frozen=True)
class ClinGenValidityResult:
    """Every ClinGen validity curation for one gene.

    Attributes:
        gene_symbol: The gene symbol the gene's first row records beside its HGNC id.
        curations: One per curated row: a (disease term, mode of inheritance) and its classification.
        raw: The curation rows verbatim, for the proto ``Struct``.
    """

    gene_symbol: str
    curations: list[Curation]
    raw: dict[str, object]


class ClinGenValidity:
    """The gene-validity table at one release: HGNC id -> its ClinGen validity curations.

    Parsed once via :meth:`from_bytes`; ``lookup`` is a synchronous in-memory query. A gene absent
    from the table is a lookup that holds nothing, never a fabricated classification.
    """

    def __init__(self, by_hgnc: dict[str, list[dict[str, str]]], release: str) -> None:
        """Hold the parsed rows and the release they were read from.

        Args:
            by_hgnc: Each gene's curation rows, keyed by its HGNC id in upper case.
            release: The download's ``FILE CREATED`` date: the one release every lookup rests on.
        """
        self._by_hgnc = by_hgnc
        self._release = release

    @classmethod
    def from_bytes(cls, data: bytes) -> ClinGenValidity:
        """Parse and index the gene-validity table (raw CSV bytes from the reference bucket).

        Raises:
            ValueError: If the download's preamble/header shape is unexpected.
        """
        rows, file_created = _clingen_download.parse(data.decode('utf-8'), download='gene-validity')
        by_hgnc: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            by_hgnc.setdefault(row[_HGNC_COL].upper(), []).append(row)
        return cls(by_hgnc, file_created)

    def lookup(self, hgnc_id: str) -> reference_table.Lookup[ClinGenValidityResult]:
        """Read the table for one gene: every validity curation it carries, at the table's release.

        Args:
            hgnc_id: HGNC id (``HGNC:nnnn``, case-insensitive).

        Returns:
            The lookup, holding nothing where the table carries no curation of the gene.

        Raises:
            ValueError: If a row carries a classification outside the curated vocabulary (a stale
                classification set, not a silent miss).
        """
        return reference_table.Lookup(
            held=self._held(hgnc_id), source=SOURCE, dataset_versions=(self._release,), query=hgnc_id
        )

    def _held(self, hgnc_id: str) -> ClinGenValidityResult | None:
        rows = self._by_hgnc.get(hgnc_id.upper())
        if not rows:
            return None
        curations = []
        for row in rows:
            gene_disease_validity.validate(row[_CLASSIFICATION_COL])
            curations.append(
                Curation(
                    disease_label=row[_DISEASE_LABEL_COL],
                    mondo_id=row[_DISEASE_ID_COL],
                    moi=row[_MOI_COL],
                    classification=row[_CLASSIFICATION_COL],
                    classification_date=row[_CLASSIFICATION_DATE_COL],
                )
            )
        return ClinGenValidityResult(gene_symbol=rows[0][_SYMBOL_COL], curations=curations, raw={'rows': rows})
