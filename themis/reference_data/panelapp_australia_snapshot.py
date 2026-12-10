"""The names of a PanelApp Australia snapshot: its objects in the resources bucket, and its files in the guest.

Three programs meet in these names, and each takes them from this module. The gene-disease refresh job writes a
snapshot under them (`themis/services/evidence/gene_disease/refresh/panelapp_australia`). The sandbox worker finds
the snapshots by them and serves one to a session (`themis/services/sandbox_worker/panelapp_australia.py`). The
guest's SQL helper finds the served files by their guest paths and gives each table a view of the table's name
(`themis/services/sandbox_worker/guest/sql.py`).

In the bucket a snapshot is three objects under a prefix of its own, `panelapp-australia/<stamp>/`: one Parquet
file for each table, and `manifest.json`, which the job writes last, so a prefix without a manifest is not a
snapshot. `<stamp>` is the UTC second by which the crawl's last request had finished, written like
`2026-11-16T014200Z`. In the guest the three files lie in one directory under the same file names, and no guest
path holds a stamp.
"""

from __future__ import annotations

import datetime

# The snapshots' directory in the resources bucket, and the name of the snapshot's directory in the guest.
DATASET = 'panelapp-australia'
PANELS = 'panels'
ENTRIES = 'entries'
# The tables of a snapshot, in the order the job writes their files.
TABLES = (PANELS, ENTRIES)
MANIFEST_FILE_NAME = 'manifest.json'
# The directory the three files have in the guest, which is the sandbox worker's directory for the reference
# data of this name (`reference_data.GUEST_ROOT` in the worker).
GUEST_DIRECTORY = f'/reference/{DATASET}'
# PanelApp's confidence levels, as an entry's `confidence_level` holds them, from its highest to its lowest: `3` is
# green, `2` amber, `1` red, and `0` what PanelApp words "No list". The job refuses an entry with any other level,
# so the snapshot that it writes holds none.
CONFIDENCE_LEVELS = ('3', '2', '1', '0')
# What every snapshot's object name starts with.
OBJECTS_PREFIX = f'{DATASET}/'
# Matches the manifest of every snapshot and no other object, in the pattern language of Cloud Storage's listing,
# where `*` stands for characters other than `/`.
MANIFESTS_GLOB = f'{OBJECTS_PREFIX}*/{MANIFEST_FILE_NAME}'

_STAMP_FORMAT = '%Y-%m-%dT%H%M%SZ'
_STAMP_EXAMPLE = '2026-11-16T014200Z'


def table_file_name(table: str) -> str:
    """The name of the Parquet file of `table`, one of `TABLES`, in the bucket and in the guest."""
    return f'{table}.parquet'


def file_names() -> tuple[str, ...]:
    """The names of a snapshot's three files: each table's file, then the manifest."""
    return (*(table_file_name(table) for table in TABLES), MANIFEST_FILE_NAME)


def stamp(taken: datetime.datetime) -> str:
    """The stamp of a snapshot taken at `taken`.

    Raises:
        ValueError: `taken` is not a whole second in UTC.
    """
    if taken.utcoffset() != datetime.timedelta(0) or taken.microsecond:
        raise ValueError(f'a snapshot is stamped with a whole second in UTC, not {taken.isoformat()}')
    return taken.strftime(_STAMP_FORMAT)


def parse_stamp(text: str) -> datetime.datetime:
    """The UTC second that `text` is the stamp of.

    Raises:
        ValueError: `text` is not a stamp as `stamp` writes one.
    """
    try:
        taken = datetime.datetime.strptime(text, _STAMP_FORMAT).replace(tzinfo=datetime.UTC)
    except ValueError as error:
        raise ValueError(_not_a_stamp(text)) from error
    # The parser also reads a field without its leading zero, which `stamp` never writes.
    if stamp(taken) != text:
        raise ValueError(_not_a_stamp(text))
    return taken


def prefix(snapshot_stamp: str) -> str:
    """The prefix of the three objects of the snapshot stamped `snapshot_stamp`, without a slash at its end."""
    return f'{OBJECTS_PREFIX}{snapshot_stamp}'


def object_name(snapshot_stamp: str, file_name: str) -> str:
    """The object name of the file `file_name` of the snapshot stamped `snapshot_stamp`."""
    return f'{prefix(snapshot_stamp)}/{file_name}'


def stamp_of_manifest(manifest_object: str) -> str:
    """The stamp in the object name of a snapshot's manifest, as `MANIFESTS_GLOB` matches one.

    Raises:
        ValueError: `manifest_object` is not `panelapp-australia/<stamp>/manifest.json` with a stamp that
            `parse_stamp` reads.
    """
    parts = manifest_object.split('/')
    if len(parts) != 3 or parts[0] != DATASET or parts[2] != MANIFEST_FILE_NAME:
        raise ValueError(
            f'{manifest_object!r} is not the name of the manifest of a snapshot, '
            f'{object_name("<stamp>", MANIFEST_FILE_NAME)}'
        )
    parse_stamp(parts[1])
    return parts[1]


def guest_path(file_name: str) -> str:
    """The guest path of the file `file_name` of the snapshot a session reads."""
    return f'{GUEST_DIRECTORY}/{file_name}'


def _not_a_stamp(text: str) -> str:
    return f'{text!r} is not the stamp of a snapshot, a UTC second written like {_STAMP_EXAMPLE}'
