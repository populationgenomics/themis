"""The dispatcher's two routes over HTTP: what a request starts, and the status it is answered with.

The application is the one the entrypoint serves, over doubles of its four backends: a scripted session
store, a job runner that records its spawns, gauges that record what they are given, and a deriver whose
token for the session `s` is `token-of-s`, so that a test states the token it expects as a literal. The
clock a sweep's budget is counted on stands still unless a double moves it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import logging
import typing
from collections.abc import AsyncIterator, Sequence
from typing import override

import aiohttp.test_utils
import pytest

from themis.clients.auth import derive
from themis.rpc import session_store_pb2
from themis.services.dispatcher import handler, session_store, sweep, waiting, wake
from themis.services.dispatcher.tests import fake_session_store, fixture_job_runner
from themis.services.session_store import cloud_tasks

_Decision = session_store_pb2.DecideWakeResponse.Decision
_START = _Decision.DECISION_START
_LEASE_LIVE = _Decision.DECISION_LEASE_LIVE
_NO_WORK = _Decision.DECISION_NO_WORK
_LIMIT_REACHED = _Decision.DECISION_START_LIMIT_REACHED
_PENDING = _Decision.DECISION_START_PENDING

_NOW = datetime.datetime(2026, 12, 11, 14, 9, tzinfo=datetime.UTC)
_MINUTE = datetime.timedelta(minutes=1)
# Wide bounds, so that only a test about a bound meets one.
_LIMITS = sweep.Limits(
    budget=datetime.timedelta(seconds=30), concurrency=4, measurement_timeout=datetime.timedelta(seconds=30)
)
_WAKE_TIMEOUTS = wake.Timeouts(
    decision=datetime.timedelta(seconds=30),
    start=datetime.timedelta(seconds=30),
    start_retry_waits=(datetime.timedelta(0), datetime.timedelta(0)),
)
_MOMENT = datetime.timedelta(milliseconds=20)
_WAKE_UP = 'application/x-protobuf'


async def _token_of(session_id: str) -> str:
    return f'token-of-{session_id}'


async def _no_derivation(session_id: str) -> str:
    raise AssertionError(f'a token was derived for {session_id!r}')


class _DerivationFailedError(Exception):
    pass


async def _failing_derivation(session_id: str) -> str:
    raise _DerivationFailedError(session_id)


async def _hanging_derivation(session_id: str) -> str:
    await asyncio.Event().wait()
    raise AssertionError(f'the derivation for {session_id!r} went on')


class _Timeline:
    """The clock a sweep's budget is counted on: it moves only when a double moves it."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


class _RecordedGauges(waiting.WaitingGauges):
    """Records each measurement, or raises what a test gives it, or never answers."""

    def __init__(self, *, raises: Exception | None = None, hanging: bool = False) -> None:
        self.recorded: list[waiting.Waiting] = []
        self._raises = raises
        self._hanging = hanging

    @override
    async def record(self, measurement: waiting.Waiting) -> None:
        if self._raises is not None:
            raise self._raises
        if self._hanging:
            await asyncio.Event().wait()
        self.recorded.append(measurement)


class _HeldSessionStore(fake_session_store.FakeSessionStore):
    """Holds every wake decision until the test releases them, and counts how many it holds at once.

    Attributes:
        release: Set by the test to let the held decisions go on.
        two_held: Set once two decisions are held at the same time.
        most_held: The most decisions that were held at the same time.
    """

    def __init__(
        self,
        *,
        decisions: dict[str, session_store_pb2.DecideWakeResponse.Decision],
        pages: Sequence[session_store_pb2.ListWaitingSessionsResponse] = (),
    ) -> None:
        super().__init__(decisions=decisions, pages=pages)
        self.release = asyncio.Event()
        self.two_held = asyncio.Event()
        self.most_held = 0
        self._held = 0

    @override
    async def decide_wake(self, session_token: str) -> session_store_pb2.DecideWakeResponse.Decision:
        self._held += 1
        self.most_held = max(self.most_held, self._held)
        if self._held == 2:
            self.two_held.set()
        try:
            await self.release.wait()
        finally:
            self._held -= 1
        return await super().decide_wake(session_token)


