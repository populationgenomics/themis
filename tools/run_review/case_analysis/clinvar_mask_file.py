"""The ClinVar mask an attempt at a case analysis states, read from the file its caller gives by path.

See analysis-scenarios.md §"The family and the data scope" and sandbox-rpc-exposure.md §"The ClinVar mask". The
file is written by another tool, as one JSON object with exactly these four keys:

    {"assembly": "GRCh38",
     "coordinates": "1-based, both ends inclusive",
     "small": [{"chrom": "chr2", "start": 5200, "end": 5200}],
     "structural": [{"chrom": "chr2", "start": 90000, "end": 94999}]}

`read` checks that the file says GRCh38 and 1-based inclusive coordinates, which are what the create request's
`ClinVarMask` counts in, and that the object and each entry hold their own keys and no other. It then maps the
entries one to one: `small` to `small_variants`, `structural` to `structural_variants`, `chrom` to `chromosome`.
It changes no value and judges none. Whether a chromosome is one the reference genome names, and whether a start
lies before its end, are rules of the create request, which `attempt.Attempt.run_request` holds the request to.

The mask is withheld information, so nothing here keeps or reports an entry. An attempt's record holds `Recorded`,
which is the file's SHA-256 digest and the number of entries in each list. A `MaskFileError` names a key, a list or
a position in a list, and quotes nothing that the file holds.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import pathlib

from themis.workbench.models import workbench_pb2
from tools.run_review import rounds

ASSEMBLY = 'GRCh38'
COORDINATES = '1-based, both ends inclusive'

# The file's two lists, whose entries go into `small_variants` and `structural_variants` of the request's mask.
_SMALL = 'small'
_STRUCTURAL = 'structural'
_KEYS = frozenset({'assembly', 'coordinates', _SMALL, _STRUCTURAL})
_ENTRY_KEYS = frozenset({'chrom', 'start', 'end'})
# The largest value `start` and `end` can hold in the create request, where both are unsigned 32-bit integers.
_MAX_POSITION = 2**32 - 1


class MaskFileError(Exception):
    """The file cannot be read, or is not a mask file as `read` takes one. The message quotes none of its content."""


class _DuplicateKeyError(Exception):
    """An object of the file holds one key twice."""


@dataclasses.dataclass(frozen=True)
class Recorded:
    """What an attempt's record holds of its mask file: the digest of its bytes, and how many entries each list has."""

    sha256: str
    small_variant_entries: int
    structural_variant_entries: int

    @classmethod
    def from_json(cls, raw: object, where: str) -> Recorded:
        fields = rounds.Fields(raw, where)
        recorded = cls(
            sha256=fields.text('sha256'),
            small_variant_entries=fields.integer('small_variant_entries'),
            structural_variant_entries=fields.integer('structural_variant_entries'),
        )
        fields.finish()
        return recorded


@dataclasses.dataclass(frozen=True)
class Stated:
    """A mask as its file states it: what an attempt records of the file, and the mask a create request carries.

    `mask` is left out of the text of an instance, so that printing one prints no entry.
    """

    recorded: Recorded
    mask: workbench_pb2.ClinVarMask = dataclasses.field(repr=False)


