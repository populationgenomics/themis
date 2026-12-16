from themis.rpc import sandbox_options_pb2 as _sandbox_options_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Role(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ROLE_UNSPECIFIED: _ClassVar[Role]
    ROLE_MANAGER: _ClassVar[Role]
    ROLE_CURATOR: _ClassVar[Role]
ROLE_UNSPECIFIED: Role
ROLE_MANAGER: Role
ROLE_CURATOR: Role

class ResolveTokenRequest(_message.Message):
    __slots__ = ("session_token",)
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    def __init__(self, session_token: _Optional[str] = ...) -> None: ...

class ProjectGrant(_message.Message):
    __slots__ = ("id", "roles")
    ID_FIELD_NUMBER: _ClassVar[int]
    ROLES_FIELD_NUMBER: _ClassVar[int]
    id: str
    roles: _containers.RepeatedScalarFieldContainer[Role]
    def __init__(self, id: _Optional[str] = ..., roles: _Optional[_Iterable[_Union[Role, str]]] = ...) -> None: ...

class SessionContext(_message.Message):
    __slots__ = ("analysis_id", "project", "data_scope", "clinvar_mask")
    ANALYSIS_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_FIELD_NUMBER: _ClassVar[int]
    DATA_SCOPE_FIELD_NUMBER: _ClassVar[int]
    CLINVAR_MASK_FIELD_NUMBER: _ClassVar[int]
    analysis_id: str
    project: ProjectGrant
    data_scope: DataScope
    clinvar_mask: ClinVarMask
    def __init__(self, analysis_id: _Optional[str] = ..., project: _Optional[_Union[ProjectGrant, _Mapping]] = ..., data_scope: _Optional[_Union[DataScope, _Mapping]] = ..., clinvar_mask: _Optional[_Union[ClinVarMask, _Mapping]] = ...) -> None: ...

class DataScope(_message.Message):
    __slots__ = ("family_ids",)
    FAMILY_IDS_FIELD_NUMBER: _ClassVar[int]
    family_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, family_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class ClinVarMask(_message.Message):
    __slots__ = ("small_variants", "structural_variants")
    class Interval(_message.Message):
        __slots__ = ("chromosome", "start", "end")
        CHROMOSOME_FIELD_NUMBER: _ClassVar[int]
        START_FIELD_NUMBER: _ClassVar[int]
        END_FIELD_NUMBER: _ClassVar[int]
        chromosome: str
        start: int
        end: int
        def __init__(self, chromosome: _Optional[str] = ..., start: _Optional[int] = ..., end: _Optional[int] = ...) -> None: ...
    SMALL_VARIANTS_FIELD_NUMBER: _ClassVar[int]
    STRUCTURAL_VARIANTS_FIELD_NUMBER: _ClassVar[int]
    small_variants: _containers.RepeatedCompositeFieldContainer[ClinVarMask.Interval]
    structural_variants: _containers.RepeatedCompositeFieldContainer[ClinVarMask.Interval]
    def __init__(self, small_variants: _Optional[_Iterable[_Union[ClinVarMask.Interval, _Mapping]]] = ..., structural_variants: _Optional[_Iterable[_Union[ClinVarMask.Interval, _Mapping]]] = ...) -> None: ...

class GetAccessRequest(_message.Message):
    __slots__ = ("email",)
    EMAIL_FIELD_NUMBER: _ClassVar[int]
    email: str
    def __init__(self, email: _Optional[str] = ...) -> None: ...

class GetAccessResponse(_message.Message):
    __slots__ = ("projects",)
    PROJECTS_FIELD_NUMBER: _ClassVar[int]
    projects: _containers.RepeatedCompositeFieldContainer[ProjectGrant]
    def __init__(self, projects: _Optional[_Iterable[_Union[ProjectGrant, _Mapping]]] = ...) -> None: ...

class CallerClaim(_message.Message):
    __slots__ = ("calling_as", "session_token", "lease_epoch")
    CALLING_AS_FIELD_NUMBER: _ClassVar[int]
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    LEASE_EPOCH_FIELD_NUMBER: _ClassVar[int]
    calling_as: _sandbox_options_pb2.CallingAs
    session_token: str
    lease_epoch: int
    def __init__(self, calling_as: _Optional[_Union[_sandbox_options_pb2.CallingAs, str]] = ..., session_token: _Optional[str] = ..., lease_epoch: _Optional[int] = ...) -> None: ...