class _SlowSessionStore(fake_session_store.FakeSessionStore):
    """Answers from its script, and moves the test's clock on by a fixed time with every call."""

    def __init__(
        self,
        timeline: _Timeline,
        *,
        seconds_per_call: float,
        decisions: dict[str, session_store_pb2.DecideWakeResponse.Decision],
        pages: Sequence[session_store_pb2.ListWaitingSessionsResponse],
    ) -> None:
        super().__init__(decisions=decisions, pages=pages)
        self._timeline = timeline
        self._seconds_per_call = seconds_per_call

    @override
    async def decide_wake(self, session_token: str) -> session_store_pb2.DecideWakeResponse.Decision:
        self._timeline.seconds += self._seconds_per_call
        return await super().decide_wake(session_token)

    @override
    async def list_waiting_sessions(
        self, *, after_session_id: str | None
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        self._timeline.seconds += self._seconds_per_call
        return await super().list_waiting_sessions(after_session_id=after_session_id)


def _dispatcher(
    store: session_store.SessionStore,
    runner: fixture_job_runner.FixtureJobRunner,
    *,
    gauges: waiting.WaitingGauges | None = None,
    deriver: derive.SessionTokenDeriver = _token_of,
    timeline: _Timeline | None = None,
    wake_timeouts: wake.Timeouts = _WAKE_TIMEOUTS,
    limits: sweep.Limits = _LIMITS,
) -> handler.Dispatcher:
    return handler.Dispatcher(
        session_store=store,
        deriver=deriver,
        job_runner=runner,
        gauges=_RecordedGauges() if gauges is None else gauges,
        clock=lambda: _NOW,
        monotonic=_Timeline() if timeline is None else timeline,
        wake_timeouts=wake_timeouts,
        sweep_limits=limits,
    )


@dataclasses.dataclass(frozen=True)
class _Answer:
    status: int
    text: str


@contextlib.asynccontextmanager
async def _serving(dispatcher: handler.Dispatcher) -> AsyncIterator[aiohttp.test_utils.TestClient]:
    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[handler.Dispatcher]:
        yield dispatcher

    app = handler.build_app(opened)
    async with aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(app)) as client:
        yield client


def _post(dispatcher: handler.Dispatcher, path: str, *, body: bytes = b'', content_type: str | None = None) -> _Answer:
    """Post one request to the application over `dispatcher`."""

    async def drive() -> _Answer:
        headers = {} if content_type is None else {'Content-Type': content_type}
        async with (
            asyncio.timeout(30),
            _serving(dispatcher) as client,
            client.post(path, data=body, headers=headers) as response,
        ):
            return _Answer(status=response.status, text=await response.text())

    return asyncio.run(drive())


def _wake_up(dispatcher: handler.Dispatcher, session_id: str) -> _Answer:
    """Deliver a wake-up for `session_id`, as the queue does."""
    body = session_store_pb2.WakeUp(session_id=session_id).SerializeToString()
    return _post(dispatcher, '/wake', body=body, content_type=_WAKE_UP)


def _sweep(dispatcher: handler.Dispatcher) -> _Answer:
    return _post(dispatcher, '/sweep')


def _waiting(
    session_id: str, since: datetime.datetime | None = _NOW
) -> session_store_pb2.ListWaitingSessionsResponse.WaitingSession:
    session = session_store_pb2.ListWaitingSessionsResponse.WaitingSession(session_id=session_id)
    if since is not None:
        session.waiting_since.FromDatetime(since)
    return session


def _page(
    *sessions: session_store_pb2.ListWaitingSessionsResponse.WaitingSession, more: bool = False
) -> session_store_pb2.ListWaitingSessionsResponse:
    return session_store_pb2.ListWaitingSessionsResponse(sessions=sessions, more=more)


# --- a wake-up -------------------------------------------------------------------------------------


def test_the_wake_up_the_session_store_enqueues_starts_an_execution() -> None:
    target = cloud_tasks.WakeTarget(
        queue_path='projects/example-project/locations/australia-southeast1/queues/themis-wake',
        dispatcher_url='https://dispatcher.example',
        invoker_service_account_email='themis-wake-invoker@example-project.iam.gserviceaccount.com',
    )
    request = cloud_tasks.wake_task(target, 'sesn-41', at=None).http_request
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    answer = _post(
        _dispatcher(store, runner),
        request.url.removeprefix('https://dispatcher.example'),
        body=request.body,
        content_type=request.headers['Content-Type'],
    )

    assert answer.status == 201
    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]


