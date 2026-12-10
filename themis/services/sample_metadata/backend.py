"""The sample metadata service's port: what it reads from the site's sample registry (family-data.md).

One method per rpc of the `SampleMetadata` service. The port speaks the registry's records as the
contract names them (families, samples, and the active records a pipeline registered, each of a
kind) and no wire message. An adapter states which Project's dataset each family it answers belongs
to. Whether a family is the session's to read, which records are its file sets, and whether they
meet the contract's rules, is decided once in the service (`servicer.py`, `file_sets.py`), whichever
adapter answered. The adapter is selected by `THEMIS_SAMPLE_METADATA_BACKEND`.
"""

from __future__ import annotations

import abc
import dataclasses
from collections.abc import Mapping, Sequence

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2


class RegistryUnavailableError(Exception):
    """The registry gave no usable answer: it could not be reached, it failed, or it refused the service's account.

    The message is logged by the service and never sent to a caller.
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
    """What the registry holds for one family that decides which files a session can read.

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


class SampleMetadataBackend(abc.ABC):
    """The site's sample registry. Async: a live adapter offloads its blocking I/O to a thread."""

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
            RegistryUnavailableError: The registry gave no usable answer.
        """
        ...
