"""Whether a run can be collected, and as what, from the reply for the coordinator's conversation."""

from __future__ import annotations

import dataclasses

import pytest

from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review.run import conversations, state

_Session = workbench_rpc_pb2.StoredSessionState
_Outcome = workbench_rpc_pb2.StoredSessionState.WorkerOutcome
_Turn = workbench_rpc_pb2.AgentTurn

_NOT_GRANTED = _Session.LEASE_STATE_NOT_GRANTED
_LIVE = _Session.LEASE_STATE_LIVE
_RELEASED = _Session.LEASE_STATE_RELEASED
_EXPIRED = _Session.LEASE_STATE_EXPIRED

_GOING = _Turn(going=_Turn.Going())
_ANSWERED = _Turn(answered=_Turn.Answered())
_STOPPED = _Turn(stopped=_Turn.Stopped())
_STARTS_GIVEN_UP_BEFORE_A_RUN = _Turn(not_started=_Turn.NotStarted(start_given_up=_Turn.NotStarted.StartGivenUp()))
_STARTS_GIVEN_UP_WITH_WORK_LEFT = _Turn(failed=_Turn.Failed(start_given_up=_Turn.Failed.StartGivenUp()))


def _failed(reason: str, detail: str | None = None) -> workbench_rpc_pb2.AgentTurn:
    return _Turn(failed=_Turn.Failed(run_failed=_Turn.Failed.RunFailed(reason=reason, detail=detail)))


def _kickoff_failed(reason: str) -> workbench_rpc_pb2.AgentTurn:
    return _Turn(not_started=_Turn.NotStarted(kickoff_failed=_Turn.NotStarted.KickoffFailed(reason=reason)))


@dataclasses.dataclass(frozen=True)
class _WebApp:
    """A web app that answers every read with one reply."""

    reply: workbench_rpc_pb2.StoredConversation

    def read_stored_conversation(
        self, analysis_id: str, thread_id: str | None, cursor: int | None
    ) -> workbench_rpc_pb2.StoredConversation:
        return self.reply


def _read(
    turn: workbench_rpc_pb2.AgentTurn | None,
    lease_state: workbench_rpc_pb2.StoredSessionState.LeaseState,
    last_outcome: workbench_rpc_pb2.StoredSessionState.WorkerOutcome | None = None,
    *,
    starts_given_up: bool = False,
) -> state.State:
    """The state of a run whose reply for the coordinator's conversation states `turn` and this session."""
    reply = workbench_rpc_pb2.StoredConversation(
        session=_Session(lease_state=lease_state, last_outcome=last_outcome, start_limit_reached=starts_given_up),
        agent_turn=turn,
    )
    return state.read(conversations.read(_WebApp(reply), 'an_1', None, None))


def _decided(read: state.State) -> tuple[state.Kind, str | None, str | None, str | None]:
    return read.kind, read.reason, read.detail, read.workspace_not_saved


@pytest.mark.parametrize(
    ('lease_state', 'last_outcome'),
    [
        (_NOT_GRANTED, None),
        (_NOT_GRANTED, _Outcome(kind=_Outcome.KIND_START_FAILED, detail='a short outage')),
        (_LIVE, None),
        (_EXPIRED, None),
        (_RELEASED, None),
        (_RELEASED, _Outcome(kind=_Outcome.KIND_WORKSPACE_NOT_SAVED, detail='the push was refused')),
        (_Session.LEASE_STATE_UNSPECIFIED, None),
    ],
    ids=[
        'a kickoff that no worker has taken',
        'a failed start that is tried again',
        'a worker at work',
        'a worker that died',
        'a message that arrived after the release',
        'a message that arrived after a release whose push failed',
        'a lease state this build does not know',
    ],
)
def test_a_turn_that_is_going_is_a_run_still_going_whatever_the_session_says_of_its_worker(
    lease_state: workbench_rpc_pb2.StoredSessionState.LeaseState,
    last_outcome: workbench_rpc_pb2.StoredSessionState.WorkerOutcome | None,
) -> None:
    assert _decided(_read(_GOING, lease_state, last_outcome)) == (state.Kind.WORKING, None, None, None)


def test_a_turn_that_ended_with_an_answer_is_a_run_that_ended_once_the_worker_has_released_the_lease() -> None:
    assert _decided(_read(_ANSWERED, _RELEASED)) == (state.Kind.ENDED, None, None, None)