def test_the_decision_is_asked_with_the_token_of_the_session_the_wake_up_names() -> None:
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _NO_WORK})

    _wake_up(_dispatcher(store, fixture_job_runner.FixtureJobRunner()), 'sesn-41')

    assert store.asked == ['token-of-sesn-41']


@pytest.mark.parametrize('decision', [_LEASE_LIVE, _NO_WORK, _LIMIT_REACHED, _PENDING], ids=_Decision.Name)
def test_a_decision_other_than_start_starts_nothing_and_ends_the_task(
    decision: session_store_pb2.DecideWakeResponse.Decision,
) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': decision})

    answer = _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert answer.status == 204
    assert runner.spawns == []


@pytest.mark.parametrize(
    'answer',
    [
        pytest.param(_Decision.DECISION_UNSPECIFIED, id='unspecified'),
        pytest.param(
            typing.cast('session_store_pb2.DecideWakeResponse.Decision', 99), id='a-value-of-a-later-contract'
        ),
    ],
)
def test_an_answer_that_is_no_decision_the_dispatcher_knows_starts_nothing_and_has_the_task_delivered_again(
    answer: session_store_pb2.DecideWakeResponse.Decision,
) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': answer})

    answer_ = _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert answer_.status == 500
    assert runner.spawns == []


