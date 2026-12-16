"""A scripted Analysis, app and clock for the run half: the web tier and its session storage, with nothing reached.

A script is a list of moments, each the offset from the start and the session storage as `ReadStoredConversation`
serves it from then on (`Stored`). The entries, the documents and the submissions are in the form of the agent
loop's library. The state of the agent's turn is what the script says it is: the web tier computes it, and
nothing here does.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
from collections.abc import Callable, Mapping, Sequence

from themis.rpc import sample_metadata_pb2
from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review.run import runner

START = datetime.datetime(2026, 10, 5, 9, 0, tzinfo=datetime.UTC)
TIMING = runner.Timing(deadline=datetime.timedelta(minutes=60), poll_every=datetime.timedelta(minutes=1))
INPUTS = workbench_pb2.AnalysisInputs(
    variant_classification=workbench_pb2.VariantClassificationInputs(
        transcript='NM_000138.5', hgvs_c='c.7003C>T', clinical_context='proband_narrative: tall'
    )
)
REQUEST = runner.RunRequest(project_id='p', inputs=INPUTS)
# The reviewer's thread, and the id of the conversation that its entries carry.
REVIEWER = '7'

_Session = workbench_rpc_pb2.StoredSessionState
NOT_GRANTED = _Session.LEASE_STATE_NOT_GRANTED
LIVE = _Session.LEASE_STATE_LIVE
RELEASED = _Session.LEASE_STATE_RELEASED
EXPIRED = _Session.LEASE_STATE_EXPIRED

_Turn = workbench_rpc_pb2.AgentTurn
GOING = _Turn(going=_Turn.Going())
ANSWERED_TURN = _Turn(answered=_Turn.Answered())
STOPPED_TURN = _Turn(stopped=_Turn.Stopped())
NEVER_STARTED_TURN = _Turn(not_started=_Turn.NotStarted(start_given_up=_Turn.NotStarted.StartGivenUp()))
STARTS_GIVEN_UP_TURN = _Turn(failed=_Turn.Failed(start_given_up=_Turn.Failed.StartGivenUp()))


def failed_turn(reason: str, detail: str | None = None) -> workbench_rpc_pb2.AgentTurn:
    """A turn of the agent that failed in the coordinator's newest run for `reason`, with `detail` where it is given."""
    return _Turn(failed=_Turn.Failed(run_failed=_Turn.Failed.RunFailed(reason=reason, detail=detail)))


def kickoff_failed_turn(reason: str) -> workbench_rpc_pb2.AgentTurn:
    """A turn of the agent that never started, because the kickoff was acknowledged as failed for `reason`."""
    return _Turn(not_started=_Turn.NotStarted(kickoff_failed=_Turn.NotStarted.KickoffFailed(reason=reason)))


Entry = dict[str, object]
Submission = dict[str, object]
# The ids of the submissions in the scripts below: the kickoff, the coordinator's brief to the reviewer, and the
# reviewer's report.
KICKOFF_ID = 51
BRIEF_ID = 52
REPORT_ID = 53
# The build that a session's agent loops are of, unless a test gives the session others.
IMAGE_COMMIT = 'commit-a'
LIBRARY_VERSION = '1.8.0'
SKILL = 'svcv4-classification'
SKILL_DIGEST = 'digest-a'


class UnreachableError(Exception):
    """What the fakes raise for a call that may succeed if made again."""


class RefusedError(Exception):
    """What the fake app raises for a request it refused before acting on it."""


class UnexpectedCallError(AssertionError):
    """What the fakes raise for a call that a harness reading its replies correctly never makes."""


def user(entry_id: int, text: str, *, conversation: int = 1) -> Entry:
    """A message handed to a conversation: the kickoff, or the coordinator's brief to a sub-agent."""
    return {
        'id': entry_id,
        'conversationId': conversation,
        'kind': 'pi.user',
        'model': [{'role': 'user', 'content': text}],
    }


