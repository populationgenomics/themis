from buf.validate import validate_pb2 as _validate_pb2
from themis.rpc import literature_pb2 as _literature_pb2
from themis.rpc import sample_metadata_pb2 as _sample_metadata_pb2
from themis.rpc import sheaf_pb2 as _sheaf_pb2
from themis.rpc import splice_pb2 as _splice_pb2
from themis.workbench.models import workbench_pb2 as _workbench_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ReadWorkspaceRefDocRequest(_message.Message):
    __slots__ = ("analysis_id",)
    ANALYSIS_ID_FIELD_NUMBER: _ClassVar[int]
    analysis_id: str
    def __init__(self, analysis_id: _Optional[str] = ...) -> None: ...

class ListWorkspacePacksRequest(_message.Message):
    __slots__ = ("analysis_id",)
    ANALYSIS_ID_FIELD_NUMBER: _ClassVar[int]
    analysis_id: str
    def __init__(self, analysis_id: _Optional[str] = ...) -> None: ...

class PublishWorkspaceRequest(_message.Message):
    __slots__ = ("analysis_id", "intent", "pack_bytes")
    ANALYSIS_ID_FIELD_NUMBER: _ClassVar[int]
    INTENT_FIELD_NUMBER: _ClassVar[int]
    PACK_BYTES_FIELD_NUMBER: _ClassVar[int]
    analysis_id: str
    intent: _sheaf_pb2.PublishIntent
    pack_bytes: _containers.RepeatedScalarFieldContainer[bytes]
    def __init__(self, analysis_id: _Optional[str] = ..., intent: _Optional[_Union[_sheaf_pb2.PublishIntent, _Mapping]] = ..., pack_bytes: _Optional[_Iterable[bytes]] = ...) -> None: ...

class SpliceAi2NotScored(_message.Message):
    __slots__ = ("reason", "detail")
    class Reason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        REASON_UNSPECIFIED: _ClassVar[SpliceAi2NotScored.Reason]
        REASON_VARIANT_INVALID: _ClassVar[SpliceAi2NotScored.Reason]
        REASON_POSITION_NOT_SERVED: _ClassVar[SpliceAi2NotScored.Reason]
        REASON_POSITION_NOT_SCORABLE: _ClassVar[SpliceAi2NotScored.Reason]
    REASON_UNSPECIFIED: SpliceAi2NotScored.Reason
    REASON_VARIANT_INVALID: SpliceAi2NotScored.Reason
    REASON_POSITION_NOT_SERVED: SpliceAi2NotScored.Reason
    REASON_POSITION_NOT_SCORABLE: SpliceAi2NotScored.Reason
    REASON_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    reason: SpliceAi2NotScored.Reason
    detail: str
    def __init__(self, reason: _Optional[_Union[SpliceAi2NotScored.Reason, str]] = ..., detail: _Optional[str] = ...) -> None: ...

class SpliceAi2Outcome(_message.Message):
    __slots__ = ("scores", "not_scored")
    SCORES_FIELD_NUMBER: _ClassVar[int]
    NOT_SCORED_FIELD_NUMBER: _ClassVar[int]
    scores: _splice_pb2.PredictSpliceAi2Response
    not_scored: SpliceAi2NotScored
    def __init__(self, scores: _Optional[_Union[_splice_pb2.PredictSpliceAi2Response, _Mapping]] = ..., not_scored: _Optional[_Union[SpliceAi2NotScored, _Mapping]] = ...) -> None: ...