def test_an_execution_that_cannot_be_started_has_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner(failing_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    answer = _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert answer.status == 500


def test_a_start_that_is_refused_once_for_now_is_asked_again_and_starts_one_execution() -> None:
    runner = fixture_job_runner.FixtureJobRunner(unavailable_once_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    answer = _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert answer.status == 201
    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert store.asked == ['token-of-sesn-41']


def test_a_start_that_is_refused_for_now_every_time_is_given_up_and_has_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner(unavailable_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})
    two_repeats = dataclasses.replace(_WAKE_TIMEOUTS, start_retry_waits=(datetime.timedelta(0), datetime.timedelta(0)))

    answer = _wake_up(_dispatcher(store, runner, wake_timeouts=two_repeats), 'sesn-41')

    assert answer.status == 500
    assert runner.requested == ['sesn-41', 'sesn-41', 'sesn-41']
    assert runner.spawns == []


def test_a_start_that_fails_for_a_reason_no_repeat_cures_is_asked_once() -> None:
    runner = fixture_job_runner.FixtureJobRunner(failing_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert runner.requested == ['sesn-41']


def test_the_waits_between_repeats_of_a_refused_start_are_cut_with_the_start() -> None:
    runner = fixture_job_runner.FixtureJobRunner(unavailable_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})
    timeouts = dataclasses.replace(_WAKE_TIMEOUTS, start=_MOMENT, start_retry_waits=(datetime.timedelta(seconds=30),))

    answer = _wake_up(_dispatcher(store, runner, wake_timeouts=timeouts), 'sesn-41')

    assert answer.status == 504
    assert runner.requested == ['sesn-41']


def test_a_session_store_out_of_reach_has_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    unreachable = session_store.SessionStoreError('DecideWake ended UNAVAILABLE')
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': unreachable})

    answer = _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert answer.status == 500
    assert runner.spawns == []


def test_a_token_that_cannot_be_derived_has_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore()

    answer = _wake_up(_dispatcher(store, runner, deriver=_failing_derivation), 'sesn-41')

    assert answer.status == 500
    assert store.asked == []
    assert runner.spawns == []


def test_steps_that_hang_in_the_derivation_are_cut_and_have_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore()
    timeouts = dataclasses.replace(_WAKE_TIMEOUTS, decision=_MOMENT)
    dispatcher = _dispatcher(store, runner, deriver=_hanging_derivation, wake_timeouts=timeouts)

    answer = _wake_up(dispatcher, 'sesn-41')

    assert answer.status == 504
    assert store.asked == []


def test_steps_that_hang_in_the_decision_are_cut_and_have_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner()

    async def drive() -> int:
        store = _HeldSessionStore(decisions={'token-of-sesn-41': _START})
        timeouts = dataclasses.replace(_WAKE_TIMEOUTS, decision=_MOMENT)
        dispatcher = _dispatcher(store, runner, wake_timeouts=timeouts)
        body = session_store_pb2.WakeUp(session_id='sesn-41').SerializeToString()
        headers = {'Content-Type': _WAKE_UP}
        async with (
            asyncio.timeout(30),
            _serving(dispatcher) as client,
            client.post('/wake', data=body, headers=headers) as response,
        ):
            return response.status

    assert asyncio.run(drive()) == 504
    assert runner.spawns == []


def test_steps_that_hang_in_the_start_are_cut_and_have_the_task_delivered_again() -> None:
    runner = fixture_job_runner.FixtureJobRunner(hanging_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    timeouts = dataclasses.replace(_WAKE_TIMEOUTS, start=_MOMENT)

    answer = _wake_up(_dispatcher(store, runner, wake_timeouts=timeouts), 'sesn-41')

    assert answer.status == 504
    assert store.asked == ['token-of-sesn-41']


@pytest.mark.parametrize(
    ('body', 'content_type'),
    [
        pytest.param(b'\xff\xff\xff', _WAKE_UP, id='not-a-message'),
        pytest.param(b'', _WAKE_UP, id='no-session-id'),
        pytest.param(session_store_pb2.WakeUp(session_id='sesn-41').SerializeToString(), 'text/plain', id='media-type'),
        # A valid wake-up followed by 5000 bytes in a field that the message does not have, which a parser skips.
        pytest.param(
            session_store_pb2.WakeUp(session_id='sesn-41').SerializeToString() + b'\x7a\x88\x27' + b'x' * 5000,
            _WAKE_UP,
            id='larger-than-the-bound',
        ),
    ],
)
def test_a_request_that_is_no_wake_up_is_dropped_before_anything_is_derived(body: bytes, content_type: str) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore()
    dispatcher = _dispatcher(store, runner, deriver=_no_derivation)

    answer = _post(dispatcher, '/wake', body=body, content_type=content_type)

    assert answer.status == 200
    assert store.asked == []
    assert runner.spawns == []


@pytest.mark.parametrize(
    'session_id',
    [
        pytest.param('sesn/41', id='two-components'),
        pytest.param('.sesn', id='leading-dot'),
        pytest.param('sesn..41', id='two-dots'),
        pytest.param('sesn.', id='trailing-dot'),
        pytest.param('sesn.lock', id='lock-suffix'),
        pytest.param('sesn 41', id='space'),
        pytest.param('sesn\n41', id='newline'),
        pytest.param('sesn\x7f41', id='control-character'),
        pytest.param('sesn\t41', id='tab'),
        pytest.param('sesn\x0041', id='nul'),
        pytest.param('sesn~41', id='tilde'),
        pytest.param('sesn^41', id='caret'),
        pytest.param('sesn:41', id='colon'),
        pytest.param('sesn?41', id='question-mark'),
        pytest.param('sesn*41', id='asterisk'),
        pytest.param('sesn[41', id='bracket'),
        pytest.param('sesn\\41', id='backslash'),
        pytest.param('sesn@{41', id='at-brace'),
        pytest.param('@', id='lone-at'),
        pytest.param('s' * 251, id='longer-than-a-ref-file-name'),
    ],
)
def test_a_wake_up_whose_session_id_is_no_git_ref_component_is_dropped_before_anything_is_derived(
    session_id: str,
) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore()

    answer = _wake_up(_dispatcher(store, runner, deriver=_no_derivation), session_id)

    assert answer.status == 200
    assert store.asked == []
    assert runner.spawns == []


@pytest.mark.parametrize(
    'session_id',
    [
        pytest.param('sesn_01AbC-x', id='underscore-and-hyphen'),
        pytest.param('sesn.41', id='inner-dot'),
        pytest.param('8f4e2c9a-6b1d-4f3e-9a7c-2d5b8e1f0a63', id='uuid'),
        pytest.param('s' * 250, id='as-long-as-a-ref-file-name-allows'),
    ],
)
def test_a_session_id_that_is_a_git_ref_component_is_handed_to_the_execution_unchanged(session_id: str) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(decisions={f'token-of-{session_id}': _START})

    _wake_up(_dispatcher(store, runner), session_id)

    assert runner.spawns == [(session_id, f'token-of-{session_id}')]


@pytest.mark.parametrize('decision', [_START, _NO_WORK], ids=_Decision.Name)
def test_a_session_id_with_a_line_separator_is_escaped_in_the_log(
    decision: session_store_pb2.DecideWakeResponse.Decision, caplog: pytest.LogCaptureFixture
) -> None:
    # git admits U+2028 in a ref component, and a log reader takes it for the end of a line.
    caplog.set_level(logging.INFO)
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn\u202841': decision})

    _wake_up(_dispatcher(store, fixture_job_runner.FixtureJobRunner()), 'sesn\u202841')

    assert 'sesn' in caplog.text
    assert '\u2028' not in caplog.text


def test_a_failed_wake_up_is_logged_with_the_session_it_was_for(caplog: pytest.LogCaptureFixture) -> None:
    runner = fixture_job_runner.FixtureJobRunner(failing_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': _START})

    _wake_up(_dispatcher(store, runner), 'sesn-41')

    assert "'sesn-41'" in caplog.text


@pytest.mark.parametrize(
    ('decision', 'failing_for', 'hanging_for', 'status'),
    [
        pytest.param(_START, [], [], 201, id='started'),
        pytest.param(_PENDING, [], [], 204, id='nothing-to-start'),
        pytest.param(_START, ['sesn-41'], [], 500, id='start-fails'),
        pytest.param(_START, [], ['sesn-41'], 504, id='start-hangs'),
        pytest.param(session_store.SessionStoreError('DecideWake ended UNAVAILABLE'), [], [], 500, id='no-decision'),
    ],
)
def test_the_session_token_reaches_neither_the_log_nor_the_answer(
    decision: session_store_pb2.DecideWakeResponse.Decision | Exception,
    failing_for: list[str],
    hanging_for: list[str],
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    runner = fixture_job_runner.FixtureJobRunner(failing_for=failing_for, hanging_for=hanging_for)
    store = fake_session_store.FakeSessionStore(decisions={'token-of-sesn-41': decision})
    timeouts = dataclasses.replace(_WAKE_TIMEOUTS, start=_MOMENT)

    answer = _wake_up(_dispatcher(store, runner, wake_timeouts=timeouts), 'sesn-41')

    assert answer.status == status
    assert 'token-of-sesn-41' not in caplog.text
    assert 'token-of-sesn-41' not in answer.text


# --- the sweep -------------------------------------------------------------------------------------


def test_a_sweep_that_finds_no_session_derives_no_token_and_asks_for_no_decision() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(pages=[_page()])

    answer = _sweep(_dispatcher(store, runner, deriver=_no_derivation))

    assert answer.status == 200
    assert store.asked == []
    assert runner.spawns == []


def test_a_sweep_that_finds_no_session_records_zero_sessions_and_a_wait_of_zero() -> None:
    gauges = _RecordedGauges()
    store = fake_session_store.FakeSessionStore(pages=[_page()])

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges))

    assert gauges.recorded == [waiting.Waiting(sessions=0, oldest_wait=datetime.timedelta(0))]


def test_a_sweep_starts_an_execution_for_each_listed_session_whose_decision_is_start() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'), _waiting('sesn-57'), _waiting('sesn-63'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _PENDING, 'token-of-sesn-63': _START},
    )

    answer = _sweep(_dispatcher(store, runner))

    assert answer.status == 200
    assert sorted(runner.spawns) == [('sesn-41', 'token-of-sesn-41'), ('sesn-63', 'token-of-sesn-63')]


def test_a_sweep_records_how_many_sessions_wait_and_how_long_the_oldest_has_waited() -> None:
    gauges = _RecordedGauges()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41', since=_NOW - 6 * _MINUTE), _waiting('sesn-57', since=_NOW - 2 * _MINUTE))],
        decisions={'token-of-sesn-41': _LIMIT_REACHED, 'token-of-sesn-57': _PENDING},
    )

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges))

    assert gauges.recorded == [waiting.Waiting(sessions=2, oldest_wait=6 * _MINUTE)]


