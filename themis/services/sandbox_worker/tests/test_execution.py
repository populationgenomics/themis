"""How an execution ends: `execution.Ending`, and `execution.RunEnd` over a scripted lease port and repository.

`RunEnd` runs with the real `lease.HeldLease` and the real `tool_calls.ToolCalls`. The session store is
`lease_fakes.FakeLeasePort`, the repository is `_Repository`, and a guest is `_GuestProcess`, which the test ends.
The port and the repository share a journal, so a test reads the order of their calls off one list. `idle` and
`last_push` are called off the event loop, as the hatch's thread and the teardown's call them, and the loop runs
on a thread of its own (`_LoopThread`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import datetime
import functools
import pathlib
import signal
import threading
from collections.abc import Callable, Iterator, Sequence

import pytest
from opentelemetry import context as otel_context

from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import execution, guest_launch, lease, tool, tool_calls
from themis.services.sandbox_worker.tests import fakes, lease_fakes, survived_failure_counts

_SESSION_ID = 'session-0042'
# How long a wait for something that a test has under way lasts before the test fails in place of hanging.
_WAIT_S = 10.0
# How long a test watches a call that has to wait, to see that it has not gone on.
_STILL_S = 0.2
_GRANT = lease.Grant(7, lease_fakes.EXPIRES_AT)
_SHELL_ARGUMENTS = {'command': 'true', 'intent': 'checks nothing'}


class _LoopThread:
    """The event loop of an execution, run on a thread of its own so that a test calls `RunEnd` from off it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    @property
    def thread_ident(self) -> int | None:
        return self._thread.ident

    def call[Result](self, function: Callable[[], Result]) -> Result:
        """Run `function` on the loop, after everything that was handed to the loop before, and give its result."""

        async def on_loop() -> Result:
            return function()

        return asyncio.run_coroutine_threadsafe(on_loop(), self.loop).result(_WAIT_S)

    def settle(self) -> None:
        """Return once the loop has run everything that was handed to it so far."""
        self.call(lambda: None)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(_WAIT_S)
        self.loop.close()


@pytest.fixture
def loop() -> Iterator[_LoopThread]:
    running = _LoopThread()
    yield running
    running.close()


@pytest.fixture
def threads() -> Iterator[concurrent.futures.ThreadPoolExecutor]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        yield pool


class _Repository:
    """An `execution.Repository` that answers each call with the next scripted answer of its kind.

    Attributes:
        calls: Every call as ``(method, session id)``, in order, the ones without an answer included.
    """

    def __init__(
        self, journal: list[str], *, pushes: Sequence[Exception | None] = (), strands: Sequence[Exception | None] = ()
    ) -> None:
        """Script the calls: None for one that lands, or what it raises. A call past the script raises."""
        self.calls: list[tuple[str, str]] = []
        self._journal = journal
        self._answers = {'push_all': list(pushes), 'strand_all': list(strands)}
        self._held: lease_fakes.Hold | None = None

    def hold_pushes(self) -> lease_fakes.Hold:
        """Keep every `push_all` from now on inside the repository until the returned hold lets it go."""
        self._held = lease_fakes.Hold()
        return self._held

    def _answer(self, method: str, session_id: str) -> None:
        self.calls.append((method, session_id))
        self._journal.append(method)
        if method == 'push_all' and self._held is not None:
            self._held.wait()
        if not self._answers[method]:
            raise lease_fakes.UnexpectedCallError(f'no answer is scripted for {method}')
        answer = self._answers[method].pop(0)
        if answer is not None:
            raise answer

    def push_all(self, session_id: str, *, held: Callable[[], bool]) -> None:
        del held
        self._answer('push_all', session_id)

    def strand_all(self, session_id: str) -> None:
        self._answer('strand_all', session_id)


