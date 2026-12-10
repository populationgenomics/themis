"""The two tables of a PanelApp Australia snapshot and the PanelApp records their rows come from.

``PANELS`` has one row per panel and ``ENTRIES`` one row per entry of a panel. The fields are
PanelApp's, under PanelApp's names and nesting, with the values as its API sends them:
``confidence_level`` is the string ``"3"`` and a timestamp is the text PanelApp wrote. Each field is
declared once, with its type and whether PanelApp may send null for it. An entry's ``confidence_level``
is one of ``panelapp_australia_snapshot.CONFIDENCE_LEVELS``.

A snapshot holds the panels whose status is in ``KEPT_STATUSES`` and which have no child panels. A
panel with child panels is a super-panel, and its child panels are in the snapshot as panels of
their own. ``belongs_in_snapshot`` is that rule, for the panel list and for a panel's detail.

An entry is a gene, an STR or a region, and each kind sends its own set of fields. ``ENTRIES`` has
the union of the three as columns, so a column that a kind does not send is NULL on that kind's
rows. ``evaluations`` holds a gene entry's reviews: NULL when they are unknown, an empty list when
PanelApp has none.

``read_panel`` and ``read_reviews`` check PanelApp's records against these declarations. A record
with an undeclared field, without a declared one, with a value of another type, or with a confidence
level outside the four raises, and the message gives the panel, the entry and the field.
``publish.write_parquet`` checks each row against its table's columns before DuckDB reads it.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Mapping, Sequence
from typing import cast

from themis.reference_data import panelapp_australia_snapshot
from themis.services.evidence.gene_disease.refresh.panelapp_australia import declared


class EntryKind(enum.Enum):
    """A kind of panel entry; the value is the key of that kind's list in PanelApp's panel detail."""

    GENE = 'genes'
    STR = 'strs'
    REGION = 'regions'

    @property
    def label(self) -> str:
        """The kind as an error message calls it."""
        return {EntryKind.GENE: 'gene', EntryKind.STR: 'STR', EntryKind.REGION: 'region'}[self]


@dataclasses.dataclass(frozen=True)
class Table:
    """One Parquet file of the snapshot.

    Attributes:
        name: The file's name without its extension.
        columns: The columns in order. ``nullable`` says whether a row may hold NULL there, and
            ``publish.write_parquet`` refuses a row that differs from them.
    """

    name: str
    columns: tuple[declared.Field, ...]


@dataclasses.dataclass(frozen=True)
class Panel:
    """A panel as PanelApp's panel detail describes it, checked against the declarations.

    Attributes:
        id: PanelApp's panel id.
        name: The panel's name.
        version: The panel's version at the crawl.
        row: The panel's row of ``PANELS``.
        entries: The panel's entries by kind, in PanelApp's order, as PanelApp sent them.
    """

    id: int
    name: str
    version: str
    row: dict[str, object]
    entries: dict[EntryKind, list[dict[str, object]]]

    def place(self, kind: EntryKind, entry: Mapping[str, object]) -> str:
        """Where ``entry`` sits, for an error message: the panel and the entry's name."""
        return f'PanelApp panel {self.id} ({self.name}), {kind.label} entry {entry["entity_name"]}'


# The statuses of the panels PanelApp's panel list serves. A panel with any other status fails the crawl.
KEPT_STATUSES = frozenset({'public', 'promoted'})

_TEXT_LIST = declared.ListOf(declared.TEXT)
_COORDINATES = declared.ListOf(declared.INTEGER)

_PANEL_TYPE = declared.Struct(
    (
        declared.Field('name', declared.TEXT),
        declared.Field('slug', declared.TEXT),
        declared.Field('description', declared.TEXT),
    )
)
_PANEL_STATS = declared.Struct(
    (
        declared.Field('number_of_genes', declared.INTEGER),
        declared.Field('number_of_strs', declared.INTEGER),
        declared.Field('number_of_regions', declared.INTEGER),
    )
)
_PANEL_FIELDS = (
    declared.Field('id', declared.INTEGER),
    declared.Field('hash_id', declared.TEXT, nullable=True),
    declared.Field('name', declared.TEXT),
    declared.Field('disease_group', declared.TEXT),
    declared.Field('disease_sub_group', declared.TEXT),
    declared.Field('description', declared.TEXT),
    declared.Field('status', declared.TEXT),
    declared.Field('version', declared.TEXT),
    declared.Field('version_created', declared.TEXT),
    declared.Field('relevant_disorders', _TEXT_LIST),
    declared.Field('stats', _PANEL_STATS),
    declared.Field('types', declared.ListOf(_PANEL_TYPE)),
    declared.Field('child_panel_ids', declared.ListOf(declared.INTEGER)),
)

