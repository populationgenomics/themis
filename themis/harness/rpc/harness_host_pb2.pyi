import datetime

from buf.validate import validate_pb2 as _validate_pb2
from google.protobuf import timestamp_pb2 as _timestamp_pb2
from themis.rpc import sandbox_options_pb2 as _sandbox_options_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class RunToolRequest(_message.Message):
    __slots__ = ("tool", "call_id", "arguments", "trace_context")
    class TraceContextEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    TOOL_FIELD_NUMBER: _ClassVar[int]
    CALL_ID_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_FIELD_NUMBER: _ClassVar[int]
    TRACE_CONTEXT_FIELD_NUMBER: _ClassVar[int]
    tool: str
    call_id: str
    arguments: str
    trace_context: _containers.ScalarMap[str, str]
    def __init__(self, tool: _Optional[str] = ..., call_id: _Optional[str] = ..., arguments: _Optional[str] = ..., trace_context: _Optional[_Mapping[str, str]] = ...) -> None: ...

class ToolImage(_message.Message):
    __slots__ = ("data", "mime_type")
    DATA_FIELD_NUMBER: _ClassVar[int]
    MIME_TYPE_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    mime_type: str
    def __init__(self, data: _Optional[bytes] = ..., mime_type: _Optional[str] = ...) -> None: ...

class ToolContent(_message.Message):
    __slots__ = ("text", "image")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    IMAGE_FIELD_NUMBER: _ClassVar[int]
    text: str
    image: ToolImage
    def __init__(self, text: _Optional[str] = ..., image: _Optional[_Union[ToolImage, _Mapping]] = ...) -> None: ...

class ToolDiagnostic(_message.Message):
    __slots__ = ("severity", "message", "code")
    class Severity(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        SEVERITY_UNSPECIFIED: _ClassVar[ToolDiagnostic.Severity]
        SEVERITY_INFO: _ClassVar[ToolDiagnostic.Severity]
        SEVERITY_WARN: _ClassVar[ToolDiagnostic.Severity]
        SEVERITY_ERROR: _ClassVar[ToolDiagnostic.Severity]
    SEVERITY_UNSPECIFIED: ToolDiagnostic.Severity
    SEVERITY_INFO: ToolDiagnostic.Severity
    SEVERITY_WARN: ToolDiagnostic.Severity
    SEVERITY_ERROR: ToolDiagnostic.Severity
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    CODE_FIELD_NUMBER: _ClassVar[int]
    severity: ToolDiagnostic.Severity
    message: str
    code: str
    def __init__(self, severity: _Optional[_Union[ToolDiagnostic.Severity, str]] = ..., message: _Optional[str] = ..., code: _Optional[str] = ...) -> None: ...

class ToolResult(_message.Message):
    __slots__ = ("content", "is_error", "details", "diagnostics")
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    IS_ERROR_FIELD_NUMBER: _ClassVar[int]
    DETAILS_FIELD_NUMBER: _ClassVar[int]
    DIAGNOSTICS_FIELD_NUMBER: _ClassVar[int]
    content: _containers.RepeatedCompositeFieldContainer[ToolContent]
    is_error: bool
    details: str
    diagnostics: _containers.RepeatedCompositeFieldContainer[ToolDiagnostic]
    def __init__(self, content: _Optional[_Iterable[_Union[ToolContent, _Mapping]]] = ..., is_error: _Optional[bool] = ..., details: _Optional[str] = ..., diagnostics: _Optional[_Iterable[_Union[ToolDiagnostic, _Mapping]]] = ...) -> None: ...

class ToolOutput(_message.Message):
    __slots__ = ("data", "skipped")
    class Skipped(_message.Message):
        __slots__ = ("bytes", "newlines", "ends_with_newline")
        BYTES_FIELD_NUMBER: _ClassVar[int]
        NEWLINES_FIELD_NUMBER: _ClassVar[int]
        ENDS_WITH_NEWLINE_FIELD_NUMBER: _ClassVar[int]
        bytes: int
        newlines: int
        ends_with_newline: bool
        def __init__(self, bytes: _Optional[int] = ..., newlines: _Optional[int] = ..., ends_with_newline: _Optional[bool] = ...) -> None: ...
    DATA_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    skipped: ToolOutput.Skipped
    def __init__(self, data: _Optional[bytes] = ..., skipped: _Optional[_Union[ToolOutput.Skipped, _Mapping]] = ...) -> None: ...

class RunToolResponse(_message.Message):
    __slots__ = ("output", "result")
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    output: ToolOutput
    result: ToolResult
    def __init__(self, output: _Optional[_Union[ToolOutput, _Mapping]] = ..., result: _Optional[_Union[ToolResult, _Mapping]] = ...) -> None: ...

class IdleRequest(_message.Message):
    __slots__ = ("earliest_timer_at",)
    EARLIEST_TIMER_AT_FIELD_NUMBER: _ClassVar[int]
    earliest_timer_at: _timestamp_pb2.Timestamp
    def __init__(self, earliest_timer_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class IdleResponse(_message.Message):
    __slots__ = ("answer",)
    class Answer(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        ANSWER_UNSPECIFIED: _ClassVar[IdleResponse.Answer]
        ANSWER_STOP: _ClassVar[IdleResponse.Answer]
        ANSWER_CONTINUE: _ClassVar[IdleResponse.Answer]
    ANSWER_UNSPECIFIED: IdleResponse.Answer
    ANSWER_STOP: IdleResponse.Answer
    ANSWER_CONTINUE: IdleResponse.Answer
    ANSWER_FIELD_NUMBER: _ClassVar[int]
    answer: IdleResponse.Answer
    def __init__(self, answer: _Optional[_Union[IdleResponse.Answer, str]] = ...) -> None: ...

class ExportTelemetryRequest(_message.Message):
    __slots__ = ("traces", "metrics")
    TRACES_FIELD_NUMBER: _ClassVar[int]
    METRICS_FIELD_NUMBER: _ClassVar[int]
    traces: bytes
    metrics: bytes
    def __init__(self, traces: _Optional[bytes] = ..., metrics: _Optional[bytes] = ...) -> None: ...

class ExportTelemetryResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