def test_a_session_that_has_waited_since_a_moment_ahead_of_the_dispatchers_clock_has_waited_for_zero() -> None:
    gauges = _RecordedGauges()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41', since=_NOW + datetime.timedelta(seconds=2)))],
        decisions={'token-of-sesn-41': _PENDING},
    )

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges))

    assert gauges.recorded == [waiting.Waiting(sessions=1, oldest_wait=datetime.timedelta(0))]


def test_a_sweep_reads_each_further_page_from_the_last_session_id_of_the_page_before() -> None:
    store = fake_session_store.FakeSessionStore(
        pages=[
            _page(_waiting('sesn-41'), _waiting('sesn-57'), more=True),
            _page(_waiting('sesn-63'), more=True),
            _page(_waiting('sesn-70')),
        ],
        decisions={f'token-of-sesn-{n}': _PENDING for n in (41, 57, 63, 70)},
    )

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner()))

    assert store.listed_after == [None, 'sesn-57', 'sesn-63']


def test_a_sweep_over_several_pages_decides_and_measures_the_sessions_of_all_of_them() -> None:
    gauges = _RecordedGauges()
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[
            _page(_waiting('sesn-41', since=_NOW - 3 * _MINUTE), more=True),
            _page(_waiting('sesn-57', since=_NOW - 8 * _MINUTE)),
        ],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START},
    )

    _sweep(_dispatcher(store, runner, gauges=gauges))

    assert sorted(runner.spawns) == [('sesn-41', 'token-of-sesn-41'), ('sesn-57', 'token-of-sesn-57')]
    assert gauges.recorded == [waiting.Waiting(sessions=2, oldest_wait=8 * _MINUTE)]


