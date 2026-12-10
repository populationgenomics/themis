"""HGNC: the symbol HGNC approves for an HGNC id, the symbols it approved for the gene before, and the gene's record.

The complete set (tab-separated, one row per gene record) is parsed once from its pinned copy in the
reference bucket and indexed by HGNC id. ``lookup`` returns the approved symbol of the gene an id
names, with the gene's previous symbols, its approved name, its alias symbols and its ids in Ensembl
and UniProt. An id the set does not hold is a ``None`` result, and so is an id it holds as
withdrawn: HGNC approves no symbol under either.

HGNC has moved symbols between genes, so one gene's previous symbol can be another gene's approved
symbol, or a previous symbol of another gene too. A caller that compares symbols to confirm an id
would take such a symbol as confirming the wrong gene, so the previous symbols returned are only the
ones that name no other gene in the set.

HGNC's alias symbols are symbols in use for a gene that HGNC never approved for it, and many name
several genes. They are returned as the set lists them, for a reader to recognise the gene by, and
confirm no id.

Only the id, the symbol, the name, the status, the alias and previous symbols, the Ensembl gene id
and the UniProt accessions of a row are read.
"""

from __future__ import annotations

import codecs
import collections
import csv
import dataclasses
import io
import re
from collections.abc import Callable, Mapping, Sequence

SOURCE = 'HGNC'

_HGNC_COL = 'hgnc_id'
_SYMBOL_COL = 'symbol'
_NAME_COL = 'name'
_STATUS_COL = 'status'
_ALIAS_COL = 'alias_symbol'
_PREVIOUS_COL = 'prev_symbol'
_ENSEMBL_COL = 'ensembl_gene_id'
_UNIPROT_COL = 'uniprot_ids'
# In the set's own order.
_REQUIRED_COLS = (
    _HGNC_COL,
    _SYMBOL_COL,
    _NAME_COL,
    _STATUS_COL,
    _ALIAS_COL,
    _PREVIOUS_COL,
    _ENSEMBL_COL,
    _UNIPROT_COL,
)

_APPROVED = 'Approved'
_WITHDRAWN = 'Entry Withdrawn'
_HGNC_ID = re.compile(r'HGNC:[1-9][0-9]*')
_NOT_IN_A_SYMBOL = re.compile(r'[\s,"]')
_ENSEMBL_GENE_ID = re.compile(r'ENSG[0-9]{11}')
# UniProt's published form of an accession.
_UNIPROT_ACCESSION = re.compile(r'[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2}')


@dataclasses.dataclass(frozen=True)
class ApprovedGene:
    """What the set records for one approved id.

    Attributes:
        symbol: The symbol HGNC approves for the id.
        name: The name HGNC approves for the gene.
        previous_symbols: The symbols HGNC approved for the gene earlier that name no other gene in
            the set, in the set's order.
        listed_previous_symbols: Every symbol HGNC approved for the gene earlier, in the set's order,
            those that name another gene too.
        alias_symbols: The gene's alias symbols, in the set's order.
        ensembl_gene_id: The gene's Ensembl id, or ``None`` where the set records none.
        uniprot_ids: The UniProtKB accessions of the gene's products, in the set's order.
    """

    symbol: str
    name: str
    previous_symbols: tuple[str, ...]
    listed_previous_symbols: tuple[str, ...]
    alias_symbols: tuple[str, ...]
    ensembl_gene_id: str | None
    uniprot_ids: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class HgncResult:
    """The gene HGNC names under one id.

    Attributes:
        gene_symbol: The symbol HGNC approves for the id.
        gene_name: The name HGNC approves for the gene.
        previous_symbols: The symbols HGNC approved for the gene earlier that name no other gene in
            the set; empty where there is none.
        listed_previous_symbols: Every symbol HGNC approved for the gene earlier, in the set's order,
            those that name another gene too. For a reader to recognise the gene by; it confirms no id.
        alias_symbols: The gene's alias symbols, in the set's order; empty where there is none.
        ensembl_gene_id: The gene's Ensembl id, or ``None`` where the set records none.
        uniprot_ids: The UniProtKB accessions of the gene's products, in the set's order; empty where
            the set records none.
        source: Provenance source label.
        dataset_versions: The release of the complete set the gene is read from.
        query: The looked-up HGNC id.
    """

    gene_symbol: str
    gene_name: str
    previous_symbols: tuple[str, ...]
    listed_previous_symbols: tuple[str, ...]
    alias_symbols: tuple[str, ...]
    ensembl_gene_id: str | None
    uniprot_ids: tuple[str, ...]
    source: str
    dataset_versions: tuple[str, ...]
    query: str