def test_a_turn_that_an_interrupt_stopped_is_a_run_that_was_interrupted() -> None:
    assert _decided(_read(_STOPPED, _RELEASED)) == (state.Kind.INTERRUPTED, None, None, None)


@pytest.mark.parametrize(
    ('reason', 'detail'),
    [('model_error', '529 overloaded'), ('a_reason_of_a_newer_library', None)],
    ids=['a model request that kept failing', 'a reason that states no detail'],
)
def test_a_turn_that_failed_in_its_newest_run_is_a_run_that_failed_for_that_run_s_reason_and_detail(
    reason: str, detail: str | None
) -> None:
    assert _decided(_read(_failed(reason, detail), _RELEASED)) == (state.Kind.FAILED, reason, detail, None)


@pytest.mark.parametrize('lease_state', [_LIVE, _RELEASED, _EXPIRED], ids=['held', 'released', 'expired'])
def test_a_turn_that_never_started_on_a_failed_kickoff_is_a_run_that_failed_and_waits_for_no_release(
    lease_state: workbench_rpc_pb2.StoredSessionState.LeaseState,
) -> None:
    """The worker that refused the kickoff may still hold the Analysis, and no agent ran that it would save."""
    turn = _kickoff_failed('the model model-c is not offered')
    assert _decided(_read(turn, lease_state)) == (
        state.Kind.FAILED,
        state.KICKOFF_FAILED,
        'the model model-c is not offered',
        None,
    )


@pytest.mark.parametrize(
    'lease_state', [_NOT_GRANTED, _RELEASED, _EXPIRED], ids=['never granted', 'released', 'expired']
)
def test_a_turn_that_never_started_because_the_starts_were_given_up_is_a_run_that_failed_for_the_last_start_s_reason(
    lease_state: workbench_rpc_pb2.StoredSessionState.LeaseState,
) -> None:
    """No worker is started before the next message, so no release is to come."""
    last_start = _Outcome(kind=_Outcome.KIND_START_FAILED, detail='the workspace could not be restored')
    assert _decided(_read(_STARTS_GIVEN_UP_BEFORE_A_RUN, lease_state, last_start)) == (
        state.Kind.FAILED,
        state.START_GIVEN_UP,
        'the workspace could not be restored',
        None,
    )


def test_a_turn_that_failed_because_no_successor_is_started_for_a_dead_worker_is_a_run_that_failed() -> None:
    """The dead worker recorded nothing, and no start got as far as recording why it failed."""
    assert _decided(_read(_STARTS_GIVEN_UP_WITH_WORK_LEFT, _EXPIRED)) == (
        state.Kind.FAILED,
        state.START_GIVEN_UP,
        None,
        None,
    )


def test_a_given_up_start_states_no_reason_where_the_last_outcome_is_not_that_of_a_start() -> None:
    """The last worker released the Analysis after a push that failed, and no later start recorded why it failed."""
    unsaved = _Outcome(kind=_Outcome.KIND_WORKSPACE_NOT_SAVED, detail='the push was refused')
    read = _read(_STARTS_GIVEN_UP_WITH_WORK_LEFT, _RELEASED, unsaved)
    assert (read.kind, read.reason, read.detail) == (state.Kind.FAILED, state.START_GIVEN_UP, None)


@pytest.mark.parametrize(
    'turn', [_ANSWERED, _STOPPED, _failed('model_error', '529 overloaded')], ids=['answered', 'stopped', 'failed']
)
def test_a_turn_that_has_ended_is_a_run_still_going_while_the_worker_holds_the_lease(
    turn: workbench_rpc_pb2.AgentTurn,
) -> None:
    """The worker pushes the workspace after the turn's end and releases the lease after that."""
    assert _decided(_read(turn, _LIVE)) == (state.Kind.WORKING, None, None, None)


@pytest.mark.parametrize(
    'turn', [_ANSWERED, _STOPPED, _failed('model_error', '529 overloaded')], ids=['answered', 'stopped', 'failed']
)
def test_a_turn_that_has_ended_is_a_run_still_going_after_its_worker_died_while_the_starts_are_not_given_up(
    turn: workbench_rpc_pb2.AgentTurn,
) -> None:
    """The session store has another worker started, which releases the lease."""
    assert _decided(_read(turn, _EXPIRED, starts_given_up=False)) == (state.Kind.WORKING, None, None, None)


