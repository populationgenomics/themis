import datetime

from buf.validate import validate_pb2 as _validate_pb2
from google.protobuf import timestamp_pb2 as _timestamp_pb2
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

class ReadStoredConversationRequest(_message.Message):
    __slots__ = ("analysis_id", "thread_id", "cursor")
    ANALYSIS_ID_FIELD_NUMBER: _ClassVar[int]
    THREAD_ID_FIELD_NUMBER: _ClassVar[int]
    CURSOR_FIELD_NUMBER: _ClassVar[int]
    analysis_id: str
    thread_id: str
    cursor: int
    def __init__(self, analysis_id: _Optional[str] = ..., thread_id: _Optional[str] = ..., cursor: _Optional[int] = ...) -> None: ...

class StoredSessionState(_message.Message):
    __slots__ = ("last_outcome", "start_limit_reached", "lease_state", "builds")
    class LeaseState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        LEASE_STATE_UNSPECIFIED: _ClassVar[StoredSessionState.LeaseState]
        LEASE_STATE_NOT_GRANTED: _ClassVar[StoredSessionState.LeaseState]
        LEASE_STATE_LIVE: _ClassVar[StoredSessionState.LeaseState]
        LEASE_STATE_RELEASED: _ClassVar[StoredSessionState.LeaseState]
        LEASE_STATE_EXPIRED: _ClassVar[StoredSessionState.LeaseState]
    LEASE_STATE_UNSPECIFIED: StoredSessionState.LeaseState
    LEASE_STATE_NOT_GRANTED: StoredSessionState.LeaseState
    LEASE_STATE_LIVE: StoredSessionState.LeaseState
    LEASE_STATE_RELEASED: StoredSessionState.LeaseState
    LEASE_STATE_EXPIRED: StoredSessionState.LeaseState
    class Build(_message.Message):
        __slots__ = ("since", "image_commit", "library_version", "skills")
        class Skill(_message.Message):
            __slots__ = ("name", "digest")
            NAME_FIELD_NUMBER: _ClassVar[int]
            DIGEST_FIELD_NUMBER: _ClassVar[int]
            name: str
            digest: str
            def __init__(self, name: _Optional[str] = ..., digest: _Optional[str] = ...) -> None: ...
        SINCE_FIELD_NUMBER: _ClassVar[int]
        IMAGE_COMMIT_FIELD_NUMBER: _ClassVar[int]
        LIBRARY_VERSION_FIELD_NUMBER: _ClassVar[int]
        SKILLS_FIELD_NUMBER: _ClassVar[int]
        since: _timestamp_pb2.Timestamp
        image_commit: str
        library_version: str
        skills: _containers.RepeatedCompositeFieldContainer[StoredSessionState.Build.Skill]
        def __init__(self, since: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., image_commit: _Optional[str] = ..., library_version: _Optional[str] = ..., skills: _Optional[_Iterable[_Union[StoredSessionState.Build.Skill, _Mapping]]] = ...) -> None: ...
    class WorkerOutcome(_message.Message):
        __slots__ = ("kind", "detail")
        class Kind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            KIND_UNSPECIFIED: _ClassVar[StoredSessionState.WorkerOutcome.Kind]
            KIND_START_FAILED: _ClassVar[StoredSessionState.WorkerOutcome.Kind]
            KIND_WORKSPACE_NOT_SAVED: _ClassVar[StoredSessionState.WorkerOutcome.Kind]
        KIND_UNSPECIFIED: StoredSessionState.WorkerOutcome.Kind
        KIND_START_FAILED: StoredSessionState.WorkerOutcome.Kind
        KIND_WORKSPACE_NOT_SAVED: StoredSessionState.WorkerOutcome.Kind
        KIND_FIELD_NUMBER: _ClassVar[int]
        DETAIL_FIELD_NUMBER: _ClassVar[int]
        kind: StoredSessionState.WorkerOutcome.Kind
        detail: str
        def __init__(self, kind: _Optional[_Union[StoredSessionState.WorkerOutcome.Kind, str]] = ..., detail: _Optional[str] = ...) -> None: ...
    LAST_OUTCOME_FIELD_NUMBER: _ClassVar[int]
    START_LIMIT_REACHED_FIELD_NUMBER: _ClassVar[int]
    LEASE_STATE_FIELD_NUMBER: _ClassVar[int]
    BUILDS_FIELD_NUMBER: _ClassVar[int]
    last_outcome: StoredSessionState.WorkerOutcome
    start_limit_reached: bool
    lease_state: StoredSessionState.LeaseState
    builds: _containers.RepeatedCompositeFieldContainer[StoredSessionState.Build]
    def __init__(self, last_outcome: _Optional[_Union[StoredSessionState.WorkerOutcome, _Mapping]] = ..., start_limit_reached: _Optional[bool] = ..., lease_state: _Optional[_Union[StoredSessionState.LeaseState, str]] = ..., builds: _Optional[_Iterable[_Union[StoredSessionState.Build, _Mapping]]] = ...) -> None: ...