def _columns(header: list[str]) -> dict[str, int]:
    """Where each column read sits in a row, by its name."""
    missing = [col for col in _REQUIRED_COLS if col not in header]
    if missing:
        raise ValueError(f'HGNC complete set is missing columns {missing}')
    return {col: header.index(col) for col in _REQUIRED_COLS}


def _is_symbol(text: str) -> bool:
    """Whether the text is one symbol: not empty, and free of whitespace, commas and quotes."""
    return bool(text) and _NOT_IN_A_SYMBOL.search(text) is None


def _is_uniprot_accession(text: str) -> bool:
    return _UNIPROT_ACCESSION.fullmatch(text) is not None


def _listed(field: str, *, what: str, is_one: Callable[[str], bool], hgnc_id: str, line: int) -> tuple[str, ...]:
    """The values one multi-valued field lists, such as the symbols of a ``prev_symbol`` field, each once.

    The set writes no value as an empty field, one as the bare value, and several as one
    double-quoted field with ``|`` between them. A value the field lists twice is returned where
    the field first lists it.

    Args:
        field: The field as the row holds it.
        what: What the field lists, as an error names it, such as ``the previous symbols``.
        is_one: Whether a text is one value of the field.
        hgnc_id: The id of the row, which an error names.
        line: The line of the row, which an error names.

    Raises:
        ValueError: If the field is in none of those three forms.
    """
    if not field:
        return ()
    quoted = len(field) > 1 and field.startswith('"') and field.endswith('"')
    values = tuple((field[1:-1] if quoted else field).split('|'))
    if not all(is_one(value) for value in values) or (len(values) > 1) != quoted:
        raise ValueError(
            f'HGNC complete set line {line} lists {what} of {hgnc_id} as {field!r}: neither one value nor a quoted '
            'list with | between its values'
        )
    return tuple(dict.fromkeys(values))


@dataclasses.dataclass(frozen=True)
class _Row:
    """What one approved row states of its gene, before the previous symbols are checked against other rows."""

    symbol: str
    name: str
    listed_previous: tuple[str, ...]
    alias_symbols: tuple[str, ...]
    ensembl_gene_id: str | None
    uniprot_ids: tuple[str, ...]


def _approved_row(row: Sequence[str], at: Mapping[str, int], hgnc_id: str, line: int) -> _Row:
    """What an approved row states of its gene.

    Raises:
        ValueError: If the row's symbol is not one symbol, it has no name, its Ensembl id is not one
            Ensembl gene id, or a multi-valued field is malformed.
    """
    symbol = row[at[_SYMBOL_COL]]
    if not _is_symbol(symbol):
        raise ValueError(f'HGNC complete set line {line} approves {symbol!r} for {hgnc_id}, which is not one symbol')
    name = row[at[_NAME_COL]]
    if not name.strip():
        raise ValueError(f'HGNC complete set line {line} approves no name for {hgnc_id}')
    ensembl = row[at[_ENSEMBL_COL]]
    if ensembl and _ENSEMBL_GENE_ID.fullmatch(ensembl) is None:
        raise ValueError(
            f'HGNC complete set line {line} has Ensembl id {ensembl!r} for {hgnc_id}, not an Ensembl gene id'
        )
    return _Row(
        symbol=symbol,
        name=name,
        listed_previous=_listed(
            row[at[_PREVIOUS_COL]], what='the previous symbols', is_one=_is_symbol, hgnc_id=hgnc_id, line=line
        ),
        alias_symbols=_listed(
            row[at[_ALIAS_COL]], what='the alias symbols', is_one=_is_symbol, hgnc_id=hgnc_id, line=line
        ),
        ensembl_gene_id=ensembl or None,
        uniprot_ids=_listed(
            row[at[_UNIPROT_COL]],
            what='the UniProt accessions',
            is_one=_is_uniprot_accession,
            hgnc_id=hgnc_id,
            line=line,
        ),
    )


