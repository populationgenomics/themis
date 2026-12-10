"""The in-memory registry for offline runs, and the parser of its seed.

`THEMIS_SAMPLE_METADATA_FIXTURE` is required: one JSON object whose `datasets` section maps each Project
id to that Project's dataset as a registry holds it. Every port method answers from it, so a Project's
listing, a family's description and the files listed for it cannot disagree. A section of `{}` is a
registry that holds no dataset::

    {"datasets": {
      "ds-a": {
        "families": {
          "f-7": {
            "external_id": "fam-19",
            "description": "Developmental delay in the child. Parents unaffected.",
            "members": {
              "p-71": {"external_id": "inst-0042", "sex": "SEX_FEMALE", "affected": "AFFECTED_STATUS_AFFECTED",
                       "father": null, "mother": "p-72",
                       "phenotype_terms_present": ["HP:0001263"], "phenotype_terms_absent": ["HP:0001250"],
                       "age_of_onset": "Infantile onset", "notes": "Hypotonia from birth.",
                       "samples": {"s-711": "exome", "s-712": "genome"}},
              "p-72": {"external_id": "inst-0043", "sex": "SEX_FEMALE", "affected": "AFFECTED_STATUS_UNAFFECTED",
                       "father": null, "mother": null,
                       "phenotype_terms_present": [], "phenotype_terms_absent": [],
                       "age_of_onset": "", "notes": "", "samples": {}}}}},
        "records": [
          {"id": "11", "kind": "FILE_SET_KIND_ALIGNED_READS", "samples": ["s-711"],
           "files": {"file": "gs://example-ds-a/cram/a.cram", "index": "gs://example-ds-a/cram/a.cram.crai"}},
          {"id": "56", "kind": "FILE_SET_KIND_ANNOTATION_TABLES", "samples": ["s-711", "s-712"],
           "files": {"manifest": "gs://example-ds-a/tables/manifest.json",
                     "variants": "gs://example-ds-a/tables/variants.parquet"}}]}}}

Every key of a family and of a member is required, as a registry's record has every column. An
`external_id` is the name a family or a member goes by, or `null` where the registry holds none. A
member's `sex` and `affected` are the contract's names for them (`sample_metadata_pb2.Sex`,
`sample_metadata_pb2.AffectedStatus`), `father` and `mother` are participant ids or `null`, and `samples`
maps each sample's id to what was sequenced. A record has a `kind`, the contract's name for it
(`sample_metadata_pb2.FileSetKind`), and its `files`. The `files` are `file` and `index` for every kind
but annotation tables, whose files sit under the record's own keys. The guest sees each of those under
the file name its location ends in, whatever its key is.

The parser refuses only what no registry can hold: a shape other than the above, a key given twice in
one object, a sample under two members, two records under one id, or a record made from a sample no
member of its dataset has. A family, member or record that breaks one of the contract's rules is seeded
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

_SECTION = 'datasets'
_DATASET_KEYS = frozenset({'families', 'records'})
_FAMILY_KEYS = frozenset({'external_id', 'description', 'members'})
_MEMBER_KEYS = frozenset(
    {
        'external_id',
        'sex',
        'affected',
        'father',
        'mother',
        'phenotype_terms_present',
        'phenotype_terms_absent',
        'age_of_onset',
        'notes',
        'samples',
    }
)
_FILE_RECORD_KEYS = frozenset({'id', 'kind', 'samples', 'files'})
_INDEXED_FILE_KEYS = frozenset({'file', 'index'})
_KINDS = {
    sample_metadata_pb2.FileSetKind.Name(kind): kind
    for kind in (*guest_paths.INDEXED_KINDS, sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES)
}
_SEXES = {
    sample_metadata_pb2.Sex.Name(sex): sex
    for sex in (sample_metadata_pb2.SEX_UNKNOWN, sample_metadata_pb2.SEX_MALE, sample_metadata_pb2.SEX_FEMALE)
}
_AFFECTED_STATUSES = {
    sample_metadata_pb2.AffectedStatus.Name(status): status
    for status in (
        sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
        sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
        sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
    )
}


class _SeedError(ValueError):
    """The seed is not of the fixture's shape; the message says where and how."""