def response(
    entry_id: int,
    text: str,
    *,
    stop_reason: str = 'stop',
    conversation: int = 1,
    answered_by: str | None = None,
    error: str | None = None,
) -> Entry:
    """A model response. It states the model of the session's settings, and `answered_by` where another answered."""
    message: dict[str, object] = {
        'role': 'assistant',
        'content': [{'type': 'text', 'text': text}],
        'stopReason': stop_reason,
    }
    if answered_by is not None:
        message['responseModel'] = answered_by
    if error is not None:
        message['errorMessage'] = error
    return {'id': entry_id, 'conversationId': conversation, 'kind': 'pi.assistant', 'model': [message]}


def report(entry_id: int, answer: str) -> Entry:
    """The reviewer's answer as it reaches the coordinator's conversation."""
    return {
        'id': entry_id,
        'conversationId': 1,
        'kind': 'themis.subagent-report',
        'model': [{'role': 'user', 'content': f'The sub-agent answered: {answer}'}],
        'data': {'conversationId': int(REVIEWER), 'answer': answer},
    }


def submission(
    submission_id: int,
    status: str,
    *,
    kind: str = 'input',
    request_id: str | None = None,
    conversation: int = 1,
    entry: int | None = None,
    answer: int | None = None,
    reason: str | None = None,
    detail: str | None = None,
) -> Submission:
    """A submission record: one input to a conversation, and what became of it.

    `entry` is the entry that a placed input became, `answer` the entry that answered a done one, and `reason`
    and `detail` why an unanswered one can no longer be answered.
    """
    record: Submission = {'id': submission_id, 'conversationId': conversation, 'type': kind, 'status': status}
    stated = {'requestId': request_id, 'entry': entry, 'answer': answer, 'reason': reason, 'detail': detail}
    record.update({key: value for key, value in stated.items() if value is not None})
    return record


def kickoff(
    status: str, *, answer: int | None = None, reason: str | None = None, detail: str | None = None
) -> Submission:
    """The submission of the kickoff, which the web tier sent."""
    return submission(
        KICKOFF_ID, status, request_id='web:kickoff', entry=1, answer=answer, reason=reason, detail=detail
    )


def run_failure(reason: str, detail: str | None = None, *, inputs: Sequence[int] = (KICKOFF_ID,)) -> dict[str, object]:
    """The live state of a conversation whose newest run, which owned `inputs`, ended without an answer."""
    failure: dict[str, object] = {'taskId': 5, 'inputs': list(inputs), 'reason': reason}
    if detail is not None:
        failure['detail'] = detail
    return {'runFailure': failure}


def build(
    image_commit: str = IMAGE_COMMIT,
    *,
    since: datetime.datetime = START,
    library_version: str = LIBRARY_VERSION,
    skills: Mapping[str, str] | None = None,
) -> workbench_rpc_pb2.StoredSessionState.Build:
    """One build of the job's image that wrote a session; without `skills`, an image with `SKILL` at `SKILL_DIGEST`."""
    held = {SKILL: SKILL_DIGEST} if skills is None else skills
    stated = _Session.Build(
        image_commit=image_commit,
        library_version=library_version,
        skills=[_Session.Build.Skill(name=name, digest=digest) for name, digest in sorted(held.items())],
    )
    stated.since.FromDatetime(since)
    return stated


RUN_GOING: Mapping[str, object] = {'run': {'taskId': 5, 'inputs': [KICKOFF_ID], 'turns': 2}}
NO_RUN: Mapping[str, object] = {}


@dataclasses.dataclass(frozen=True)
class SubAgent:
    """A sub-agent's conversation: its thread id, its entries so far, its live state and its submissions."""

    thread_id: str
    entries: tuple[Entry, ...]
    live_state: Mapping[str, object] | None
    submissions: tuple[Submission, ...] = ()