def _approved_genes(rows: Mapping[str, _Row]) -> dict[str, ApprovedGene]:
    """Each approved id's gene, with only the previous symbols that name no other gene in the set.

    A previous symbol is dropped where the set approves it for a gene today, which is a symbol HGNC
    moved to another gene or, rarely, the gene's own approved symbol. It is dropped from every gene
    that lists it where two or more do.

    Args:
        rows: What the row of each approved id states.
    """
    approved_today = {row.symbol for row in rows.values()}
    listing_ids = collections.Counter(previous for row in rows.values() for previous in row.listed_previous)
    return {
        hgnc_id: ApprovedGene(
            symbol=row.symbol,
            name=row.name,
            previous_symbols=tuple(
                previous
                for previous in row.listed_previous
                if previous not in approved_today and listing_ids[previous] == 1
            ),
            listed_previous_symbols=row.listed_previous,
            alias_symbols=row.alias_symbols,
            ensembl_gene_id=row.ensembl_gene_id,
            uniprot_ids=row.uniprot_ids,
        )
        for hgnc_id, row in rows.items()
    }


class HgncCompleteSet:
    """The HGNC complete set: HGNC id -> the symbol HGNC approves for it, the gene's previous ones, and its record.

    Parsed once via :meth:`from_bytes`; ``lookup`` is a synchronous in-memory query. An id HGNC
    approves no symbol under is a ``None`` result, never a fabricated symbol.

    Attributes:
        version: The release of the set, as the reference bucket names it.
    """

    def __init__(self, approved: Mapping[str, ApprovedGene], version: str) -> None:
        self._approved = approved
        self.version = version

    @classmethod
    def from_bytes(cls, data: bytes, *, version: str) -> HgncCompleteSet:
        """Parse and index the complete set (raw TSV bytes from the reference bucket).

        Args:
            data: The set's bytes.
            version: The release the bytes are. The file states none, so its reader does.

        Raises:
            ValueError: If the set starts with a byte-order mark, is empty or lacks a required
                column; if a row has more or fewer fields than the header, carries an id that is
                not an HGNC id or that an earlier row carries, or has a status that is neither
                approved nor withdrawn; if an approved row has a symbol that is not one symbol, no
                name, an Ensembl id that is not an Ensembl gene id, or a malformed list of alias
                symbols, previous symbols or UniProt accessions; or if no row is approved.
        """
        if data.startswith(codecs.BOM_UTF8):
            raise ValueError(
                'HGNC complete set starts with a UTF-8 byte-order mark; the set is read as HGNC publishes it, '
                'which is without one'
            )
        # QUOTE_NONE: every line is one row, so a stray quote cannot swallow the rows after it.
        reader = csv.reader(io.StringIO(data.decode('utf-8')), delimiter='\t', quoting=csv.QUOTE_NONE)
        header = next(reader, None)
        if header is None:
            raise ValueError('HGNC complete set is empty')
        at = _columns(header)
        rows: dict[str, _Row] = {}
        seen: set[str] = set()
        for row in reader:
            if not row:
                continue
            # A stray or a missing tab moves every later field one column over, the status among them.
            if len(row) != len(header):
                raise ValueError(
                    f'HGNC complete set line {reader.line_num} has {len(row)} fields where the header has {len(header)}'
                )
            hgnc_id = row[at[_HGNC_COL]].upper()
            if _HGNC_ID.fullmatch(hgnc_id) is None:
                raise ValueError(
                    f'HGNC complete set line {reader.line_num} has id {row[at[_HGNC_COL]]!r}, not an HGNC id'
                )
            if hgnc_id in seen:
                raise ValueError(f'HGNC complete set holds {hgnc_id} twice')
            seen.add(hgnc_id)
            status = row[at[_STATUS_COL]]
            if status == _WITHDRAWN:
                continue
            if status != _APPROVED:
                raise ValueError(
                    f'HGNC complete set line {reader.line_num} has status {status!r}, which is neither '
                    f'{_APPROVED!r} nor {_WITHDRAWN!r}'
                )
            rows[hgnc_id] = _approved_row(row, at, hgnc_id, reader.line_num)
        if not rows:
            raise ValueError(f'HGNC complete set has no row with status {_APPROVED!r}')
        return cls(_approved_genes(rows), version)

    def lookup(self, hgnc_id: str) -> HgncResult | None:
        """Return the gene HGNC names under the id, or ``None`` if it approves no symbol under it.

        Args:
            hgnc_id: HGNC id (``HGNC:nnnn``, case-insensitive).
        """
        gene = self._approved.get(hgnc_id.upper())
        if gene is None:
            return None
        return HgncResult(
            gene_symbol=gene.symbol,
            gene_name=gene.name,
            previous_symbols=gene.previous_symbols,
            listed_previous_symbols=gene.listed_previous_symbols,
            alias_symbols=gene.alias_symbols,
            ensembl_gene_id=gene.ensembl_gene_id,
            uniprot_ids=gene.uniprot_ids,
            source=SOURCE,
            dataset_versions=(self.version,),
            query=hgnc_id,
        )
