"""The sweep: every session that has work and no live lease gets the steps of a wake-up, and the list is measured.

A wake-up is a hint that can be lost, so a scheduler calls the sweep every five minutes
(docs/design/session-store.md, "The sweep"). The sweep reads the session store's whole list, records how
many sessions wait and how long the oldest has waited, and then runs the wake decision for each listed
session.

A sweep ends in bounded time whatever it finds. Once its budget is spent it asks for no further page and
begins no further session. It cancels nothing that is under way, because the session store counts a start
when it answers "start", and a start cut off after that answer would be counted without an execution.
What is under way has bounds of its own: one call for a page, the steps for one session, and the export of
the measurement. A fixed number of sessions are in progress at a time, and each page of the list has to
move the cursor on. A session that the sweep did not begin is in the next sweep's list.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime
import logging
from collections.abc import Awaitable, Callable, Sequence

from themis.rpc import session_store_pb2
from themis.services.dispatcher import session_store as session_store_mod
from themis.services.dispatcher import waiting as waiting_mod
from themis.services.dispatcher import wake as wake_mod

_logger = logging.getLogger(__name__)

WaitingSession = session_store_pb2.ListWaitingSessionsResponse.WaitingSession


@dataclasses.dataclass(frozen=True)
class Limits:
    """The bounds of one sweep.

    Attributes:
        budget: For how long the sweep asks for a further page and begins a further session.
        concurrency: How many sessions are in progress at the same time.
        measurement_timeout: How long the sweep waits for its measurement to be recorded, whatever the
            gauges do.

    Raises:
        ValueError: The budget, the concurrency or the measurement's bound is not positive.
    """

    budget: datetime.timedelta
    concurrency: int
    measurement_timeout: datetime.timedelta

    def __post_init__(self) -> None:
        if self.budget <= datetime.timedelta(0):
            raise ValueError(f'the budget of a sweep must be positive, got {self.budget}')
        if self.measurement_timeout <= datetime.timedelta(0):
            raise ValueError(f"the bound on a sweep's measurement must be positive, got {self.measurement_timeout}")
        if self.concurrency < 1:
            raise ValueError(f'a sweep has at least one session in progress at a time, got {self.concurrency}')


# A session that is begun in the last moment of the budget takes at most the minute of
# `wake.SERVICE_TIMEOUTS`, so a sweep ends within two minutes. That is inside a scheduler's default deadline
# of three minutes and well inside the interval between two sweeps. Eight sessions at a time take a list
# of hundreds within seconds and stay far below what the session store's instances serve at once. The
# export of a measurement bounds itself at `waiting.EXPORT_TIMEOUT`, half of the bound here.
SERVICE_LIMITS = Limits(
    budget=datetime.timedelta(minutes=1), concurrency=8, measurement_timeout=2 * waiting_mod.EXPORT_TIMEOUT
)


class BudgetSpentError(Exception):
    """The budget of a sweep ran out while the list was read."""


@dataclasses.dataclass(frozen=True)
class Report:
    """What one sweep did.

    Attributes:
        listed: How many sessions the session store listed.
        measured: Whether the measurement of the list was recorded.
        started: How many sessions an execution was started for.
        failed: How many sessions' decision or start failed.
        unreached: How many sessions the sweep did not begin within its budget.
    """

    listed: int
    measured: bool
    started: int
    failed: int
    unreached: int

    @property
    def complete(self) -> bool:
        """Whether the sweep measured its list and ran the steps for every listed session."""
        return self.measured and self.failed == 0 and self.unreached == 0


async def run(
    *,
    session_store: session_store_mod.SessionStore,
    wake: Callable[[str], Awaitable[wake_mod.Outcome]],
    gauges: waiting_mod.WaitingGauges,
    clock: Callable[[], datetime.datetime],
    monotonic: Callable[[], float],
    limits: Limits,
) -> Report:
    """Run one sweep.

    Args:
        session_store: Lists the sessions that have work and no live lease.
        wake: Runs the steps of a wake-up for one session id, within a bound of its own.
        gauges: Where the measurement of the list is recorded.
        clock: The time, with a time zone, that a session's wait is measured to.
        monotonic: Seconds on a clock that only moves forward, which the budget is counted on.
        limits: The sweep's bounds.

    Returns:
        What the sweep did. A session whose steps failed, a measurement that was not recorded and a
        budget that ran out during the decisions are reported there and raise nothing.

    Raises:
        session_store_mod.SessionStoreError: The list could not be read, or a page of it broke the
            contract. Nothing was measured and no decision was run.
        BudgetSpentError: The budget ran out while the list was read, with the same result.
    """
    deadline = monotonic() + limits.budget.total_seconds()
    sessions = await _list_waiting(session_store, monotonic=monotonic, deadline=deadline)
    measured = await _record(gauges, sessions, now=clock(), timeout=limits.measurement_timeout)
    outcomes = await _wake_each(sessions, wake, monotonic=monotonic, deadline=deadline, concurrency=limits.concurrency)
    return Report(
        listed=len(sessions),
        measured=measured,
        started=outcomes[wake_mod.Outcome.STARTED],
        failed=outcomes[None],
        unreached=len(sessions) - sum(outcomes.values()),
    )


async def _list_waiting(
    session_store: session_store_mod.SessionStore, *, monotonic: Callable[[], float], deadline: float
) -> list[WaitingSession]:
    sessions: list[WaitingSession] = []
    cursors: set[str] = set()
    after: str | None = None
    while True:
        page = await session_store.list_waiting_sessions(after_session_id=after)
        sessions.extend(page.sessions)
        if not page.more:
            return sessions
        if monotonic() >= deadline:
            raise BudgetSpentError(f'the budget ran out with {len(sessions)} waiting sessions read and more to come')
        # The loop ends only if every page moves the cursor to an id it has not been at. The check
        # compares for equality alone, so it holds whatever order the session store sorts ids in.
        if not page.sessions or page.sessions[-1].session_id in cursors:
            raise session_store_mod.SessionStoreError(
                'ListWaitingSessions announced more sessions on a page that does not read on from the last'
            )
        after = page.sessions[-1].session_id
        cursors.add(after)


async def _record(
    gauges: waiting_mod.WaitingGauges,
    sessions: Sequence[WaitingSession],
    *,
    now: datetime.datetime,
    timeout: datetime.timedelta,
) -> bool:
    try:
        measurement = waiting_mod.measure(sessions, now=now)
        async with asyncio.timeout(timeout.total_seconds()):
            await gauges.record(measurement)
    except Exception:
        # The decisions do not depend on the measurement, so a sweep that cannot measure still restarts
        # what it can. The failure is reported, and the sweep's caller is answered with an error.
        _logger.exception('the sweep did not record what it found waiting')
        return False
    return True


async def _wake_each(
    sessions: Sequence[WaitingSession],
    wake: Callable[[str], Awaitable[wake_mod.Outcome]],
    *,
    monotonic: Callable[[], float],
    deadline: float,
    concurrency: int,
) -> collections.Counter[wake_mod.Outcome | None]:
    """Run `wake` for each session until the deadline, `concurrency` at a time; a failure is counted under `None`."""
    outcomes: collections.Counter[wake_mod.Outcome | None] = collections.Counter()
    remaining = iter(sessions)

    async def work() -> None:
        # Each worker takes the next session from the one iterator, so no session is taken twice.
        while monotonic() < deadline:
            session = next(remaining, None)
            if session is None:
                return
            try:
                outcome = await wake(session.session_id)
            except Exception:
                # One session's failure must not end the sweep for the others. It is counted, and the
                # sweep's caller is answered with an error.
                _logger.exception('the sweep could not run the wake-up of session %.100r', session.session_id)
                outcomes[None] += 1
            else:
                outcomes[outcome] += 1

    async with asyncio.TaskGroup() as group:
        for _ in range(min(concurrency, len(sessions))):
            group.create_task(work())
    unreached = len(sessions) - sum(outcomes.values())
    if unreached:
        _logger.error('the sweep spent its budget with %d waiting sessions not begun', unreached)
    return outcomes
