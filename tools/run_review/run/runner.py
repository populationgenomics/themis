"""One run, from creation to collection: create it as a curator would, wait for it to end, collect what it left.

The run is created with the BFF's `CreateAnalysis`, and the Analysis the Project then lists has to hold
the inputs the request stated. A request the app would store as another text than it states, one with a
string input that starts with a byte-order mark, is refused before it is sent. The Analysis's stored state
is read through the BFF's `ReadStoredConversation` until it says that the agent's turn has ended and the
worker has released the Analysis (`state`). A run still going at its deadline is interrupted through the BFF's
`Interrupt`, and the record says that the round sent it, since the turn's state shows that an interrupt
stopped the agent and not who asked. The worker pushes the workspace before it releases the Analysis, so the
harness clones the repository as soon as it reads the end. It then reads every conversation whole and writes
the entries as they are stored, with each conversation's settings, live state and submissions, and what the
run was made of (`provenance`). It renders nothing.

Every step is recorded in `run.json` as it happens. The intent to create comes first, with the ids of
the Analyses the Project already lists with the same inputs, so a harness that stopped between sending
`CreateAnalysis` and recording its answer finds the one Analysis new since then rather than creating a
second. A run the harness stopped on, a state it does not model or an interrupt that did not end the run,
is left uncollected and read again on the next pass. A run that raised is recorded with the
cause and resumed on the next pass.
"""

from __future__ import annotations

import dataclasses
import datetime
import pathlib
import shutil
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from google.protobuf import json_format

from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import protos, rounds
from tools.run_review.run import conversations, provenance, state

RUN_RECORD = 'run.json'
# What the run's directory holds of its conversations: an index with each conversation's settings, live state
# and submissions, and under the directory one file of entries for each conversation.
CONVERSATIONS = 'conversations.json'
CONVERSATIONS_DIR = 'conversations'
REPOSITORY = 'repository'

# How long a run may take to end after an interrupt before the round sends it again.
_INTERRUPT_GRACE = datetime.timedelta(minutes=10)
# Interrupts sent in all before a run that never ends counts as stuck; past the deadline by this many
# grace periods, it counts as stuck however many were sent.
_INTERRUPTS = 3
# Transient failures in a row of one operation, reading the state or interrupting, before the watch gives up.
_TRANSIENT_LIMIT = 10
INTERRUPT_UNANSWERED = 'interrupt_unanswered'
# The endings the harness stops on rather than collects.
_STOPPING = frozenset({state.Kind.UNMODELLED.value, INTERRUPT_UNANSWERED})
# How often one pass collects a run that it finds to have gone on each time, before the pass gives up.
_COLLECTIONS = 5
# The reason of an ending on a stored document that the harness could not read.
_UNREADABLE = 'stored_state_unreadable'
# The states a run is collected in.
_ENDS = frozenset({state.Kind.ENDED, state.Kind.INTERRUPTED, state.Kind.FAILED})
_SUPERSEDED = 'superseded-{at:%Y%m%dT%H%M%SZ}'
# The web tier decodes each string of a request with a `TextDecoder`, which drops this character from the
# start of a string, so the app stores and lists a string that starts with it as another text.
BYTE_ORDER_MARK = '\N{BYTE ORDER MARK}'
# The scenarios a run's record can hold the inputs of: an Analysis's inputs are those of one member of the oneof.
_SCENARIOS = frozenset(workbench_pb2.AnalysisInputs.DESCRIPTOR.fields_by_name)


class RunError(Exception):
    """A run cannot proceed on its request, on what the BFF answered, or on the round's record of it."""


class RefusedReplyError(RunError):
    """The run was created, and its create reply states something its scenario does not accept.

    For a run whose create reply was never seen, it is the Analysis as the Project lists it that states it, and
    that Analysis may be another round's run.
    """


class CloneError(Exception):
    """The repository could not be cloned; the run is recorded as uncollected."""


