from buf.validate import validate_pb2 as _validate_pb2
from themis.widgets.models import widget_pb2 as _widget_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable
from typing import ClassVar as _ClassVar, Optional as _Optional

DESCRIPTOR: _descriptor.FileDescriptor

class CaseOverview(_message.Message):
    __slots__ = ("summary_accurate", "note", "phenotype_summary", "highlighted_term_ids", "highlighted_features")
    SUMMARY_ACCURATE_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    PHENOTYPE_SUMMARY_FIELD_NUMBER: _ClassVar[int]
    HIGHLIGHTED_TERM_IDS_FIELD_NUMBER: _ClassVar[int]
    HIGHLIGHTED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    summary_accurate: bool
    note: str
    phenotype_summary: str
    highlighted_term_ids: _containers.RepeatedScalarFieldContainer[str]
    highlighted_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, summary_accurate: _Optional[bool] = ..., note: _Optional[str] = ..., phenotype_summary: _Optional[str] = ..., highlighted_term_ids: _Optional[_Iterable[str]] = ..., highlighted_features: _Optional[_Iterable[str]] = ...) -> None: ...