@dataclasses.dataclass(frozen=True)
class Stored:
    """The session storage of the Analysis at one moment: the coordinator's conversation, the sub-agents, the session.

    `turn` is the state of the agent's turn that the reply for the coordinator's conversation states, None for a
    reply that states none. `lease` is the state of the newest lease. `live_state` is None while the coordinator
    has no conversation, and `submissions` are the coordinator's. `last_outcome` is the kind and the detail that
    the last worker recorded. `starts_given_up` is whether the session store has stopped starting workers.
    """

    turn: workbench_rpc_pb2.AgentTurn | None
    lease: workbench_rpc_pb2.StoredSessionState.LeaseState = RELEASED
    entries: tuple[Entry, ...] = ()
    live_state: Mapping[str, object] | None = None
    submissions: tuple[Submission, ...] = ()
    sub_agents: tuple[SubAgent, ...] = ()
    last_outcome: tuple[workbench_rpc_pb2.StoredSessionState.WorkerOutcome.Kind, str] | None = None
    starts_given_up: bool = False


_KICKOFF = user(1, 'Classify the variant.')
_DELEGATES = response(2, 'I brief a reviewer.', stop_reason='toolUse')
_BRIEF = user(3, 'Read the draft against the evidence.', conversation=int(REVIEWER))
_REVIEW = response(4, 'The draft holds.', conversation=int(REVIEWER))
_REPORT = report(5, 'The draft holds.')
_ANSWER = response(6, 'The classification is done.')

_BRIEFED = submission(BRIEF_ID, 'placed', request_id='subagent:40', conversation=int(REVIEWER), entry=3)
_BRIEF_ANSWERED = {**_BRIEFED, 'status': 'done', 'answer': 4}
_REPORTED = submission(REPORT_ID, 'done', request_id=f'subagent-report:{REVIEWER}:answer:4', entry=5, answer=6)

QUEUED = Stored(turn=GOING, lease=NOT_GRANTED)
AT_WORK = Stored(turn=GOING, lease=LIVE, entries=(_KICKOFF,), live_state=RUN_GOING, submissions=(kickoff('placed'),))
# The coordinator's run has ended, and the reviewer it briefed still reads.
REVIEWER_AT_WORK = Stored(
    turn=GOING,
    lease=LIVE,
    entries=(_KICKOFF, _DELEGATES),
    live_state=NO_RUN,
    submissions=(kickoff('done', answer=2),),
    sub_agents=(SubAgent(REVIEWER, (_BRIEF,), {'run': {'taskId': 6, 'inputs': [BRIEF_ID], 'turns': 1}}, (_BRIEFED,)),),
)
ANSWERED = Stored(
    turn=ANSWERED_TURN,
    entries=(_KICKOFF, _DELEGATES, _REPORT, _ANSWER),
    live_state=NO_RUN,
    submissions=(kickoff('done', answer=2), _REPORTED),
    sub_agents=(SubAgent(REVIEWER, (_BRIEF, _REVIEW), NO_RUN, (_BRIEF_ANSWERED,)),),
)


def answered(*entries: Entry) -> Stored:
    """A run whose worker has released the Analysis after the coordinator answered the kickoff in its last entry."""
    last = entries[-1]['id']
    assert isinstance(last, int)
    return Stored(turn=ANSWERED_TURN, entries=entries, live_state=NO_RUN, submissions=(kickoff('done', answer=last),))


def failed(reason: str, detail: str | None = None) -> Stored:
    """A run whose worker has released the Analysis after the coordinator's run ended without an answer.

    The kickoff's record states the reason and the detail of the run failure, as the library settles the inputs
    of a run that it ended itself for a reason other than `no_model`.
    """
    return Stored(
        turn=failed_turn(reason, detail),
        entries=(_KICKOFF,),
        live_state=run_failure(reason, detail),
        submissions=(kickoff('unanswered', reason=reason, detail=detail),),
    )


def aborted(stored: Stored) -> Stored:
    """`stored` once a worker has taken an interrupt and released the Analysis.

    A turn that was going has ended as stopped, and one that had ended is as it was. The conversations' records
    stay as scripted.
    """
    was_going = stored.turn is not None and stored.turn.HasField('going')
    return dataclasses.replace(stored, turn=STOPPED_TURN if was_going else stored.turn, lease=RELEASED)