@pytest.mark.parametrize(
    'turn', [_ANSWERED, _STOPPED, _failed('model_error', '529 overloaded')], ids=['answered', 'stopped', 'failed']
)
def test_a_turn_that_has_ended_is_a_run_that_failed_once_the_starts_are_given_up_after_its_worker_died(
    turn: workbench_rpc_pb2.AgentTurn,
) -> None:
    """No worker is started before the next message, so the expired lease is never released."""
    last_start = _Outcome(kind=_Outcome.KIND_START_FAILED, detail='the workspace could not be restored')
    assert _decided(_read(turn, _EXPIRED, last_start, starts_given_up=True)) == (
        state.Kind.FAILED,
        state.START_GIVEN_UP,
        'the workspace could not be restored',
        None,
    )


def test_a_start_given_up_after_the_turn_ended_states_no_reason_where_no_start_recorded_one() -> None:
    """Every worker that was started died before it recorded an outcome."""
    read = _read(_ANSWERED, _EXPIRED, starts_given_up=True)
    assert (read.kind, read.reason, read.detail) == (state.Kind.FAILED, state.START_GIVEN_UP, None)


def test_a_run_that_failed_for_starts_given_up_after_the_turn_ended_holds_the_turn_as_the_reply_stated_it() -> None:
    read = _read(_ANSWERED, _EXPIRED, starts_given_up=True)
    assert (read.kind, read.agent_turn) == (state.Kind.FAILED, {'answered': {}})


@pytest.mark.parametrize(
    ('turn', 'kind'),
    [
        (_ANSWERED, state.Kind.ENDED),
        (_STOPPED, state.Kind.INTERRUPTED),
        (_failed('model_error'), state.Kind.FAILED),
    ],
    ids=['answered', 'stopped', 'failed'],
)
def test_a_run_that_ended_states_the_failed_push_that_the_last_worker_recorded(
    turn: workbench_rpc_pb2.AgentTurn, kind: state.Kind
) -> None:
    unsaved = _Outcome(kind=_Outcome.KIND_WORKSPACE_NOT_SAVED, detail='the push was refused')
    read = _read(turn, _RELEASED, unsaved)
    assert (read.kind, read.workspace_not_saved) == (kind, 'the push was refused')


def test_a_failed_start_after_the_release_stops_the_deciding_for_a_turn_that_ended_and_was_released() -> None:
    """The failed start replaced what the release recorded of its push, and the next worker's grant clears it."""
    read = _read(_ANSWERED, _RELEASED, _Outcome(kind=_Outcome.KIND_START_FAILED, detail='a short outage'))
    assert read.kind is state.Kind.UNMODELLED
    assert read.detail is not None
    assert 'KIND_START_FAILED' in read.detail
    assert 'a short outage' in read.detail


@pytest.mark.parametrize(
    ('kind', 'named'),
    [(_Outcome.KIND_UNSPECIFIED, 'KIND_UNSPECIFIED'), (9, ': 9: whatever the worker wrote')],
    ids=['unspecified', 'a kind of a newer contract'],
)
def test_an_outcome_of_a_kind_this_build_does_not_know_is_refused_for_a_turn_that_ended_and_was_released(
    kind: workbench_rpc_pb2.StoredSessionState.WorkerOutcome.Kind, named: str
) -> None:
    with pytest.raises(state.UnknownStateError, match=named):
        _read(_ANSWERED, _RELEASED, _Outcome(kind=kind, detail='whatever the worker wrote'))


@pytest.mark.parametrize(
    ('lease_state', 'named'),
    [(_Session.LEASE_STATE_UNSPECIFIED, 'does not read: LEASE_STATE_UNSPECIFIED'), (9, 'does not read: 9')],
    ids=['unspecified', 'a state of a newer contract'],
)
def test_a_lease_state_this_build_does_not_know_is_refused_for_a_turn_that_ended_with_an_answer(
    lease_state: workbench_rpc_pb2.StoredSessionState.LeaseState, named: str
) -> None:
    with pytest.raises(state.UnknownStateError, match=named):
        _read(_ANSWERED, lease_state)


def test_a_turn_that_ended_with_an_answer_is_refused_where_no_worker_was_granted_the_lease() -> None:
    """An answer takes a run, and a run takes a worker."""
    with pytest.raises(state.UnknownStateError, match=r'ended as answered.*LEASE_STATE_NOT_GRANTED'):
        _read(_ANSWERED, _NOT_GRANTED)


