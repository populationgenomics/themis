"""The phenotype term table: what one release of a phenotype ontology states about each of its term ids.

The reference build derives a table from the release's file (`tools/resources/phenotype_ontology.py`), and the
sample metadata service's label lookup is built over one (`themis/services/sample_metadata/phenotype_labels.py`;
design: `docs/design/family-data.md` §"Labels for phenotype terms"). A `Table` meets the rules
`schema/proto/themis/rpc/sample_metadata.proto` states for a `PhenotypeTermLabel`, so the build fails on a
release that breaks one, and the lookup's loader on a document that does. `encode` and `decode` are the table's
one serialisation.
"""

from __future__ import annotations

import dataclasses
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence

# The object a built table is stored as, under its build's prefix in the resources bucket.
FILE_NAME = 'terms.json'
# Stated in every document and entered in the table's build id: bump it when `encode` writes another shape.
FORMAT = 1
MAX_LABEL_CHARACTERS = 255
MAX_RELEASE_CHARACTERS = 64
MAX_TERM_ID_CHARACTERS = 32

_TERM_ID = re.compile(r'[A-Za-z][A-Za-z0-9_]*:[A-Za-z0-9_]+')
# The Unicode categories no label holds: Cc is the C0 controls, DEL and the C1 controls; Zl and Zp are U+2028
# and U+2029.
_REFUSED_LABEL_CATEGORIES = frozenset({'Cc', 'Zl', 'Zp'})
_DOCUMENT_KEYS = frozenset({'format', 'release', 'terms', 'merged_into'})
_TERM_KEYS = frozenset({'label', 'obsolete', 'replaced_by'})


class TableError(ValueError):
    """A term table breaks one of its rules, or a document is not an encoded table."""


@dataclasses.dataclass(frozen=True)
class Term:
    """What the release states about one term.

    Attributes:
        label: The term's label, as the release states it.
        obsolete: Whether the release marks the term obsolete.
        replaced_by: For an obsolete term for which the release names exactly one replacement, that term's id.
            A term for which the release names several has none, as has one for which it names none.
    """

    label: str
    obsolete: bool = False
    replaced_by: str | None = None


@dataclasses.dataclass(frozen=True)
class Table:
    """The terms of one release, and the alternative ids the ontology has merged into them.

    A release may keep a merged term as an obsolete term of its own and also list its id as an alternative id
    of the term it was merged into. Such an id stands for its own term: its label, that it is obsolete, and
    the replacement the release names for it where it names exactly one. `merged_into` decides what an id
    stands for only where the id is no term, and is never read as a replacement.

    Attributes:
        release: The release's own name for itself, such as `2026-09-01`.
        terms: Every term of the release, obsolete ones included, by its id.
        merged_into: The id of the term each alternative id was merged into, by the alternative id.

    Raises:
        TableError: The release name is blank or too long, the table holds no term, an id is not a CURIE of
            the contract's form, a label is blank, too long or holds a control character or a line or
            paragraph separator, an alternative id is merged into itself or into no term of the table or is
            also a current term, or a replacement is stated for a term that is not obsolete, names no term of
            the table, or names the term it replaces.
    """

    release: str
    terms: Mapping[str, Term]
    merged_into: Mapping[str, str]

    def __post_init__(self) -> None:
        if not self.release.strip() or len(self.release) > MAX_RELEASE_CHARACTERS:
            raise TableError(
                f'the release name {self.release!r} is blank or longer than {MAX_RELEASE_CHARACTERS} characters'
            )
        if not self.terms:
            raise TableError('the table holds no term')
        for alternative_id, term_id in self.merged_into.items():
            self._require_merge(alternative_id, term_id)
        for term_id, term in self.terms.items():
            _require_term_id(term_id)
            _require_label(term_id, term.label)
            if term.replaced_by is not None:
                self._require_replacement(term_id, term.obsolete, term.replaced_by)

    def _require_merge(self, alternative_id: str, term_id: str) -> None:
        _require_term_id(alternative_id)
        if alternative_id == term_id:
            raise TableError(f'{alternative_id} is an alternative id of itself')
        if term_id not in self.terms:
            raise TableError(f'{alternative_id} is merged into {term_id}, which is no term of the table')
        own = self.terms.get(alternative_id)
        if own is not None and not own.obsolete:
            raise TableError(f'{alternative_id} is a current term and also an alternative id of {term_id}')

    def _require_replacement(self, term_id: str, obsolete: bool, replaced_by: str) -> None:
        if not obsolete:
            raise TableError(f'{term_id}: replaced by {replaced_by} without being obsolete')
        if replaced_by not in self.terms:
            raise TableError(f'{term_id}: replaced by {replaced_by}, which is no term of the table')
        if replaced_by == term_id:
            raise TableError(f'{term_id}: replaced by {replaced_by}, which is the term itself')

    def term(self, term_id: str) -> Term | None:
        """The term an id stands for: the term of that id, or else the term an alternative id was merged into.

        Returns:
            The term, or `None` for an id the release does not know.
        """
        own = self.terms.get(term_id)
        if own is not None:
            return own
        merged_into = self.merged_into.get(term_id)
        return None if merged_into is None else self.terms[merged_into]


