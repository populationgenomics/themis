"""The dispatcher's two routes, and the status each request is answered with.

`POST /wake` is a wake-up: a Cloud Tasks task whose body is a `WakeUp` message, enqueued by the session
store. `POST /sweep` is the sweep, called by a Cloud Scheduler job. Both lead to the steps in `wake.py`
(docs/design/sandbox-worker.md, "The dispatcher's wake route").

Cloud Run's IAM check admits the queue's invoker account and the scheduler's account before a request
reaches the container, so there is no check of the caller here.

Cloud Tasks reads the status of a wake-up as its retry signal: any 2xx ends the task, and any other
status has it delivered again after the queue's backoff. So a wake-up is answered

- 201 when an execution was started,
- 204 when the session store decided that nothing is to be started,
- 200 when the wake-up was dropped: its body is not a `WakeUp` that names a session id, which no later
  delivery could change. The drop is logged as an error.
- 500 when the token could not be derived, the decision could not be had or the execution could not be
  requested, and 504 when a step ran out of its time. A later delivery can succeed. A wake-up for a
  session that is gone ends with 500 too, until the queue gives the task up: the session store answers it
  as it answers a caller it does not admit (`session_store.py`), and a wake-up is dropped only for what is
  known to be final.

A sweep is answered 200 when it measured the list and ran the steps for every listed session, and 500
when any part of that failed, so that the scheduler's record shows a sweep that did not do all of its work.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import functools
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

from aiohttp import web
from google.protobuf import message

from themis.clients.auth import derive as derive_mod
from themis.rpc import session_store_pb2
from themis.services.dispatcher import job_runner as job_runner_mod
from themis.services.dispatcher import session_store as session_store_mod
from themis.services.dispatcher import sweep as sweep_mod
from themis.services.dispatcher import waiting as waiting_mod
from themis.services.dispatcher import wake as wake_mod

# The routes and the media type of a wake-up's body, as the session store's queue writes them
# (`themis/services/session_store/cloud_tasks.py`).
WAKE_PATH = '/wake'
SWEEP_PATH = '/sweep'
WAKE_UP_MEDIA_TYPE = 'application/x-protobuf'

# The largest request body a route reads. A `WakeUp` holds one session id, which is at most 250 bytes.
MAX_BODY_BYTES = 4096

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Dispatcher:
    """What the routes work through.

    Attributes:
        session_store: Decides whether a session needs a worker, and lists the sessions that wait.
        deriver: Derives a session's token from its id.
        job_runner: Starts an execution of the sandbox job.
        gauges: Where a sweep records what it found waiting.
        clock: The time, with a time zone, that a session's wait is measured to.
        monotonic: Seconds on a clock that only moves forward, which a sweep's budget is counted on.
        wake_timeouts: How long the steps for one session may take.
        sweep_limits: The bounds of one sweep.
    """

    session_store: session_store_mod.SessionStore
    deriver: derive_mod.SessionTokenDeriver
    job_runner: job_runner_mod.JobRunner
    gauges: waiting_mod.WaitingGauges
    clock: Callable[[], datetime.datetime]
    monotonic: Callable[[], float]
    wake_timeouts: wake_mod.Timeouts
    sweep_limits: sweep_mod.Limits


async def wake_up(dispatcher: Dispatcher, request: web.Request) -> web.Response:
    """Answer a wake-up; the module docstring lists the statuses."""
    session_id = await _session_id(request)
    if session_id is None:
        return web.Response(status=200, text='dropped: the body is not a WakeUp that names a session id')
    try:
        outcome = await _wake(dispatcher, session_id)
    except Exception as e:
        # Whatever failed, the task is delivered again. The log names the session, and its traceback the
        # step: after a failed start the next delivery is told that a start is pending.
        _logger.exception('the wake-up of session %r failed', session_id)
        return web.Response(status=504 if isinstance(e, TimeoutError) else 500)
    if outcome is wake_mod.Outcome.STARTED:
        return web.Response(status=201, text='started an execution')
    return web.Response(status=204)


async def sweep(dispatcher: Dispatcher, _request: web.Request) -> web.Response:
    """Answer a sweep; the module docstring lists the statuses."""
    report = await sweep_mod.run(
        session_store=dispatcher.session_store,
        wake=functools.partial(_wake, dispatcher),
        gauges=dispatcher.gauges,
        clock=dispatcher.clock,
        monotonic=dispatcher.monotonic,
        limits=dispatcher.sweep_limits,
    )
    summary = (
        f'waiting={report.listed} started={report.started} failed={report.failed} '
        f'unreached={report.unreached} measured={str(report.measured).lower()}'
    )
    if not report.complete:
        _logger.error('the sweep did not do all of its work: %s', summary)
        return web.Response(status=500, text=summary)
    _logger.info('sweep: %s', summary)
    return web.Response(status=200, text=summary)


def _wake(dispatcher: Dispatcher, session_id: str) -> Awaitable[wake_mod.Outcome]:
    return wake_mod.wake(
        session_id,
        session_store=dispatcher.session_store,
        deriver=dispatcher.deriver,
        job_runner=dispatcher.job_runner,
        timeouts=dispatcher.wake_timeouts,
    )


async def _session_id(request: web.Request) -> str | None:
    """The session id a wake-up names, or `None` for a request that is no wake-up; the reason is logged."""
    if request.content_type != WAKE_UP_MEDIA_TYPE:
        _logger.error('a wake-up arrived with the media type %.100r', request.content_type)
        return None
    try:
        body = await request.read()
    except web.HTTPRequestEntityTooLarge:
        _logger.error('a wake-up arrived with a body of more than %d bytes', MAX_BODY_BYTES)
        return None
    try:
        return wake_mod.require_session_id(session_store_pb2.WakeUp.FromString(body).session_id)
    except (message.DecodeError, wake_mod.InvalidSessionIdError):
        _logger.error('a wake-up arrived whose body is not a WakeUp that names a session id')
        return None


def build_app(dispatcher: Callable[[], contextlib.AbstractAsyncContextManager[Dispatcher]]) -> web.Application:
    """The dispatcher's HTTP application.

    Args:
        dispatcher: Opens what the routes work through when the application starts, and closes it when
            the application stops.
    """
    key = web.AppKey('dispatcher', Dispatcher)

    async def opened(app: web.Application) -> AsyncIterator[None]:
        async with dispatcher() as opened_dispatcher:
            app[key] = opened_dispatcher
            yield

    async def healthz(_request: web.Request) -> web.Response:
        return web.Response(text='ok')

    async def handle_wake_up(request: web.Request) -> web.Response:
        return await wake_up(request.app[key], request)

    async def handle_sweep(request: web.Request) -> web.Response:
        return await sweep(request.app[key], request)

    app = web.Application(client_max_size=MAX_BODY_BYTES)
    app.cleanup_ctx.append(opened)
    app.router.add_get('/healthz', healthz)
    app.router.add_post(WAKE_PATH, handle_wake_up)
    app.router.add_post(SWEEP_PATH, handle_sweep)
    return app