class _GuestProcess:
    """A started guest, as `guest_launch.Process`, which the test ends.

    It writes `stdout` at once. A guest that `stays` then runs until it is killed, and its exit waits for
    `let_exit`. One that does not stay has exited when its output ends.

    Attributes:
        started: Set once the launch reads the guest's output.
        reaping: Set once the launch waits for the guest's exit.
    """

    def __init__(self, journal: list[str], *, exits_with: int, stdout: bytes = b'', stays: bool = False) -> None:
        self.started = threading.Event()
        self.reaping = threading.Event()
        self._journal = journal
        self._exits_with = exits_with
        self._stdout = stdout
        self._killed = threading.Event()
        self._exited = threading.Event()
        if not stays:
            self._killed.set()
            self._exited.set()

    def let_exit(self) -> None:
        self._exited.set()

    def output(self) -> Iterator[tuple[str, bytes]]:
        self.started.set()
        if self._stdout:
            yield 'stdout', self._stdout
        assert self._killed.wait(_WAIT_S)

    def kill(self) -> None:
        self._killed.set()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.reaping.set()
        assert self._exited.wait(_WAIT_S)
        self._journal.append('launch exited')
        return self._exits_with

    def close(self) -> None:
        pass


class _Starter:
    """A `guest_launch.Starter` that hands out the scripted guests in order. A launch past the script raises.

    Attributes:
        launched: The argv of each launch that was asked for.
    """

    def __init__(self, processes: Sequence[_GuestProcess] = ()) -> None:
        self._processes = list(processes)
        self.launched: list[list[str]] = []

    def start(self, argv: list[str]) -> _GuestProcess:
        self.launched.append(argv)
        if not self._processes:
            raise lease_fakes.UnexpectedCallError('no guest is scripted for this launch')
        return self._processes.pop(0)


@dataclasses.dataclass
class _Run:
    """The end of one execution's run, and what a test sees of it.

    Attributes:
        run_end: The object under test.
        held: The lease the execution holds.
        ending: What ends the execution.
        tools: The execution's tool calls.
        released_on: The thread that each call of `released` ran on.
        survived: The failures that the run end counted as outlived.
    """

    run_end: execution.RunEnd
    held: lease.HeldLease
    ending: execution.Ending
    tools: tool_calls.ToolCalls
    released_on: list[int]
    survived: survived_failure_counts.Counted


def _run(port: lease_fakes.FakeLeasePort, repository: _Repository, loop: _LoopThread, starter: _Starter) -> _Run:
    """A `RunEnd` for the session `_SESSION_ID` under the lease `_GRANT`, with `shell` calls launched by `starter`."""
    guests = tool_calls.Guests(
        shell=guest_launch.Guest(starter, None),
        shim=fakes.SHELL_ARGV,
        files=guest_launch.Guest(_Starter(), None),
        file_tool=('python3', '-I', '/guest/file_tool.py'),
        requests=pathlib.Path('/no-file-tool-runs-here'),
    )
    tools = tool_calls.ToolCalls(guests)
    ending = execution.Ending()
    released_on: list[int] = []
    survived = survived_failure_counts.Counted()
    held = lease.HeldLease(port, _GRANT)
    run_end = execution.RunEnd(
        session_id=_SESSION_ID,
        held=held,
        tools=tools,
        repository=repository,
        ending=ending,
        loop=loop.loop,
        released=lambda: released_on.append(threading.get_ident()),
        failures=survived.failures,
    )
    return _Run(run_end, held, ending, tools, released_on, survived)


def _shell_call(tools: tool_calls.ToolCalls, cancel: guest_launch.Cancel) -> list[harness_host_pb2.RunToolResponse]:
    """Make one `shell` call as the hatch does, and give every message of its reply."""
    return list(tools.run(tool.NAME, _SHELL_ARGUMENTS, parent=otel_context.Context(), cancel=cancel))


def _texts(responses: Sequence[harness_host_pb2.RunToolResponse]) -> list[str]:
    return [content.text for response in responses for content in response.result.content]


