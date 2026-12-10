"""Derive a phenotype term table from one release of an ontology in OBO format.

The reference build runs `derive` over the mirrored release file and stores the encoded table
(`tools/resources/build.py`). Of the file, `derive` reads the header's `data-version` and, in each `[Term]`
stanza, `id`, `name`, `alt_id`, `is_obsolete` and `replaced_by`. Every other tag is passed over, as are the
`[Typedef]` and `[Instance]` stanzas. Ids and labels are taken as the release states them.

A table states a replacement only where the release names exactly one. The format lets a term carry several
`replaced_by` lines, and a term that names several terms has no replacement in the table, as has a term that
names none. An alternative id is never read as a replacement.

A line ends with a line feed, or with a carriage return and a line feed. A file is refused wherever reading it
would take a guess: a carriage return anywhere else, a line that is neither a stanza header nor `tag: value`, a
stanza of a kind the format does not define, a line continued with a trailing backslash, a term without exactly
one id and one name, and a name holding an unescaped `!` or `{`, which the format reads as the start of a
comment or of trailing qualifiers. It is refused as well where it contradicts itself: a `replaced_by`
on a term that is not obsolete or naming no term of the file, and whatever else no table holds
(`phenotype_terms.Table`).
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
from collections.abc import Iterator

from themis.family_data import phenotype_terms

# Enters the table's build id: bump it when `derive` would make another table of the same file.
DERIVATION = 1

# The format's whitespace. Any other, such as a form feed or a no-break space, stays in the value it is found in.
_WHITESPACE = ' \t'
_STANZA = re.compile(r'\[(?P<kind>[^\]]*)\]')
_CLAUSE = re.compile(r'(?P<tag>[^\s:!]+):[ \t]*(?P<value>.*)')
_TERM = 'Term'
# The stanzas OBO 1.4 defines.
_KINDS = frozenset({_TERM, 'Typedef', 'Instance'})
# OBO 1.4 §2.2.2 with the bracket escapes of OBO 1.2, each standing for itself, and the three letters that do not.
_ESCAPES = {char: char for char in ':"!\\,()[]{}'} | {'n': '\n', 'W': ' ', 't': '\t'}
_FLAGS = {'true': True, 'false': False}


class OntologyError(ValueError):
    """The file is not OBO that `derive` reads with certainty, or it contradicts itself."""


@dataclasses.dataclass(frozen=True)
class _Clause:
    line: int
    tag: str
    value: str

    @property
    def plain(self) -> str:
        """The value of a clause whose values hold no escapes, without its trailing comment."""
        return self.value.split('!', 1)[0].strip(_WHITESPACE)


@dataclasses.dataclass(frozen=True)
class _Frame:
    """The header (`kind` is None) or one stanza, with its clauses in the file's order."""

    line: int
    kind: str | None
    clauses: tuple[_Clause, ...]

    def tagged(self, tag: str) -> list[_Clause]:
        return [clause for clause in self.clauses if clause.tag == tag]


@dataclasses.dataclass(frozen=True)
class _Stated:
    """What one `[Term]` stanza states, before the stanzas are checked against each other."""

    where: str
    term_id: str
    label: str
    obsolete: bool
    # Each id a `replaced_by` line names, once, in the stanza's order.
    replaced_by: tuple[str, ...]
    alternative_ids: tuple[str, ...]


def _lines(path: pathlib.Path) -> Iterator[tuple[int, str]]:
    """Each line of the file with its number, without the line feed or the carriage return and line feed that ends it.

    Raises:
        OntologyError: A carriage return stands anywhere but before a line feed.
    """
    # newline='\n': only a line feed ends a line, so a lone carriage return never splits one unseen.
    with path.open(encoding='utf-8', newline='\n') as handle:
        for number, raw in enumerate(handle, start=1):
            line = raw.removesuffix('\n')
            if line != raw:
                line = line.removesuffix('\r')
            if '\r' in line:
                raise OntologyError(f'{path.name}:{number}: a carriage return that is not followed by a line feed')
            yield number, line


def _frames(path: pathlib.Path) -> Iterator[_Frame]:
    kind: str | None = None
    start = 1
    clauses: list[_Clause] = []
    for number, raw in _lines(path):
        line = raw.strip(_WHITESPACE)
        if not line or line.startswith('!'):
            continue
        if (len(line) - len(line.rstrip('\\'))) % 2:
            raise OntologyError(f'{path.name}:{number}: the line is continued with a trailing backslash')
        if (stanza := _STANZA.fullmatch(line)) is not None:
            if stanza['kind'] not in _KINDS:
                raise OntologyError(
                    f'{path.name}:{number}: a stanza of kind {stanza["kind"]!r}; the format has {sorted(_KINDS)}'
                )
            yield _Frame(start, kind, tuple(clauses))
            kind, start, clauses = stanza['kind'], number, []
            continue
        clause = _CLAUSE.fullmatch(line)
        if clause is None:
            raise OntologyError(f'{path.name}:{number}: neither a stanza header nor a `tag: value` line')
        clauses.append(_Clause(number, clause['tag'], clause['value']))
    yield _Frame(start, kind, tuple(clauses))


