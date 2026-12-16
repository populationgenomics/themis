"""Whether a run can be collected, and as what, read from the web app's reply for the coordinator's conversation.

Whether the agent has finished, and how, is the state of the agent's turn (docs/design/agent-runtime.md, "The
agent's turn"). The web tier computes it from one snapshot of the Analysis's session storage, over the
coordinator's conversation and every sub-agent's, and states it on the reply for the coordinator's conversation
(`StoredConversation.agent_turn`). This module derives none of it. It maps the turn's endings to the outcomes a
round records, and adds the one thing a round needs that the turn does not say: whether the worker has saved
the workspace and let the Analysis go. The worker pushes what the agent left unpushed and releases the lease
afterwards, so a turn in which the agent worked is collected once the lease is released.

The read is `read`, and it takes the first of these that applies:

    the reply states no turn                              an error
    the turn is going                                     working
    the turn never started, because the kickoff was
        acknowledged as failed                            failed: `kickoff_failed`, with the reason stored for it
    the turn never started, or failed with work left,
        because the session store gave up starting a
        worker                                            failed: `start_given_up`, with the last start's reason
    the turn is in a state, or failed or never started
        for a cause, that this build does not know        an error
    a worker holds the lease                              working: it has not released the Analysis yet
    the lease expired without a release, and the
        session store gave up starting a worker           failed: `start_given_up`, with the last start's reason
    the lease expired without a release                   working: the worker died before it released, and the
                                                              session store has another one started
    the lease is in any other state than released         an error
    the last worker recorded a failed start               unmodelled
    the last worker recorded an outcome of a kind that
        this build does not know                          an error
    the turn ended with an answer                         ended: the agent handed the turn back
    an interrupt stopped the agent                        interrupted
    the turn failed in the coordinator's newest run       failed, with the run's reason and its detail

A run that ended in one of the last three ways also states the reason the last worker recorded where its last
push of the workspace failed.

The two rows that read the turn's reason, of a start that was given up and of a failed kickoff, read no lease.
No worker is started for such an Analysis before its next message, and a round sends none, so no release is to
come. A turn that never started left nothing of the agent's to save. One that failed with work left may have:
what a dead worker had not pushed is not in the repository.

A turn that ended with no work left does not say whether a release is still to come, because that depends on
the worker. The session's state says it (`StoredSessionState`). The session store has a worker started for an
expired lease, and that worker pushes the workspace and releases the lease. Where the session store gave up
starting one (`start_limit_reached`), no worker comes before the Analysis's next message. Such a run is
collected at once as failed, whichever way its turn ended, because what the dead worker had not pushed is not
in the repository. `State.agent_turn` still holds the turn as the reply stated it.

The rows that end in an error raise `UnknownStateError`, because waiting changes none of them. The web tier
stores a run's first message before it answers a read, so a reply without a turn is a fault. A turn's state, a
cause, a lease state or an outcome that this build has no name for is read by a newer build and by no later
read of this one. A turn in which the agent worked needs a worker, so such a turn with a lease that was never
granted is a reply that contradicts itself.

One state is unmodelled, and the watch goes on reading a run in it: a failed start that the session store
recorded after the release. The failed start replaced what the release had recorded of its push, so the reply
does not say whether the workspace was saved. The session store is starting a worker for a message that
arrived after the release, and the outcome is cleared when a worker takes the lease.
"""

from __future__ import annotations

import dataclasses
import enum

from google.protobuf import descriptor, json_format, message, unknown_fields

from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import rounds
from tools.run_review.run import conversations

START_GIVEN_UP = 'start_given_up'
KICKOFF_FAILED = 'kickoff_failed'

_Session = workbench_rpc_pb2.StoredSessionState


class Kind(enum.Enum):
    WORKING = 'working'
    # The agent handed the turn back and waits for a user; in a round nobody answers.
    ENDED = 'ended'
    # An interrupt stopped the agent. The turn does not say who asked; the run's record says whether the round did.
    INTERRUPTED = 'interrupted'
    FAILED = 'failed'
    # A state the harness has no model of and that may pass; it stops deciding and does not guess what the state means.
    UNMODELLED = 'unmodelled'


class UnknownStateError(Exception):
    """The reply states a value that this build cannot read as a state of the run, and waiting does not change it."""


# What a run is collected as whose turn ended so and states nothing further, by the case of `AgentTurn.state`,
# once the worker has released the Analysis.
_COLLECTED_AS = {
    'answered': Kind.ENDED,
    'stopped': Kind.INTERRUPTED,
}


@dataclasses.dataclass(frozen=True)
class State:
    """Where a run stands.

    `reason` and `detail` say why for a run that failed and for a state that is not modelled.
    `workspace_not_saved` is the reason the last worker recorded where its last push of the workspace failed,
    so that the repository lacks the commits the agent had not pushed by then; None where the push was made, and
    for a run that has not ended. `agent_turn` is the state of the agent's turn as the reply stated it, in the
    JSON form of the contract's `AgentTurn`; None where the reply stated none.
    """

    kind: Kind
    reason: str | None = None
    detail: str | None = None
    workspace_not_saved: str | None = None
    agent_turn: rounds.Json | None = None