class Clock:
    def __init__(self) -> None:
        self.at = START

    def now(self) -> datetime.datetime:
        return self.at

    def sleep(self, seconds: float) -> None:
        self.at += datetime.timedelta(seconds=seconds)


@dataclasses.dataclass
class Session:
    """The Analysis's session storage, which is at each moment what the latest moment of the script says."""

    clock: Clock
    script: list[tuple[datetime.timedelta, Stored]]
    # Reads that fail, transiently, before one succeeds.
    unreachable_reads: int = 0
    # The model and the effort level that every conversation's settings state.
    model_id: str = 'claude-model'
    effort: str = 'high'
    # The builds of the job's image that wrote the session, which a reply holds once a worker has taken a lease.
    builds: list[workbench_rpc_pb2.StoredSessionState.Build] = dataclasses.field(default_factory=lambda: [build()])
    # How many entries a reply holds at most.
    page_size: int = 2
    # Every read answered, as the thread and the cursor it asked for.
    reads: list[tuple[str | None, int | None]] = dataclasses.field(default_factory=list)
    # A text served as every conversation's live state in place of the scripted one; None serves the script's.
    live_state_text: str | None = None
    # The cursor of the last reply for each thread, which is the one cursor a read of it may go on from.
    _cursors: dict[str | None, int | None] = dataclasses.field(default_factory=dict)

    def stored(self) -> Stored:
        reached = [
            stored
            for offset, stored in sorted(self.script, key=lambda item: item[0])
            if START + offset <= self.clock.at
        ]
        if not reached:
            raise UnexpectedCallError(f'the script says nothing of the session at {self.clock.at}')
        return reached[-1]

    def end_after_interrupt(self) -> None:
        offset = self.clock.at - START + datetime.timedelta(minutes=1)
        self.script.append((offset, aborted(self.stored())))

    def read(self, thread_id: str | None, cursor: int | None) -> workbench_rpc_pb2.StoredConversation:
        if self.unreachable_reads:
            self.unreachable_reads -= 1
            raise UnreachableError('the web app is unreachable')
        stored = self.stored()
        if thread_id is None:
            entries, live_state, submissions = stored.entries, stored.live_state, stored.submissions
        else:
            listed = [sub_agent for sub_agent in stored.sub_agents if sub_agent.thread_id == thread_id]
            if len(listed) != 1:
                raise UnexpectedCallError(f'the coordinator lists no thread {thread_id!r}')
            entries, live_state, submissions = listed[0].entries, listed[0].live_state, listed[0].submissions
        ids = [entry['id'] for entry in entries]
        if cursor is not None and (cursor != self._cursors.get(thread_id) or cursor not in ids):
            raise UnexpectedCallError(
                f'a read of {thread_id or "the coordinator"} from the cursor {cursor}, which is not the cursor of '
                'the last reply for it'
            )
        self.reads.append((thread_id, cursor))
        after = entries if cursor is None else entries[ids.index(cursor) + 1 :]
        page = after[: self.page_size]
        last = page[-1]['id'] if page else cursor
        self._cursors[thread_id] = last if isinstance(last, int) else None
        outcome = None
        if stored.last_outcome is not None:
            kind, detail = stored.last_outcome
            outcome = workbench_rpc_pb2.StoredSessionState.WorkerOutcome(kind=kind, detail=detail)
        session = workbench_rpc_pb2.StoredSessionState(
            last_outcome=outcome,
            start_limit_reached=stored.starts_given_up,
            lease_state=stored.lease,
            builds=[] if stored.lease == NOT_GRANTED else self.builds,
        )
        return workbench_rpc_pb2.StoredConversation(
            entries=[json.dumps(self._stated(entry)) for entry in page],
            cursor=last if isinstance(last, int) else None,
            more_entries=len(after) > len(page),
            settings=json.dumps(self._settings()) if entries else None,
            live_state=self.live_state_text or (None if live_state is None else json.dumps(live_state)),
            thread_ids=[sub_agent.thread_id for sub_agent in stored.sub_agents] if thread_id is None else [],
            session=session,
            submissions=[json.dumps(record) for record in submissions],
            agent_turn=stored.turn if thread_id is None else None,
        )

    def _settings(self) -> dict[str, object]:
        return {'model': {'provider': 'anthropic', 'modelId': self.model_id}, 'thinkingLevel': self.effort}

    def _stated(self, entry: Entry) -> Entry:
        """`entry` with the model its conversation asks for, as the agent loop's library states it in a response."""
        if entry['kind'] != 'pi.assistant':
            return entry
        [message] = entry['model']  # pyright: ignore[reportGeneralTypeIssues]
        return {**entry, 'model': [{'model': self.model_id, **message}]}


