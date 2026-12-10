from buf.validate import validate_pb2 as _validate_pb2
from google.protobuf import empty_pb2 as _empty_pb2
from themis.rpc import sandbox_options_pb2 as _sandbox_options_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Sex(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    SEX_UNSPECIFIED: _ClassVar[Sex]
    SEX_UNKNOWN: _ClassVar[Sex]
    SEX_MALE: _ClassVar[Sex]
    SEX_FEMALE: _ClassVar[Sex]

class AffectedStatus(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    AFFECTED_STATUS_UNSPECIFIED: _ClassVar[AffectedStatus]
    AFFECTED_STATUS_UNKNOWN: _ClassVar[AffectedStatus]
    AFFECTED_STATUS_UNAFFECTED: _ClassVar[AffectedStatus]
    AFFECTED_STATUS_AFFECTED: _ClassVar[AffectedStatus]

class FileSetKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    FILE_SET_KIND_UNSPECIFIED: _ClassVar[FileSetKind]
    FILE_SET_KIND_ALIGNED_READS: _ClassVar[FileSetKind]
    FILE_SET_KIND_GENOME_VCF: _ClassVar[FileSetKind]
    FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS: _ClassVar[FileSetKind]
    FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS: _ClassVar[FileSetKind]
    FILE_SET_KIND_COPY_NUMBER_CALLS: _ClassVar[FileSetKind]
    FILE_SET_KIND_ANNOTATION_TABLES: _ClassVar[FileSetKind]
SEX_UNSPECIFIED: Sex
SEX_UNKNOWN: Sex
SEX_MALE: Sex
SEX_FEMALE: Sex
AFFECTED_STATUS_UNSPECIFIED: AffectedStatus
AFFECTED_STATUS_UNKNOWN: AffectedStatus
AFFECTED_STATUS_UNAFFECTED: AffectedStatus
AFFECTED_STATUS_AFFECTED: AffectedStatus
FILE_SET_KIND_UNSPECIFIED: FileSetKind
FILE_SET_KIND_ALIGNED_READS: FileSetKind
FILE_SET_KIND_GENOME_VCF: FileSetKind
FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS: FileSetKind
FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS: FileSetKind
FILE_SET_KIND_COPY_NUMBER_CALLS: FileSetKind
FILE_SET_KIND_ANNOTATION_TABLES: FileSetKind

class DescribeFamilyRequest(_message.Message):
    __slots__ = ("family_id",)
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    family_id: str
    def __init__(self, family_id: _Optional[str] = ...) -> None: ...

class Sample(_message.Message):
    __slots__ = ("sample_id", "sequencing_type")
    SAMPLE_ID_FIELD_NUMBER: _ClassVar[int]
    SEQUENCING_TYPE_FIELD_NUMBER: _ClassVar[int]
    sample_id: str
    sequencing_type: str
    def __init__(self, sample_id: _Optional[str] = ..., sequencing_type: _Optional[str] = ...) -> None: ...

class PhenotypeTermLabel(_message.Message):
    __slots__ = ("term_id", "label", "obsolete", "replaced_by_term_id", "replaced_by_label")
    TERM_ID_FIELD_NUMBER: _ClassVar[int]
    LABEL_FIELD_NUMBER: _ClassVar[int]
    OBSOLETE_FIELD_NUMBER: _ClassVar[int]
    REPLACED_BY_TERM_ID_FIELD_NUMBER: _ClassVar[int]
    REPLACED_BY_LABEL_FIELD_NUMBER: _ClassVar[int]
    term_id: str
    label: str
    obsolete: bool
    replaced_by_term_id: str
    replaced_by_label: str
    def __init__(self, term_id: _Optional[str] = ..., label: _Optional[str] = ..., obsolete: _Optional[bool] = ..., replaced_by_term_id: _Optional[str] = ..., replaced_by_label: _Optional[str] = ...) -> None: ...

class Member(_message.Message):
    __slots__ = ("participant_id", "sex", "affected", "father_participant_id", "mother_participant_id", "phenotype_terms_present", "phenotype_terms_absent", "age_of_onset", "notes", "samples", "external_id", "phenotype_term_labels")
    PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    SEX_FIELD_NUMBER: _ClassVar[int]
    AFFECTED_FIELD_NUMBER: _ClassVar[int]
    FATHER_PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    MOTHER_PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_TERMS_PRESENT_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_TERMS_ABSENT_FIELD_NUMBER: _ClassVar[int]
    AGE_OF_ONSET_FIELD_NUMBER: _ClassVar[int]
    NOTES_FIELD_NUMBER: _ClassVar[int]
    SAMPLES_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_TERM_LABELS_FIELD_NUMBER: _ClassVar[int]
    participant_id: str
    sex: Sex
    affected: AffectedStatus
    father_participant_id: str
    mother_participant_id: str
    phenotype_terms_present: _containers.RepeatedScalarFieldContainer[str]
    phenotype_terms_absent: _containers.RepeatedScalarFieldContainer[str]
    age_of_onset: str
    notes: str
    samples: _containers.RepeatedCompositeFieldContainer[Sample]
    external_id: str
    phenotype_term_labels: _containers.RepeatedCompositeFieldContainer[PhenotypeTermLabel]
    def __init__(self, participant_id: _Optional[str] = ..., sex: _Optional[_Union[Sex, str]] = ..., affected: _Optional[_Union[AffectedStatus, str]] = ..., father_participant_id: _Optional[str] = ..., mother_participant_id: _Optional[str] = ..., phenotype_terms_present: _Optional[_Iterable[str]] = ..., phenotype_terms_absent: _Optional[_Iterable[str]] = ..., age_of_onset: _Optional[str] = ..., notes: _Optional[str] = ..., samples: _Optional[_Iterable[_Union[Sample, _Mapping]]] = ..., external_id: _Optional[str] = ..., phenotype_term_labels: _Optional[_Iterable[_Union[PhenotypeTermLabel, _Mapping]]] = ...) -> None: ...

class GuestFile(_message.Message):
    __slots__ = ("path",)
    PATH_FIELD_NUMBER: _ClassVar[int]
    path: str
    def __init__(self, path: _Optional[str] = ...) -> None: ...

class GuestFiles(_message.Message):
    __slots__ = ("files",)
    FILES_FIELD_NUMBER: _ClassVar[int]
    files: _containers.RepeatedCompositeFieldContainer[GuestFile]
    def __init__(self, files: _Optional[_Iterable[_Union[GuestFile, _Mapping]]] = ...) -> None: ...

class FileSet(_message.Message):
    __slots__ = ("file_set_id", "kind", "sample_ids", "guest_files")
    FILE_SET_ID_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    SAMPLE_IDS_FIELD_NUMBER: _ClassVar[int]
    GUEST_FILES_FIELD_NUMBER: _ClassVar[int]
    file_set_id: str
    kind: FileSetKind
    sample_ids: _containers.RepeatedScalarFieldContainer[str]
    guest_files: GuestFiles
    def __init__(self, file_set_id: _Optional[str] = ..., kind: _Optional[_Union[FileSetKind, str]] = ..., sample_ids: _Optional[_Iterable[str]] = ..., guest_files: _Optional[_Union[GuestFiles, _Mapping]] = ...) -> None: ...

class DescribeFamilyResponse(_message.Message):
    __slots__ = ("family_id", "description", "members", "file_sets", "external_id", "phenotype_ontology_release")
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    MEMBERS_FIELD_NUMBER: _ClassVar[int]
    FILE_SETS_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_ONTOLOGY_RELEASE_FIELD_NUMBER: _ClassVar[int]
    family_id: str
    description: str
    members: _containers.RepeatedCompositeFieldContainer[Member]
    file_sets: _containers.RepeatedCompositeFieldContainer[FileSet]
    external_id: str
    phenotype_ontology_release: str
    def __init__(self, family_id: _Optional[str] = ..., description: _Optional[str] = ..., members: _Optional[_Iterable[_Union[Member, _Mapping]]] = ..., file_sets: _Optional[_Iterable[_Union[FileSet, _Mapping]]] = ..., external_id: _Optional[str] = ..., phenotype_ontology_release: _Optional[str] = ...) -> None: ...

class FileLocation(_message.Message):
    __slots__ = ("storage_uri", "guest_path")
    STORAGE_URI_FIELD_NUMBER: _ClassVar[int]
    GUEST_PATH_FIELD_NUMBER: _ClassVar[int]
    storage_uri: str
    guest_path: str
    def __init__(self, storage_uri: _Optional[str] = ..., guest_path: _Optional[str] = ...) -> None: ...

class FileSetLocations(_message.Message):
    __slots__ = ("file_set_id", "files")
    FILE_SET_ID_FIELD_NUMBER: _ClassVar[int]
    FILES_FIELD_NUMBER: _ClassVar[int]
    file_set_id: str
    files: _containers.RepeatedCompositeFieldContainer[FileLocation]
    def __init__(self, file_set_id: _Optional[str] = ..., files: _Optional[_Iterable[_Union[FileLocation, _Mapping]]] = ...) -> None: ...

class ListFamilyFileLocationsResponse(_message.Message):
    __slots__ = ("file_sets",)
    FILE_SETS_FIELD_NUMBER: _ClassVar[int]
    file_sets: _containers.RepeatedCompositeFieldContainer[FileSetLocations]
    def __init__(self, file_sets: _Optional[_Iterable[_Union[FileSetLocations, _Mapping]]] = ...) -> None: ...

class ListProjectFamiliesRequest(_message.Message):
    __slots__ = ("project_id",)
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    def __init__(self, project_id: _Optional[str] = ...) -> None: ...

class ListedMember(_message.Message):
    __slots__ = ("participant_id", "external_id", "sex", "affected", "father_participant_id", "mother_participant_id", "sequencing_types")
    PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    SEX_FIELD_NUMBER: _ClassVar[int]
    AFFECTED_FIELD_NUMBER: _ClassVar[int]
    FATHER_PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    MOTHER_PARTICIPANT_ID_FIELD_NUMBER: _ClassVar[int]
    SEQUENCING_TYPES_FIELD_NUMBER: _ClassVar[int]
    participant_id: str
    external_id: str
    sex: Sex
    affected: AffectedStatus
    father_participant_id: str
    mother_participant_id: str
    sequencing_types: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, participant_id: _Optional[str] = ..., external_id: _Optional[str] = ..., sex: _Optional[_Union[Sex, str]] = ..., affected: _Optional[_Union[AffectedStatus, str]] = ..., father_participant_id: _Optional[str] = ..., mother_participant_id: _Optional[str] = ..., sequencing_types: _Optional[_Iterable[str]] = ...) -> None: ...

class ListedFamily(_message.Message):
    __slots__ = ("family_id", "external_id", "members")
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    MEMBERS_FIELD_NUMBER: _ClassVar[int]
    family_id: str
    external_id: str
    members: _containers.RepeatedCompositeFieldContainer[ListedMember]
    def __init__(self, family_id: _Optional[str] = ..., external_id: _Optional[str] = ..., members: _Optional[_Iterable[_Union[ListedMember, _Mapping]]] = ...) -> None: ...

class ListedFileSet(_message.Message):
    __slots__ = ("kind", "sample_ids")
    KIND_FIELD_NUMBER: _ClassVar[int]
    SAMPLE_IDS_FIELD_NUMBER: _ClassVar[int]
    kind: FileSetKind
    sample_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, kind: _Optional[_Union[FileSetKind, str]] = ..., sample_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class ListProjectFamiliesResponse(_message.Message):
    __slots__ = ("families",)
    FAMILIES_FIELD_NUMBER: _ClassVar[int]
    families: _containers.RepeatedCompositeFieldContainer[ListedFamily]
    def __init__(self, families: _Optional[_Iterable[_Union[ListedFamily, _Mapping]]] = ...) -> None: ...

class DescribeProjectFamilyRequest(_message.Message):
    __slots__ = ("project_id", "family_id")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    family_id: str
    def __init__(self, project_id: _Optional[str] = ..., family_id: _Optional[str] = ...) -> None: ...

class DescribeProjectFamilyResponse(_message.Message):
    __slots__ = ("family_id", "external_id", "description", "members", "phenotype_ontology_release", "file_sets")
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    MEMBERS_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_ONTOLOGY_RELEASE_FIELD_NUMBER: _ClassVar[int]
    FILE_SETS_FIELD_NUMBER: _ClassVar[int]
    family_id: str
    external_id: str
    description: str
    members: _containers.RepeatedCompositeFieldContainer[Member]
    phenotype_ontology_release: str
    file_sets: _containers.RepeatedCompositeFieldContainer[ListedFileSet]
    def __init__(self, family_id: _Optional[str] = ..., external_id: _Optional[str] = ..., description: _Optional[str] = ..., members: _Optional[_Iterable[_Union[Member, _Mapping]]] = ..., phenotype_ontology_release: _Optional[str] = ..., file_sets: _Optional[_Iterable[_Union[ListedFileSet, _Mapping]]] = ...) -> None: ...

class ResolveProjectSampleReadsRequest(_message.Message):
    __slots__ = ("project_id", "family_id", "sample_id")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    FAMILY_ID_FIELD_NUMBER: _ClassVar[int]
    SAMPLE_ID_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    family_id: str
    sample_id: str
    def __init__(self, project_id: _Optional[str] = ..., family_id: _Optional[str] = ..., sample_id: _Optional[str] = ...) -> None: ...

class ResolveProjectSampleReadsResponse(_message.Message):
    __slots__ = ("reads_uri", "index_uri")
    READS_URI_FIELD_NUMBER: _ClassVar[int]
    INDEX_URI_FIELD_NUMBER: _ClassVar[int]
    reads_uri: str
    index_uri: str
    def __init__(self, reads_uri: _Optional[str] = ..., index_uri: _Optional[str] = ...) -> None: ...
