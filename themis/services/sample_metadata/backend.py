"""The sample metadata service's port: what it reads from the site's sample registry (family-data.md).

One method per question the `SampleMetadata` service asks the registry. `DescribeFamily` and
`DescribeProjectFamily` ask the same one, for the agent and for the web tier. `ListFamilyFileLocations` and
`ResolveProjectSampleReads` ask the same one too, for the worker about a scope's families and for the web
tier about one. `ListProjectFamilies` has a method of its own. The port speaks the registry's records as the
contract names them (families, samples, and the active records a pipeline registered, each of a
kind) and no wire message. An adapter states which Project's dataset each family it answers belongs
to. Whether a family is the session's to read, which records are its file sets, and whether they
meet the contract's rules, is decided once in the service (`servicer.py`, `file_sets.py`), whichever
adapter answered. The adapter is selected by `THEMIS_SAMPLE_METADATA_BACKEND`.
"""

from __future__ import annotations

import abc
import dataclasses
import enum
from collections.abc import Mapping, Sequence

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2


class RegistryUnavailableError(Exception):
    """The registry gave no usable answer: it could not be reached, it failed, or it refused the service's account.

    The message is logged by the service and never sent to a caller.
    """


class NoDatasetError(RegistryUnavailableError):
    """The registry holds no dataset for the Project asked about.

    Every port method raises it, and it is the one way the port says so. It is a
    `RegistryUnavailableError`: an rpc that answers for a session treats it as any registry that gave no
    usable answer, since a session's Project without a dataset is a fault of the deployment and no
    answer about a family. An rpc that the web tier names the Project for catches it first, and answers
    that there is no such dataset. An adapter whose registry does not tell such a Project from one it
    refuses the service's account for raises it for both.
    """


@dataclasses.dataclass(frozen=True)
class IndexedFile:
    """A file and its index, the files of every kind but annotation tables.

    Attributes:
        file_uri: Where the file lies in the dataset's storage, as `<scheme>://<storage>/<object>`.
        index_uri: Where its index lies, in the same form. An adapter for a registry that records no
            index supplies the location the format's convention puts it at.
    """

    file_uri: str
    index_uri: str


@dataclasses.dataclass(frozen=True)
class TableFiles:
    """The files of a set of annotation tables.

    Attributes:
        uri_by_key: Where each file lies in the dataset's storage, as `<scheme>://<storage>/<object>`, under
            the key the record holds it under. The guest sees each file under the last segment of its
            object's name. A key gives a file no name there, and the service names a file by it in a fault.
    """

    uri_by_key: Mapping[str, str]


@dataclasses.dataclass(frozen=True)
class FileRecord:
    """One active registry record whose type maps to a kind, with every file a reader of it needs.

    Attributes:
        record_id: The registry's id for the record.
        kind: The kind the adapter maps the record's type to.
        sample_ids: Every sample the record was made from, whichever family each belongs to, by its name
            inside the files.
        files: `TableFiles` for annotation tables, `IndexedFile` for every other kind.

    Raises:
        ValueError: `kind` is none of the contract's kinds, or `files` is not the shape `kind` has.
    """

    record_id: str
    kind: sample_metadata_pb2.FileSetKind
    sample_ids: tuple[str, ...]
    files: IndexedFile | TableFiles

    def __post_init__(self) -> None:
        if self.kind == sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES:
            shape = TableFiles
        elif self.kind in guest_paths.INDEXED_KINDS:
            shape = IndexedFile
        else:
            raise ValueError(f'{self.kind} is no kind of file set')
        if not isinstance(self.files, shape):
            name = sample_metadata_pb2.FileSetKind.Name(self.kind)
            raise ValueError(f'a record of kind {name} holds {type(self.files).__name__}, not {shape.__name__}')


@dataclasses.dataclass(frozen=True)
class FamilyRecords:
    """What the registry holds for one family that decides its file sets and where their files lie.

    Attributes:
        project_id: The Project whose dataset the registry holds the family in, in the tier the
            deployment reads.
        sample_ids: The samples of the family's members, each by its name inside the files made from it.
        records: Each active record of a kind that was made from at least one of those samples, once. The
            service refuses an answer that holds one record id twice.
    """

    project_id: str
    sample_ids: frozenset[str]
    records: tuple[FileRecord, ...]


