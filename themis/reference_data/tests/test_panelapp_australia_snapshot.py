"""The names of a PanelApp Australia snapshot: the stamp's form, and what names an object or a file of one."""

from __future__ import annotations

import datetime

import pytest

from themis.reference_data import panelapp_australia_snapshot

_TAKEN = datetime.datetime(2026, 11, 16, 1, 42, tzinfo=datetime.UTC)


def test_a_stamp_is_read_back_as_the_second_it_was_written_for() -> None:
    stamp = panelapp_australia_snapshot.stamp(_TAKEN)
    assert stamp == '2026-11-16T014200Z'
    assert panelapp_australia_snapshot.parse_stamp(stamp) == _TAKEN


def test_stamps_sort_as_their_seconds_do() -> None:
    seconds = [_TAKEN + datetime.timedelta(seconds=step * 9_999_991) for step in range(-40, 40)]
    stamps = [panelapp_australia_snapshot.stamp(second) for second in seconds]
    assert sorted(stamps) == stamps


@pytest.mark.parametrize(
    'taken',
    [
        _TAKEN.replace(microsecond=1),
        _TAKEN.astimezone(datetime.timezone(datetime.timedelta(hours=10))),
        _TAKEN.replace(tzinfo=None),
    ],
    ids=['a part of a second', 'another zone', 'no zone'],
)
def test_only_a_whole_second_in_utc_is_stamped(taken: datetime.datetime) -> None:
    with pytest.raises(ValueError, match='whole second in UTC'):
        panelapp_australia_snapshot.stamp(taken)


@pytest.mark.parametrize(
    'text',
    [
        '',
        '2026-11-16',
        '2026-11-16T01:42:00Z',
        '2026-11-16T014200',
        '2026-11-16T014200+0000',
        '2026-11-6T014200Z',
        '2026-11-16T14200Z',
        '2026-13-16T014200Z',
        '2026-11-16T014200Z ',
        '..',
    ],
    ids=repr,
)
def test_a_text_in_another_form_is_no_stamp(text: str) -> None:
    with pytest.raises(ValueError, match='is not the stamp of a snapshot'):
        panelapp_australia_snapshot.parse_stamp(text)


def test_every_object_of_a_snapshot_lies_under_its_prefix_and_the_listing_finds_its_manifest() -> None:
    stamp = panelapp_australia_snapshot.stamp(_TAKEN)
    names = [
        panelapp_australia_snapshot.object_name(stamp, file_name)
        for file_name in panelapp_australia_snapshot.file_names()
    ]
    assert len(set(names)) == len(panelapp_australia_snapshot.TABLES) + 1
    assert all(name.startswith(f'{panelapp_australia_snapshot.prefix(stamp)}/') for name in names)
    assert all(name.startswith(panelapp_australia_snapshot.OBJECTS_PREFIX) for name in names)
    # The pattern's one `*` stands for the stamp, so it matches the manifest's name and no other of the three.
    manifest = panelapp_australia_snapshot.MANIFESTS_GLOB.replace('*', stamp)
    assert manifest == names[-1]
    assert panelapp_australia_snapshot.stamp_of_manifest(manifest) == stamp


@pytest.mark.parametrize(
    'name',
    [
        'panelapp-australia/manifest.json',
        'panelapp-australia/2026-11-16T014200Z/panels.parquet',
        'panelapp-australia/2026-11-16T014200Z/part/manifest.json',
        'panelapp-australia/latest/manifest.json',
        'panelapp-australia//manifest.json',
        'gene-disease/2026-11-16T014200Z/manifest.json',
    ],
)
def test_no_other_name_is_read_as_a_snapshots_manifest(name: str) -> None:
    with pytest.raises(ValueError, match='snapshot'):
        panelapp_australia_snapshot.stamp_of_manifest(name)
