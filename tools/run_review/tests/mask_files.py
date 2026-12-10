"""ClinVar mask files for the harness's tests, with invented positions that no other test data holds.

A test that shows nothing kept or reported an entry looks for `POSITIONS` in what was written and printed. The
chromosome names are left out of that search, since a run's own record states chromosomes too.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Iterable, Sequence

from themis.workbench.models import workbench_pb2
from tools.run_review.case_analysis import clinvar_mask_file

Entry = dict[str, object]

SMALL: Sequence[Entry] = (
    {'chrom': 'chr7', 'start': 1110001, 'end': 1110003},
    {'chrom': 'chr12', 'start': 2220002, 'end': 2220002},
)
STRUCTURAL: Sequence[Entry] = ({'chrom': 'chrX', 'start': 3330001, 'end': 3339999},)
# Every start and end above, as a file, a record or a message would spell it.
POSITIONS = ('1110001', '1110003', '2220002', '3330001', '3339999')
SIZE = (len(SMALL), len(STRUCTURAL))


def document(small: Sequence[Entry] = SMALL, structural: Sequence[Entry] = STRUCTURAL) -> dict[str, object]:
    """A mask file's object, with the two statements the harness requires."""
    return {
        'assembly': clinvar_mask_file.ASSEMBLY,
        'coordinates': clinvar_mask_file.COORDINATES,
        'small': list(small),
        'structural': list(structural),
    }


def write(directory: pathlib.Path, held: object | None = None, name: str = 'mask.json') -> pathlib.Path:
    """Write `held` as JSON, or the mask of `SMALL` and `STRUCTURAL` for None, to a file in `directory`."""
    path = directory / name
    path.write_text(json.dumps(document() if held is None else held), 'utf-8')
    return path


def request_mask() -> workbench_pb2.ClinVarMask:
    """The mask a create request carries for the file of `SMALL` and `STRUCTURAL`, written out by hand."""
    interval = workbench_pb2.ClinVarMask.Interval
    return workbench_pb2.ClinVarMask(
        small_variants=[
            interval(chromosome='chr7', start=1110001, end=1110003),
            interval(chromosome='chr12', start=2220002, end=2220002),
        ],
        structural_variants=[interval(chromosome='chrX', start=3330001, end=3339999)],
    )


def size_reply(size: tuple[int, int] = SIZE) -> workbench_pb2.ClinVarMaskSize:
    """What a create reply states of a stored mask with `size` entries, small-variant then structural-variant."""
    return workbench_pb2.ClinVarMaskSize(small_variant_entries=size[0], structural_variant_entries=size[1])


def positions_in(texts: Iterable[str]) -> list[str]:
    """Each of `POSITIONS` that one of `texts` holds: empty where no text holds an entry's start or end."""
    held = list(texts)
    return [position for position in POSITIONS if any(position in text for text in held)]


def texts_under(directory: pathlib.Path) -> list[str]:
    """The text of every file under `directory`, undecodable bytes replaced, so a search covers all of them."""
    return [path.read_bytes().decode('utf-8', 'replace') for path in sorted(directory.rglob('*')) if path.is_file()]