_STATED_SEXES = frozenset(
    {sample_metadata_pb2.SEX_UNKNOWN, sample_metadata_pb2.SEX_MALE, sample_metadata_pb2.SEX_FEMALE}
)
_STATED_AFFECTED_STATUSES = frozenset(
    {
        sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
        sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
        sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
    }
)


@dataclasses.dataclass(frozen=True)
class SampleRecord:
    """One sequencing of a member.

    Attributes:
        sample_id: The sample's name inside every file made from it.
        sequencing_type: What was sequenced, such as `exome` or `genome`.
    """

    sample_id: str
    sequencing_type: str


@dataclasses.dataclass(frozen=True)
class MemberRecord:
    """One member of a family, as the registry records the participant.

    Attributes:
        participant_id: The registry's id for the participant.
        external_id: What the submitting clinic or laboratory calls the participant, or `''` where the
            registry holds no such name.
        sex: The member's sex, `SEX_UNKNOWN` where the registry records none.
        affected: Whether the member is affected, `AFFECTED_STATUS_UNKNOWN` where the registry records
            no status.
        father_participant_id: The registry's id for the member's father, whether or not he is a member of
            this family, or `None` where the registry records no father.
        mother_participant_id: The same for the member's mother.
        phenotype_terms_present: The ontology ids of the terms observed in the member, as recorded. The
            service refuses a list that repeats an id, so an adapter for a registry whose own writing
            repeats one answers it once.
        phenotype_terms_absent: The same for the terms looked for and found absent.
        age_of_onset: Free text, `''` where the registry records none.
        notes: Free text about the member, `''` where the registry records none.
        samples: The member's samples.

    Raises:
        ValueError: `sex` or `affected` is unspecified or no value of its enum.
    """

    participant_id: str
    external_id: str
    sex: sample_metadata_pb2.Sex
    affected: sample_metadata_pb2.AffectedStatus
    father_participant_id: str | None
    mother_participant_id: str | None
    phenotype_terms_present: tuple[str, ...]
    phenotype_terms_absent: tuple[str, ...]
    age_of_onset: str
    notes: str
    samples: tuple[SampleRecord, ...]

    def __post_init__(self) -> None:
        if self.sex not in _STATED_SEXES:
            raise ValueError(f'{self.sex} is no sex a member is stated to have')
        if self.affected not in _STATED_AFFECTED_STATUSES:
            raise ValueError(f'{self.affected} is no affected status a member is stated to have')


class MemberFault(enum.Enum):
    """What in the registry's records keeps an adapter from stating a member as a `MemberRecord`.

    Each is a fault in the records themselves, which the same question meets again until someone corrects
    them. The service words the fault for the caller; an adapter states which it is and for whom.
    """

    UNDEFINED_SEX = 'undefined_sex'
    """The registry records a sex for the participant that is none it defines."""
    UNDEFINED_AFFECTED_STATUS = 'undefined_affected_status'
    """The registry records an affected status for the participant that is none it defines."""
    OUTSIDE_THE_FAMILYS_DATASET = 'outside_the_familys_dataset'
    """The registry holds the participant in another dataset than the one it holds the family in."""
    NOT_AMONG_THE_PARTICIPANTS = 'not_among_the_participants'
    """The registry's pedigree names the participant for the family, and it lists no such participant of it."""


@dataclasses.dataclass(frozen=True)
class FaultyMember:
    """One participant the registry names for a family and about whom its records hold a fault.

    Attributes:
        participant_id: The registry's id for the participant.
        fault: What is at fault.
    """

    participant_id: str
    fault: MemberFault


@dataclasses.dataclass(frozen=True)
class FamilyDescription:
    """What the registry holds for one family: who its members are, and which records were made from them.

    Attributes:
        project_id: The Project whose dataset the registry holds the family in, in the tier the
            deployment reads.
        external_id: What the submitting clinic or laboratory calls the family, or `''` where the
            registry holds no such name.
        description: Free text about the family as a whole, `''` where the registry records none.
        members: Every participant of the family that the adapter can state, once, sequenced or not.
        faulty_members: Every other participant the registry names for the family, once. The service
            describes no family that has one, and answers the first as a fault in the registry.
        records: Each active record of a kind that was made from at least one sample of a member, once.
    """

    project_id: str
    external_id: str
    description: str
    members: tuple[MemberRecord, ...]
    faulty_members: tuple[FaultyMember, ...]
    records: tuple[FileRecord, ...]

    def family_records(self) -> FamilyRecords:
        """The part of the description that decides the family's file sets."""
        sample_ids = frozenset(sample.sample_id for member in self.members for sample in member.samples)
        return FamilyRecords(project_id=self.project_id, sample_ids=sample_ids, records=self.records)


