"""The in-memory registry for offline runs, and the parser of its seed.

`THEMIS_SAMPLE_METADATA_FIXTURE` is required: one JSON object with one section per port method. The
`list_family_file_locations` section maps each Project id to that Project's dataset as a registry holds
it, the families with their samples and the active file records with the samples each was made from.
A section of `{}` is a registry that holds no dataset::

    {"list_family_file_locations": {
      "ds-a": {
        "families": {"f-7": {"samples": ["s-711", "s-712"]}, "f-8": {"samples": []}},
        "records": [
          {"id": "11", "kind": "FILE_SET_KIND_ALIGNED_READS", "samples": ["s-711"],
           "files": {"file": "gs://example-ds-a/cram/a.cram", "index": "gs://example-ds-a/cram/a.cram.crai"}},
          {"id": "56", "kind": "FILE_SET_KIND_ANNOTATION_TABLES", "samples": ["s-711", "s-712"],
           "files": {"manifest": "gs://example-ds-a/tables/manifest.json",
                     "variants": "gs://example-ds-a/tables/variants.parquet"}}]}}}

A record's `kind` is the contract's name for it (`sample_metadata_pb2.FileSetKind`). Its `files` are
`file` and `index` for every kind but annotation tables, whose files sit under the record's own keys. The
guest sees each of those under the file name its location ends in, whatever its key is.

The parser refuses only what no registry can hold: a shape other than the above, a key given twice in
one object, a sample under two families or twice in one, two records under one id, or a record made
from a sample no family of its dataset has. A record that breaks one of the contract's rules is seeded
as it is and is refused when a call meets it, as the same fault in a site's registry is.
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Mapping, Sequence
from typing import override

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod

FIXTURE_VAR = 'THEMIS_SAMPLE_METADATA_FIXTURE'

_SECTION = 'list_family_file_locations'
_DATASET_KEYS = frozenset({'families', 'records'})
_FAMILY_KEYS = frozenset({'samples'})
_RECORD_KEYS = frozenset({'id', 'kind', 'samples', 'files'})
_INDEXED_FILE_KEYS = frozenset({'file', 'index'})
_KINDS = {
    sample_metadata_pb2.FileSetKind.Name(kind): kind
    for kind in (*guest_paths.INDEXED_KINDS, sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES)
}


class _SeedError(ValueError):
    """The seed is not of the fixture's shape; the message says where and how."""


@dataclasses.dataclass(frozen=True)
class SeededDataset:
    """One Project's dataset: each family's samples, and every active record with a kind."""

    sample_ids_by_family: Mapping[str, frozenset[str]]
    records: tuple[backend_mod.FileRecord, ...]


class FixtureBackend(backend_mod.SampleMetadataBackend):
    """A registry held in memory, reached the way a site's is: from a family to its samples to their records.

    A family is stated to belong to the Project its dataset is seeded under. A Project the seed names no
    dataset for is `RegistryUnavailableError`, as a registry asked for a dataset it does not hold gives
    no usable answer; an empty answer there would read as families without files.
    """

    def __init__(self, datasets: Mapping[str, SeededDataset]) -> None:
        self._datasets = dict(datasets)

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        dataset = self._datasets.get(project_id)
        if dataset is None:
            raise backend_mod.RegistryUnavailableError(
                f'the fixture registry holds no dataset for Project {project_id!r}'
            )
        held: dict[str, backend_mod.FamilyRecords] = {}
        for family_id in family_ids:
            sample_ids = dataset.sample_ids_by_family.get(family_id)
            if sample_ids is None:
                continue
            records = tuple(record for record in dataset.records if not sample_ids.isdisjoint(record.sample_ids))
            held[family_id] = backend_mod.FamilyRecords(project_id=project_id, sample_ids=sample_ids, records=records)
        return held


def backend_from_env() -> FixtureBackend:
    """The fixture backend seeded from `THEMIS_SAMPLE_METADATA_FIXTURE`, or `SystemExit`."""
    raw = os.environ.get(FIXTURE_VAR)
    if raw is None:
        raise SystemExit(
            f'{FIXTURE_VAR} is required for the fixture backend: a JSON object with the section {_SECTION!r}, '
            'a map of Project id to dataset, or {} there for a registry that holds none'
        )
    try:
        seed = json.loads(raw, object_pairs_hook=_unique_keys)
    except _SeedError as e:
        raise SystemExit(f'{FIXTURE_VAR}: {e}') from e
    # ValueError covers JSONDecodeError and an integer past the int-string conversion limit.
    except (ValueError, RecursionError) as e:
        raise SystemExit(f'{FIXTURE_VAR} is not JSON this parser can decode: {e}') from e
    return backend_from_seed(seed, source=FIXTURE_VAR)