class AgentTurn(_message.Message):
    __slots__ = ("going", "answered", "stopped", "failed", "not_started")
    class Going(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Answered(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Stopped(_message.Message):
        __slots__ = ()
        def __init__(self) -> None: ...
    class Failed(_message.Message):
        __slots__ = ("run_failed", "start_given_up")
        class RunFailed(_message.Message):
            __slots__ = ("reason", "detail")
            REASON_FIELD_NUMBER: _ClassVar[int]
            DETAIL_FIELD_NUMBER: _ClassVar[int]
            reason: str
            detail: str
            def __init__(self, reason: _Optional[str] = ..., detail: _Optional[str] = ...) -> None: ...
        class StartGivenUp(_message.Message):
            __slots__ = ()
            def __init__(self) -> None: ...
        RUN_FAILED_FIELD_NUMBER: _ClassVar[int]
        START_GIVEN_UP_FIELD_NUMBER: _ClassVar[int]
        run_failed: AgentTurn.Failed.RunFailed
        start_given_up: AgentTurn.Failed.StartGivenUp
        def __init__(self, run_failed: _Optional[_Union[AgentTurn.Failed.RunFailed, _Mapping]] = ..., start_given_up: _Optional[_Union[AgentTurn.Failed.StartGivenUp, _Mapping]] = ...) -> None: ...
    class NotStarted(_message.Message):
        __slots__ = ("start_given_up", "kickoff_failed")
        class StartGivenUp(_message.Message):
            __slots__ = ()
            def __init__(self) -> None: ...
        class KickoffFailed(_message.Message):
            __slots__ = ("reason",)
            REASON_FIELD_NUMBER: _ClassVar[int]
            reason: str
            def __init__(self, reason: _Optional[str] = ...) -> None: ...
        START_GIVEN_UP_FIELD_NUMBER: _ClassVar[int]
        KICKOFF_FAILED_FIELD_NUMBER: _ClassVar[int]
        start_given_up: AgentTurn.NotStarted.StartGivenUp
        kickoff_failed: AgentTurn.NotStarted.KickoffFailed
        def __init__(self, start_given_up: _Optional[_Union[AgentTurn.NotStarted.StartGivenUp, _Mapping]] = ..., kickoff_failed: _Optional[_Union[AgentTurn.NotStarted.KickoffFailed, _Mapping]] = ...) -> None: ...
    GOING_FIELD_NUMBER: _ClassVar[int]
    ANSWERED_FIELD_NUMBER: _ClassVar[int]
    STOPPED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    NOT_STARTED_FIELD_NUMBER: _ClassVar[int]
    going: AgentTurn.Going
    answered: AgentTurn.Answered
    stopped: AgentTurn.Stopped
    failed: AgentTurn.Failed
    not_started: AgentTurn.NotStarted
    def __init__(self, going: _Optional[_Union[AgentTurn.Going, _Mapping]] = ..., answered: _Optional[_Union[AgentTurn.Answered, _Mapping]] = ..., stopped: _Optional[_Union[AgentTurn.Stopped, _Mapping]] = ..., failed: _Optional[_Union[AgentTurn.Failed, _Mapping]] = ..., not_started: _Optional[_Union[AgentTurn.NotStarted, _Mapping]] = ...) -> None: ...

class StoredConversation(_message.Message):
    __slots__ = ("entries", "cursor", "more_entries", "settings", "live_state", "thread_ids", "session", "submissions", "agent_turn")
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    CURSOR_FIELD_NUMBER: _ClassVar[int]
    MORE_ENTRIES_FIELD_NUMBER: _ClassVar[int]
    SETTINGS_FIELD_NUMBER: _ClassVar[int]
    LIVE_STATE_FIELD_NUMBER: _ClassVar[int]
    THREAD_IDS_FIELD_NUMBER: _ClassVar[int]
    SESSION_FIELD_NUMBER: _ClassVar[int]
    SUBMISSIONS_FIELD_NUMBER: _ClassVar[int]
    AGENT_TURN_FIELD_NUMBER: _ClassVar[int]
    entries: _containers.RepeatedScalarFieldContainer[str]
    cursor: int
    more_entries: bool
    settings: str
    live_state: str
    thread_ids: _containers.RepeatedScalarFieldContainer[str]
    session: StoredSessionState
    submissions: _containers.RepeatedScalarFieldContainer[str]
    agent_turn: AgentTurn
    def __init__(self, entries: _Optional[_Iterable[str]] = ..., cursor: _Optional[int] = ..., more_entries: _Optional[bool] = ..., settings: _Optional[str] = ..., live_state: _Optional[str] = ..., thread_ids: _Optional[_Iterable[str]] = ..., session: _Optional[_Union[StoredSessionState, _Mapping]] = ..., submissions: _Optional[_Iterable[str]] = ..., agent_turn: _Optional[_Union[AgentTurn, _Mapping]] = ...) -> None: ...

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