@dataclasses.dataclass
class App:
    """The BFF: it lists every Analysis it created and the families a test gives it, and can fail a create it made."""

    session: Session
    analyses: list[workbench_pb2.Analysis] = dataclasses.field(default_factory=list)
    interrupted: list[datetime.datetime] = dataclasses.field(default_factory=list)
    # How many interrupts leave the run going; the interrupts of an Analysis that no worker can start for all do.
    ignored_interrupts: int = 0
    # How many interrupts the BFF answers without storing one, as it does where it finds nothing to stop.
    unstored_interrupts: int = 0
    # How many calls of `Interrupt` fail before they reach the BFF.
    unreachable_interrupts: int = 0
    # How many interrupts the BFF acts on and then fails to answer.
    lost_interrupt_answers: int = 0
    # The request id of every call of `Interrupt`, in order, those that never reached the BFF included.
    interrupt_request_ids: list[str] = dataclasses.field(default_factory=list)
    # The request ids under which an interrupt is stored. A repeat under one of them is answered as stored,
    # whether a worker has taken the interrupt or not, and a call under any other id is a first call.
    _stored_interrupts: set[str] = dataclasses.field(default_factory=set)
    # Listing fails once the run's Analysis exists, between the create and the read of its session.
    list_fails_once_created: bool = False
    create_fails_after_creating: bool = False
    create_refused: bool = False
    # How far the app's clock is behind the harness's, as the Analysis's `created_at` shows it.
    clock_behind: datetime.timedelta = datetime.timedelta(0)
    # What a create reply states the deployment applied, its id aside: nothing, as a deployment that stores
    # neither a data scope nor a ClinVar mask answers. The Analysis is listed with the model and the effort
    # level that the reply states.
    applied: workbench_pb2.CreateAnalysisResponse = dataclasses.field(
        default_factory=workbench_pb2.CreateAnalysisResponse
    )
    # Every create request received, in order, also one whose answer was lost.
    requests: list[workbench_pb2.CreateAnalysisRequest] = dataclasses.field(default_factory=list)
    # The Project's family listing: no family, until a test lists some.
    families: sample_metadata_pb2.ListProjectFamiliesResponse = dataclasses.field(
        default_factory=sample_metadata_pb2.ListProjectFamiliesResponse
    )
    # What a read of the family listing raises in place of answering; None for a listing that answers.
    families_unlisted: Exception | None = None

    def __post_init__(self) -> None:
        other = workbench_pb2.Analysis(id='an_other', session_id='sesn_other', inputs=INPUTS)
        other.created_at.FromDatetime(START - datetime.timedelta(days=1))
        self.analyses.append(other)

    @property
    def created(self) -> int:
        return len(self.analyses) - 1

    def list_analyses(self, project_id: str) -> workbench_pb2.ListAnalysesResponse:
        if self.list_fails_once_created and self.created:
            raise UnreachableError('the BFF is unreachable')
        return workbench_pb2.ListAnalysesResponse(analyses=self.analyses)

    def create_analysis(self, request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        if self.create_refused:
            raise RefusedError('invalid_argument: the request was refused at the boundary')
        self.requests.append(request)
        n = self.created + 1
        analysis = workbench_pb2.Analysis(
            id=f'an_{n}',
            session_id=f'ths_{n:032x}',
            inputs=request.inputs,
            model_id=self.applied.model_id if self.applied.HasField('model_id') else None,
            effort=self.applied.effort,
        )
        analysis.created_at.FromDatetime(self.session.clock.at - self.clock_behind)
        self.analyses.append(analysis)
        if self.create_fails_after_creating:
            raise UnreachableError('the answer to CreateAnalysis was lost')
        reply = workbench_pb2.CreateAnalysisResponse()
        reply.CopyFrom(self.applied)
        reply.id = analysis.id
        return reply

    def list_project_families(self, project_id: str) -> sample_metadata_pb2.ListProjectFamiliesResponse:
        if self.families_unlisted is not None:
            raise self.families_unlisted
        return self.families

    def interrupt(self, analysis_id: str, request_id: str) -> bool:
        self.interrupt_request_ids.append(request_id)
        if self.unreachable_interrupts:
            self.unreachable_interrupts -= 1
            raise UnreachableError('the BFF is unreachable')
        self._require_created(analysis_id)
        if request_id in self._stored_interrupts:
            return True
        stored = self._act_on_interrupt()
        if stored:
            self._stored_interrupts.add(request_id)
        if self.lost_interrupt_answers:
            self.lost_interrupt_answers -= 1
            raise UnreachableError('the answer to Interrupt was lost')
        return stored

    def _act_on_interrupt(self) -> bool:
        """Take one interrupt, and return whether it was stored."""
        self.interrupted.append(self.session.clock.at)
        if self.unstored_interrupts:
            self.unstored_interrupts -= 1
            return False
        if self.ignored_interrupts:
            self.ignored_interrupts -= 1
        else:
            self.session.end_after_interrupt()
        return True

    def read_stored_conversation(
        self, analysis_id: str, thread_id: str | None, cursor: int | None
    ) -> workbench_rpc_pb2.StoredConversation:
        self._require_created(analysis_id)
        return self.session.read(thread_id, cursor)

    def _require_created(self, analysis_id: str) -> None:
        if analysis_id not in {analysis.id for analysis in self.analyses[1:]}:
            raise UnexpectedCallError(f'{analysis_id} is not an Analysis that this app created')


@dataclasses.dataclass
class Harness:
    clock: Clock
    session: Session
    app: App
    cloned_at: list[datetime.datetime]
    clone_fails: bool = False
    logged: list[str] = dataclasses.field(default_factory=list)
    # Fills the directory a clone is made in with what the run's repository holds; None leaves it empty.
    repository: Callable[[pathlib.Path], None] | None = None
    # How long a clone takes.
    clone_takes: datetime.timedelta = datetime.timedelta(0)
    request_ids_made: int = 0

    def deps(self) -> runner.Deps:
        return runner.Deps(
            workbench=self.app,
            clone=self.clone,
            now=self.clock.now,
            sleep=self.clock.sleep,
            log=self.logged.append,
            request_id=self.new_request_id,
            transient=(UnreachableError,),
            rejected=(RefusedError,),
        )

    def new_request_id(self) -> str:
        """A request id that no interrupt of this harness has had: `interrupt-1`, `interrupt-2`, and so on."""
        self.request_ids_made += 1
        return f'interrupt-{self.request_ids_made}'

    def clone(self, analysis_id: str, destination: pathlib.Path) -> None:
        if self.clone_fails:
            raise runner.CloneError('git clone failed')
        destination.mkdir(parents=True)
        if self.repository is not None:
            self.repository(destination)
        self.cloned_at.append(self.clock.at)
        self.clock.sleep(self.clone_takes.total_seconds())

    def execute(self, run_dir: pathlib.Path) -> runner.RunRecord:
        return runner.execute(REQUEST, run_dir, timing=TIMING, deps=self.deps())


def harness(*script: tuple[int, Stored]) -> Harness:
    clock = Clock()
    session = Session(clock, [(datetime.timedelta(minutes=minutes), stored) for minutes, stored in script])
    return Harness(clock, session, App(session), [])


KICKOFF = (0, QUEUED)
WORKING = (1, AT_WORK)
REVIEWING = (5, REVIEWER_AT_WORK)
