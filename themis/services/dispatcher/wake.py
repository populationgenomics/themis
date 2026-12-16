"""The steps of a wake-up for one session: derive its token, ask for the decision, start an execution on "start".

Both routes run these steps, a wake-up for the session it names and the sweep for each session of its
list, so the two cannot come to different decisions about one Analysis. The decision is the session
store's. The dispatcher holds no copy of the rules and starts an execution for no answer but "start"
(docs/design/sandbox-worker.md, "The dispatcher's wake route").

One step is repeated after a failure: the request for the execution, when the platform refused it for
now. The session store has counted the start by then, so a later delivery would be told that a start is
pending and would start nothing. For every other failure the caller answers its own caller with an error,
and a later delivery or the next sweep runs the steps again.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import enum
import logging
import re

from themis.clients.auth import derive as derive_mod
from themis.services.dispatcher import job_runner as job_runner_mod
from themis.services.dispatcher import session_store as session_store_mod

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Timeouts:
    """How long the steps for one session may take.

    The request for the execution has a bound of its own, so that a slow derivation or decision cannot
    leave it less: the session store has counted the start by then, and a start that is cut is a start
    spent.

    Attributes:
        decision: The derivation of the token and the wake decision, together.
        start: The request for the execution, with its repeats and the waits between them.
        start_retry_waits: The wait before each repeat of a request that the platform refused for now.
            A request is repeated once per wait, and no more.
    """

    decision: datetime.timedelta
    start: datetime.timedelta
    start_retry_waits: tuple[datetime.timedelta, ...]

    @property
    def total(self) -> datetime.timedelta:
        """The longest the steps for one session take."""
        return self.decision + self.start


# The decision's call is itself given `session_store.CALL_TIMEOUT`, and the Cloud Run Admin API answers a
# `:run` within seconds. The waits add up to half of the start's time, so five requests share the other half.
SERVICE_TIMEOUTS = Timeouts(
    decision=datetime.timedelta(seconds=30),
    start=datetime.timedelta(seconds=30),
    start_retry_waits=tuple(datetime.timedelta(seconds=seconds) for seconds in (1, 2, 4, 8)),
)

# What git refuses in one component of a ref name (refs.c, check_refname_component), and `/`, which
# would make the id several components.
_ILLEGAL_IN_REF_COMPONENT = re.compile(r'(\.\.)|([/:?\[\\^~\s*])|(@\{)|([\x00-\x1f\x7f])', re.ASCII)
# git writes `<name>.lock` beside a ref, and a file name holds 255 bytes.
_MAX_SESSION_ID_BYTES = 255 - len('.lock')

_NOTHING_TO_START = frozenset(
    {
        session_store_mod.Decision.DECISION_LEASE_LIVE,
        session_store_mod.Decision.DECISION_NO_WORK,
        session_store_mod.Decision.DECISION_START_LIMIT_REACHED,
        session_store_mod.Decision.DECISION_START_PENDING,
    }
)


class Outcome(enum.Enum):
    """What a wake-up led to."""

    STARTED = 'started an execution'
    NOTHING_TO_START = 'nothing to start'


class InvalidSessionIdError(ValueError):
    """A session id is not one component of a git ref name."""


def require_session_id(session_id: str) -> str:
    """Return `session_id` if it is a session id the dispatcher acts on.

    A session id is one component of a git ref name: the worker keeps refs under it. An id that is not
    one names no session, so no token is derived for it and no execution is handed it.

    Raises:
        InvalidSessionIdError: `session_id` is empty, is longer than a ref's file name allows, or holds
            what git refuses in a component of a ref name. The message repeats no part of the id.
    """
    valid = (
        session_id
        and session_id != '@'
        and len(session_id.encode()) <= _MAX_SESSION_ID_BYTES
        and not _ILLEGAL_IN_REF_COMPONENT.search(session_id)
        and not session_id.startswith('.')
        and not session_id.endswith(('.', '.lock'))
    )
    if not valid:
        raise InvalidSessionIdError('the session id is not one component of a git ref name')
    return session_id


async def wake(
    session_id: str,
    *,
    session_store: session_store_mod.SessionStore,
    deriver: derive_mod.SessionTokenDeriver,
    job_runner: job_runner_mod.JobRunner,
    timeouts: Timeouts,
) -> Outcome:
    """Run the wake decision for one session, and start one execution of the sandbox job if it says so.

    Args:
        session_id: The session id of an Analysis row, from a wake-up or from the sweep's list.
        session_store: Decides whether the session needs a worker.
        deriver: Derives the session's token from its id.
        job_runner: Starts the execution, which is handed the session's id and token.
        timeouts: How long the steps may take.

    Returns:
        `STARTED` once the execution was requested, `NOTHING_TO_START` for every decision but "start".

    Raises:
        InvalidSessionIdError: `session_id` is not a session id. Nothing was derived or asked.
        session_store_mod.SessionStoreError: The decision could not be had, or was none this dispatcher
            knows.
        TimeoutError: A step ran out of its time.
        job_runner_mod.SpawnUnavailableError: The platform refused the request for the execution and
            every repeat of it. The session store has already counted the start.
        Exception: Whatever the deriver or the job runner raised. When the job runner fails, the session
            store has already counted the start.
    """
    require_session_id(session_id)
    async with asyncio.timeout(timeouts.decision.total_seconds()):
        session_token = await deriver(session_id)
        decision = await session_store.decide_wake(session_token)
    if decision in _NOTHING_TO_START:
        # `%r`: git admits characters in a ref component that would break a log line.
        _logger.info('session %r: nothing to start (%s)', session_id, session_store_mod.Decision.Name(decision))
        return Outcome.NOTHING_TO_START
    if decision != session_store_mod.Decision.DECISION_START:
        raise session_store_mod.SessionStoreError(
            f'DecideWake answered a decision this dispatcher does not know: {decision}'
        )
    request = job_runner_mod.SpawnRequest(session_id=session_id, session_token=session_token)
    async with asyncio.timeout(timeouts.start.total_seconds()):
        await _spawn(job_runner, request, retry_waits=timeouts.start_retry_waits)
    _logger.info('session %r: started an execution', session_id)
    return Outcome.STARTED


async def _spawn(
    job_runner: job_runner_mod.JobRunner,
    request: job_runner_mod.SpawnRequest,
    *,
    retry_waits: tuple[datetime.timedelta, ...],
) -> None:
    """Request the execution, and again after each wait while the platform refuses it for now."""
    for wait in retry_waits:
        try:
            await job_runner.spawn(request)
        except job_runner_mod.SpawnUnavailableError as e:
            _logger.warning(
                'session %r: the request for an execution was refused for now, and is repeated in %.0f s: %s',
                request.session_id,
                wait.total_seconds(),
                e,
            )
            await asyncio.sleep(wait.total_seconds())
        else:
            return
    await job_runner.spawn(request)