def test_a_reply_that_states_no_turn_is_refused() -> None:
    with pytest.raises(state.UnknownStateError, match='states no turn of the agent'):
        _read(None, _RELEASED)


def test_a_turn_in_a_state_of_a_newer_contract_is_refused_with_the_number_of_its_field() -> None:
    # Field 15 of `AgentTurn` with an empty message, as a build that lacks the field decodes it.
    of_a_newer_contract = _Turn.FromString(bytes([15 << 3 | 2, 0]))
    with pytest.raises(state.UnknownStateError, match='AgentTurn` holds the field 15'):
        _read(of_a_newer_contract, _RELEASED)


def test_a_turn_that_never_started_for_a_cause_of_a_newer_contract_is_refused_with_the_number_of_its_field() -> None:
    # Field 15 of `AgentTurn.NotStarted` with an empty message, as a build that lacks the field decodes it.
    of_a_newer_contract = _Turn(not_started=_Turn.NotStarted.FromString(bytes([15 << 3 | 2, 0])))
    with pytest.raises(state.UnknownStateError, match='NotStarted` holds the field 15'):
        _read(of_a_newer_contract, _RELEASED)


def test_a_turn_that_failed_for_a_cause_of_a_newer_contract_is_refused_with_the_number_of_its_field() -> None:
    # Field 15 of `AgentTurn.Failed` with an empty message, as a build that lacks the field decodes it.
    of_a_newer_contract = _Turn(failed=_Turn.Failed.FromString(bytes([15 << 3 | 2, 0])))
    with pytest.raises(state.UnknownStateError, match='Failed` holds the field 15'):
        _read(of_a_newer_contract, _RELEASED)


# A turn in each state that holds more than its case: the others are read as the empty message of their case.
_WITH_CONTENT = {
    'failed': _failed('model_error'),
    'not_started': _STARTS_GIVEN_UP_BEFORE_A_RUN,
}


def _in_state(case: str) -> workbench_rpc_pb2.AgentTurn:
    if case in _WITH_CONTENT:
        return _WITH_CONTENT[case]
    turn = _Turn()
    getattr(turn, case).SetInParent()
    return turn


@pytest.mark.parametrize('case', [field.name for field in _Turn.DESCRIPTOR.oneofs_by_name['state'].fields])
def test_every_state_of_the_turn_that_the_contract_has_is_read(case: str) -> None:
    """A state that is added to the contract fails here until `state.read` has a reading of it."""
    assert _read(_in_state(case), _RELEASED).kind in (
        state.Kind.WORKING,
        state.Kind.ENDED,
        state.Kind.INTERRUPTED,
        state.Kind.FAILED,
    )


@pytest.mark.parametrize('cause', [field.name for field in _Turn.NotStarted.DESCRIPTOR.oneofs_by_name['cause'].fields])
def test_every_cause_of_a_turn_that_never_started_that_the_contract_has_is_read(cause: str) -> None:
    """A cause that is added to the contract fails here until `state.read` has a reading of it."""
    not_started = _Turn.NotStarted()
    getattr(not_started, cause).SetInParent()
    assert _read(_Turn(not_started=not_started), _RELEASED).kind is state.Kind.FAILED


@pytest.mark.parametrize('cause', [field.name for field in _Turn.Failed.DESCRIPTOR.oneofs_by_name['cause'].fields])
def test_every_cause_of_a_turn_that_failed_that_the_contract_has_is_read(cause: str) -> None:
    """A cause that is added to the contract fails here until `state.read` has a reading of it."""
    failed = _Turn.Failed()
    getattr(failed, cause).SetInParent()
    assert _read(_Turn(failed=failed), _RELEASED).kind is state.Kind.FAILED


@pytest.mark.parametrize(
    ('turn', 'stated'),
    [
        (_GOING, {'going': {}}),
        (
            _failed('model_error', '529 overloaded'),
            {'failed': {'run_failed': {'reason': 'model_error', 'detail': '529 overloaded'}}},
        ),
    ],
    ids=['going', 'failed'],
)
def test_a_state_holds_the_turn_as_the_reply_stated_it(
    turn: workbench_rpc_pb2.AgentTurn, stated: dict[str, object]
) -> None:
    assert _read(turn, _RELEASED).agent_turn == stated