def test_the_first_cause_ends_the_execution_and_a_later_one_changes_nothing() -> None:
    ending = execution.Ending()
    first = execution.HarnessExitedError(3)

    assert ending.ask(first) is True
    assert ending.ask(lease.LeaseLostError('the renewal of epoch 7 was refused')) is False

    assert ending.cause is first
    with pytest.raises(execution.HarnessExitedError) as raised:
        ending.check()
    assert raised.value is first


def test_a_later_cause_is_logged_as_one_that_ended_nothing(caplog: pytest.LogCaptureFixture) -> None:
    ending = execution.Ending()
    ending.ask(execution.HarnessExitedError(3))

    ending.ask(lease.LeaseLostError('the renewal of epoch 7 was refused'))

    assert 'the renewal of epoch 7 was refused; the execution was ending already' in caplog.messages


def test_sigterm_as_the_cause_ends_the_execution_as_terminated() -> None:
    ending = execution.Ending()

    assert ending.ask(signal.SIGTERM) is True

    assert ending.cause is signal.SIGTERM
    with pytest.raises(execution.TerminatedError):
        ending.check()


def test_the_good_order_does_not_end_an_execution_that_a_cause_ended_first() -> None:
    ending = execution.Ending()
    ending.ask(execution.HarnessExitedError(3))

    assert ending.finish() is False

    assert ending.finished is False


def test_a_cause_after_the_good_order_ends_nothing() -> None:
    ending = execution.Ending()
    assert ending.finish() is True

    assert ending.ask(execution.HarnessExitedError(0)) is False

    assert ending.finished is True
    assert ending.cause is None
    ending.check()


def test_a_cause_cancels_the_cancellable_stretch_which_leaves_as_the_causes_error() -> None:
    ending = execution.Ending()
    cause = execution.HarnessExitedError(3)
    went_on: list[bool] = []

    async def serving() -> None:
        with ending.cancellable():
            asyncio.get_running_loop().call_soon(ending.ask, cause)
            await asyncio.wait_for(asyncio.Event().wait(), _WAIT_S)
            went_on.append(True)

    with pytest.raises(execution.HarnessExitedError) as raised:
        asyncio.run(serving())

    assert raised.value is cause
    # A wait that ran out would be the error's cause: the stretch ended on the cancellation.
    assert raised.value.__cause__ is None
    assert went_on == []


def test_a_cancellable_stretch_is_not_entered_once_a_cause_has_asked() -> None:
    ending = execution.Ending()
    cause = execution.HarnessExitedError(3)
    ending.ask(cause)
    entered: list[bool] = []

    with pytest.raises(execution.HarnessExitedError) as raised, ending.cancellable():
        entered.append(True)

    assert raised.value is cause
    assert entered == []


def test_what_the_stretch_raised_while_a_cause_was_ending_it_is_chained_to_the_causes_error() -> None:
    ending = execution.Ending()
    cause = execution.HarnessExitedError(3)
    broke = RuntimeError('the launch was cut short')

    async def serving() -> None:
        with ending.cancellable():
            ending.ask(cause)
            raise broke

    with pytest.raises(execution.HarnessExitedError) as raised:
        asyncio.run(serving())

    assert raised.value is cause
    assert raised.value.__cause__ is broke


def test_a_stretch_that_raises_without_a_cause_leaves_as_what_it_raised() -> None:
    ending = execution.Ending()
    broke = RuntimeError('the launch could not be started')

    async def serving() -> None:
        with ending.cancellable():
            raise broke

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(serving())

    assert raised.value is broke


def test_of_two_causes_in_one_turn_of_the_loop_the_first_ends_the_execution_and_the_other_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ending = execution.Ending()

    async def serving() -> None:
        with ending.cancellable():
            loop = asyncio.get_running_loop()
            loop.call_soon(ending.ask, signal.SIGTERM)
            loop.call_soon(ending.ask, execution.HarnessExitedError(143))
            await asyncio.wait_for(asyncio.Event().wait(), _WAIT_S)

    with pytest.raises(execution.TerminatedError) as raised:
        asyncio.run(serving())

    # A wait that ran out would be the error's cause: the stretch ended on the cancellation.
    assert raised.value.__cause__ is None
    assert ending.cause is signal.SIGTERM
    assert (
        'the harness exited with status 143 while nothing had asked it to stop; the execution was ending already'
        in caplog.messages
    )