def backend_from_seed(seed: object, *, source: str) -> FixtureBackend:
    """The fixture backend over a parsed seed document.

    Args:
        seed: The document, as `json.loads` returns it.
        source: Where it was read from, named in every refusal.

    Raises:
        SystemExit: The seed is not of the shape the module docstring gives.
    """
    try:
        sections = _object(seed, 'the seed', frozenset({_SECTION}))
        datasets = {
            _non_empty(project_id, f'a Project id of {_SECTION}'): _dataset(dataset, f'{_SECTION}.{project_id}')
            for project_id, dataset in _object(sections[_SECTION], _SECTION).items()
        }
    except _SeedError as e:
        raise SystemExit(f'{source}: {e}') from e
    return FixtureBackend(datasets)


def _unique_keys(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    seen: set[str] = set()
    for key, _ in pairs:
        if key in seen:
            raise _SeedError(f'an object gives the key {key!r} twice')
        seen.add(key)
    return dict(pairs)


def _dataset(value: object, where: str) -> SeededDataset:
    dataset = _object(value, where, _DATASET_KEYS)
    family_of_sample: dict[str, str] = {}
    sample_ids_by_family: dict[str, frozenset[str]] = {}
    for family_id, family in _object(dataset['families'], f'{where}.families').items():
        family_where = f'{where}.families.{_non_empty(family_id, f"a family id of {where}.families")}'
        sample_ids = _strings(_object(family, family_where, _FAMILY_KEYS)['samples'], f'{family_where}.samples')
        for sample_id in sample_ids:
            if sample_id in family_of_sample:
                raise _SeedError(
                    f'{family_where}.samples lists sample {sample_id!r}, which family '
                    f'{family_of_sample[sample_id]!r} already has; a sample is one sequencing of one participant'
                )
            family_of_sample[sample_id] = family_id
        sample_ids_by_family[family_id] = frozenset(sample_ids)
    records = _records(dataset['records'], f'{where}.records')
    for index, record in enumerate(records):
        for sample_id in record.sample_ids:
            if sample_id not in family_of_sample:
                raise _SeedError(
                    f'{where}.records[{index}].samples names sample {sample_id!r}, which no family of {where} has'
                )
    return SeededDataset(sample_ids_by_family=sample_ids_by_family, records=records)


def _records(value: object, where: str) -> tuple[backend_mod.FileRecord, ...]:
    if not isinstance(value, list):
        raise _SeedError(f'{where} must be a JSON array of records, got {type(value).__name__}')
    records = tuple(_record(record, f'{where}[{index}]') for index, record in enumerate(value))
    seen: set[str] = set()
    for record in records:
        if record.record_id in seen:
            raise _SeedError(f'{where}: two records share the id {record.record_id!r}; a registry holds each id once')
        seen.add(record.record_id)
    return records


def _record(value: object, where: str) -> backend_mod.FileRecord:
    record = _object(value, where, _RECORD_KEYS)
    kind_name = _string(record['kind'], f'{where}.kind')
    if kind_name not in _KINDS:
        raise _SeedError(f'{where}.kind is {kind_name!r}; the kinds are {sorted(_KINDS)}')
    kind = _KINDS[kind_name]
    return backend_mod.FileRecord(
        record_id=_string(record['id'], f'{where}.id'),
        kind=kind,
        sample_ids=tuple(_strings(record['samples'], f'{where}.samples')),
        files=_files(record['files'], kind, f'{where}.files'),
    )


def _files(
    value: object, kind: sample_metadata_pb2.FileSetKind, where: str
) -> backend_mod.IndexedFile | backend_mod.TableFiles:
    if kind == sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES:
        return backend_mod.TableFiles(
            uri_by_key={key: _string(uri, f'{where}.{key}') for key, uri in _object(value, where).items()}
        )
    files = _object(value, where, _INDEXED_FILE_KEYS)
    return backend_mod.IndexedFile(
        file_uri=_string(files['file'], f'{where}.file'), index_uri=_string(files['index'], f'{where}.index')
    )


def _object(value: object, where: str, keys: frozenset[str] | None = None) -> dict[str, object]:
    """`value` as a JSON object, holding exactly `keys` where they are given."""
    if not isinstance(value, dict):
        raise _SeedError(f'{where} must be a JSON object, got {type(value).__name__}')
    if keys is not None and value.keys() != keys:
        raise _SeedError(f'{where} must hold exactly the keys {sorted(keys)}, got {sorted(value)}')
    return value


def _string(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise _SeedError(f'{where} must be a string, got {type(value).__name__}')
    return value


def _non_empty(value: str, what: str) -> str:
    if not value:
        raise _SeedError(f'{what} is empty')
    return value


def _strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list):
        raise _SeedError(f'{where} must be a JSON array of strings, got {type(value).__name__}')
    return [_string(item, f'{where}[{index}]') for index, item in enumerate(value)]
