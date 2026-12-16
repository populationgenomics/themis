"""How an execution ends: on the exchange that ends a run, or on the first cause that cuts the run short.

See sandbox-worker.md §"The end of an execution" and session-store.md §"How a worker exits". An execution serves
its Analysis until one of two things happens.

The run ends in good order. The harness reports on its hatch that nothing is left to run, and `RunEnd.idle`
answers it: the worker pushes the workspace while it holds the lease, and then asks the session store to release
the lease. The session store keeps the lease when an inbound message is unread, and the harness goes back to work.
Otherwise the lease is released, and the worker stops the harness and exits.

Or a cause ends the execution early: SIGTERM, an exit of the harness or of the file channel's process that
nothing asked for, a harness that calls its hatch no more, a lease that the session store no longer renews, or a
session store that gave no answer to the release. `Ending` holds the first cause that asks. A later cause is
logged and changes nothing, and the release in good order counts as the first where it came first. After an early
end the worker makes no clean release, so the lease runs out and the next sweep starts a fresh execution, which
continues the run.

The workspace has one more rule, which `RunEnd` holds for both ways out. The worker pushes the agent's branches
only while it holds the lease, and it asks the session store for a renewal immediately before each push to know
that it does. A worker whose lease is gone, or that cannot tell, preserves each unpushed branch under
``refs/stranded/<session-id>/<execution>/<branch>`` and pushes no branch itself: another worker may have restored the
workspace by then, and a push could land after that restore. A worker that has released its lease pushes nothing
further either. The push that came before the release landed everything, and no tool has run since.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
import signal
import threading
from collections.abc import Callable, Iterator
from typing import Protocol

import anyio

from themis.services.sandbox_worker import lease, survived_failures, tool_calls
from themis.telemetry import operational_names

# How long the exchange that ends a run waits for the launches of calls that the harness cancelled.
QUIET_WITHIN_S = 30.0
# How long the renewal before the last push of an execution that ends early may take. After SIGTERM the push has
# to fit into what is left of the platform's grace period.
_CONFIRM_WITHIN_S = 3.0
# What the release records when the push before it failed. The error's text can name the worker's own paths, so
# the reason has its type alone.
_NOT_SAVED = (
    'the last push of the workspace failed ({error}), so the changes that the run committed and left unpushed '
    'are not saved'
)

_logger = logging.getLogger(__name__)


class TerminatedError(Exception):
    """SIGTERM asked the execution to end."""

    def __init__(self) -> None:
        super().__init__('terminated by SIGTERM; teardown attempted')


class HarnessExitedError(Exception):
    """The harness exited while nothing had asked it to.

    Attributes:
        status: The exit status of the harness's launch; negative for a launcher that a signal killed.
        cannot_start: Why the harness could not start on what the worker told it, in the harness's words for a
            curator and an operator. None for every other exit.
    """

    def __init__(self, status: int, *, cannot_start: str | None = None) -> None:
        super().__init__(f'the harness exited with status {status} while nothing had asked it to stop')
        self.status = status
        self.cannot_start = cannot_start


class HarnessSilentError(Exception):
    """The harness made no call on its hatch for longer than a harness that serves ever does.

    Attributes:
        seconds: How long it had made none.
    """

    def __init__(self, seconds: float) -> None:
        super().__init__(
            f'the harness made no call on its hatch for {seconds:.0f} s while nothing had asked it to stop'
        )
        self.seconds = seconds


class RunStalledError(Exception):
    """The harness still called its hatch, and its run advanced no more: no commit, no tool call, no model request.

    Attributes:
        seconds: How long the run had not advanced.
    """

    def __init__(self, seconds: float) -> None:
        super().__init__(f'the run did not advance for {seconds:.0f} s under a harness that still called its hatch')
        self.seconds = seconds


class ReleaseUnansweredError(Exception):
    """The session store gave no answer when the worker asked whether it holds the lease or to release it."""


class ExecutionEndingError(Exception):
    """The execution is ending on a cause of its own, so the exchange that ends a run was not made."""


class CallsOpenError(Exception):
    """The harness reported that nothing is left to run while a tool call of its own was still open."""


class Ending:
    """What ends the execution, and the cancel scope of anyio's that the serving is ended through.

    The stretches of the serving that a cause has to end run inside `cancellable`, and a cause cancels the scope
    that is open. The teardown runs once that stretch is left, so no cancellation reaches it.

    `ask` and `finish` exclude each other, so exactly one of a cause and the good order ends the execution.

    Attributes:
        cause: What first asked for the early end, ``signal.SIGTERM`` or the error of another cause. `None`
            while nothing has.
        finished: Whether the run ended in good order before any cause asked.
    """

    def __init__(self) -> None:
        self.cause: signal.Signals | Exception | None = None
        self.finished = False
        self._deciding = threading.Lock()
        self._ended: Exception | None = None
        self._scope: anyio.CancelScope | None = None

    def ask(self, cause: signal.Signals | Exception) -> bool:
        """End the serving for `cause`, unless the execution is ending already. Called on the event loop.

        Returns:
            Whether `cause` is what the execution ends on.
        """
        named, level = (
            (cause.name, logging.WARNING) if isinstance(cause, signal.Signals) else (str(cause), logging.ERROR)
        )
        with self._deciding:
            first = self.cause is None and not self.finished
            if first:
                self.cause = cause
                self._ended = TerminatedError() if isinstance(cause, signal.Signals) else cause
        if not first:
            _logger.log(level, '%s; the execution was ending already', named)
            return False
        _logger.log(level, '%s; ending the execution', named)
        if self._scope is not None:
            self._scope.cancel()
        return True

    def finish(self) -> bool:
        """Record that the run ended in good order. Safe from any thread.

        Returns:
            Whether the good order is what the execution ends on. False where a cause asked first.
        """
        with self._deciding:
            if self.cause is None:
                self.finished = True
            return self.finished

    def check(self) -> None:
        """Raise the error of the cause that has asked for the end, where one has.

        Raises:
            Exception: The cause's error: `TerminatedError` for SIGTERM, and the cause itself otherwise.
        """
        if self._ended is not None:
            raise self._ended

    @contextlib.contextmanager
    def cancellable(self) -> Iterator[None]:
        """A stretch of the serving that a cause cancels.

        The block is left before anything of the teardown runs. Where a cause has asked for the end, what leaves
        the block is that cause's error, whatever the block did. What the block itself raised meanwhile is logged
        with its traceback and is the cause of that error.

        Raises:
            Exception: The error of the cause that asked for the end, before the block or in it (`check`).
        """
        self.check()
        self._scope = anyio.CancelScope()
        try:
            with self._scope:
                yield
        except (Exception, SystemExit) as raised:
            if self._ended is None or raised is self._ended:
                raise
            _logger.error('the serving raised while a cause was ending the execution', exc_info=raised)
            raise self._ended from raised
        finally:
            self._scope = None
        self.check()


class Repository(Protocol):
    """What of the Analysis's repository the end of an execution uses: `guest_git.GuestGit` in the worker."""

    def push_all(self, session_id: str, *, held: Callable[[], bool]) -> None: ...

    def strand_all(self, session_id: str) -> None: ...