@pytest.mark.parametrize(
    'failure',
    [
        pytest.param(session_store.SessionStoreError('DecideWake ended UNAVAILABLE'), id='out-of-reach'),
        pytest.param(session_store.SessionStoreError('DecideWake ended PERMISSION_DENIED'), id='refused'),
        pytest.param(_Decision.DECISION_UNSPECIFIED, id='no-decision'),
    ],
)
def test_a_session_whose_decision_fails_does_not_stop_the_sweep_for_the_others(
    failure: Exception | session_store_pb2.DecideWakeResponse.Decision,
) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'), _waiting('sesn-57'), _waiting('sesn-63'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': failure, 'token-of-sesn-63': _START},
    )

    answer = _sweep(_dispatcher(store, runner))

    assert sorted(runner.spawns) == [('sesn-41', 'token-of-sesn-41'), ('sesn-63', 'token-of-sesn-63')]
    assert answer.status == 500


def test_a_session_whose_execution_cannot_be_started_does_not_stop_the_sweep_for_the_others() -> None:
    runner = fixture_job_runner.FixtureJobRunner(failing_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'), _waiting('sesn-57'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START},
    )

    answer = _sweep(_dispatcher(store, runner))

    assert runner.spawns == [('sesn-57', 'token-of-sesn-57')]
    assert answer.status == 500


def test_a_session_whose_steps_hang_is_cut_and_does_not_stop_the_sweep_for_the_others() -> None:
    runner = fixture_job_runner.FixtureJobRunner(hanging_for=['sesn-41'])
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'), _waiting('sesn-57'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START},
    )
    timeouts = dataclasses.replace(_WAKE_TIMEOUTS, start=_MOMENT)
    limits = dataclasses.replace(_LIMITS, concurrency=1)

    answer = _sweep(_dispatcher(store, runner, wake_timeouts=timeouts, limits=limits))

    assert runner.spawns == [('sesn-57', 'token-of-sesn-57')]
    assert answer.status == 500


def test_a_listed_session_whose_id_is_no_git_ref_component_gets_no_token_and_fails_the_sweep() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn/41'), _waiting('sesn-57'))], decisions={'token-of-sesn-57': _START}
    )

    answer = _sweep(_dispatcher(store, runner))

    assert store.asked == ['token-of-sesn-57']
    assert runner.spawns == [('sesn-57', 'token-of-sesn-57')]
    assert answer.status == 500


def test_a_list_that_cannot_be_read_fails_the_sweep_with_nothing_measured_and_nothing_decided() -> None:
    gauges = _RecordedGauges()
    store = fake_session_store.FakeSessionStore(
        pages=[
            _page(_waiting('sesn-41'), more=True),
            session_store.SessionStoreError('ListWaitingSessions ended UNAVAILABLE'),
        ],
        decisions={'token-of-sesn-41': _START},
    )

    answer = _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges))

    assert answer.status == 500
    assert gauges.recorded == []
    assert store.asked == []