def _unescaped(clause: _Clause, where: str) -> str:
    """The text of an unquoted value, its escapes resolved.

    Raises:
        OntologyError: The value holds an escape the format does not define, or an unescaped `!` or `{`.
    """
    text: list[str] = []
    chars = iter(clause.value)
    for char in chars:
        if char in '!{':
            raise OntologyError(
                f'{where}: line {clause.line} holds an unescaped {char!r}, which starts a comment or qualifiers'
            )
        if char != '\\':
            text.append(char)
            continue
        escaped = next(chars, '')
        if escaped not in _ESCAPES:
            raise OntologyError(f'{where}: line {clause.line} holds the unknown escape \\{escaped}')
        text.append(_ESCAPES[escaped])
    # A space is all that is trimmed: an escaped newline or tab at either end stays, for the table to refuse.
    return ''.join(text).strip(' ')


def _one(frame: _Frame, tag: str, where: str) -> _Clause:
    clauses = frame.tagged(tag)
    if len(clauses) != 1:
        raise OntologyError(f'{where}: states {len(clauses)} `{tag}` lines; a term states one')
    return clauses[0]


def _obsolete(frame: _Frame, where: str) -> bool:
    if not frame.tagged('is_obsolete'):
        return False
    flag = _one(frame, 'is_obsolete', where).plain
    if flag not in _FLAGS:
        raise OntologyError(f'{where}: `is_obsolete` is {flag!r}, neither true nor false')
    return _FLAGS[flag]


def _stated(frame: _Frame, source: str) -> _Stated:
    term_id = _one(frame, 'id', f'{source}:{frame.line}: the term').plain
    where = f'{source}:{frame.line}: {term_id}'
    return _Stated(
        where=where,
        term_id=term_id,
        label=_unescaped(_one(frame, 'name', where), where),
        obsolete=_obsolete(frame, where),
        replaced_by=tuple(dict.fromkeys(clause.plain for clause in frame.tagged('replaced_by'))),
        alternative_ids=tuple(clause.plain for clause in frame.tagged('alt_id')),
    )


def _require_release(header: _Frame, data_version: str, source: str) -> None:
    stated = [clause.plain for clause in header.tagged('data-version')]
    if len(stated) != 1:
        raise OntologyError(f'{source}: the header states {len(stated)} `data-version` lines; a release states one')
    if stated[0] != data_version:
        raise OntologyError(f'{source}: the header states `data-version: {stated[0]}`, not {data_version}')


def _terms(frames: Iterator[_Frame], source: str) -> dict[str, _Stated]:
    """What every `[Term]` stanza states, by the term's id."""
    stated: dict[str, _Stated] = {}
    for frame in frames:
        if frame.kind != _TERM:
            continue
        term = _stated(frame, source)
        if term.term_id in stated:
            raise OntologyError(f'{term.where} is a term twice')
        stated[term.term_id] = term
    return stated


def _require_replacements(stated: dict[str, _Stated]) -> None:
    for term in stated.values():
        if term.replaced_by and not term.obsolete:
            raise OntologyError(f'{term.where}: states `replaced_by` without being obsolete')
        for replacement_id in term.replaced_by:
            if replacement_id not in stated:
                raise OntologyError(f'{term.where}: replaced by {replacement_id!r}, which is no term of the file')


def _merged_into(stated: dict[str, _Stated]) -> dict[str, str]:
    merged_into: dict[str, str] = {}
    for term in stated.values():
        for alternative_id in term.alternative_ids:
            if alternative_id in merged_into:
                raise OntologyError(
                    f'{term.where}: {alternative_id} is claimed as an alternative id twice, by '
                    f'{merged_into[alternative_id]} and by {term.term_id}'
                )
            merged_into[alternative_id] = term.term_id
    return merged_into


def derive(path: pathlib.Path, *, release: str, data_version: str) -> phenotype_terms.Table:
    """The term table of the release in `path`.

    Args:
        path: The release's file, OBO in UTF-8.
        release: The release's own name for itself, which the table states.
        data_version: What the file's header states as `data-version` for this ontology at this release, such
            as `hp/releases/2026-09-01`.

    Raises:
        OntologyError: The file is not OBO this module reads with certainty, its header states another
            `data-version`, two terms share an id, an alternative id is claimed twice, or a `replaced_by` is
            on a term that is not obsolete or names no term of the file.
        phenotype_terms.TableError: What the file states breaks a rule of the table.
        UnicodeDecodeError: The file is not UTF-8.
        OSError: The file cannot be read.
    """
    frames = _frames(path)
    _require_release(next(frames), data_version, path.name)
    stated = _terms(frames, path.name)
    _require_replacements(stated)
    terms = {
        term.term_id: phenotype_terms.Term(
            label=term.label,
            obsolete=term.obsolete,
            replaced_by=term.replaced_by[0] if len(term.replaced_by) == 1 else None,
        )
        for term in stated.values()
    }
    return phenotype_terms.Table(release=release, terms=terms, merged_into=_merged_into(stated))