def read(path: pathlib.Path) -> Stated:
    """The mask the file at `path` states, with the digest of the file's bytes.

    Raises:
        MaskFileError: If the file cannot be read, is not UTF-8 JSON, is not one object with the four keys of a
            mask file and no other, holds a key twice, states another assembly or another way of counting than
            `ASSEMBLY` and `COORDINATES`, or holds an entry that is not an object of `chrom`, `start` and `end`
            with a string and two whole numbers the create request can hold.
    """
    try:
        data = path.read_bytes()
    except OSError as e:
        raise MaskFileError(f'the ClinVar mask file {path} cannot be read: {e}') from e
    document = _document(path, data)
    if not isinstance(document, dict):
        raise MaskFileError(f'the ClinVar mask file {path} is not one JSON object')
    missing = sorted(_KEYS - document.keys())
    if missing:
        raise MaskFileError(f'the ClinVar mask file {path} has no `{"`, `".join(missing)}`')
    if document.keys() - _KEYS:
        raise MaskFileError(
            f'the ClinVar mask file {path} holds a key other than {_named(_KEYS)}, which this harness does not read'
        )
    for key, expected in (('assembly', ASSEMBLY), ('coordinates', COORDINATES)):
        if document[key] != expected:
            raise MaskFileError(
                f'the ClinVar mask file {path} does not state its `{key}` as {expected!r}, which is what a '
                "create request's mask is counted in; nothing is converted"
            )
    mask = workbench_pb2.ClinVarMask()
    for name, mapped in ((_SMALL, mask.small_variants), (_STRUCTURAL, mask.structural_variants)):
        entries = document[name]
        if not isinstance(entries, list):
            raise MaskFileError(f'the ClinVar mask file {path}: `{name}` is not a list')
        for position, entry in enumerate(entries, start=1):
            chromosome, start, end = _entry(entry, f'the ClinVar mask file {path}: entry {position} of `{name}`')
            mapped.add(chromosome=chromosome, start=start, end=end)
    recorded = Recorded(
        sha256=hashlib.sha256(data).hexdigest(),
        small_variant_entries=len(mask.small_variants),
        structural_variant_entries=len(mask.structural_variants),
    )
    return Stated(recorded=recorded, mask=mask)


def _document(path: pathlib.Path, data: bytes) -> object:
    """The JSON value that `data`, the bytes of the file at `path`, holds.

    Raises:
        MaskFileError: If the bytes are not UTF-8 text, the text is not JSON, or an object holds one key twice.
    """
    # Each failure is raised without its cause, which holds the text of the file.
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_without_duplicates)
    except UnicodeDecodeError:
        raise MaskFileError(f'the ClinVar mask file {path} does not hold UTF-8 text') from None
    except json.JSONDecodeError as e:
        raise MaskFileError(f'the ClinVar mask file {path} is not JSON, at line {e.lineno}, column {e.colno}') from None
    except _DuplicateKeyError:
        raise MaskFileError(f'the ClinVar mask file {path} holds one key twice in an object') from None


def _without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """The object `pairs` are the members of, which the JSON reader would otherwise build from the last of each key.

    Raises:
        _DuplicateKeyError: If two members have one key.
    """
    members = dict(pairs)
    if len(members) != len(pairs):
        raise _DuplicateKeyError
    return members


def _entry(entry: object, where: str) -> tuple[str, int, int]:
    """The chromosome, start and end that `entry` states, as they are.

    Raises:
        MaskFileError: If it is not an object of exactly `chrom`, `start` and `end`, its `chrom` is not a string,
            or its `start` or `end` is not a whole number from 0 to `_MAX_POSITION`.
    """
    if not isinstance(entry, dict) or entry.keys() != _ENTRY_KEYS:
        raise MaskFileError(f'{where} is not an object of {_named(_ENTRY_KEYS)} and nothing else')
    chromosome = entry['chrom']
    if not isinstance(chromosome, str):
        raise MaskFileError(f'{where} has a `chrom` that is not a string')
    return (
        chromosome,
        _position(entry['start'], f'{where} has a `start`'),
        _position(entry['end'], f'{where} has an `end`'),
    )


def _position(stated: object, what: str) -> int:
    """`stated` as the position it is.

    Raises:
        MaskFileError: If it is not a whole number from 0 to `_MAX_POSITION`.
    """
    # A JSON `true` reads as a Python bool, which is an int.
    if not isinstance(stated, int) or isinstance(stated, bool) or not 0 <= stated <= _MAX_POSITION:
        raise MaskFileError(f'{what} that is not a whole number from 0 to {_MAX_POSITION}')
    return stated


def _named(keys: frozenset[str]) -> str:
    return ', '.join(f'`{key}`' for key in sorted(keys))
