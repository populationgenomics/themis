"""A scripted session, app and clock for the run half: the platform and the web tier, with nothing reached."""

from __future__ import annotations

import dataclasses
import datetime
import pathlib
from collections.abc import Callable, Mapping
from typing import override

from themis.rpc import sample_metadata_pb2
from themis.workbench.models import workbench_pb2
from tools.run_review.run import runner, sessions

START = datetime.datetime(2026, 10, 5, 9, 0, tzinfo=datetime.UTC)
COMMIT = 'c' * 40
DIGEST = 'sha256:' + 'd' * 64
TIMING = runner.Timing(
    deadline=datetime.timedelta(minutes=60),
    settle=datetime.timedelta(minutes=3),
    poll_every=datetime.timedelta(minutes=1),
)
INPUTS = workbench_pb2.AnalysisInputs(
    variant_classification=workbench_pb2.VariantClassificationInputs(
        transcript='NM_000138.5', hgvs_c='c.7003C>T', clinical_context='proband_narrative: tall'
    )
)
REQUEST = runner.RunRequest(project_id='p', inputs=INPUTS)


class UnreachableError(Exception):
    """What the fakes raise for a call that may succeed if made again."""


class RefusedError(Exception):
    """What the fake app raises for a request it refused before acting on it."""


def idle(stop_reason: str) -> dict[str, object]:
    return {'type': 'session.status_idle', 'id': f'idle-{stop_reason}', 'stop_reason': {'type': stop_reason}}


RUNNING: dict[str, object] = {'type': 'session.status_running', 'id': 'running'}


class Clock:
    def __init__(self) -> None:
        self.at = START

    def now(self) -> datetime.datetime:
        return self.at

    def sleep(self, seconds: float) -> None:
        self.at += datetime.timedelta(seconds=seconds)


@dataclasses.dataclass
class Session(sessions.Sessions):
    """A session whose events are processed at fixed offsets from the start; an interrupt ends it a minute later."""

    clock: Clock
    script: list[tuple[datetime.timedelta, Mapping[str, object]]]
    # Reads of the log that fail, transiently, before one succeeds.
    unreachable_reads: int = 0
    # Events listed with no `processed_at` until their offset: queued behind earlier ones.
    queued: frozenset[str] = frozenset()
    thread_ids: tuple[object, ...] = ('thread_main', 'thread_reviewer')
    # The model the session's agent snapshot states.
    model_id: str = 'claude-model'

    def end_after_interrupt(self) -> None:
        offset = self.clock.at - START + datetime.timedelta(minutes=1)
        self.script.append((offset, {**idle('end_turn'), 'id': f'idle-after-interrupt-{offset}'}))

    def _listed(self) -> list[dict[str, object]]:
        listed: list[dict[str, object]] = []
        for offset, event in sorted(self.script, key=lambda item: item[0]):
            if START + offset <= self.clock.at:
                listed.append({**event, 'processed_at': (START + offset).isoformat()})
            elif event.get('id') in self.queued:
                listed.append({**event, 'processed_at': None})
        return listed

    @override
    def session(self, session_id: str) -> dict[str, object]:
        return {
            'id': session_id,
            'agent': {
                'id': 'agent_1',
                'version': 7,
                'model': {'id': self.model_id},
                'skills': [{'type': 'custom', 'skill_id': 's', 'version': '3'}],
            },
        }

    @override
    def events(self, session_id: str, *, since: datetime.datetime | None) -> list[dict[str, object]]:
        if self.unreachable_reads:
            self.unreachable_reads -= 1
            raise UnreachableError('the API is unreachable')
        return [
            event
            for event in self._listed()
            if since is None
            or event['processed_at'] is None
            or datetime.datetime.fromisoformat(str(event['processed_at'])) >= since
        ]

    @override
    def threads(self, session_id: str) -> list[dict[str, object]]:
        return [{'id': thread_id} for thread_id in self.thread_ids]

    @override
    def thread_events(self, session_id: str, thread_id: str) -> list[dict[str, object]]:
        late: dict[str, object] = {
            'type': 'agent.message',
            'id': 'late',
            'processed_at': (START + datetime.timedelta(minutes=9)).isoformat(),
        }
        early: dict[str, object] = {'type': 'agent.message', 'id': 'early', 'processed_at': START.isoformat()}
        return [late, early]

    @override
    def agent_metadata(self, agent_id: str, version: int) -> dict[str, str]:
        return {'skill:classifying': f's@3 {DIGEST} {COMMIT}'}


@dataclasses.dataclass
class App:
    """The BFF: it lists every Analysis it created and the families a test gives it, and can fail a create it made."""

    session: Session
    analyses: list[workbench_pb2.Analysis] = dataclasses.field(default_factory=list)
    interrupted: list[datetime.datetime] = dataclasses.field(default_factory=list)
    # How many interrupts the session ignores before it idles; a session whose worker died ignores all.
    ignored_interrupts: int = 0
    unreachable_interrupts: int = 0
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
            session_id=f'sesn_{n}',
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

    def interrupt(self, analysis_id: str) -> None:
        if self.unreachable_interrupts:
            self.unreachable_interrupts -= 1
            raise UnreachableError('the BFF is unreachable')
        self.interrupted.append(self.session.clock.at)
        if self.ignored_interrupts:
            self.ignored_interrupts -= 1
        else:
            self.session.end_after_interrupt()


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

    def deps(self) -> runner.Deps:
        return runner.Deps(
            workbench=self.app,
            sessions=self.session,
            clone=self.clone,
            now=self.clock.now,
            sleep=self.clock.sleep,
            log=self.logged.append,
            our_skills=frozenset({'classifying'}),
            transient=(UnreachableError,),
            rejected=(RefusedError,),
        )

    def clone(self, analysis_id: str, destination: pathlib.Path) -> None:
        if self.clone_fails:
            raise runner.CloneError('git clone failed')
        destination.mkdir(parents=True)
        if self.repository is not None:
            self.repository(destination)
        self.cloned_at.append(self.clock.at)

    def execute(self, run_dir: pathlib.Path) -> runner.RunRecord:
        return runner.execute(REQUEST, run_dir, timing=TIMING, deps=self.deps())


def harness(*script: tuple[int, Mapping[str, object]]) -> Harness:
    clock = Clock()
    session = Session(clock, [(datetime.timedelta(minutes=minutes), event) for minutes, event in script])
    return Harness(clock, session, App(session), [])


KICKOFF = (0, {'type': 'user.message', 'id': 'k'})
WORKING = (1, RUNNING)
SHELL_CALL = (5, idle('requires_action'))