def is_term_id(term_id: str) -> bool:
    """Whether `term_id` is a term id of the contract's form, in a table or as a registry records one."""
    return len(term_id) <= MAX_TERM_ID_CHARACTERS and _TERM_ID.fullmatch(term_id) is not None


def _require_term_id(term_id: str) -> None:
    if not is_term_id(term_id):
        raise TableError(
            f'{term_id!r} is no term id: a prefix that starts with a letter, a colon and a local id, each of '
            f'[A-Za-z0-9_], at most {MAX_TERM_ID_CHARACTERS} characters in all'
        )


def _require_label(term_id: str, label: str) -> None:
    if not label.strip() or len(label) > MAX_LABEL_CHARACTERS:
        raise TableError(f'{term_id}: its label is blank or longer than {MAX_LABEL_CHARACTERS} characters')
    if any(unicodedata.category(char) in _REFUSED_LABEL_CATEGORIES for char in label):
        raise TableError(f'{term_id}: its label holds a control character or a line or paragraph separator')


def encode(table: Table) -> bytes:
    """The table as a document: the same bytes for equal tables, in whatever order each was filled."""
    document = {
        'format': FORMAT,
        'release': table.release,
        'terms': {term_id: _encoded_term(term) for term_id, term in table.terms.items()},
        'merged_into': dict(table.merged_into),
    }
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')


def _encoded_term(term: Term) -> dict[str, object]:
    encoded: dict[str, object] = {'label': term.label}
    if term.obsolete:
        encoded['obsolete'] = True
    if term.replaced_by is not None:
        encoded['replaced_by'] = term.replaced_by
    return encoded


def decode(data: bytes) -> Table:
    """The table a document encodes.

    Raises:
        TableError: The bytes are not a document of this format, an object gives a key twice, or the table
            breaks one of its rules.
    """
    try:
        document = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_keys)
    except TableError:
        raise
    # ValueError covers UnicodeDecodeError, JSONDecodeError and an integer past the int-string conversion limit.
    except (ValueError, RecursionError) as e:
        raise TableError(f'the document is not JSON in UTF-8: {e}') from e
    stated = document.get('format') if isinstance(document, dict) else None
    if type(stated) is not int or stated != FORMAT:
        raise TableError(f'the document is not a term table of format {FORMAT}')
    fields = _object(document, 'the document', _DOCUMENT_KEYS)
    return Table(
        release=_string(fields['release'], 'release'),
        terms={
            term_id: _decoded_term(term, f'terms.{term_id}')
            for term_id, term in _object(fields['terms'], 'terms').items()
        },
        merged_into={
            alternative_id: _string(term_id, f'merged_into.{alternative_id}')
            for alternative_id, term_id in _object(fields['merged_into'], 'merged_into').items()
        },
    )


def _decoded_term(value: object, where: str) -> Term:
    term = _object(value, where)
    if 'label' not in term or not term.keys() <= _TERM_KEYS:
        raise TableError(f'{where} must hold a label and at most the keys {sorted(_TERM_KEYS)}, got {sorted(term)}')
    obsolete = term.get('obsolete', False)
    if not isinstance(obsolete, bool):
        raise TableError(f'{where}.obsolete must be true or false, got {type(obsolete).__name__}')
    return Term(
        label=_string(term['label'], f'{where}.label'),
        obsolete=obsolete,
        replaced_by=_string(term['replaced_by'], f'{where}.replaced_by') if 'replaced_by' in term else None,
    )


def _unique_keys(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    seen: set[str] = set()
    for key, _ in pairs:
        if key in seen:
            raise TableError(f'an object gives the key {key!r} twice')
        seen.add(key)
    return dict(pairs)


def _object(value: object, where: str, keys: frozenset[str] | None = None) -> dict[str, object]:
    """`value` as a JSON object, holding exactly `keys` where they are given."""
    if not isinstance(value, dict):
        raise TableError(f'{where} must be a JSON object, got {type(value).__name__}')
    if keys is not None and value.keys() != keys:
        raise TableError(f'{where} must hold exactly the keys {sorted(keys)}, got {sorted(value)}')
    return value


def _string(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise TableError(f'{where} must be a string, got {type(value).__name__}')
    return value
