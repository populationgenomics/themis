"""A ClinVar mask file as the harness reads it: what it maps, what it records, and what it refuses without quoting."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import pathlib

import pytest

from themis.workbench.models import workbench_pb2
from tools.run_review import rounds
from tools.run_review.case_analysis import clinvar_mask_file
from tools.run_review.tests import mask_files


def test_the_entries_of_both_lists_reach_the_request_s_mask_one_to_one_and_in_order(tmp_path: pathlib.Path) -> None:
    stated = clinvar_mask_file.read(mask_files.write(tmp_path))
    assert stated.mask == mask_files.request_mask()


def test_an_entry_is_mapped_as_it_is_whatever_the_create_request_s_rules_say_of_it(tmp_path: pathlib.Path) -> None:
    """The rules are the create request's, so the reader neither repairs nor judges a chromosome or an order."""
    small = [{'chrom': '7', 'start': 1110003, 'end': 1110001}, {'chrom': '', 'start': 0, 'end': 2**32 - 1}]
    stated = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document(small, [])))
    interval = workbench_pb2.ClinVarMask.Interval
    assert list(stated.mask.small_variants) == [
        interval(chromosome='7', start=1110003, end=1110001),
        interval(chromosome='', start=0, end=2**32 - 1),
    ]
    assert list(stated.mask.structural_variants) == []


def test_what_an_attempt_records_is_the_digest_of_the_file_s_bytes_and_the_size_of_each_list(
    tmp_path: pathlib.Path,
) -> None:
    path = mask_files.write(tmp_path)
    recorded = clinvar_mask_file.read(path).recorded
    assert recorded == clinvar_mask_file.Recorded(
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(), small_variant_entries=2, structural_variant_entries=1
    )
    as_recorded = json.loads(json.dumps(dataclasses.asdict(recorded)))
    assert clinvar_mask_file.Recorded.from_json(as_recorded, 'record') == recorded


def test_two_files_that_state_one_mask_in_other_bytes_have_other_digests(tmp_path: pathlib.Path) -> None:
    first = mask_files.write(tmp_path, name='first.json')
    second = tmp_path / 'second.json'
    second.write_text(json.dumps(mask_files.document(), indent=2), 'utf-8')
    one, other = clinvar_mask_file.read(first), clinvar_mask_file.read(second)
    assert one.mask == other.mask
    assert one.recorded.sha256 != other.recorded.sha256


def test_a_file_with_two_empty_lists_states_the_empty_mask(tmp_path: pathlib.Path) -> None:
    stated = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document([], [])))
    assert stated.mask == workbench_pb2.ClinVarMask()
    assert (stated.recorded.small_variant_entries, stated.recorded.structural_variant_entries) == (0, 0)


def test_the_text_of_a_mask_as_read_holds_no_entry(tmp_path: pathlib.Path) -> None:
    stated = clinvar_mask_file.read(mask_files.write(tmp_path))
    assert mask_files.positions_in([repr(stated), str(stated), repr(stated.recorded)]) == []


def _with(**changes: object) -> dict[str, object]:
    return mask_files.document() | changes


def _without(key: str) -> dict[str, object]:
    held = mask_files.document()
    del held[key]
    return held


def _entry(**changes: object) -> dict[str, object]:
    """A file whose second small entry is the first one's neighbour with `changes` laid over it."""
    entry: dict[str, object] = {'chrom': 'chr7', 'start': 1110001, 'end': 1110003}
    return mask_files.document([*mask_files.SMALL, entry | changes], mask_files.STRUCTURAL)