@pytest.mark.parametrize(
    ('pages', 'asked_after'),
    [
        pytest.param([_page(_waiting('sesn-41'), more=True), _page(more=True)], [None, 'sesn-41'], id='empty-page'),
        pytest.param(
            [_page(_waiting('sesn-41'), more=True), _page(_waiting('sesn-41'), more=True)],
            [None, 'sesn-41'],
            id='the-same-session-again',
        ),
        pytest.param(
            [
                _page(_waiting('sesn-41'), more=True),
                _page(_waiting('sesn-57'), more=True),
                _page(_waiting('sesn-41'), more=True),
            ],
            [None, 'sesn-41', 'sesn-57'],
            id='back-to-an-earlier-session',
        ),
    ],
)
def test_a_page_that_announces_more_without_reading_on_fails_the_sweep_instead_of_being_asked_for_again(
    pages: list[session_store_pb2.ListWaitingSessionsResponse], asked_after: list[str | None]
) -> None:
    gauges = _RecordedGauges()
    store = fake_session_store.FakeSessionStore(
        pages=pages, decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START}
    )

    answer = _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges))

    assert answer.status == 500
    assert store.listed_after == asked_after
    assert gauges.recorded == []
    assert store.asked == []


def test_pages_are_read_on_whatever_order_the_session_store_sorts_ids_in() -> None:
    # `sesn_B` sorts before `sesn_a` by code point and behind it in a language's collation.
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn_a'), more=True), _page(_waiting('sesn_B'), more=True), _page(_waiting('sesn_c'))],
        decisions={'token-of-sesn_a': _START, 'token-of-sesn_B': _START, 'token-of-sesn_c': _START},
    )

    answer = _sweep(_dispatcher(store, runner))

    assert answer.status == 200
    assert store.listed_after == [None, 'sesn_a', 'sesn_B']


@pytest.mark.parametrize(
    'failure',
    [
        pytest.param(waiting.NotExportedError('the export was not accepted'), id='not-accepted'),
        pytest.param(RuntimeError('the exporter broke'), id='any-other-failure'),
    ],
)
def test_a_measurement_that_is_not_recorded_fails_the_sweep_after_its_sessions_were_started(
    failure: Exception,
) -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'))], decisions={'token-of-sesn-41': _START}
    )

    answer = _sweep(_dispatcher(store, runner, gauges=_RecordedGauges(raises=failure)))

    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert answer.status == 500


def test_a_listed_session_without_the_time_it_has_waited_since_is_started_and_the_sweep_fails_unmeasured() -> None:
    gauges = _RecordedGauges()
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41', since=None))], decisions={'token-of-sesn-41': _START}
    )

    answer = _sweep(_dispatcher(store, runner, gauges=gauges))

    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert gauges.recorded == []
    assert answer.status == 500


def test_a_measurement_whose_recording_hangs_is_given_up_and_the_sessions_are_still_started() -> None:
    runner = fixture_job_runner.FixtureJobRunner()
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn-41'))], decisions={'token-of-sesn-41': _START}
    )
    limits = dataclasses.replace(_LIMITS, measurement_timeout=_MOMENT)

    answer = _sweep(_dispatcher(store, runner, gauges=_RecordedGauges(hanging=True), limits=limits))

    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert answer.status == 500


def test_a_listed_session_id_with_a_line_separator_is_escaped_in_the_log_of_its_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = fake_session_store.FakeSessionStore(
        pages=[_page(_waiting('sesn\u202841'))],
        decisions={'token-of-sesn\u202841': session_store.SessionStoreError('DecideWake ended UNAVAILABLE')},
    )

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner()))

    assert 'sesn' in caplog.text
    assert '\u2028' not in caplog.text


def test_a_sweep_has_no_more_sessions_in_progress_at_a_time_than_its_limit() -> None:
    async def drive() -> _HeldSessionStore:
        store = _HeldSessionStore(
            decisions={f'token-of-sesn-{n}': _PENDING for n in (1, 2, 3, 4, 5)},
            pages=[_page(*(_waiting(f'sesn-{n}') for n in (1, 2, 3, 4, 5)))],
        )
        limits = dataclasses.replace(_LIMITS, concurrency=2)
        dispatcher = _dispatcher(store, fixture_job_runner.FixtureJobRunner(), limits=limits)
        async with _serving(dispatcher) as client, asyncio.timeout(30):
            request = asyncio.ensure_future(client.post('/sweep'))
            await store.two_held.wait()
            store.release.set()
            (await request).release()
        return store

    store = asyncio.run(drive())

    assert store.most_held == 2
    assert len(store.asked) == 5