@dataclasses.dataclass(frozen=True)
class SeededFamily:
    """One family: what it is called, the free text about it, and its members."""

    external_id: str
    description: str
    members: tuple[backend_mod.MemberRecord, ...]

    def sample_ids(self) -> frozenset[str]:
        return frozenset(sample.sample_id for member in self.members for sample in member.samples)


@dataclasses.dataclass(frozen=True)
class SeededDataset:
    """One Project's dataset: its families, and every active record of a kind."""

    families: Mapping[str, SeededFamily]
    records: tuple[backend_mod.FileRecord, ...]


class FixtureBackend(backend_mod.SampleMetadataBackend):
    """A registry held in memory, reached the way a site's is: from a family to its samples to their records.

    A family is stated to belong to the Project its dataset is seeded under. A Project the seed names no
    dataset for is `NoDatasetError`, whatever is asked about it; an empty answer there would read as
    families without files.
    """

    def __init__(self, datasets: Mapping[str, SeededDataset]) -> None:
        self._datasets = dict(datasets)

    def _dataset(self, project_id: str) -> SeededDataset:
        dataset = self._datasets.get(project_id)
        if dataset is None:
            raise backend_mod.NoDatasetError(f'the fixture registry holds no dataset for Project {project_id!r}')
        return dataset

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        dataset = self._dataset(project_id)
        family = dataset.families.get(family_id)
        if family is None:
            return None
        sample_ids = family.sample_ids()
        return backend_mod.FamilyDescription(
            project_id=project_id,
            external_id=family.external_id,
            description=family.description,
            members=family.members,
            faulty_members=(),
            records=tuple(record for record in dataset.records if not sample_ids.isdisjoint(record.sample_ids)),
        )

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        dataset = self._dataset(project_id)
        return [
            backend_mod.ListedFamily(
                family_id=family_id,
                project_id=project_id,
                external_id=family.external_id,
                members=tuple(_listed(member) for member in family.members),
                faulty_members=(),
            )
            for family_id, family in dataset.families.items()
        ]

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        dataset = self._dataset(project_id)
        held: dict[str, backend_mod.FamilyRecords] = {}
        for family_id in family_ids:
            family = dataset.families.get(family_id)
            if family is None:
                continue
            sample_ids = family.sample_ids()
            records = tuple(record for record in dataset.records if not sample_ids.isdisjoint(record.sample_ids))
            held[family_id] = backend_mod.FamilyRecords(project_id=project_id, sample_ids=sample_ids, records=records)
        return held


def _listed(member: backend_mod.MemberRecord) -> backend_mod.ListedMember:
    """`member` as a Project's listing holds them."""
    return backend_mod.ListedMember(
        participant_id=member.participant_id,
        external_id=member.external_id,
        sex=member.sex,
        affected=member.affected,
        father_participant_id=member.father_participant_id,
        mother_participant_id=member.mother_participant_id,
        sequencing_types=tuple(sample.sequencing_type for sample in member.samples),
    )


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
    member_of_sample: dict[str, str] = {}
    families: dict[str, SeededFamily] = {}
    for family_id, family in _object(dataset['families'], f'{where}.families').items():
        family_where = f'{where}.families.{_non_empty(family_id, f"a family id of {where}.families")}'
        families[family_id] = _family(family, family_where, member_of_sample)
    records = _records(dataset['records'], f'{where}.records')
    for index, record in enumerate(records):
        for sample_id in record.sample_ids:
            if sample_id not in member_of_sample:
                raise _SeedError(
                    f'{where}.records[{index}].samples names sample {sample_id!r}, which no member of {where} has'
                )
    return SeededDataset(families=families, records=tuple(records))


