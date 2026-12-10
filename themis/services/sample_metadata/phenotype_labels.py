"""What one release of the phenotype ontology says about a phenotype term id that the registry records.

The answer is the contract's `PhenotypeTermLabel` (`schema/proto/themis/rpc/sample_metadata.proto`), read from
the release's term table (`themis/family_data/phenotype_terms.py`). Design: `docs/design/family-data.md`
§"Labels for phenotype terms". A recorded id is passed on exactly as recorded, whatever the release says
about it, and an id is looked up as written: no case is folded and no prefix is added.
"""

from __future__ import annotations

from themis.family_data import phenotype_terms
from themis.rpc import sample_metadata_pb2

# The build of the term table the service labels from, as a prefix in the resources bucket. It has to
# be the prefix the reference build (`tools/resources/build.py`) writes for the release that
# `resources/reference.toml` pins: a new release, or a change to the table's derivation or format, lands
# under another prefix, and moving to it is a change here.
TERM_TABLE_BUILD = 'reference-phenotype-terms/hpo/2026-09-01/8afccce78e3c1ed9'
TERM_TABLE_OBJECT = f'{TERM_TABLE_BUILD}/{phenotype_terms.FILE_NAME}'


class PhenotypeLabels:
    """The labels of one release of the phenotype ontology."""

    def __init__(self, table: phenotype_terms.Table) -> None:
        self._table = table

    @classmethod
    def from_bytes(cls, data: bytes) -> PhenotypeLabels:
        """The labels of the release whose encoded term table `data` is.

        Raises:
            phenotype_terms.TableError: `data` is not an encoded term table, or the table breaks one of its rules.
        """
        return cls(phenotype_terms.decode(data))

    @property
    def release(self) -> str:
        """The release every label comes from, by its own name: an answer's `phenotype_ontology_release`."""
        return self._table.release

    def label(self, term_id: str) -> sample_metadata_pb2.PhenotypeTermLabel:
        """What the release says about `term_id`.

        Args:
            term_id: The term's id exactly as the registry records it.

        Returns:
            For an id of a term, the term's label and whether it is obsolete. For an alternative id that is no
            term itself, the same of the term it was merged into. Either carries a replacement's id and label
            only where the release names exactly one replacement for the term: a term for which it names
            several carries none, and the term an id was merged into is never given as its replacement. For
            an id the release does not know, the id alone.
        """
        term = self._table.term(term_id)
        if term is None:
            return sample_metadata_pb2.PhenotypeTermLabel(term_id=term_id)
        answer = sample_metadata_pb2.PhenotypeTermLabel(term_id=term_id, label=term.label, obsolete=term.obsolete)
        if term.replaced_by is not None:
            answer.replaced_by_term_id = term.replaced_by
            # A table's replacement names one of its terms.
            answer.replaced_by_label = self._table.terms[term.replaced_by].label
        return answer