def test_idle_renews_the_lease_then_pushes_then_asks_for_the_release(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    repository = _Repository(journal, pushes=[None])
    run = _run(port, repository, loop, _Starter())

    run.run_end.idle(None)

    assert journal == ['renew', 'push_all', 'release']
    assert repository.calls == [('push_all', _SESSION_ID)]
    assert port.calls == [lease_fakes.Renew(7, lease.CALL_TIMEOUT_S), lease_fakes.Release(7, None, None)]


def test_idle_hands_the_harnesss_earliest_timer_to_the_release(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())
    timer = datetime.datetime(2031, 5, 17, 14, 30, tzinfo=datetime.UTC)

    run.run_end.idle(timer)

    assert port.calls[-1] == lease_fakes.Release(7, timer, None)


def test_a_kept_lease_answers_false_and_tool_calls_are_admitted_again(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[False], journal=journal)
    guest = _GuestProcess(journal, exits_with=0, stdout=fakes.shell_reply('ran after the kept lease').stdout.encode())
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter([guest]))

    released = run.run_end.idle(None)

    assert released is False
    loop.settle()
    assert run.ending.finished is False
    assert run.released_on == []
    assert _texts(_shell_call(run.tools, guest_launch.Cancel())) == ['ran after the kept lease']


def test_a_second_idle_after_a_kept_lease_pushes_again_before_it_asks_for_the_release_again(
    loop: _LoopThread,
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(
        renew=[lease_fakes.EXPIRES_AT, lease_fakes.EXPIRES_AT], release=[False, True], journal=journal
    )
    run = _run(port, _Repository(journal, pushes=[None, None]), loop, _Starter())
    first = run.run_end.idle(None)

    second = run.run_end.idle(None)

    assert (first, second) == (False, True)
    assert journal == ['renew', 'push_all', 'release', 'renew', 'push_all', 'release']


def test_a_released_lease_answers_true_and_ends_the_execution_in_good_order_on_the_loop(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())

    released = run.run_end.idle(None)

    assert released is True
    assert run.ending.finished is True
    loop.settle()
    assert run.released_on == [loop.thread_ident]


def test_tool_calls_are_refused_after_the_release(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    starter = _Starter()
    run = _run(port, _Repository(journal, pushes=[None]), loop, starter)
    run.run_end.idle(None)

    with pytest.raises(tool_calls.RunEndingError):
        _shell_call(run.tools, guest_launch.Cancel())

    assert starter.launched == []


def test_a_failed_push_still_releases_and_the_release_carries_the_errors_type_without_its_text(
    loop: _LoopThread,
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    repository = _Repository(journal, pushes=[ConnectionRefusedError('no route to /srv/mirror-7f3a')])
    run = _run(port, repository, loop, _Starter())

    released = run.run_end.idle(None)

    assert released is True
    release = port.calls[-1]
    assert isinstance(release, lease_fakes.Release)
    assert release.workspace_not_saved is not None
    assert 'ConnectionRefusedError' in release.workspace_not_saved
    assert 'mirror-7f3a' not in release.workspace_not_saved
    assert 'no route' not in release.workspace_not_saved


def test_a_release_after_a_failed_push_is_counted_as_a_workspace_that_was_not_saved(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    repository = _Repository(journal, pushes=[ConnectionRefusedError('no route')])
    run = _run(port, repository, loop, _Starter())

    run.run_end.idle(None)

    assert run.survived.by_kind() == {'workspace_not_saved': 1}


def test_a_lease_that_is_kept_after_a_failed_push_is_counted_as_no_failure(loop: _LoopThread) -> None:
    # The harness goes back to work, and the push before the next release can still land.
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[False], journal=journal)
    repository = _Repository(journal, pushes=[ConnectionRefusedError('no route')])
    run = _run(port, repository, loop, _Starter())

    run.run_end.idle(None)

    assert run.survived.by_kind() == {}


def test_a_release_after_a_push_that_landed_is_counted_as_no_failure(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())

    run.run_end.idle(None)

    assert run.survived.by_kind() == {}


def test_a_second_idle_after_the_release_answers_true_without_a_push(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())
    run.run_end.idle(None)

    again = run.run_end.idle(None)

    assert again is True
    assert journal == ['renew', 'push_all', 'release']
    loop.settle()
    assert run.released_on == [loop.thread_ident]


def test_a_lease_lost_at_the_renewal_ends_the_execution_on_the_loss_and_nothing_is_pushed(loop: _LoopThread) -> None:
    journal: list[str] = []
    lost = lease.LeaseLostError('the session store refused to renew the lease of epoch 7')
    port = lease_fakes.FakeLeasePort(renew=[lost], journal=journal)
    run = _run(port, _Repository(journal), loop, _Starter())

    with pytest.raises(lease.LeaseLostError) as raised:
        run.run_end.idle(None)

    assert raised.value is lost
    loop.settle()
    assert run.ending.cause is lost
    assert journal == ['renew']


def test_a_lease_lost_at_the_release_ends_the_execution_on_the_loss(loop: _LoopThread) -> None:
    journal: list[str] = []
    lost = lease.LeaseLostError('the session store refused the release of the lease of epoch 7')
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[lost], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())

    with pytest.raises(lease.LeaseLostError) as raised:
        run.run_end.idle(None)

    assert raised.value is lost
    loop.settle()
    assert run.ending.cause is lost
    assert run.ending.finished is False
    assert run.released_on == []


def test_a_store_that_does_not_answer_the_renewal_ends_the_execution_with_the_release_unanswered(
    loop: _LoopThread,
) -> None:
    journal: list[str] = []
    unreachable = lease.StoreUnreachableError('the session store did not answer RenewLease (UNAVAILABLE)')
    port = lease_fakes.FakeLeasePort(renew=[unreachable, unreachable, unreachable], journal=journal)
    run = _run(port, _Repository(journal), loop, _Starter())

    with pytest.raises(lease.StoreUnreachableError):
        run.run_end.idle(None)

    loop.settle()
    assert isinstance(run.ending.cause, execution.ReleaseUnansweredError)
    assert str(run.ending.cause) == 'the session store did not answer RenewLease (UNAVAILABLE)'
    # The renewal is asked for three times, and nothing is pushed on a lease that could not be confirmed.
    assert journal == ['renew', 'renew', 'renew']


def test_a_renewal_before_the_push_that_is_answered_at_its_second_asking_lets_the_run_end(loop: _LoopThread) -> None:
    journal: list[str] = []
    unreachable = lease.StoreUnreachableError('the session store did not answer RenewLease (UNAVAILABLE)')
    port = lease_fakes.FakeLeasePort(renew=[unreachable, lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal), loop, _Starter())

    assert run.run_end.idle(None) is True

    assert journal == ['renew', 'renew', 'push_all', 'release']


def test_a_store_that_does_not_answer_the_release_ends_the_execution_with_the_release_unanswered(
    loop: _LoopThread,
) -> None:
    journal: list[str] = []
    unreachable = lease.StoreUnreachableError('the session store did not answer ReleaseLease (DEADLINE_EXCEEDED)')
    port = lease_fakes.FakeLeasePort(
        renew=[lease_fakes.EXPIRES_AT], release=[unreachable, unreachable, unreachable], journal=journal
    )
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())

    with pytest.raises(lease.StoreUnreachableError):
        run.run_end.idle(None)

    loop.settle()
    assert isinstance(run.ending.cause, execution.ReleaseUnansweredError)
    assert str(run.ending.cause) == 'the session store did not answer ReleaseLease (DEADLINE_EXCEEDED)'
    assert run.ending.finished is False
    assert run.released_on == []


def test_idle_in_an_execution_that_is_ending_on_a_cause_asks_for_nothing(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(journal=journal)
    run = _run(port, _Repository(journal), loop, _Starter())
    loop.call(functools.partial(run.ending.ask, signal.SIGTERM))

    with pytest.raises(execution.ExecutionEndingError):
        run.run_end.idle(None)

    assert journal == []


def test_idle_in_an_execution_that_is_ending_on_a_lost_lease_raises_the_loss_and_asks_for_nothing(
    loop: _LoopThread,
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(journal=journal)
    run = _run(port, _Repository(journal), loop, _Starter())
    lost = lease.LeaseLostError('the session store refused to renew the lease of epoch 7')
    loop.call(functools.partial(run.ending.ask, lost))

    with pytest.raises(lease.LeaseLostError) as raised:
        run.run_end.idle(None)

    assert raised.value is lost
    assert journal == []


def test_a_cause_that_arrives_during_the_push_means_no_release(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], journal=journal)
    repository = _Repository(journal, pushes=[None])
    push = repository.hold_pushes()
    run = _run(port, repository, loop, _Starter())

    idling = threads.submit(run.run_end.idle, None)
    assert push.reached.wait(_WAIT_S)
    loop.call(functools.partial(run.ending.ask, signal.SIGTERM))
    push.let_go()

    with pytest.raises(execution.ExecutionEndingError):
        idling.result(_WAIT_S)
    assert journal == ['renew', 'push_all']
    assert run.ending.finished is False


def test_a_cause_that_arrives_during_the_release_wins_over_the_good_order(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    release = port.hold('release')
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())

    idling = threads.submit(run.run_end.idle, None)
    assert release.reached.wait(_WAIT_S)
    loop.call(functools.partial(run.ending.ask, signal.SIGTERM))
    release.let_go()

    assert idling.result(_WAIT_S) is True
    loop.settle()
    assert run.ending.cause is signal.SIGTERM
    assert run.ending.finished is False
    assert run.released_on == []


def test_idle_waits_for_the_launch_of_a_cancelled_call_to_exit_before_it_pushes(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    guest = _GuestProcess(journal, exits_with=-9, stays=True)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter([guest]))
    cancel = guest_launch.Cancel()
    calling = threads.submit(_shell_call, run.tools, cancel)
    assert guest.started.wait(_WAIT_S)
    cancel.set()
    assert guest.reaping.wait(_WAIT_S)

    idling = threads.submit(run.run_end.idle, None)
    with pytest.raises(TimeoutError):
        idling.result(_STILL_S)
    assert journal == []
    guest.let_exit()

    assert idling.result(_WAIT_S) is True
    assert calling.result(_WAIT_S) == []
    assert journal == ['launch exited', 'renew', 'push_all', 'release']


def test_idle_raises_and_asks_for_nothing_when_a_tool_call_stays_open(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution, 'QUIET_WITHIN_S', 0.05)
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(journal=journal)
    guest = _GuestProcess(journal, exits_with=-9, stays=True)
    run = _run(port, _Repository(journal), loop, _Starter([guest]))
    cancel = guest_launch.Cancel()
    calling = threads.submit(_shell_call, run.tools, cancel)
    assert guest.started.wait(_WAIT_S)

    with pytest.raises(execution.CallsOpenError):
        run.run_end.idle(None)

    assert journal == []
    cancel.set()
    guest.let_exit()
    calling.result(_WAIT_S)


def test_the_last_push_pushes_once_a_renewal_within_its_own_bound_confirms_the_lease(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], journal=journal)
    repository = _Repository(journal, pushes=[None])
    run = _run(port, repository, loop, _Starter())

    run.run_end.last_push()

    assert journal == ['renew', 'push_all']
    assert repository.calls == [('push_all', _SESSION_ID)]
    assert port.calls == [lease_fakes.Renew(7, execution._CONFIRM_WITHIN_S)]
    assert execution._CONFIRM_WITHIN_S < lease.CALL_TIMEOUT_S


@pytest.mark.parametrize(
    'refused',
    [
        lease.LeaseLostError('the session store refused to renew the lease of epoch 7'),
        lease.StoreUnreachableError('the session store did not answer RenewLease (UNAVAILABLE)'),
    ],
    ids=['the lease is lost', 'the session store does not answer'],
)
def test_the_last_push_strands_the_branches_and_pushes_none_when_the_renewal_does_not_confirm_the_lease(
    loop: _LoopThread, refused: Exception
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[refused], journal=journal)
    repository = _Repository(journal, strands=[None])
    run = _run(port, repository, loop, _Starter())

    run.run_end.last_push()

    assert repository.calls == [('strand_all', _SESSION_ID)]
    assert journal == ['renew', 'strand_all']


def test_the_last_push_does_nothing_after_a_release(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], release=[True], journal=journal)
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter())
    run.run_end.idle(None)

    run.run_end.last_push()

    assert journal == ['renew', 'push_all', 'release']