@dataclasses.dataclass(frozen=True)
class ListedMember:
    """One member of a family in a Project's listing, as the registry records the participant.

    Attributes:
        participant_id: The registry's id for the participant.
        external_id: What the submitting clinic or laboratory calls the participant, or `''` where the
            registry holds no such name.
        sex: The member's sex, `SEX_UNKNOWN` where the registry records none.
        affected: Whether the member is affected, `AFFECTED_STATUS_UNKNOWN` where the registry records
            no status.
        father_participant_id: The registry's id for the member's father, whether or not he is a member of
            this family, or `None` where the registry records no father.
        mother_participant_id: The same for the member's mother.
        sequencing_types: What was sequenced for each of the member's samples, such as `exome` or
            `genome`, one entry a sample.

    Raises:
        ValueError: `sex` or `affected` is unspecified or no value of its enum.
    """

    participant_id: str
    external_id: str
    sex: sample_metadata_pb2.Sex
    affected: sample_metadata_pb2.AffectedStatus
    father_participant_id: str | None
    mother_participant_id: str | None
    sequencing_types: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.sex not in _STATED_SEXES:
            raise ValueError(f'{self.sex} is no sex a member is stated to have')
        if self.affected not in _STATED_AFFECTED_STATUSES:
            raise ValueError(f'{self.affected} is no affected status a member is stated to have')


@dataclasses.dataclass(frozen=True)
class ListedFamily:
    """One family in a Project's listing: what it is called and who its members are.

    Attributes:
        family_id: The registry's id for the family.
        project_id: The Project whose dataset the registry holds the family in, in the tier the
            deployment reads.
        external_id: What the submitting clinic or laboratory calls the family, or `''` where the
            registry holds no such name.
        members: Every participant of the family that the adapter can state, once, sequenced or not.
        faulty_members: Every other participant the registry names for the family, once. The service
            lists no Project whose listing has one, and answers the first as a fault in the registry.
    """

    family_id: str
    project_id: str
    external_id: str
    members: tuple[ListedMember, ...]
    faulty_members: tuple[FaultyMember, ...]


class SampleMetadataBackend(abc.ABC):
    """The site's sample registry. Async: a live adapter offloads its blocking I/O to a thread."""

    @abc.abstractmethod
    async def describe_family(self, project_id: str, family_id: str) -> FamilyDescription | None:
        """Read one family, looked for in one Project's dataset: its members and the records made from them.

        Args:
            project_id: The Project whose dataset to ask, in the tier the deployment reads.
            family_id: The registry's id of the family asked about.

        Returns:
            The family as the registry holds it, stating the Project it belongs to, or `None` where the
            registry holds no such family. The service describes a family only if its stated Project is
            the one it asked for.

        Raises:
            NoDatasetError: The registry holds no dataset for the Project.
            RegistryUnavailableError: The registry gave no usable answer.
        """
        ...

    @abc.abstractmethod
    async def list_project_families(self, project_id: str) -> list[ListedFamily]:
        """Read the families of one Project's dataset, each with its members.

        Args:
            project_id: The Project whose dataset to ask, in the tier the deployment reads.

        Returns:
            Each family that the dataset holds, once, each stating the Project it belongs to. The
            service lists a family only if its stated Project is the one it asked for.

        Raises:
            NoDatasetError: The registry holds no dataset for the Project.
            RegistryUnavailableError: The registry gave no usable answer.
        """
        ...

    @abc.abstractmethod
    async def list_family_file_locations(self, project_id: str, family_ids: Sequence[str]) -> dict[str, FamilyRecords]:
        """Read the samples and the file records of families, looked for in one Project's dataset.

        Args:
            project_id: The Project whose dataset to ask, in the tier the deployment reads.
            family_ids: The registry's ids of the families asked about.

        Returns:
            The records of each family in `family_ids` that the registry holds, by family id, each stating
            the Project it belongs to. A family the registry does not hold is absent. The service uses
            a family only if its stated Project is the one it asked for.

        Raises:
            NoDatasetError: The registry holds no dataset for the Project.
            RegistryUnavailableError: The registry gave no usable answer.
        """
        ...