class RunEnd:
    """The end of one execution's run, on the worker's side: the pushes of the workspace and the lease's release.

    `idle` runs on the hatch's thread for the harness's ``Idle``, and `last_push` on a thread of the teardown.
    One of them runs at a time, so two pushes never share the workspace.
    """

    def __init__(
        self,
        *,
        session_id: str,
        held: lease.HeldLease,
        tools: tool_calls.ToolCalls,
        repository: Repository,
        ending: Ending,
        loop: asyncio.AbstractEventLoop,
        released: Callable[[], None],
        failures: survived_failures.SurvivedFailures,
    ) -> None:
        """Hold what the end of the run acts on.

        Args:
            session_id: Names the stranded refs.
            held: The lease this execution holds.
            tools: The execution's tool calls, which have to be over before a push.
            repository: Pushes the workspace's branches, or strands them.
            ending: What ends the execution.
            loop: The event loop the execution runs on, which a cause is handed to.
            released: Called on `loop` once the lease is released in good order and the run is over.
            failures: Counts a release that recorded the workspace as not saved, after which the worker exits
                with 0.
        """
        self._session_id = session_id
        self._held = held
        self._tools = tools
        self._repository = repository
        self._ending = ending
        self._loop = loop
        self._released = released
        self._failures = failures
        self._workspace = threading.Lock()

    def idle(self, timer: datetime.datetime | None) -> bool:
        """Answer the harness's report that nothing is left to run: push, then ask for the release. Blocking.

        From the push to a kept lease or to the end of the execution, the worker takes no tool call. A push that
        fails does not hold the release up: its reason is recorded with the release.

        Args:
            timer: The earliest time at which a sleeping task of the session is due, or None.

        Returns:
            Whether the lease is released, so that the harness exits. False where the session store kept the
            lease for an unread inbound message, and the harness goes back to work.

        Raises:
            lease.LeaseLostError: The worker no longer holds the lease. The execution ends on that.
            lease.StoreUnreachableError: The session store gave no answer. The execution ends on that.
            ExecutionEndingError: A cause is ending the execution, so no release is asked for.
            CallsOpenError: A tool call was still open after `QUIET_WITHIN_S`.
        """
        with self._workspace:
            if self._held.released:
                return True
            self._check_not_ending()
            if not self._tools.begin_idle(QUIET_WITHIN_S):
                self._check_not_ending()
                raise CallsOpenError
            # On a refusal, a silence or a cause the door stays closed: the execution is ending.
            released = self._push_and_release(timer)
            if not released:
                self._tools.end_idle()
            elif self._ending.finish():
                self._loop.call_soon_threadsafe(self._released)
            return released

    def _still_held(self) -> bool:
        """Whether nothing has told the worker that its lease is gone, which a renewal can do while a push runs."""
        return self._held.lost is None

    def _check_not_ending(self) -> None:
        """Raise where a cause is ending the execution.

        Raises:
            lease.LeaseLostError: The cause is a lost lease.
            ExecutionEndingError: Any other cause.
        """
        cause = self._ending.cause
        if isinstance(cause, lease.LeaseLostError):
            raise cause
        if cause is not None:
            raise ExecutionEndingError

    def _push_and_release(self, timer: datetime.datetime | None) -> bool:
        """Push while the lease is held, then ask for its release. A refusal or a silence ends the execution."""
        try:
            self._held.confirm()
            not_saved: str | None = None
            try:
                self._repository.push_all(self._session_id, held=self._still_held)
            except Exception as error:
                _logger.exception('the push before the release of the lease failed')
                not_saved = _NOT_SAVED.format(error=type(error).__name__)
            self._check_not_ending()
            released = self._held.release(timer=timer, workspace_not_saved=not_saved)
            if released and not_saved is not None:
                self._failures.count(operational_names.SurvivedFailure.WORKSPACE_NOT_SAVED)
            return released
        except lease.LeaseLostError as lost:
            if self._ending.cause is not lost:
                self._loop.call_soon_threadsafe(self._ending.ask, lost)
            raise
        except lease.StoreUnreachableError as unanswered:
            self._loop.call_soon_threadsafe(self._ending.ask, ReleaseUnansweredError(str(unanswered)))
            raise
        except ExecutionEndingError:
            raise
        except Exception as failed:
            # The door to tool calls stays closed after this, so the execution cannot go on.
            self._loop.call_soon_threadsafe(self._ending.ask, failed)
            raise

    def last_push(self) -> None:
        """Save what the agent committed and left unpushed, at the end of an execution that ends early. Blocking.

        Called once every launch that served the agent has exited. The branches are pushed where the session
        store renews the lease at this moment, and stranded where it refuses or does not answer. After a release
        nothing is pushed.

        Raises:
            Exception: The push or the stranding failed, and unpushed commits are lost with the execution.
        """
        with self._workspace:
            if self._held.released:
                return
            try:
                self._held.renew(timeout=_CONFIRM_WITHIN_S)
            except (lease.LeaseLostError, lease.StoreUnreachableError) as error:
                _logger.warning('%s; preserving the unpushed branches as stranded refs', error)
                self._repository.strand_all(self._session_id)
                return
            self._repository.push_all(self._session_id, held=self._still_held)