_ENSEMBL_GENE = declared.Struct(
    (
        declared.Field('ensembl_id', declared.TEXT),
        declared.Field('location', declared.TEXT),
    )
)
_GENE_DATA = declared.Struct(
    (
        declared.Field('hgnc_id', declared.TEXT),
        declared.Field('gene_symbol', declared.TEXT),
        declared.Field('gene_name', declared.TEXT),
        declared.Field('hgnc_symbol', declared.TEXT),
        declared.Field('hgnc_release', declared.TEXT),
        declared.Field('hgnc_date_symbol_changed', declared.TEXT, nullable=True),
        declared.Field('alias', _TEXT_LIST),
        declared.Field('alias_name', _TEXT_LIST, nullable=True),
        declared.Field('biotype', declared.TEXT, nullable=True),
        declared.Field('omim_gene', _TEXT_LIST, nullable=True),
        # Keyed by assembly ("GRch38") and then by Ensembl release ("115"): both are data, and a
        # release that PanelApp adds is a key the map already has room for.
        declared.Field('ensembl_genes', declared.MapOf(declared.MapOf(_ENSEMBL_GENE))),
    )
)

_COMMENT = declared.Struct(
    (
        declared.Field('created', declared.TEXT),
        declared.Field('comment', declared.TEXT),
        declared.Field('user_name', declared.TEXT),
    )
)
_EVALUATION = declared.Struct(
    (
        declared.Field('created', declared.TEXT),
        declared.Field('rating', declared.TEXT),
        declared.Field('mode_of_pathogenicity', declared.TEXT, nullable=True),
        declared.Field('publications', _TEXT_LIST, nullable=True),
        declared.Field('phenotypes', _TEXT_LIST, nullable=True),
        declared.Field('moi', declared.TEXT, nullable=True),
        declared.Field('current_diagnostic', declared.BOOLEAN),
        declared.Field('clinically_relevant', declared.BOOLEAN, nullable=True),
        declared.Field('comments', declared.ListOf(_COMMENT)),
    )
)

_EVERY_KIND = frozenset(EntryKind)
_GENE = frozenset({EntryKind.GENE})
_STR = frozenset({EntryKind.STR})
_REGION = frozenset({EntryKind.REGION})

# Each field of an entry, with the kinds of entry that send it. `nullable` is what PanelApp may send
# on those kinds: a region has `gene_data` and `grch37_coordinates` null, a gene and an STR do not.
_ENTRY_FIELDS: tuple[tuple[declared.Field, frozenset[EntryKind]], ...] = (
    (declared.Field('entity_type', declared.TEXT), _EVERY_KIND),
    (declared.Field('entity_name', declared.TEXT), _EVERY_KIND),
    (declared.Field('confidence_level', declared.TEXT), _EVERY_KIND),
    (declared.Field('mode_of_inheritance', declared.TEXT), _EVERY_KIND),
    (declared.Field('mode_of_pathogenicity', declared.TEXT, nullable=True), _GENE | _REGION),
    (declared.Field('penetrance', declared.TEXT, nullable=True), _EVERY_KIND),
    (declared.Field('phenotypes', _TEXT_LIST), _EVERY_KIND),
    (declared.Field('publications', _TEXT_LIST), _EVERY_KIND),
    (declared.Field('evidence', _TEXT_LIST), _EVERY_KIND),
    (declared.Field('tags', _TEXT_LIST), _EVERY_KIND),
    (declared.Field('transcript', _TEXT_LIST, nullable=True), _GENE),
    (declared.Field('gene_data', _GENE_DATA, nullable=True), _EVERY_KIND),
    (declared.Field('chromosome', declared.TEXT), _STR | _REGION),
    (declared.Field('grch37_coordinates', _COORDINATES, nullable=True), _STR | _REGION),
    (declared.Field('grch38_coordinates', _COORDINATES), _STR | _REGION),
    (declared.Field('repeated_sequence', declared.TEXT), _STR),
    (declared.Field('normal_repeats', declared.INTEGER), _STR),
    (declared.Field('pathogenic_repeats', declared.INTEGER), _STR),
    (declared.Field('verbose_name', declared.TEXT, nullable=True), _REGION),
    (declared.Field('type_of_variants', declared.TEXT), _REGION),
    (declared.Field('required_overlap_percentage', declared.INTEGER), _REGION),
    (declared.Field('haploinsufficiency_score', declared.TEXT, nullable=True), _REGION),
    (declared.Field('triplosensitivity_score', declared.TEXT, nullable=True), _REGION),
)

PANELS = Table(panelapp_australia_snapshot.PANELS, _PANEL_FIELDS)
ENTRIES = Table(
    panelapp_australia_snapshot.ENTRIES,
    (
        declared.Field('panel_id', declared.INTEGER),
        declared.Field('panel_name', declared.TEXT),
        declared.Field('panel_version', declared.TEXT),
        *(
            dataclasses.replace(field, nullable=field.nullable or kinds != _EVERY_KIND)
            for field, kinds in _ENTRY_FIELDS
        ),
        declared.Field('evaluations', declared.ListOf(_EVALUATION), nullable=True),
    ),
)