class Workbench(Protocol):
    def list_analyses(self, project_id: str) -> workbench_pb2.ListAnalysesResponse: ...
    def create_analysis(self, request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse: ...
    def interrupt(self, analysis_id: str, request_id: str) -> bool: ...
    def read_stored_conversation(
        self, analysis_id: str, thread_id: str | None, cursor: int | None
    ) -> workbench_rpc_pb2.StoredConversation: ...


@dataclasses.dataclass(frozen=True)
class RunRequest:
    """What a run is created from: the Project, and a scenario's inputs, exactly as `CreateAnalysis` takes them.

    The request states no data scope, so the Analysis gets its scenario's default. `clinvar_mask` is the ClinVar
    mask the request states; with None it states none, and the Analysis gets the empty mask. The mask is no
    input of the Analysis: the run's record holds the inputs and never the mask, and the text of an instance
    leaves it out, so that nothing written or logged from a request holds an entry. `model_id` is the model the
    request states, by the provider's id, and `effort` the effort level; with None and `EFFORT_UNSPECIFIED` it
    states neither, and the Analysis runs on the deployment's default model at its default level.
    Neither is an input of the Analysis: the run's record holds what the create reply states of them, and not
    what the request stated. `refuses` is how a scenario holds the deployment to what it asked for: given the
    create reply, it returns why the run must not go on, or None for a reply it accepts. A request without it
    accepts every reply. `refuses_listed` does the same for a run whose create reply the harness never saw:
    it is given the Analysis as the Project lists it, which states the model and the effort level and neither
    a data scope nor a mask's size. A run it refuses is not interrupted, since an Analysis found in the list may
    be another round's. A request without it holds such a run to nothing.
    """

    project_id: str
    inputs: workbench_pb2.AnalysisInputs
    refuses: Callable[[workbench_pb2.CreateAnalysisResponse], str | None] | None = None
    refuses_listed: Callable[[workbench_pb2.Analysis], str | None] | None = None
    clinvar_mask: workbench_pb2.ClinVarMask | None = dataclasses.field(default=None, repr=False)
    model_id: str | None = None
    effort: workbench_pb2.Effort = workbench_pb2.EFFORT_UNSPECIFIED

    def create_request(self) -> workbench_pb2.CreateAnalysisRequest:
        return workbench_pb2.CreateAnalysisRequest(
            project_id=self.project_id,
            inputs=self.inputs,
            clinvar_mask=self.clinvar_mask,
            model_id=self.model_id,
            effort=self.effort,
        )


@dataclasses.dataclass(frozen=True)
class Timing:
    """The round's bounds on a run: when it is interrupted, and how often the harness looks.

    Raises:
        ValueError: If the deadline or the poll interval is not positive.
    """

    deadline: datetime.timedelta
    poll_every: datetime.timedelta

    def __post_init__(self) -> None:
        if self.deadline <= datetime.timedelta(0) or self.poll_every <= datetime.timedelta(0):
            raise ValueError('the deadline and the poll interval are positive')


@dataclasses.dataclass(frozen=True)
class Deps:
    workbench: Workbench
    # Clones the Analysis's repository into a directory that does not exist; raises CloneError.
    clone: Callable[[str, pathlib.Path], None]
    now: Callable[[], datetime.datetime]
    sleep: Callable[[float], None]
    log: Callable[[str], None]
    # A new UUID, as the id of an interrupt that the round is about to send.
    request_id: Callable[[], str]
    # What a read of the stored state or an interrupt may raise that is worth trying again at the next poll.
    transient: tuple[type[Exception], ...]
    # What `create_analysis` raises when the app never received the request or refused it outright, so
    # nothing was created.
    rejected: tuple[type[Exception], ...]


@dataclasses.dataclass(frozen=True)
class Ending:
    """How a run ended: a `state.Kind` value or `interrupt_unanswered`, why, and when the harness read it.

    `reason`, `detail`, `workspace_not_saved` and `agent_turn` are the ones of `state.State`, so `agent_turn`
    is the state of the agent's turn that the web app stated when the end was read. `cursors` holds how far each
    conversation had been read when the end was read, by the conversation's name: the collection is of this end
    only if it finds every conversation to stop there. It is empty for an ending that no read of the run's
    state gave.
    """

    kind: str
    reason: str | None
    detail: str | None
    observed_at: str
    workspace_not_saved: str | None = None
    agent_turn: rounds.Json | None = None
    cursors: rounds.Json = dataclasses.field(default_factory=dict)

    @classmethod
    def from_json(cls, raw: object, where: str) -> Ending:
        """Read back an ending that `_save` wrote.

        Raises:
            rounds.RoundError: If a field is missing, of another type, or not one an ending records. An ending
                without `agent_turn` is one: it was written before a run's record held the state of the agent's
                turn, and this version reads no such record.
        """
        fields = rounds.Fields(raw, where)
        if not fields.has('agent_turn'):
            raise rounds.RoundError(
                f"{where} has no `agent_turn`: the record was written before a run's ending held the state of "
                "the agent's turn, and this version of the harness cannot read it"
            )
        ending = cls(
            kind=fields.text('kind'),
            reason=fields.optional_text('reason'),
            detail=fields.optional_text('detail'),
            observed_at=fields.text('observed_at'),
            workspace_not_saved=fields.optional_text('workspace_not_saved'),
            agent_turn=fields.optional_mapping('agent_turn'),
            cursors=fields.mapping('cursors'),
        )
        fields.finish()
        return ending

    def state(self) -> state.State | None:
        """The state the ending was read from; None for an ending that is no state, an interrupt left unanswered."""
        if self.kind == INTERRUPT_UNANSWERED:
            return None
        return state.State(state.Kind(self.kind), self.reason, self.detail, self.workspace_not_saved, self.agent_turn)


@dataclasses.dataclass(frozen=True)
class Created:
    """The Analysis the run is: its id, when it was created and when the round interrupts it, by the harness's clock.

    `applied` is what the create reply says the deployment applied to the Analysis, as the reply's JSON without
    the id: its data scope, the size of its ClinVar mask and, where the reply states them, the model and the
    effort level of its conversations. A reply holds the mask's size and none of its entries. It is None for a run
    whose reply the harness never saw: one found in the Project's list after its answer was lost. The list
    states neither a data scope nor a mask's size, so nothing of it is recorded here. It does state the model
    and the effort level of the Analysis, which a request's `refuses_listed` reads there on every pass.
    """

    analysis_id: str
    created_at: str
    deadline_at: str
    applied: rounds.Json | None = None

    @classmethod
    def from_json(cls, raw: object, where: str) -> Created:
        fields = rounds.Fields(raw, where)
        created = cls(
            analysis_id=fields.text('analysis_id'),
            created_at=fields.text('created_at'),
            deadline_at=fields.text('deadline_at'),
            applied=fields.mapping_where_recorded('applied'),
        )
        fields.finish()
        return created

    def reply(self) -> workbench_pb2.CreateAnalysisResponse | None:
        """The create reply as it was recorded, or None where the harness never saw it."""
        if self.applied is None:
            return None
        return json_format.ParseDict({**self.applied, 'id': self.analysis_id}, workbench_pb2.CreateAnalysisResponse())


@dataclasses.dataclass(frozen=True)
class Intent:
    """A `CreateAnalysis` about to be sent: when, and the Analyses the Project listed with the same inputs before."""

    sent_at: str
    preexisting: list[str]

    @classmethod
    def from_json(cls, raw: object, where: str) -> Intent:
        fields = rounds.Fields(raw, where)
        intent = cls(sent_at=fields.text('sent_at'), preexisting=fields.texts('preexisting'))
        fields.finish()
        return intent


@dataclasses.dataclass
class SentInterrupt:
    """An `Interrupt` about to be sent, or sent without an answer so far: its request id and when it was first sent."""

    request_id: str
    sent_at: str

    @classmethod
    def from_json(cls, raw: object, where: str) -> SentInterrupt:
        fields = rounds.Fields(raw, where)
        sent = cls(request_id=fields.text('request_id'), sent_at=fields.text('sent_at'))
        fields.finish()
        return sent


@dataclasses.dataclass
class RunRecord:
    """`run.json`: what the round did to one run and what it saw, written as each step happens.

    `intent` is written before `CreateAnalysis` is sent, and `created` once its answer is; an intent with
    no `created` is a create whose answer was lost. `session_id` is None until the Project's list names
    the session. `unanswered_interrupt` is written before an `Interrupt` is sent and cleared once its answer
    is read, so an interrupt whose answer was lost is sent again under the same request id. `interrupts` holds
    the time at which each interrupt of the round that the web tier stored was first sent; a call that found
    nothing to stop stored none and is not in it. `failure` holds the cause of the last pass that raised.

    The rest is written at collection. `errors` holds the model requests that failed, in any conversation
    (`conversations.failed_requests`). `provenance` holds the builds of the job's image that wrote the session
    and what each conversation's stored settings ask for. `model_disagreement` says how a conversation's stored
    model differs from the model the create reply stated; None where it does not.
    """

    inputs: rounds.Json
    intent: Intent | None = None
    created: Created | None = None
    session_id: str | None = None
    unanswered_interrupt: SentInterrupt | None = None
    interrupts: list[str] = dataclasses.field(default_factory=list)
    ending: Ending | None = None
    errors: list[rounds.Json] = dataclasses.field(default_factory=list)
    collected_at: str | None = None
    collection_error: str | None = None
    provenance: provenance.Provenance | None = None
    model_disagreement: str | None = None
    failure: str | None = None

    @property
    def stopped(self) -> bool:
        """Whether the harness stopped on the run: a state it does not model, or an interrupt that did not end it."""
        return self.ending is not None and self.ending.kind in _STOPPING

    @classmethod
    def from_json(cls, raw: object, where: str) -> RunRecord:
        """Read back what `_save` wrote.

        Raises:
            rounds.OtherScenarioError: If the inputs are those of a scenario the contract, as these stubs have it,
                does not name.
            rounds.RoundError: If a field is missing, of another type, or not one a run records. A record that
                an earlier harness collected is one: its provenance has no builds. So is a record whose ending
                was written before it held the state of the agent's turn (`Ending.from_json`).
        """
        fields = rounds.Fields(raw, where)
        inputs = fields.mapping('inputs')
        for scenario in inputs:
            rounds.require_scenario(scenario, _SCENARIOS, where)
        intent = fields.optional_mapping('intent')
        created = fields.optional_mapping('created')
        ending = fields.optional_mapping('ending')
        made_of = fields.optional_mapping('provenance')
        unanswered = fields.optional_mapping('unanswered_interrupt')
        record = cls(
            inputs=inputs,
            intent=None if intent is None else Intent.from_json(intent, f'{where}: `intent`'),
            created=None if created is None else Created.from_json(created, f'{where}: `created`'),
            session_id=fields.optional_text('session_id'),
            unanswered_interrupt=(
                None if unanswered is None else SentInterrupt.from_json(unanswered, f'{where}: `unanswered_interrupt`')
            ),
            interrupts=fields.texts('interrupts'),
            ending=None if ending is None else Ending.from_json(ending, f'{where}: `ending`'),
            errors=fields.mappings('errors'),
            collected_at=fields.optional_text('collected_at'),
            collection_error=fields.optional_text('collection_error'),
            provenance=None if made_of is None else provenance.Provenance.from_json(made_of, f'{where}: `provenance`'),
            model_disagreement=fields.optional_text('model_disagreement'),
            failure=fields.optional_text('failure'),
        )
        fields.finish()
        return record


def load(run_dir: pathlib.Path) -> RunRecord | None:
    """The run's record, or None for a run not yet intended.

    Raises:
        rounds.OtherScenarioError: If the record is of a run of a scenario this harness does not have.
        rounds.RoundError: If the record exists and is not one. A record that an earlier version of the harness
            wrote is not one where its ending predates the state of the agent's turn, or its provenance has no
            builds.
    """
    raw = rounds.read_json(run_dir / RUN_RECORD)
    return None if raw is None else RunRecord.from_json(raw, str(run_dir / RUN_RECORD))


def _save(run_dir: pathlib.Path, record: RunRecord) -> None:
    rounds.write_json(run_dir / RUN_RECORD, dataclasses.asdict(record))


def supersede(run_dir: pathlib.Path, at: datetime.datetime, derived: Sequence[pathlib.Path]) -> pathlib.Path:
    """Move the run in `run_dir`, and what was derived from it, aside so the next `execute` creates a new one.

    Both go into one directory beside `run_dir`, stamped with `at`. The old run's Analysis is left as it
    is; nothing is interrupted.

    Args:
        run_dir: The run's directory.
        at: The time the directory is stamped with.
        derived: Paths beside `run_dir` holding what was made from the run (a rendering, a review); those
            that exist move with it.

    Returns:
        The directory the old run and its derived files now sit in.

    Raises:
        RunError: If `run_dir` holds no run, a derived path is not beside it, or the stamped name is taken.
    """
    if not (run_dir / RUN_RECORD).is_file():
        raise RunError(f'{run_dir} holds no run to move aside')
    outside = [str(path) for path in derived if path.parent != run_dir.parent]
    if outside:
        raise RunError(f'derived paths are not beside {run_dir}: {outside}')
    target = run_dir.parent / _SUPERSEDED.format(at=at.astimezone(datetime.UTC))
    try:
        target.mkdir()
    except FileExistsError as e:
        raise RunError(f'{target} exists; a run was moved aside in this second already') from e
    for path in (run_dir, *derived):
        if path.exists():
            path.rename(target / path.name)
    return target


def execute(request: RunRequest, run_dir: pathlib.Path, *, timing: Timing, deps: Deps) -> RunRecord:
    """Create the run, or resume the one `run_dir` records, and take it as far as collection.

    Returns:
        The record. The run is collected where `collected_at` is set; otherwise `ending` or
        `collection_error` says what stopped it.

    Raises:
        rounds.OtherScenarioError: If `run_dir` records a run of a scenario this harness does not have, collected
            or not. Nothing is written.
        RunError: If a string input of a request not yet sent starts with a byte-order mark, the BFF names no
            analysis id, an interrupted create cannot be matched to exactly one Analysis, the Project does not
            list the Analysis with a session or lists it with other inputs than the request's, the record of a
            run not yet collected holds inputs the contract does not read, the watch met more transient
            failures in a row than it allows, the web app's reply states a value that this build cannot read as
            the run's state (`state.UnknownStateError`), or the run was found to have gone on at every collection
            of the pass.
        provenance.ProvenanceError: If a conversation's stored settings or the session's builds cannot be read.
        conversations.StoredFormError: If a stored record or document is not in the form the harness reads.
        web_app.AccessRefusedError, web_app.RpcError: From the calls, as raised.
        Each but the first is recorded in `failure` before it propagates.
    """
    record = load(run_dir)
    if record is None:
        record = RunRecord(inputs=json_format.MessageToDict(request.inputs, preserving_proto_field_name=True))
        _save(run_dir, record)
    record.failure = None
    try:
        _advance(record, request, run_dir, timing=timing, deps=deps)
    except Exception as e:
        record.failure = f'{type(e).__name__}: {e}'
        _save(run_dir, record)
        raise
    return record


def _advance(record: RunRecord, request: RunRequest, run_dir: pathlib.Path, *, timing: Timing, deps: Deps) -> None:
    if record.collected_at is not None:
        return
    try:
        recorded = json_format.ParseDict(record.inputs, workbench_pb2.AnalysisInputs())
    except json_format.ParseError as e:
        raise RunError(
            f'{run_dir / RUN_RECORD} holds inputs that the contract, as these stubs have it, does not read, so the '
            f'run cannot be held to the inputs the round now holds: {e}'
        ) from e
    if recorded != request.inputs:
        raise RunError(f'{run_dir / RUN_RECORD} was created from other inputs than the round now holds')
    if record.created is None:
        if record.intent is None:
            record.created = _create(record, request, run_dir, timing=timing, deps=deps)
        else:
            record.created, record.session_id = _reconcile(record.intent, request, timing=timing, deps=deps)
        _save(run_dir, record)
    _require_accepted(record, record.created, request, run_dir, deps)
    if record.session_id is None:
        listed = _listed(record.created.analysis_id, request.project_id, deps)
        _require_stored(record, record.created, listed, request, run_dir, deps)
        record.session_id = listed.session_id
        _save(run_dir, record)
    for _ in range(_COLLECTIONS):
        if record.ending is None or record.stopped:
            record.ending = _watch(record, record.created, run_dir, timing=timing, deps=deps)
            _save(run_dir, record)
        if record.stopped:
            why = ' '.join(part for part in (record.ending.reason, record.ending.detail) if part)
            deps.log(f'stopped, not collected: {record.ending.kind} {why}')
            return
        still_ended = _collect(record, record.created, record.ending, run_dir, deps)
        if not still_ended:
            record.ending = None
        _save(run_dir, record)
        if still_ended:
            return
        deps.log('the run has gone on since its end was read; it is watched to its next end')
        deps.sleep(timing.poll_every.total_seconds())
    raise RunError(
        f'{record.created.analysis_id} read as ended and was found to have gone on by the time it was collected, '
        f'{_COLLECTIONS} times in one pass; the next pass watches it again'
    )


def _create(record: RunRecord, request: RunRequest, run_dir: pathlib.Path, *, timing: Timing, deps: Deps) -> Created:
    """Record the intent, then send `CreateAnalysis`; a request the app provably did not act on clears the intent.

    Raises:
        RunError: If the app would store the request's inputs as other than stated, or the BFF names no
            analysis id.
    """
    _require_storable(request)
    record.intent = Intent(sent_at=deps.now().isoformat(), preexisting=_same_inputs(request, deps))
    _save(run_dir, record)
    try:
        reply = deps.workbench.create_analysis(request.create_request())
    except deps.rejected:
        record.intent = None
        _save(run_dir, record)
        raise
    created = deps.now()
    if not reply.id:
        raise RunError('CreateAnalysis named no analysis id')
    deps.log(f'created {reply.id}')
    if reply.effort not in workbench_pb2.Effort.values():
        deps.log(
            f'the create reply states an effort level numbered {reply.effort}, which the contract this harness '
            'is built with lacks'
        )
    applied = json_format.MessageToDict(reply, preserving_proto_field_name=True)
    del applied['id']
    return _created(reply.id, created, timing, applied)


def _require_storable(request: RunRequest) -> None:
    """Refuse a request with a string input the app would store as another text than the request states.

    The Analysis would hold the string without its leading byte-order mark, and `_require_stored` would find
    the listed inputs to differ from the request's and interrupt a run that is otherwise as asked for.

    Raises:
        RunError: If a string among the request's inputs starts with `BYTE_ORDER_MARK`.
    """
    marked = [path for path, string in protos.strings(request.inputs) if string.startswith(BYTE_ORDER_MARK)]
    if marked:
        raise RunError(
            f'the request states a byte-order mark (U+FEFF) at the start of {", ".join(marked)}, which the app '
            'drops from the inputs it stores, so the Analysis would be listed with other inputs than the request '
            'stated; no create request was sent'
        )


def _require_accepted(
    record: RunRecord, created: Created, request: RunRequest, run_dir: pathlib.Path, deps: Deps
) -> None:
    """Hold the create reply to what the request's scenario needs of it, on every pass, so a refused run stays so.

    A refused run is never watched, so the round's deadline would not stop it: its session is recorded and
    interrupted here, once, before the refusal is raised. An interrupt that fails is sent on the next pass.

    A run whose reply the harness never saw is held to the Analysis as the Project lists it
    (`_require_listed_accepted`).

    Raises:
        RefusedReplyError: If the request refuses the reply, or the listed Analysis of a run whose reply was
            never seen.
        RunError: If the Project does not list the run with its session, where the list is read.
    """
    reply = created.reply()
    if reply is None:
        _require_listed_accepted(created, request, deps)
        return
    if request.refuses is None:
        return
    reason = request.refuses(reply)
    if reason is None:
        return
    if record.session_id is None:
        record.session_id = _listed(created.analysis_id, request.project_id, deps).session_id
        _save(run_dir, record)
    stopped = _interrupt_unwatched(record, created, record.session_id, run_dir, deps)
    raise RefusedReplyError(f'{created.analysis_id} was created, and its create reply is refused: {reason}. {stopped}')


def _require_listed_accepted(created: Created, request: RunRequest, deps: Deps) -> None:
    """Hold a run whose create reply was never seen to the Analysis as the Project lists it, on every pass.

    The list states neither the data scope nor the ClinVar mask the deployment applied, so those are not known,
    and that is logged. It states the model and the effort level, which the request's `refuses_listed` reads.

    The Analysis was found in the list by its inputs (`_reconcile`), so it may be the run of another round
    that has the same inputs. One that is refused is therefore left as it is. Nothing interrupts it: an
    interrupt would cut another round's run short and leave no mark of it there. If the run is this round's,
    it goes on unwatched to its own end.

    Raises:
        RefusedReplyError: If the request refuses the listed Analysis.
        RunError: If the Project does not list the Analysis with its session.
    """
    if request.refuses is not None:
        deps.log(
            f'the reply to the create of {created.analysis_id} was never seen, so the data scope and the ClinVar '
            'mask the deployment applied to it are not known'
        )
    if request.refuses_listed is None:
        return
    listed = _listed(created.analysis_id, request.project_id, deps)
    reason = request.refuses_listed(listed)
    if reason is not None:
        raise RefusedReplyError(
            f'{created.analysis_id} was taken for the run of a create whose reply was never seen, and the Analysis '
            f'as {request.project_id} lists it is refused: {reason}. Its session {listed.session_id} was not '
            "interrupted, since an Analysis found in the list may be another round's run"
        )


def _require_stored(
    record: RunRecord,
    created: Created,
    listed: workbench_pb2.Analysis,
    request: RunRequest,
    run_dir: pathlib.Path,
    deps: Deps,
) -> None:
    """Hold the Analysis the Project lists to the inputs the request stated, before its session is recorded.

    Equal inputs show what the app stored for the Analysis. They do not show which kickoff its session was sent:
    the web tier writes the kickoff from the inputs as its own build of the schema reads them, and the list does
    not carry it. A web tier built without one of the request's fields keeps that field among those it does not
    know, stores and lists it unchanged, and writes the kickoff without it.

    A run refused here has no session recorded, so every later pass reads the list and refuses it again. Nothing
    watches it either, so its session is interrupted once, as that of a run whose reply is refused is.

    Raises:
        RunError: If the listed Analysis holds other inputs than the request's.
    """
    if listed.inputs == request.inputs:
        return
    stopped = _interrupt_unwatched(record, created, listed.session_id, run_dir, deps)
    raise RunError(
        f'{created.analysis_id} was created, and {request.project_id} lists it with other inputs than the request '
        f'stated, so it is not the run that was asked for. {stopped}'
    )


def _interrupt_unwatched(
    record: RunRecord, created: Created, session_id: str, run_dir: pathlib.Path, deps: Deps
) -> str:
    """Interrupt, once, a run the pass refuses to go on with, and say what became of its session.

    An interrupt that fails transiently stays in the record as unanswered, so the next pass sends it again under
    the same request id. One that the web tier stored nothing for is not recorded, because nothing of the session
    was running.
    """
    if record.interrupts:
        return f'Its session {session_id} was interrupted at {record.interrupts[-1]}'
    try:
        stored = _send_interrupt(record, created, run_dir, deps.now(), deps)
    except deps.transient as e:
        return (
            f'The interrupt of its session {session_id} failed and is sent again on the next pass '
            f'({type(e).__name__}: {e})'
        )
    if not stored:
        return f'Its session {session_id} had nothing running to interrupt'
    return f'Its session {session_id} was interrupted'


def _send_interrupt(
    record: RunRecord, created: Created, run_dir: pathlib.Path, at: datetime.datetime, deps: Deps
) -> bool:
    """Send the interrupt that has no answer yet, or a new one, and record it where the web tier stored one.

    The interrupt is written to the record with a new request id before it is sent. A call that raises leaves
    it there, and the next call sends it again under that id, which the web tier takes as the same interrupt.
    An interrupt that was stored is recorded with the time at which it was first sent.

    Returns:
        Whether the web tier stored the interrupt.

    Raises:
        Exception: What the call raised. The interrupt stays in the record as unanswered.
    """
    if record.unanswered_interrupt is None:
        record.unanswered_interrupt = SentInterrupt(request_id=deps.request_id(), sent_at=at.isoformat())
        _save(run_dir, record)
    sent = record.unanswered_interrupt
    stored = deps.workbench.interrupt(created.analysis_id, sent.request_id)
    record.unanswered_interrupt = None
    if stored:
        record.interrupts.append(sent.sent_at)
    _save(run_dir, record)
    return stored


def _same_inputs(request: RunRequest, deps: Deps) -> list[str]:
    """The ids of the Analyses the Project lists with the request's inputs, in list order."""
    return [a.id for a in deps.workbench.list_analyses(request.project_id).analyses if a.inputs == request.inputs]


def _reconcile(intent: Intent, request: RunRequest, *, timing: Timing, deps: Deps) -> tuple[Created, str | None]:
    """Find the Analysis a create whose answer was lost made: the one with its inputs the Project did not list before.

    Raises:
        RunError: If the Project lists no such Analysis, or more than one.
    """
    before = set(intent.preexisting)
    matches = [
        analysis
        for analysis in deps.workbench.list_analyses(request.project_id).analyses
        if analysis.inputs == request.inputs and analysis.id not in before
    ]
    if len(matches) != 1:
        raise RunError(
            f'CreateAnalysis was sent at {intent.sent_at} and its answer never recorded, and the Project lists '
            f'{len(matches)} new Analyses with these inputs ({", ".join(a.id for a in matches) or "none"}). '
            'Settle it by hand; `run --rerun` moves this run aside and creates a new one'
        )
    [analysis] = matches
    deps.log(f'found {analysis.id}, which an interrupted pass created')
    # The harness's clock, not the app's: the deadline is compared with the harness's own `now`.
    created = _created(analysis.id, datetime.datetime.fromisoformat(intent.sent_at), timing, None)
    return created, analysis.session_id or None


def _created(analysis_id: str, at: datetime.datetime, timing: Timing, applied: rounds.Json | None) -> Created:
    return Created(
        analysis_id=analysis_id,
        created_at=at.isoformat(),
        deadline_at=(at + timing.deadline).isoformat(),
        applied=applied,
    )


def _listed(analysis_id: str, project_id: str, deps: Deps) -> workbench_pb2.Analysis:
    """The Analysis the Project lists as `analysis_id`, with the session the BFF created for it.

    Matched by id: another run's Analysis may be newer.

    Raises:
        RunError: If the Project does not list the Analysis once, or lists it without a session.
    """
    listed = [a for a in deps.workbench.list_analyses(project_id).analyses if a.id == analysis_id]
    if len(listed) != 1 or not listed[0].session_id:
        raise RunError(f'{project_id} does not list the created Analysis {analysis_id} with its session')
    deps.log(f'{analysis_id} runs in session {listed[0].session_id}')
    return listed[0]


@dataclasses.dataclass
class _Transient:
    """One operation's transient failures in a row; each is logged, and one past the limit gives the run up."""

    deps: Deps
    what: str
    in_a_row: int = 0

    def failed(self, error: Exception) -> None:
        self.in_a_row += 1
        self.deps.log(f'{self.what} failed ({self.in_a_row} in a row): {type(error).__name__}: {error}')
        if self.in_a_row > _TRANSIENT_LIMIT:
            raise RunError(f'{self.what} failed {self.in_a_row} times in a row; the last: {error}') from error

    def succeeded(self) -> None:
        self.in_a_row = 0


def _read_state(analysis_id: str, cursors: dict[str, int | None], deps: Deps) -> state.State:
    """Read the run's state now, from the coordinator's conversation, and where a run that ended stops.

    The reply for the coordinator's conversation states the run's state whole. `cursors` holds how far each
    conversation was read, by the conversation's name, and is moved on: the coordinator's with every read, and
    each sub-agent's once the run has ended, since the collection is held to where every conversation stopped
    then. The entries are neither kept nor parsed: the state is in what a reply holds beside them, and a reply
    from a cursor is small.

    Raises:
        conversations.StoredFormError: If a settings document, a live state document or a submission record
            is not a JSON object, or a conversation's pages do not advance.
        RunError: If the reply states a value that this build cannot read as the run's state.
    """
    coordinator = _read_on(analysis_id, None, cursors, deps)
    current = _state_of(analysis_id, coordinator)
    if current.kind in _ENDS:
        for thread_id in coordinator.thread_ids:
            _read_on(analysis_id, thread_id, cursors, deps)
    return current


def _state_of(analysis_id: str, coordinator: conversations.Conversation) -> state.State:
    """The state of the run `analysis_id` that the reply for its coordinator's conversation states.

    Raises:
        RunError: If the reply states a value that this build cannot read as the run's state, and that waiting
            does not change. The run is left as it is: it is neither interrupted nor recorded as ended.
    """
    try:
        return state.read(coordinator)
    except state.UnknownStateError as e:
        raise RunError(f'{analysis_id} cannot be watched by this build: {e}') from e


def _read_on(
    analysis_id: str, thread_id: str | None, cursors: dict[str, int | None], deps: Deps
) -> conversations.Conversation:
    name = conversations.COORDINATOR if thread_id is None else thread_id
    conversation = conversations.read(deps.workbench, analysis_id, thread_id, cursors.get(name), keep_entries=False)
    cursors[name] = conversation.cursor
    return conversation


def _watch(record: RunRecord, created: Created, run_dir: pathlib.Path, *, timing: Timing, deps: Deps) -> Ending:
    """Read the run's stored state until the run ends; interrupt it at the deadline and record that it did.

    A state the harness does not model stops the deciding: the watch interrupts the run at the deadline all
    the same, and returns the state as the ending once the interrupt is sent, unless the state has passed by
    then. A stored document that the harness cannot read is such a state. A run still going `_INTERRUPTS` grace
    periods past its deadline ends as `interrupt_unanswered`, however many interrupts went out or were stored.

    Raises:
        RunError: If reading the state, or sending the interrupt, fails transiently more often in a row than
            `_TRANSIENT_LIMIT`, or a reply states a value that this build cannot read as the run's state.
    """
    deadline = datetime.datetime.fromisoformat(created.deadline_at)
    give_up_at = deadline + _INTERRUPT_GRACE * _INTERRUPTS
    cursors: dict[str, int | None] = {}
    reads = _Transient(deps, 'reading the stored state')
    interrupts = _Transient(deps, 'the interrupt')
    unmodelled: Ending | None = None
    while True:
        at = deps.now()
        try:
            current = _read_state(created.analysis_id, cursors, deps)
        except deps.transient as e:
            reads.failed(e)
        except conversations.StoredFormError as e:
            reads.succeeded()
            if unmodelled is None:
                deps.log(f'the stored state cannot be read; the harness stops deciding and waits for the deadline: {e}')
            unmodelled = _ending(state.State(state.Kind.UNMODELLED, _UNREADABLE, str(e)), at, {})
        else:
            reads.succeeded()
            if current.kind in _ENDS:
                if record.unanswered_interrupt is not None and not _interrupt(
                    record, created, run_dir, at, interrupts, deps
                ):
                    # The run has ended, and the record does not yet say whether the round interrupted it.
                    deps.sleep(timing.poll_every.total_seconds())
                    continue
                return _ending(current, at, cursors)
            if current.kind is not state.Kind.UNMODELLED:
                unmodelled = None
            elif unmodelled is None:
                unmodelled = _ending(current, at, cursors)
                deps.log(
                    'a state the harness does not model; it stops deciding and waits for the deadline: '
                    f'{current.reason} {current.detail}'
                )
        if record.interrupts:
            if unmodelled is not None:
                return unmodelled
            if at - datetime.datetime.fromisoformat(record.interrupts[-1]) >= _INTERRUPT_GRACE:
                if len(record.interrupts) >= _INTERRUPTS:
                    return Ending(kind=INTERRUPT_UNANSWERED, reason=None, detail=None, observed_at=at.isoformat())
                _interrupt(record, created, run_dir, at, interrupts, deps)
        elif at >= deadline and _interrupt(record, created, run_dir, at, interrupts, deps) and unmodelled is not None:
            return unmodelled
        if at >= give_up_at:
            reason, detail = (None, None) if unmodelled is None else (unmodelled.reason, unmodelled.detail)
            return Ending(kind=INTERRUPT_UNANSWERED, reason=reason, detail=detail, observed_at=at.isoformat())
        deps.sleep(timing.poll_every.total_seconds())


def _ending(current: state.State, at: datetime.datetime, cursors: Mapping[str, int | None]) -> Ending:
    return Ending(
        kind=current.kind.value,
        reason=current.reason,
        detail=current.detail,
        observed_at=at.isoformat(),
        workspace_not_saved=current.workspace_not_saved,
        agent_turn=current.agent_turn,
        cursors=dict(cursors),
    )


def _interrupt(
    record: RunRecord,
    created: Created,
    run_dir: pathlib.Path,
    at: datetime.datetime,
    transient: _Transient,
    deps: Deps,
) -> bool:
    """Send an interrupt, and record it where the web tier stored one.

    The web tier stores none where it finds nothing to stop, as for a run that ended a moment before. Such a
    call is logged and not recorded, and the next poll reads how the run stands.

    Returns:
        False where the call failed transiently, to be sent again at the next poll under the same request id.
    """
    try:
        stored = _send_interrupt(record, created, run_dir, at, deps)
    except deps.transient as e:
        transient.failed(e)
        return False
    transient.succeeded()
    if not stored:
        deps.log('past its deadline, and the web tier found nothing to stop: no interrupt was stored')
        return True
    deps.log(f'past its deadline, interrupt {len(record.interrupts)} of at most {_INTERRUPTS} sent')
    return True


def _collect(record: RunRecord, created: Created, ending: Ending, run_dir: pathlib.Path, deps: Deps) -> bool:
    """Clone the repository, then read every conversation whole and write it with what the run was made of.

    The clone is of the end in `ending` only if nothing was stored between the read of that end and the read
    of the conversations here, which comes after the clone. So each conversation has to stop where it stopped
    when the end was read, and the state has to be the one read then. A run that a new message set going in
    the meantime differs in one of the two, also where it has ended again since: its clone could lack what the
    later run pushed. Such a run's clone is removed and nothing else is written.

    Returns:
        False where the run was found to have gone on since its end was read, and True otherwise: for a run that
        is collected, and for one whose clone failed, which `collection_error` records.

    Raises:
        RunError: If the coordinator lists a thread whose id cannot name a file, or its reply states a value that
            this build cannot read as the run's state.
        provenance.ProvenanceError: If a conversation's stored settings or the session's builds cannot be read.
        conversations.StoredFormError: If a stored record or document is not in the form the harness reads.
    """
    analysis_id = created.analysis_id
    repository = run_dir / REPOSITORY
    # A clone left by a pass that stopped before recording it is not known to be whole.
    shutil.rmtree(repository, ignore_errors=True)
    try:
        deps.clone(analysis_id, repository)
    except CloneError as e:
        record.collection_error = str(e)
        deps.log(f'not collected: {e}')
        return True
    record.collection_error = None
    coordinator = conversations.read(deps.workbench, analysis_id, None, None)
    for thread_id in coordinator.thread_ids:
        if not thread_id or pathlib.PurePath(thread_id).name != thread_id or thread_id == conversations.COORDINATOR:
            raise RunError(f'{analysis_id} lists a thread whose id cannot name a file: {thread_id!r}')
    sub_agents = [
        conversations.read(deps.workbench, analysis_id, thread_id, None) for thread_id in coordinator.thread_ids
    ]
    every = [coordinator, *sub_agents]
    stops_at = {conversation.name: conversation.cursor for conversation in every}
    if stops_at != ending.cursors or _state_of(analysis_id, coordinator) != ending.state():
        shutil.rmtree(repository, ignore_errors=True)
        return False
    read = provenance.read(coordinator, sub_agents)
    errors = conversations.failed_requests(every)
    shutil.rmtree(run_dir / CONVERSATIONS_DIR, ignore_errors=True)
    for conversation in every:
        rounds.publish(run_dir / _entries_file(conversation), conversations.as_lines(conversation.records))
    rounds.write_json(
        run_dir / CONVERSATIONS,
        {
            'conversations': [
                {
                    'conversation': conversation.name,
                    'entries': _entries_file(conversation),
                    'settings': conversation.settings,
                    'live_state': conversation.live_state,
                    'submissions': list(conversation.submissions),
                }
                for conversation in every
            ],
            'session': json_format.MessageToDict(every[-1].session, preserving_proto_field_name=True),
        },
    )
    record.errors = errors
    record.provenance = read
    record.model_disagreement = provenance.disagreement(read, created.reply())
    if ending.workspace_not_saved is not None:
        deps.log(f"the worker's last push failed, so the clone lacks what was not pushed: {ending.workspace_not_saved}")
    if record.model_disagreement is not None:
        deps.log(record.model_disagreement)
    record.collected_at = deps.now().isoformat()
    deps.log('collected')
    return True


def collected_entries(run_dir: pathlib.Path) -> dict[str, list[rounds.Json]]:
    """The entries of each conversation of the collected run in `run_dir`, by the conversation's name, in order.

    Raises:
        rounds.RoundError: If the directory holds no index of conversations, or one that is not as written here.
        conversations.StoredFormError: If a file of entries holds a line that is no entry.
    """
    where = str(run_dir / CONVERSATIONS)
    index = rounds.read_json(run_dir / CONVERSATIONS)
    if index is None:
        raise rounds.RoundError(f'{where} is missing, so the run holds no conversations to read')
    entries: dict[str, list[rounds.Json]] = {}
    for listed in rounds.Fields(index, where).mappings('conversations'):
        fields = rounds.Fields(listed, f'{where}: a conversation')
        file = run_dir / fields.text('entries')
        entries[fields.text('conversation')] = conversations.from_lines(file.read_bytes(), str(file))
    return entries


def _entries_file(conversation: conversations.Conversation) -> str:
    """Where a conversation's entries are written, from the run's directory."""
    return f'{CONVERSATIONS_DIR}/{conversation.name}.jsonl'
