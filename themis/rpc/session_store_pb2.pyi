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

class RecordKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    RECORD_KIND_UNSPECIFIED: _ClassVar[RecordKind]
    RECORD_KIND_CONVERSATION: _ClassVar[RecordKind]
    RECORD_KIND_ENTRY: _ClassVar[RecordKind]
    RECORD_KIND_TASK: _ClassVar[RecordKind]
    RECORD_KIND_SUBMISSION: _ClassVar[RecordKind]
    RECORD_KIND_DOCUMENT: _ClassVar[RecordKind]

class ScanOrder(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    SCAN_ORDER_UNSPECIFIED: _ClassVar[ScanOrder]
    SCAN_ORDER_ASCENDING: _ClassVar[ScanOrder]
    SCAN_ORDER_DESCENDING: _ClassVar[ScanOrder]

class LeaseState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    LEASE_STATE_UNSPECIFIED: _ClassVar[LeaseState]
    LEASE_STATE_NOT_GRANTED: _ClassVar[LeaseState]
    LEASE_STATE_LIVE: _ClassVar[LeaseState]
    LEASE_STATE_RELEASED: _ClassVar[LeaseState]
    LEASE_STATE_EXPIRED: _ClassVar[LeaseState]
RECORD_KIND_UNSPECIFIED: RecordKind
RECORD_KIND_CONVERSATION: RecordKind
RECORD_KIND_ENTRY: RecordKind
RECORD_KIND_TASK: RecordKind
RECORD_KIND_SUBMISSION: RecordKind
RECORD_KIND_DOCUMENT: RecordKind
SCAN_ORDER_UNSPECIFIED: ScanOrder
SCAN_ORDER_ASCENDING: ScanOrder
SCAN_ORDER_DESCENDING: ScanOrder
LEASE_STATE_UNSPECIFIED: LeaseState
LEASE_STATE_NOT_GRANTED: LeaseState
LEASE_STATE_LIVE: LeaseState
LEASE_STATE_RELEASED: LeaseState
LEASE_STATE_EXPIRED: LeaseState

class TakeLeaseRequest(_message.Message):
    __slots__ = ("holder", "storage_format")
    HOLDER_FIELD_NUMBER: _ClassVar[int]
    STORAGE_FORMAT_FIELD_NUMBER: _ClassVar[int]
    holder: str
    storage_format: int
    def __init__(self, holder: _Optional[str] = ..., storage_format: _Optional[int] = ...) -> None: ...

class LeaseGrant(_message.Message):
    __slots__ = ("epoch", "expires_at")
    EPOCH_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    epoch: int
    expires_at: _timestamp_pb2.Timestamp
    def __init__(self, epoch: _Optional[int] = ..., expires_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class LeaseHeldElsewhere(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class NoWork(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class TakeLeaseResponse(_message.Message):
    __slots__ = ("granted", "held_elsewhere", "no_work")
    GRANTED_FIELD_NUMBER: _ClassVar[int]
    HELD_ELSEWHERE_FIELD_NUMBER: _ClassVar[int]
    NO_WORK_FIELD_NUMBER: _ClassVar[int]
    granted: LeaseGrant
    held_elsewhere: LeaseHeldElsewhere
    no_work: NoWork
    def __init__(self, granted: _Optional[_Union[LeaseGrant, _Mapping]] = ..., held_elsewhere: _Optional[_Union[LeaseHeldElsewhere, _Mapping]] = ..., no_work: _Optional[_Union[NoWork, _Mapping]] = ...) -> None: ...

class RenewLeaseRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class RenewLeaseResponse(_message.Message):
    __slots__ = ("expires_at",)
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    expires_at: _timestamp_pb2.Timestamp
    def __init__(self, expires_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class ReleaseLeaseRequest(_message.Message):
    __slots__ = ("no_timer", "earliest_timer_at", "workspace_not_saved_reason")
    class NoTimer(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    NO_TIMER_FIELD_NUMBER: _ClassVar[int]
    EARLIEST_TIMER_AT_FIELD_NUMBER: _ClassVar[int]
    WORKSPACE_NOT_SAVED_REASON_FIELD_NUMBER: _ClassVar[int]
    no_timer: ReleaseLeaseRequest.NoTimer
    earliest_timer_at: _timestamp_pb2.Timestamp
    workspace_not_saved_reason: str
    def __init__(self, no_timer: _Optional[_Union[ReleaseLeaseRequest.NoTimer, _Mapping]] = ..., earliest_timer_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., workspace_not_saved_reason: _Optional[str] = ...) -> None: ...

class ReleaseLeaseResponse(_message.Message):
    __slots__ = ("result",)
    class Result(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        RESULT_UNSPECIFIED: _ClassVar[ReleaseLeaseResponse.Result]
        RESULT_RELEASED: _ClassVar[ReleaseLeaseResponse.Result]
        RESULT_KEPT_FOR_UNREAD_INBOUND: _ClassVar[ReleaseLeaseResponse.Result]
    RESULT_UNSPECIFIED: ReleaseLeaseResponse.Result
    RESULT_RELEASED: ReleaseLeaseResponse.Result
    RESULT_KEPT_FOR_UNREAD_INBOUND: ReleaseLeaseResponse.Result
    RESULT_FIELD_NUMBER: _ClassVar[int]
    result: ReleaseLeaseResponse.Result
    def __init__(self, result: _Optional[_Union[ReleaseLeaseResponse.Result, str]] = ...) -> None: ...

class RecordStartFailureRequest(_message.Message):
    __slots__ = ("holder", "reason", "final")
    HOLDER_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    FINAL_FIELD_NUMBER: _ClassVar[int]
    holder: str
    reason: str
    final: bool
    def __init__(self, holder: _Optional[str] = ..., reason: _Optional[str] = ..., final: _Optional[bool] = ...) -> None: ...

class RecordStartFailureResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReadCountersRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReadCountersResponse(_message.Message):
    __slots__ = ("next_id", "next_seq")
    NEXT_ID_FIELD_NUMBER: _ClassVar[int]
    NEXT_SEQ_FIELD_NUMBER: _ClassVar[int]
    next_id: int
    next_seq: int
    def __init__(self, next_id: _Optional[int] = ..., next_seq: _Optional[int] = ...) -> None: ...

class ReadRecordRequest(_message.Message):
    __slots__ = ("kind", "id")
    KIND_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    kind: RecordKind
    id: int
    def __init__(self, kind: _Optional[_Union[RecordKind, str]] = ..., id: _Optional[int] = ...) -> None: ...

class ReadRecordResponse(_message.Message):
    __slots__ = ("record",)
    RECORD_FIELD_NUMBER: _ClassVar[int]
    record: str
    def __init__(self, record: _Optional[str] = ...) -> None: ...

class ScanConversationsRequest(_message.Message):
    __slots__ = ("owner_conversation_id", "owner_task_id", "order", "after_id", "limit")
    OWNER_CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    OWNER_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ORDER_FIELD_NUMBER: _ClassVar[int]
    AFTER_ID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    owner_conversation_id: int
    owner_task_id: int
    order: ScanOrder
    after_id: int
    limit: int
    def __init__(self, owner_conversation_id: _Optional[int] = ..., owner_task_id: _Optional[int] = ..., order: _Optional[_Union[ScanOrder, str]] = ..., after_id: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class RecordPage(_message.Message):
    __slots__ = ("records", "more")
    RECORDS_FIELD_NUMBER: _ClassVar[int]
    MORE_FIELD_NUMBER: _ClassVar[int]
    records: _containers.RepeatedScalarFieldContainer[str]
    more: bool
    def __init__(self, records: _Optional[_Iterable[str]] = ..., more: _Optional[bool] = ...) -> None: ...

class Entry(_message.Message):
    __slots__ = ("record", "commit_seq")
    RECORD_FIELD_NUMBER: _ClassVar[int]
    COMMIT_SEQ_FIELD_NUMBER: _ClassVar[int]
    record: str
    commit_seq: int
    def __init__(self, record: _Optional[str] = ..., commit_seq: _Optional[int] = ...) -> None: ...

class ScanEntriesRequest(_message.Message):
    __slots__ = ("conversation_id", "min_id", "max_id", "head_markers_only", "order", "limit")
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    MIN_ID_FIELD_NUMBER: _ClassVar[int]
    MAX_ID_FIELD_NUMBER: _ClassVar[int]
    HEAD_MARKERS_ONLY_FIELD_NUMBER: _ClassVar[int]
    ORDER_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    conversation_id: int
    min_id: int
    max_id: int
    head_markers_only: bool
    order: ScanOrder
    limit: int
    def __init__(self, conversation_id: _Optional[int] = ..., min_id: _Optional[int] = ..., max_id: _Optional[int] = ..., head_markers_only: _Optional[bool] = ..., order: _Optional[_Union[ScanOrder, str]] = ..., limit: _Optional[int] = ...) -> None: ...

class ScanEntriesResponse(_message.Message):
    __slots__ = ("entries", "more")
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    MORE_FIELD_NUMBER: _ClassVar[int]
    entries: _containers.RepeatedCompositeFieldContainer[Entry]
    more: bool
    def __init__(self, entries: _Optional[_Iterable[_Union[Entry, _Mapping]]] = ..., more: _Optional[bool] = ...) -> None: ...

class ScanTasksRequest(_message.Message):
    __slots__ = ("conversation_id", "kind", "status", "abort_requested", "background", "order", "after_id", "limit")
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ABORT_REQUESTED_FIELD_NUMBER: _ClassVar[int]
    BACKGROUND_FIELD_NUMBER: _ClassVar[int]
    ORDER_FIELD_NUMBER: _ClassVar[int]
    AFTER_ID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    conversation_id: int
    kind: str
    status: str
    abort_requested: bool
    background: bool
    order: ScanOrder
    after_id: int
    limit: int
    def __init__(self, conversation_id: _Optional[int] = ..., kind: _Optional[str] = ..., status: _Optional[str] = ..., abort_requested: _Optional[bool] = ..., background: _Optional[bool] = ..., order: _Optional[_Union[ScanOrder, str]] = ..., after_id: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class ScanSubmissionsRequest(_message.Message):
    __slots__ = ("conversation_id", "status", "request_id", "order", "after_id", "limit")
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    ORDER_FIELD_NUMBER: _ClassVar[int]
    AFTER_ID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    conversation_id: int
    status: str
    request_id: str
    order: ScanOrder
    after_id: int
    limit: int
    def __init__(self, conversation_id: _Optional[int] = ..., status: _Optional[str] = ..., request_id: _Optional[str] = ..., order: _Optional[_Union[ScanOrder, str]] = ..., after_id: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class DocumentScope(_message.Message):
    __slots__ = ("session", "conversation_id", "task_id")
    class Session(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    SESSION_FIELD_NUMBER: _ClassVar[int]
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    session: DocumentScope.Session
    conversation_id: int
    task_id: int
    def __init__(self, session: _Optional[_Union[DocumentScope.Session, _Mapping]] = ..., conversation_id: _Optional[int] = ..., task_id: _Optional[int] = ...) -> None: ...

class DocumentAddress(_message.Message):
    __slots__ = ("kind", "scope", "key")
    KIND_FIELD_NUMBER: _ClassVar[int]
    SCOPE_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    kind: str
    scope: DocumentScope
    key: str
    def __init__(self, kind: _Optional[str] = ..., scope: _Optional[_Union[DocumentScope, _Mapping]] = ..., key: _Optional[str] = ...) -> None: ...

class DocumentRevision(_message.Message):
    __slots__ = ("seq", "kind", "version", "content")
    class Kind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        KIND_UNSPECIFIED: _ClassVar[DocumentRevision.Kind]
        KIND_BASE: _ClassVar[DocumentRevision.Kind]
        KIND_DELTA: _ClassVar[DocumentRevision.Kind]
    KIND_UNSPECIFIED: DocumentRevision.Kind
    KIND_BASE: DocumentRevision.Kind
    KIND_DELTA: DocumentRevision.Kind
    SEQ_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    seq: int
    kind: DocumentRevision.Kind
    version: int
    content: str
    def __init__(self, seq: _Optional[int] = ..., kind: _Optional[_Union[DocumentRevision.Kind, str]] = ..., version: _Optional[int] = ..., content: _Optional[str] = ...) -> None: ...

class DocumentState(_message.Message):
    __slots__ = ("record", "base", "deltas", "more")
    RECORD_FIELD_NUMBER: _ClassVar[int]
    BASE_FIELD_NUMBER: _ClassVar[int]
    DELTAS_FIELD_NUMBER: _ClassVar[int]
    MORE_FIELD_NUMBER: _ClassVar[int]
    record: str
    base: DocumentRevision
    deltas: _containers.RepeatedCompositeFieldContainer[DocumentRevision]
    more: bool
    def __init__(self, record: _Optional[str] = ..., base: _Optional[_Union[DocumentRevision, _Mapping]] = ..., deltas: _Optional[_Iterable[_Union[DocumentRevision, _Mapping]]] = ..., more: _Optional[bool] = ...) -> None: ...

class FindDocumentRequest(_message.Message):
    __slots__ = ("address", "at_seq")
    ADDRESS_FIELD_NUMBER: _ClassVar[int]
    AT_SEQ_FIELD_NUMBER: _ClassVar[int]
    address: DocumentAddress
    at_seq: int
    def __init__(self, address: _Optional[_Union[DocumentAddress, _Mapping]] = ..., at_seq: _Optional[int] = ...) -> None: ...

class FindDocumentResponse(_message.Message):
    __slots__ = ("record",)
    RECORD_FIELD_NUMBER: _ClassVar[int]
    record: str
    def __init__(self, record: _Optional[str] = ...) -> None: ...

class ReadDocumentRequest(_message.Message):
    __slots__ = ("id", "at_seq", "held_seq")
    ID_FIELD_NUMBER: _ClassVar[int]
    AT_SEQ_FIELD_NUMBER: _ClassVar[int]
    HELD_SEQ_FIELD_NUMBER: _ClassVar[int]
    id: int
    at_seq: int
    held_seq: int
    def __init__(self, id: _Optional[int] = ..., at_seq: _Optional[int] = ..., held_seq: _Optional[int] = ...) -> None: ...

class ReadDocumentResponse(_message.Message):
    __slots__ = ("document",)
    DOCUMENT_FIELD_NUMBER: _ClassVar[int]
    document: DocumentState
    def __init__(self, document: _Optional[_Union[DocumentState, _Mapping]] = ...) -> None: ...

class ScanDocumentsRequest(_message.Message):
    __slots__ = ("scope", "kind", "at_seq", "after_id", "limit")
    SCOPE_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    AT_SEQ_FIELD_NUMBER: _ClassVar[int]
    AFTER_ID_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    scope: DocumentScope
    kind: str
    at_seq: int
    after_id: int
    limit: int
    def __init__(self, scope: _Optional[_Union[DocumentScope, _Mapping]] = ..., kind: _Optional[str] = ..., at_seq: _Optional[int] = ..., after_id: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class ReadCommitStateRequest(_message.Message):
    __slots__ = ("ids", "document_ids", "addresses")
    IDS_FIELD_NUMBER: _ClassVar[int]
    DOCUMENT_IDS_FIELD_NUMBER: _ClassVar[int]
    ADDRESSES_FIELD_NUMBER: _ClassVar[int]
    ids: _containers.RepeatedScalarFieldContainer[int]
    document_ids: _containers.RepeatedScalarFieldContainer[int]
    addresses: _containers.RepeatedCompositeFieldContainer[DocumentAddress]
    def __init__(self, ids: _Optional[_Iterable[int]] = ..., document_ids: _Optional[_Iterable[int]] = ..., addresses: _Optional[_Iterable[_Union[DocumentAddress, _Mapping]]] = ...) -> None: ...

class ReadCommitStateResponse(_message.Message):
    __slots__ = ("taken_ids", "documents", "current_documents")
    class TakenId(_message.Message):
        __slots__ = ("id", "kind")
        ID_FIELD_NUMBER: _ClassVar[int]
        KIND_FIELD_NUMBER: _ClassVar[int]
        id: int
        kind: RecordKind
        def __init__(self, id: _Optional[int] = ..., kind: _Optional[_Union[RecordKind, str]] = ...) -> None: ...
    class StoredDocument(_message.Message):
        __slots__ = ("record", "latest_version")
        RECORD_FIELD_NUMBER: _ClassVar[int]
        LATEST_VERSION_FIELD_NUMBER: _ClassVar[int]
        record: str
        latest_version: int
        def __init__(self, record: _Optional[str] = ..., latest_version: _Optional[int] = ...) -> None: ...
    class CurrentDocument(_message.Message):
        __slots__ = ("address", "document_id")
        ADDRESS_FIELD_NUMBER: _ClassVar[int]
        DOCUMENT_ID_FIELD_NUMBER: _ClassVar[int]
        address: DocumentAddress
        document_id: int
        def __init__(self, address: _Optional[_Union[DocumentAddress, _Mapping]] = ..., document_id: _Optional[int] = ...) -> None: ...
    TAKEN_IDS_FIELD_NUMBER: _ClassVar[int]
    DOCUMENTS_FIELD_NUMBER: _ClassVar[int]
    CURRENT_DOCUMENTS_FIELD_NUMBER: _ClassVar[int]
    taken_ids: _containers.RepeatedCompositeFieldContainer[ReadCommitStateResponse.TakenId]
    documents: _containers.RepeatedCompositeFieldContainer[ReadCommitStateResponse.StoredDocument]
    current_documents: _containers.RepeatedCompositeFieldContainer[ReadCommitStateResponse.CurrentDocument]
    def __init__(self, taken_ids: _Optional[_Iterable[_Union[ReadCommitStateResponse.TakenId, _Mapping]]] = ..., documents: _Optional[_Iterable[_Union[ReadCommitStateResponse.StoredDocument, _Mapping]]] = ..., current_documents: _Optional[_Iterable[_Union[ReadCommitStateResponse.CurrentDocument, _Mapping]]] = ...) -> None: ...

class ConversationRow(_message.Message):
    __slots__ = ("id", "owner", "record")
    class Owner(_message.Message):
        __slots__ = ("conversation_id", "task_id")
        CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
        TASK_ID_FIELD_NUMBER: _ClassVar[int]
        conversation_id: int
        task_id: int
        def __init__(self, conversation_id: _Optional[int] = ..., task_id: _Optional[int] = ...) -> None: ...
    ID_FIELD_NUMBER: _ClassVar[int]
    OWNER_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    owner: ConversationRow.Owner
    record: str
    def __init__(self, id: _Optional[int] = ..., owner: _Optional[_Union[ConversationRow.Owner, _Mapping]] = ..., record: _Optional[str] = ...) -> None: ...

class EntryRow(_message.Message):
    __slots__ = ("id", "conversation_id", "head", "commit_seq", "record")
    ID_FIELD_NUMBER: _ClassVar[int]
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    HEAD_FIELD_NUMBER: _ClassVar[int]
    COMMIT_SEQ_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    conversation_id: int
    head: int
    commit_seq: int
    record: str
    def __init__(self, id: _Optional[int] = ..., conversation_id: _Optional[int] = ..., head: _Optional[int] = ..., commit_seq: _Optional[int] = ..., record: _Optional[str] = ...) -> None: ...

class TaskRow(_message.Message):
    __slots__ = ("id", "conversation_id", "kind", "status", "abort_requested", "background", "record")
    ID_FIELD_NUMBER: _ClassVar[int]
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ABORT_REQUESTED_FIELD_NUMBER: _ClassVar[int]
    BACKGROUND_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    conversation_id: int
    kind: str
    status: str
    abort_requested: bool
    background: bool
    record: str
    def __init__(self, id: _Optional[int] = ..., conversation_id: _Optional[int] = ..., kind: _Optional[str] = ..., status: _Optional[str] = ..., abort_requested: _Optional[bool] = ..., background: _Optional[bool] = ..., record: _Optional[str] = ...) -> None: ...

class SubmissionRow(_message.Message):
    __slots__ = ("id", "conversation_id", "request_id", "status", "record")
    ID_FIELD_NUMBER: _ClassVar[int]
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    conversation_id: int
    request_id: str
    status: str
    record: str
    def __init__(self, id: _Optional[int] = ..., conversation_id: _Optional[int] = ..., request_id: _Optional[str] = ..., status: _Optional[str] = ..., record: _Optional[str] = ...) -> None: ...

class DocumentRow(_message.Message):
    __slots__ = ("id", "address", "created_seq", "retired_seq", "record")
    ID_FIELD_NUMBER: _ClassVar[int]
    ADDRESS_FIELD_NUMBER: _ClassVar[int]
    CREATED_SEQ_FIELD_NUMBER: _ClassVar[int]
    RETIRED_SEQ_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    address: DocumentAddress
    created_seq: int
    retired_seq: int
    record: str
    def __init__(self, id: _Optional[int] = ..., address: _Optional[_Union[DocumentAddress, _Mapping]] = ..., created_seq: _Optional[int] = ..., retired_seq: _Optional[int] = ..., record: _Optional[str] = ...) -> None: ...

class DocumentRetirement(_message.Message):
    __slots__ = ("id", "retired_seq", "record")
    ID_FIELD_NUMBER: _ClassVar[int]
    RETIRED_SEQ_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    id: int
    retired_seq: int
    record: str
    def __init__(self, id: _Optional[int] = ..., retired_seq: _Optional[int] = ..., record: _Optional[str] = ...) -> None: ...

class DocumentRevisionRow(_message.Message):
    __slots__ = ("document_id", "revision")
    DOCUMENT_ID_FIELD_NUMBER: _ClassVar[int]
    REVISION_FIELD_NUMBER: _ClassVar[int]
    document_id: int
    revision: DocumentRevision
    def __init__(self, document_id: _Optional[int] = ..., revision: _Optional[_Union[DocumentRevision, _Mapping]] = ...) -> None: ...

class RowChange(_message.Message):
    __slots__ = ("insert_conversation", "insert_entry", "upsert_task", "upsert_submission", "insert_document", "retire_document", "delete_document_revisions", "insert_document_revision")
    INSERT_CONVERSATION_FIELD_NUMBER: _ClassVar[int]
    INSERT_ENTRY_FIELD_NUMBER: _ClassVar[int]
    UPSERT_TASK_FIELD_NUMBER: _ClassVar[int]
    UPSERT_SUBMISSION_FIELD_NUMBER: _ClassVar[int]
    INSERT_DOCUMENT_FIELD_NUMBER: _ClassVar[int]
    RETIRE_DOCUMENT_FIELD_NUMBER: _ClassVar[int]
    DELETE_DOCUMENT_REVISIONS_FIELD_NUMBER: _ClassVar[int]
    INSERT_DOCUMENT_REVISION_FIELD_NUMBER: _ClassVar[int]
    insert_conversation: ConversationRow
    insert_entry: EntryRow
    upsert_task: TaskRow
    upsert_submission: SubmissionRow
    insert_document: DocumentRow
    retire_document: DocumentRetirement
    delete_document_revisions: int
    insert_document_revision: DocumentRevisionRow
    def __init__(self, insert_conversation: _Optional[_Union[ConversationRow, _Mapping]] = ..., insert_entry: _Optional[_Union[EntryRow, _Mapping]] = ..., upsert_task: _Optional[_Union[TaskRow, _Mapping]] = ..., upsert_submission: _Optional[_Union[SubmissionRow, _Mapping]] = ..., insert_document: _Optional[_Union[DocumentRow, _Mapping]] = ..., retire_document: _Optional[_Union[DocumentRetirement, _Mapping]] = ..., delete_document_revisions: _Optional[int] = ..., insert_document_revision: _Optional[_Union[DocumentRevisionRow, _Mapping]] = ...) -> None: ...

class CommitRequest(_message.Message):
    __slots__ = ("expected_next_seq", "next_seq", "next_id", "changes", "commit_token")
    EXPECTED_NEXT_SEQ_FIELD_NUMBER: _ClassVar[int]
    NEXT_SEQ_FIELD_NUMBER: _ClassVar[int]
    NEXT_ID_FIELD_NUMBER: _ClassVar[int]
    CHANGES_FIELD_NUMBER: _ClassVar[int]
    COMMIT_TOKEN_FIELD_NUMBER: _ClassVar[int]
    expected_next_seq: int
    next_seq: int
    next_id: int
    changes: _containers.RepeatedCompositeFieldContainer[RowChange]
    commit_token: str
    def __init__(self, expected_next_seq: _Optional[int] = ..., next_seq: _Optional[int] = ..., next_id: _Optional[int] = ..., changes: _Optional[_Iterable[_Union[RowChange, _Mapping]]] = ..., commit_token: _Optional[str] = ...) -> None: ...

class CommitResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class InboundMessage(_message.Message):
    __slots__ = ("kickoff", "steer", "interrupt")
    class Kickoff(_message.Message):
        __slots__ = ("text", "model_id", "effort")
        TEXT_FIELD_NUMBER: _ClassVar[int]
        MODEL_ID_FIELD_NUMBER: _ClassVar[int]
        EFFORT_FIELD_NUMBER: _ClassVar[int]
        text: str
        model_id: str
        effort: str
        def __init__(self, text: _Optional[str] = ..., model_id: _Optional[str] = ..., effort: _Optional[str] = ...) -> None: ...
    class Steer(_message.Message):
        __slots__ = ("text",)
        TEXT_FIELD_NUMBER: _ClassVar[int]
        text: str
        def __init__(self, text: _Optional[str] = ...) -> None: ...
    class Interrupt(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    KICKOFF_FIELD_NUMBER: _ClassVar[int]
    STEER_FIELD_NUMBER: _ClassVar[int]
    INTERRUPT_FIELD_NUMBER: _ClassVar[int]
    kickoff: InboundMessage.Kickoff
    steer: InboundMessage.Steer
    interrupt: InboundMessage.Interrupt
    def __init__(self, kickoff: _Optional[_Union[InboundMessage.Kickoff, _Mapping]] = ..., steer: _Optional[_Union[InboundMessage.Steer, _Mapping]] = ..., interrupt: _Optional[_Union[InboundMessage.Interrupt, _Mapping]] = ...) -> None: ...

class Inbound(_message.Message):
    __slots__ = ("request_id", "message", "appended_at")
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    APPENDED_AT_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    message: InboundMessage
    appended_at: _timestamp_pb2.Timestamp
    def __init__(self, request_id: _Optional[str] = ..., message: _Optional[_Union[InboundMessage, _Mapping]] = ..., appended_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class AppendInboundRequest(_message.Message):
    __slots__ = ("request_id", "message")
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    message: InboundMessage
    def __init__(self, request_id: _Optional[str] = ..., message: _Optional[_Union[InboundMessage, _Mapping]] = ...) -> None: ...

class AppendInboundResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class FindInboundRequest(_message.Message):
    __slots__ = ("request_id",)
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    def __init__(self, request_id: _Optional[str] = ...) -> None: ...

class FindInboundResponse(_message.Message):
    __slots__ = ("inbound",)
    INBOUND_FIELD_NUMBER: _ClassVar[int]
    inbound: Inbound
    def __init__(self, inbound: _Optional[_Union[Inbound, _Mapping]] = ...) -> None: ...

class ReadInboundRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReadInboundResponse(_message.Message):
    __slots__ = ("messages",)
    MESSAGES_FIELD_NUMBER: _ClassVar[int]
    messages: _containers.RepeatedCompositeFieldContainer[Inbound]
    def __init__(self, messages: _Optional[_Iterable[_Union[Inbound, _Mapping]]] = ...) -> None: ...

class AckInboundRequest(_message.Message):
    __slots__ = ("request_id", "delivered", "failed")
    class Delivered(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Failed(_message.Message):
        __slots__ = ("reason",)
        REASON_FIELD_NUMBER: _ClassVar[int]
        reason: str
        def __init__(self, reason: _Optional[str] = ...) -> None: ...
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    DELIVERED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    delivered: AckInboundRequest.Delivered
    failed: AckInboundRequest.Failed
    def __init__(self, request_id: _Optional[str] = ..., delivered: _Optional[_Union[AckInboundRequest.Delivered, _Mapping]] = ..., failed: _Optional[_Union[AckInboundRequest.Failed, _Mapping]] = ...) -> None: ...

class AckInboundResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReadTranscriptRequest(_message.Message):
    __slots__ = ("conversation_id", "after_entry_id", "after_child_id", "documents", "submissions", "tasks")
    class DocumentRead(_message.Message):
        __slots__ = ("address", "held")
        class Held(_message.Message):
            __slots__ = ("document_id", "seq")
            DOCUMENT_ID_FIELD_NUMBER: _ClassVar[int]
            SEQ_FIELD_NUMBER: _ClassVar[int]
            document_id: int
            seq: int
            def __init__(self, document_id: _Optional[int] = ..., seq: _Optional[int] = ...) -> None: ...
        ADDRESS_FIELD_NUMBER: _ClassVar[int]
        HELD_FIELD_NUMBER: _ClassVar[int]
        address: DocumentAddress
        held: ReadTranscriptRequest.DocumentRead.Held
        def __init__(self, address: _Optional[_Union[DocumentAddress, _Mapping]] = ..., held: _Optional[_Union[ReadTranscriptRequest.DocumentRead.Held, _Mapping]] = ...) -> None: ...
    class SubmissionRead(_message.Message):
        __slots__ = ("after_id",)
        AFTER_ID_FIELD_NUMBER: _ClassVar[int]
        after_id: int
        def __init__(self, after_id: _Optional[int] = ...) -> None: ...
    class TaskRead(_message.Message):
        __slots__ = ("kind", "statuses")
        KIND_FIELD_NUMBER: _ClassVar[int]
        STATUSES_FIELD_NUMBER: _ClassVar[int]
        kind: str
        statuses: _containers.RepeatedScalarFieldContainer[str]
        def __init__(self, kind: _Optional[str] = ..., statuses: _Optional[_Iterable[str]] = ...) -> None: ...
    CONVERSATION_ID_FIELD_NUMBER: _ClassVar[int]
    AFTER_ENTRY_ID_FIELD_NUMBER: _ClassVar[int]
    AFTER_CHILD_ID_FIELD_NUMBER: _ClassVar[int]
    DOCUMENTS_FIELD_NUMBER: _ClassVar[int]
    SUBMISSIONS_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    conversation_id: int
    after_entry_id: int
    after_child_id: int
    documents: _containers.RepeatedCompositeFieldContainer[ReadTranscriptRequest.DocumentRead]
    submissions: ReadTranscriptRequest.SubmissionRead
    tasks: ReadTranscriptRequest.TaskRead
    def __init__(self, conversation_id: _Optional[int] = ..., after_entry_id: _Optional[int] = ..., after_child_id: _Optional[int] = ..., documents: _Optional[_Iterable[_Union[ReadTranscriptRequest.DocumentRead, _Mapping]]] = ..., submissions: _Optional[_Union[ReadTranscriptRequest.SubmissionRead, _Mapping]] = ..., tasks: _Optional[_Union[ReadTranscriptRequest.TaskRead, _Mapping]] = ...) -> None: ...

class WorkerOutcome(_message.Message):
    __slots__ = ("kind", "detail")
    class Kind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        KIND_UNSPECIFIED: _ClassVar[WorkerOutcome.Kind]
        KIND_START_FAILED: _ClassVar[WorkerOutcome.Kind]
        KIND_WORKSPACE_NOT_SAVED: _ClassVar[WorkerOutcome.Kind]
    KIND_UNSPECIFIED: WorkerOutcome.Kind
    KIND_START_FAILED: WorkerOutcome.Kind
    KIND_WORKSPACE_NOT_SAVED: WorkerOutcome.Kind
    KIND_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    kind: WorkerOutcome.Kind
    detail: str
    def __init__(self, kind: _Optional[_Union[WorkerOutcome.Kind, str]] = ..., detail: _Optional[str] = ...) -> None: ...

class ReadTranscriptResponse(_message.Message):
    __slots__ = ("conversation", "entries", "more_entries", "documents", "children", "more_children", "unread_inbound", "failed_inbound", "last_outcome", "start_limit_reached", "storage_format", "more_unread_inbound", "lease_state", "submissions", "more_submissions", "tasks")
    class FailedInbound(_message.Message):
        __slots__ = ("inbound", "reason")
        INBOUND_FIELD_NUMBER: _ClassVar[int]
        REASON_FIELD_NUMBER: _ClassVar[int]
        inbound: Inbound
        reason: str
        def __init__(self, inbound: _Optional[_Union[Inbound, _Mapping]] = ..., reason: _Optional[str] = ...) -> None: ...
    CONVERSATION_FIELD_NUMBER: _ClassVar[int]
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    MORE_ENTRIES_FIELD_NUMBER: _ClassVar[int]
    DOCUMENTS_FIELD_NUMBER: _ClassVar[int]
    CHILDREN_FIELD_NUMBER: _ClassVar[int]
    MORE_CHILDREN_FIELD_NUMBER: _ClassVar[int]
    UNREAD_INBOUND_FIELD_NUMBER: _ClassVar[int]
    FAILED_INBOUND_FIELD_NUMBER: _ClassVar[int]
    LAST_OUTCOME_FIELD_NUMBER: _ClassVar[int]
    START_LIMIT_REACHED_FIELD_NUMBER: _ClassVar[int]
    STORAGE_FORMAT_FIELD_NUMBER: _ClassVar[int]
    MORE_UNREAD_INBOUND_FIELD_NUMBER: _ClassVar[int]
    LEASE_STATE_FIELD_NUMBER: _ClassVar[int]
    SUBMISSIONS_FIELD_NUMBER: _ClassVar[int]
    MORE_SUBMISSIONS_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    conversation: str
    entries: _containers.RepeatedCompositeFieldContainer[Entry]
    more_entries: bool
    documents: _containers.RepeatedCompositeFieldContainer[DocumentState]
    children: _containers.RepeatedScalarFieldContainer[str]
    more_children: bool
    unread_inbound: _containers.RepeatedCompositeFieldContainer[Inbound]
    failed_inbound: _containers.RepeatedCompositeFieldContainer[ReadTranscriptResponse.FailedInbound]
    last_outcome: WorkerOutcome
    start_limit_reached: bool
    storage_format: int
    more_unread_inbound: bool
    lease_state: LeaseState
    submissions: _containers.RepeatedScalarFieldContainer[str]
    more_submissions: bool
    tasks: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, conversation: _Optional[str] = ..., entries: _Optional[_Iterable[_Union[Entry, _Mapping]]] = ..., more_entries: _Optional[bool] = ..., documents: _Optional[_Iterable[_Union[DocumentState, _Mapping]]] = ..., children: _Optional[_Iterable[str]] = ..., more_children: _Optional[bool] = ..., unread_inbound: _Optional[_Iterable[_Union[Inbound, _Mapping]]] = ..., failed_inbound: _Optional[_Iterable[_Union[ReadTranscriptResponse.FailedInbound, _Mapping]]] = ..., last_outcome: _Optional[_Union[WorkerOutcome, _Mapping]] = ..., start_limit_reached: _Optional[bool] = ..., storage_format: _Optional[int] = ..., more_unread_inbound: _Optional[bool] = ..., lease_state: _Optional[_Union[LeaseState, str]] = ..., submissions: _Optional[_Iterable[str]] = ..., more_submissions: _Optional[bool] = ..., tasks: _Optional[_Iterable[str]] = ...) -> None: ...

class WakeUp(_message.Message):
    __slots__ = ("session_id",)
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    session_id: str
    def __init__(self, session_id: _Optional[str] = ...) -> None: ...

class DecideWakeRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class DecideWakeResponse(_message.Message):
    __slots__ = ("decision",)
    class Decision(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        DECISION_UNSPECIFIED: _ClassVar[DecideWakeResponse.Decision]
        DECISION_START: _ClassVar[DecideWakeResponse.Decision]
        DECISION_LEASE_LIVE: _ClassVar[DecideWakeResponse.Decision]
        DECISION_NO_WORK: _ClassVar[DecideWakeResponse.Decision]
        DECISION_START_LIMIT_REACHED: _ClassVar[DecideWakeResponse.Decision]
        DECISION_START_PENDING: _ClassVar[DecideWakeResponse.Decision]
    DECISION_UNSPECIFIED: DecideWakeResponse.Decision
    DECISION_START: DecideWakeResponse.Decision
    DECISION_LEASE_LIVE: DecideWakeResponse.Decision
    DECISION_NO_WORK: DecideWakeResponse.Decision
    DECISION_START_LIMIT_REACHED: DecideWakeResponse.Decision
    DECISION_START_PENDING: DecideWakeResponse.Decision
    DECISION_FIELD_NUMBER: _ClassVar[int]
    decision: DecideWakeResponse.Decision
    def __init__(self, decision: _Optional[_Union[DecideWakeResponse.Decision, str]] = ...) -> None: ...

class ListWaitingSessionsRequest(_message.Message):
    __slots__ = ("after_session_id",)
    AFTER_SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    after_session_id: str
    def __init__(self, after_session_id: _Optional[str] = ...) -> None: ...

class ListWaitingSessionsResponse(_message.Message):
    __slots__ = ("sessions", "more")
    class WaitingSession(_message.Message):
        __slots__ = ("session_id", "waiting_since")
        SESSION_ID_FIELD_NUMBER: _ClassVar[int]
        WAITING_SINCE_FIELD_NUMBER: _ClassVar[int]
        session_id: str
        waiting_since: _timestamp_pb2.Timestamp
        def __init__(self, session_id: _Optional[str] = ..., waiting_since: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...
    SESSIONS_FIELD_NUMBER: _ClassVar[int]
    MORE_FIELD_NUMBER: _ClassVar[int]
    sessions: _containers.RepeatedCompositeFieldContainer[ListWaitingSessionsResponse.WaitingSession]
    more: bool
    def __init__(self, sessions: _Optional[_Iterable[_Union[ListWaitingSessionsResponse.WaitingSession, _Mapping]]] = ..., more: _Optional[bool] = ...) -> None: ...