def belongs_in_snapshot(status: str, child_panel_ids: Sequence[object], where: str) -> bool:
    """Whether a snapshot holds a panel that has this status and these child panels.

    Args:
        status: The panel's ``status``.
        child_panel_ids: The panel's ``child_panel_ids``.
        where: The panel, for an error message.

    Returns:
        False for a super-panel, which is a panel with child panels; true for any other panel.

    Raises:
        ValueError: If ``status`` is not in ``KEPT_STATUSES``.
    """
    if status not in KEPT_STATUSES:
        raise ValueError(
            f'{where} has the status {status!r}; the crawl expects one of {sorted(KEPT_STATUSES)} and has no rule '
            'for any other'
        )
    return not child_panel_ids


def read_panel(detail: object, panel_id: int) -> Panel | None:
    """Check PanelApp's detail of panel ``panel_id`` and split it into the panel and its entries.

    Args:
        detail: The decoded body of ``GET /panels/{panel_id}/``.
        panel_id: The panel that was requested.

    Returns:
        The panel, with its own fields as a row of ``PANELS`` and its entries by kind; ``None`` if
        the detail is that of a super-panel, whose entries are not checked.

    Raises:
        ValueError: If the detail is that of another panel, the panel's status is not in
            ``KEPT_STATUSES``, the panel or one of its entries differs from its declaration, or an
            entry states a confidence level outside ``panelapp_australia_snapshot.CONFIDENCE_LEVELS``;
            the message gives the panel, the entry and the field.
    """
    where = f'PanelApp panel {panel_id}'
    if not isinstance(detail, dict):
        raise ValueError(f'{where}: the panel detail is not a JSON object')
    entry_lists = {kind.value for kind in EntryKind}
    row = {name: value for name, value in detail.items() if name not in entry_lists}
    try:
        declared.check_fields(row, PANELS.columns)
    except declared.DeclarationError as e:
        raise ValueError(f'{where}: {e}') from e
    if row['id'] != panel_id:
        raise ValueError(f'{where}: PanelApp answered with the detail of panel {row["id"]}')
    name = cast('str', row['name'])
    if not belongs_in_snapshot(
        cast('str', row['status']), cast('list[object]', row['child_panel_ids']), f'{where} ({name})'
    ):
        return None
    entries: dict[EntryKind, list[dict[str, object]]] = {}
    for kind in EntryKind:
        if kind.value not in detail:
            raise ValueError(f'{where} ({name}): field {kind.value} is missing')
        listed = detail[kind.value]
        if not isinstance(listed, list):
            raise ValueError(f'{where} ({name}): field {kind.value} is not an array')
        fields = [field for field, kinds in _ENTRY_FIELDS if kind in kinds]
        for index, entry in enumerate(listed):
            _check_entry(entry, fields, f'{where} ({name}), {kind.label} entry', index)
        entries[kind] = listed
    return Panel(id=panel_id, name=name, version=cast('str', row['version']), row=row, entries=entries)


def read_reviews(results: list[object], place: str) -> list[dict[str, object]]:
    """Check the reviews PanelApp returned for one gene entry.

    Args:
        results: The ``results`` of the entry's evaluations endpoint, across its pages.
        place: The panel and the entry, for an error message.

    Returns:
        The reviews as PanelApp sent them, in PanelApp's order.

    Raises:
        ValueError: If a review or one of its comments differs from its declaration.
    """
    reviews: list[dict[str, object]] = []
    for index, review in enumerate(results):
        path = f'evaluations[{index}]'
        try:
            declared.check(review, _EVALUATION, path)
        except declared.DeclarationError as e:
            raise ValueError(f'{place}: {e}') from e
        reviews.append(cast('dict[str, object]', review))
    return reviews


def entry_row(
    panel: Panel, entry: Mapping[str, object], evaluations: list[dict[str, object]] | None
) -> dict[str, object]:
    """The row of ``ENTRIES`` for one entry of ``panel``.

    Args:
        panel: The panel the entry is on.
        entry: The entry as ``read_panel`` returned it.
        evaluations: The entry's reviews; ``None`` when they are unknown, as they are for every STR
            and region entry.
    """
    return {
        'panel_id': panel.id,
        'panel_name': panel.name,
        'panel_version': panel.version,
        **{field.name: entry.get(field.name) for field, _kinds in _ENTRY_FIELDS},
        'evaluations': evaluations,
    }


def _check_entry(entry: object, fields: list[declared.Field], where: str, index: int) -> None:
    if not isinstance(entry, dict):
        raise ValueError(f'{where} at index {index}: the entry is not a JSON object')
    name = entry.get('entity_name')
    place = f'{where} {name}' if isinstance(name, str) else f'{where} at index {index}'
    try:
        declared.check_fields(entry, fields)
    except declared.DeclarationError as e:
        raise ValueError(f'{place}: {e}') from e
    level = entry['confidence_level']
    if level not in panelapp_australia_snapshot.CONFIDENCE_LEVELS:
        levels = ', '.join(panelapp_australia_snapshot.CONFIDENCE_LEVELS)
        raise ValueError(f"{place}: field confidence_level is {level!r} where PanelApp's levels are {levels}")