_REFUSED = {
    'another assembly': (_with(assembly='GRCh37'), "does not state its `assembly` as 'GRCh38'"),
    'the assembly in other letters': (_with(assembly='grch38'), "does not state its `assembly` as 'GRCh38'"),
    'no assembly': (_without('assembly'), 'has no `assembly`'),
    'another way of counting': (
        _with(coordinates='0-based, half-open'),
        "does not state its `coordinates` as '1-based, both ends inclusive'",
    ),
    'coordinates that are no string': (_with(coordinates=1), 'does not state its `coordinates` as'),
    'no coordinates': (_without('coordinates'), 'has no `coordinates`'),
    'no list of small variants': (_without('small'), 'has no `small`'),
    'no list of structural variants': (_without('structural'), 'has no `structural`'),
    'a key the harness does not read': (_with(note='chr7:1110001 is the one'), 'holds a key other than'),
    'a list that is an object': (_with(small={'chr7': 1110001}), '`small` is not a list'),
    'a list that is null': (_with(structural=None), '`structural` is not a list'),
    'an entry that is a string': (
        _with(small=['chr7:1110001-1110003'], structural=[]),
        'entry 1 of `small` is not an object of `chrom`, `end`, `start` and nothing else',
    ),
    'an entry with a key of its own': (_entry(ref='ACG'), 'entry 3 of `small` is not an object of'),
    'an entry without an end': (
        mask_files.document([], [{'chrom': 'chrX', 'start': 3330001}]),
        'entry 1 of `structural` is not an object of',
    ),
    'a chromosome that is a number': (_entry(chrom=7), 'entry 3 of `small` has a `chrom` that is not a string'),
    'a start that is a string': (_entry(start='1110001'), 'entry 3 of `small` has a `start` that is not a whole'),
    'a start that is a fraction': (_entry(start=1110001.5), 'entry 3 of `small` has a `start` that is not a whole'),
    'a start that is true': (_entry(start=True), 'entry 3 of `small` has a `start` that is not a whole'),
    'a start below zero': (_entry(start=-1110001), 'entry 3 of `small` has a `start` that is not a whole'),
    'an end past what the request can hold': (
        _entry(end=11100011110001),
        'entry 3 of `small` has an `end` that is not a whole number from 0 to 4294967295',
    ),
    'a list in place of the object': ([mask_files.document()], 'is not one JSON object'),
}


@pytest.mark.parametrize(('held', 'reason'), _REFUSED.values(), ids=_REFUSED.keys())
def test_a_file_that_is_no_mask_file_is_refused_with_a_reason_that_quotes_nothing_of_it(
    tmp_path: pathlib.Path, held: object, reason: str
) -> None:
    path = mask_files.write(tmp_path, held)
    with pytest.raises(clinvar_mask_file.MaskFileError) as refused:
        clinvar_mask_file.read(path)
    assert reason in str(refused.value)
    assert str(path) in str(refused.value)
    assert mask_files.positions_in([str(refused.value)]) == []


_UNREADABLE = {
    'bytes that are not UTF-8': (b'{"assembly": "GRCh38", "small": [1110001, \xff]}', 'does not hold UTF-8 text'),
    'text that is not JSON': (b'{"small": [{"chrom": "chr7", "start": 1110001,}]}', 'is not JSON, at line 1, column'),
    'a byte-order mark': ('﻿{}'.encode(), 'is not JSON, at line 1, column 1'),
    'no text': (b'', 'is not JSON, at line 1, column 1'),
    'one key twice': (
        b'{"assembly": "GRCh38", "coordinates": "1-based, both ends inclusive", "small": [], "structural": [],'
        b' "small": [{"chrom": "chr7", "start": 1110001, "end": 1110003}]}',
        'holds one key twice in an object',
    ),
    'an entry with one key twice': (
        b'{"assembly": "GRCh38", "coordinates": "1-based, both ends inclusive", "structural": [],'
        b' "small": [{"chrom": "chr7", "start": 1110001, "start": 1110002, "end": 1110003}]}',
        'holds one key twice in an object',
    ),
}


@pytest.mark.parametrize(('data', 'reason'), _UNREADABLE.values(), ids=_UNREADABLE.keys())
def test_a_file_that_does_not_parse_is_refused_without_its_text(
    tmp_path: pathlib.Path, data: bytes, reason: str
) -> None:
    path = tmp_path / 'mask.json'
    path.write_bytes(data)
    with pytest.raises(clinvar_mask_file.MaskFileError, match=reason) as refused:
        clinvar_mask_file.read(path)
    assert mask_files.positions_in([str(refused.value)]) == []
    # The parser's own error holds the text of the file, so a traceback of the refusal must not show it.
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


def test_a_file_that_is_not_there_is_refused_by_its_path(tmp_path: pathlib.Path) -> None:
    with pytest.raises(clinvar_mask_file.MaskFileError, match=r'no-such\.json cannot be read'):
        clinvar_mask_file.read(tmp_path / 'no-such.json')


def test_a_record_of_a_mask_file_with_a_field_this_harness_does_not_read_is_refused() -> None:
    held = {'sha256': 'a' * 64, 'small_variant_entries': 2, 'structural_variant_entries': 1, 'small': []}
    with pytest.raises(rounds.RoundError, match='holds fields this harness does not read'):
        clinvar_mask_file.Recorded.from_json(held, 'record')