def test_the_last_push_raises_what_the_push_raised(loop: _LoopThread) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], journal=journal)
    refused = RuntimeError('the push was refused twice')
    run = _run(port, _Repository(journal, pushes=[refused]), loop, _Starter())

    with pytest.raises(RuntimeError) as raised:
        run.run_end.last_push()

    assert raised.value is refused


def test_idle_waits_for_a_last_push_that_is_under_way_before_it_reaches_the_lease_or_the_workspace(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(
        renew=[lease_fakes.EXPIRES_AT, lease_fakes.EXPIRES_AT], release=[True], journal=journal
    )
    repository = _Repository(journal, pushes=[None, None])
    push = repository.hold_pushes()
    run = _run(port, repository, loop, _Starter())
    pushing = threads.submit(run.run_end.last_push)
    assert push.reached.wait(_WAIT_S)

    idling = threads.submit(run.run_end.idle, None)
    with pytest.raises(TimeoutError):
        idling.result(_STILL_S)
    assert journal == ['renew', 'push_all']
    push.let_go()

    pushing.result(_WAIT_S)
    assert idling.result(_WAIT_S) is True
    assert journal == ['renew', 'push_all', 'renew', 'push_all', 'release']


def test_a_tool_call_whose_launch_ends_by_itself_during_the_teardown_is_answered_before_the_last_push(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT], journal=journal)
    guest = _GuestProcess(
        journal, exits_with=0, stdout=fakes.shell_reply('finished as the execution ended').stdout.encode(), stays=True
    )
    run = _run(port, _Repository(journal, pushes=[None]), loop, _Starter([guest]))
    calling = threads.submit(_shell_call, run.tools, guest_launch.Cancel())
    assert guest.started.wait(_WAIT_S)

    run.tools.shut()
    assert guest.reaping.wait(_WAIT_S)
    guest.let_exit()
    closed = run.tools.wait_closed(_WAIT_S)
    run.run_end.last_push()

    assert closed is True
    assert _texts(calling.result(_WAIT_S)) == ['finished as the execution ended']
    assert journal == ['launch exited', 'renew', 'push_all']


def test_idle_behind_a_renewal_that_the_session_store_refuses_finds_the_lease_lost_and_pushes_nothing(
    loop: _LoopThread, threads: concurrent.futures.ThreadPoolExecutor
) -> None:
    journal: list[str] = []
    lost = lease.LeaseLostError('the session store refused to renew the lease of epoch 7')
    port = lease_fakes.FakeLeasePort(renew=[lost], journal=journal)
    renewal = port.hold('renew')
    run = _run(port, _Repository(journal), loop, _Starter())
    renewing = threads.submit(run.held.renew)
    assert renewal.reached.wait(_WAIT_S)

    idling = threads.submit(run.run_end.idle, None)
    renewal.let_go()

    with pytest.raises(lease.LeaseLostError):
        renewing.result(_WAIT_S)
    with pytest.raises(lease.LeaseLostError) as raised:
        idling.result(_WAIT_S)
    assert raised.value is lost
    loop.settle()
    assert run.ending.cause is lost
    assert journal == ['renew']