def test_a_sweep_begins_no_further_session_once_its_budget_is_spent_and_ends_with_an_error() -> None:
    # One session at a time, 40 seconds each on the test's clock, against a budget of a minute: the first
    # begins at 0:40 (after the list was read), the second at 1:20.
    timeline = _Timeline()
    runner = fixture_job_runner.FixtureJobRunner()
    store = _SlowSessionStore(
        timeline,
        seconds_per_call=40,
        pages=[_page(_waiting('sesn-41'), _waiting('sesn-57'), _waiting('sesn-63'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START, 'token-of-sesn-63': _START},
    )
    limits = dataclasses.replace(_LIMITS, budget=datetime.timedelta(minutes=1), concurrency=1)

    answer = _sweep(_dispatcher(store, runner, timeline=timeline, limits=limits))

    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert answer.status == 500
    assert 'unreached=2' in answer.text


def test_a_session_in_progress_when_the_budget_is_spent_is_finished() -> None:
    # The one decision moves the test's clock past the budget, and its start is still made.
    timeline = _Timeline()
    runner = fixture_job_runner.FixtureJobRunner()
    store = _SlowSessionStore(
        timeline,
        seconds_per_call=40,
        pages=[_page(_waiting('sesn-41'))],
        decisions={'token-of-sesn-41': _START},
    )
    limits = dataclasses.replace(_LIMITS, budget=datetime.timedelta(minutes=1), concurrency=1)

    answer = _sweep(_dispatcher(store, runner, timeline=timeline, limits=limits))

    assert runner.spawns == [('sesn-41', 'token-of-sesn-41')]
    assert answer.status == 200


def test_a_sweep_whose_budget_is_spent_still_records_what_it_found_waiting() -> None:
    timeline = _Timeline()
    gauges = _RecordedGauges()
    store = _SlowSessionStore(
        timeline,
        seconds_per_call=70,
        pages=[_page(_waiting('sesn-41', since=_NOW - 6 * _MINUTE))],
        decisions={'token-of-sesn-41': _START},
    )
    limits = dataclasses.replace(_LIMITS, budget=datetime.timedelta(minutes=1), concurrency=1)

    _sweep(_dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges, timeline=timeline, limits=limits))

    assert gauges.recorded == [waiting.Waiting(sessions=1, oldest_wait=6 * _MINUTE)]


def test_a_budget_spent_while_the_list_is_read_fails_the_sweep_with_no_further_page_asked_for() -> None:
    timeline = _Timeline()
    gauges = _RecordedGauges()
    store = _SlowSessionStore(
        timeline,
        seconds_per_call=70,
        pages=[_page(_waiting('sesn-41'), more=True), _page(_waiting('sesn-57'))],
        decisions={'token-of-sesn-41': _START, 'token-of-sesn-57': _START},
    )
    limits = dataclasses.replace(_LIMITS, budget=datetime.timedelta(minutes=1), concurrency=1)

    answer = _sweep(
        _dispatcher(store, fixture_job_runner.FixtureJobRunner(), gauges=gauges, timeline=timeline, limits=limits)
    )

    assert answer.status == 500
    assert store.listed_after == [None]
    assert gauges.recorded == []
    assert store.asked == []


@pytest.mark.parametrize(
    ('budget', 'concurrency', 'measurement_timeout'),
    [
        pytest.param(datetime.timedelta(0), 8, _MINUTE, id='no-budget'),
        pytest.param(_MINUTE, 0, _MINUTE, id='no-session-at-a-time'),
        pytest.param(_MINUTE, 8, datetime.timedelta(0), id='no-time-for-the-measurement'),
    ],
)
def test_limits_that_would_let_a_sweep_do_nothing_are_refused(
    budget: datetime.timedelta, concurrency: int, measurement_timeout: datetime.timedelta
) -> None:
    with pytest.raises(ValueError, match='sweep'):
        sweep.Limits(budget=budget, concurrency=concurrency, measurement_timeout=measurement_timeout)


def test_the_health_route_answers_without_a_backend() -> None:
    async def drive() -> int:
        dispatcher = _dispatcher(fake_session_store.FakeSessionStore(), fixture_job_runner.FixtureJobRunner())
        async with _serving(dispatcher) as client, client.get('/healthz') as response:
            return response.status

    assert asyncio.run(drive()) == 200