def read(coordinator: conversations.Conversation) -> State:
    """The run's state from one read of the coordinator's conversation.

    Args:
        coordinator: The coordinator's conversation, whose reply states the agent's turn.

    Raises:
        UnknownStateError: If the reply states no turn, a state of the turn, a cause, a lease state or a worker's
            outcome that this build does not know, or a turn in which the agent worked with a lease that was
            never granted.
    """
    turn = coordinator.agent_turn
    if turn is None:
        raise UnknownStateError(
            "the reply for the coordinator's conversation states no turn of the agent, although the web tier "
            "stores an Analysis's first message before it answers the read"
        )
    stated = json_format.MessageToDict(turn, preserving_proto_field_name=True)
    return dataclasses.replace(_of_turn(turn, coordinator.session), agent_turn=stated)


def _of_turn(turn: workbench_rpc_pb2.AgentTurn, session: workbench_rpc_pb2.StoredSessionState) -> State:
    """The state of a run by its turn and by what the session says of its worker."""
    case = turn.WhichOneof('state')
    if case == 'going':
        return State(Kind.WORKING)
    if case == 'not_started':
        return _not_started(turn.not_started, session)
    if case == 'failed':
        return _failed(turn.failed, session)
    if case not in _COLLECTED_AS:
        raise UnknownStateError(
            f"the agent's turn is in a state that this build of the contract does not read: {_unread(turn, case)}"
        )
    return _once_released(State(_COLLECTED_AS[case]), case, session)


def _failed(failed: workbench_rpc_pb2.AgentTurn.Failed, session: workbench_rpc_pb2.StoredSessionState) -> State:
    """The state of a run whose turn failed, by the cause."""
    cause = failed.WhichOneof('cause')
    if cause == 'start_given_up':
        return _start_given_up(session)
    if cause == 'run_failed':
        run = failed.run_failed
        detail = run.detail if run.HasField('detail') else None
        return _once_released(State(Kind.FAILED, run.reason, detail), 'failed', session)
    raise UnknownStateError(
        f"the agent's turn failed, for a cause that this build of the contract does not read: {_unread(failed, cause)}"
    )


def _not_started(
    not_started: workbench_rpc_pb2.AgentTurn.NotStarted, session: workbench_rpc_pb2.StoredSessionState
) -> State:
    """The state of a run whose turn never started, by the cause."""
    cause = not_started.WhichOneof('cause')
    if cause == 'kickoff_failed':
        return State(Kind.FAILED, KICKOFF_FAILED, not_started.kickoff_failed.reason)
    if cause == 'start_given_up':
        return _start_given_up(session)
    raise UnknownStateError(
        "the agent's turn never started, for a cause that this build of the contract does not read: "
        f'{_unread(not_started, cause)}'
    )


def _once_released(collected: State, ended_as: str, session: workbench_rpc_pb2.StoredSessionState) -> State:
    """The state of a run whose turn ended as `ended_as` after the agent worked: `collected` once it is released."""
    if session.lease_state == _Session.LEASE_STATE_LIVE:
        return State(Kind.WORKING)
    if session.lease_state == _Session.LEASE_STATE_EXPIRED:
        return _start_given_up(session) if session.start_limit_reached else State(Kind.WORKING)
    lease_state = _name(_Session.LeaseState.DESCRIPTOR, session.lease_state)
    if session.lease_state == _Session.LEASE_STATE_NOT_GRANTED:
        raise UnknownStateError(
            f"the agent's turn ended as {ended_as}, which takes a worker, and the Analysis's lease is {lease_state}"
        )
    if session.lease_state != _Session.LEASE_STATE_RELEASED:
        raise UnknownStateError(
            f"the agent's turn ended as {ended_as}, and the Analysis's lease is in a state that this build of the "
            f'contract does not read: {lease_state}'
        )
    if not session.HasField('last_outcome'):
        return collected
    outcome = session.last_outcome
    outcome_kind = _name(_Session.WorkerOutcome.Kind.DESCRIPTOR, outcome.kind)
    if outcome.kind == _Session.WorkerOutcome.KIND_START_FAILED:
        return State(
            Kind.UNMODELLED,
            detail=f"the agent's turn ended as {ended_as}, the worker released the Analysis, and a later start "
            f'recorded the outcome {outcome_kind} in the place of what the release recorded: {outcome.detail}',
        )
    if outcome.kind != _Session.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED:
        raise UnknownStateError(
            f"the agent's turn ended as {ended_as}, the worker released the Analysis, and it recorded an outcome of "
            f'a kind that this build of the contract does not read: {outcome_kind}: {outcome.detail}'
        )
    return dataclasses.replace(collected, workspace_not_saved=outcome.detail)


def _start_given_up(session: workbench_rpc_pb2.StoredSessionState) -> State:
    """The state of a run that no worker is started for, with the reason of the last start where one failed."""
    last = session.last_outcome
    return State(
        Kind.FAILED,
        START_GIVEN_UP,
        last.detail if last.kind == _Session.WorkerOutcome.KIND_START_FAILED else None,
    )


def _name(values: descriptor.EnumDescriptor, number: int) -> str:
    """The name of an enum value, or its number where this build of the contract has no name for it."""
    value = values.values_by_number.get(number)
    return str(number) if value is None else value.name


def _unread(stated: message.Message, case: str | None) -> str:
    """What `stated` holds in the place of a case that this build reads: the case, or the numbers of its fields."""
    if case is not None:
        return f'`{case}`'
    numbers = sorted(field.field_number for field in unknown_fields.UnknownFieldSet(stated))
    name = stated.DESCRIPTOR.full_name
    if not numbers:
        return f'no field of `{name}` is set'
    return f'`{name}` holds the field {", ".join(map(str, numbers))}, which this build has no name for'