def _family(value: object, where: str, member_of_sample: dict[str, str]) -> SeededFamily:
    """One family, with each of its samples entered in `member_of_sample` under the member that has it."""
    family = _object(value, where, _FAMILY_KEYS)
    members: list[backend_mod.MemberRecord] = []
    for participant_id, member in _object(family['members'], f'{where}.members').items():
        member_where = f'{where}.members.{_non_empty(participant_id, f"a participant id of {where}.members")}'
        record = _member(participant_id, member, member_where)
        for sample in record.samples:
            if sample.sample_id in member_of_sample:
                raise _SeedError(
                    f'{member_where}.samples holds sample {sample.sample_id!r}, which member '
                    f'{member_of_sample[sample.sample_id]!r} already has; a sample is one sequencing of one '
                    'participant'
                )
            member_of_sample[sample.sample_id] = participant_id
        members.append(record)
    return SeededFamily(
        external_id=_optional_string(family['external_id'], f'{where}.external_id') or '',
        description=_string(family['description'], f'{where}.description'),
        members=tuple(members),
    )


def _member(participant_id: str, value: object, where: str) -> backend_mod.MemberRecord:
    member = _object(value, where, _MEMBER_KEYS)
    samples = _object(member['samples'], f'{where}.samples')
    return backend_mod.MemberRecord(
        participant_id=participant_id,
        external_id=_optional_string(member['external_id'], f'{where}.external_id') or '',
        sex=_named(member['sex'], _SEXES, f'{where}.sex'),
        affected=_named(member['affected'], _AFFECTED_STATUSES, f'{where}.affected'),
        father_participant_id=_optional_string(member['father'], f'{where}.father'),
        mother_participant_id=_optional_string(member['mother'], f'{where}.mother'),
        phenotype_terms_present=tuple(_strings(member['phenotype_terms_present'], f'{where}.phenotype_terms_present')),
        phenotype_terms_absent=tuple(_strings(member['phenotype_terms_absent'], f'{where}.phenotype_terms_absent')),
        age_of_onset=_string(member['age_of_onset'], f'{where}.age_of_onset'),
        notes=_string(member['notes'], f'{where}.notes'),
        samples=tuple(
            backend_mod.SampleRecord(
                sample_id=sample_id, sequencing_type=_string(sequencing_type, f'{where}.samples.{sample_id}')
            )
            for sample_id, sequencing_type in samples.items()
        ),
    )


def _records(value: object, where: str) -> list[backend_mod.FileRecord]:
    """Every record, in the array's order."""
    if not isinstance(value, list):
        raise _SeedError(f'{where} must be a JSON array of records, got {type(value).__name__}')
    records = [_record(entry, f'{where}[{index}]') for index, entry in enumerate(value)]
    seen: set[str] = set()
    for record in records:
        if record.record_id in seen:
            raise _SeedError(f'{where}: two records share the id {record.record_id!r}; a registry holds each id once')
        seen.add(record.record_id)
    return records


def _record(value: object, where: str) -> backend_mod.FileRecord:
    record = _object(value, where, _FILE_RECORD_KEYS)
    kind = _named(record['kind'], _KINDS, f'{where}.kind')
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


def _named[Value](value: object, values: Mapping[str, Value], where: str) -> Value:
    """The value of the contract's enum that `value` names."""
    name = _string(value, where)
    if name not in values:
        raise _SeedError(f'{where} is {name!r}; it is one of {sorted(values)}')
    return values[name]


def _string(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise _SeedError(f'{where} must be a string, got {type(value).__name__}')
    return value


def _optional_string(value: object, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _SeedError(f'{where} must be a string or null, got {type(value).__name__}')
    return value


def _non_empty(value: str, what: str) -> str:
    if not value:
        raise _SeedError(f'{what} is empty')
    return value


def _strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list):
        raise _SeedError(f'{where} must be a JSON array of strings, got {type(value).__name__}')
    return [_string(item, f'{where}[{index}]') for index, item in enumerate(value)]
