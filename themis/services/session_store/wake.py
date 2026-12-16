"""Whether a session needs a worker: the wake decision, and the list the dispatcher's sweep reads.

`decide` runs inside one write of the session's storage, so two decisions for one session take their
turns. Design: docs/design/session-store.md, "Waking a worker".
"""

from __future__ import annotations

import dataclasses
import datetime

from themis.rpc import session_store_pb2
from themis.services.session_store import lease, storage
from themis.services.session_store import settings as settings_mod

_Decision = session_store_pb2.DecideWakeResponse.Decision


def decision(
    session: storage.SessionRow | None,
    *,
    unread_inbound: bool,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> session_store_pb2.DecideWakeResponse.Decision:
    """What the stored state of a session says about starting a worker for it, with nothing changed."""
    if session is None:
        return _Decision.DECISION_NO_WORK
    if lease.is_live(session, now):
        return _Decision.DECISION_LEASE_LIVE
    if not lease.has_work(session, now, unread_inbound=unread_inbound):
        return _Decision.DECISION_NO_WORK
    if session.start_answered_at is not None and now - session.start_answered_at < settings.start_allowance:
        return _Decision.DECISION_START_PENDING
    if session.starts_without_progress >= settings.start_limit:
        return _Decision.DECISION_START_LIMIT_REACHED
    return _Decision.DECISION_START


def decide(
    tx: storage.Transaction, *, now: datetime.datetime, settings: settings_mod.Settings
) -> session_store_pb2.DecideWakeResponse:
    """Decide whether to start a worker for the session, and count a start that is answered."""
    session = tx.session()
    decided = decision(session, unread_inbound=tx.has_unread_inbound(), now=now, settings=settings)
    if session is not None and decided == _Decision.DECISION_START:
        tx.update_session(
            dataclasses.replace(
                session, starts_without_progress=session.starts_without_progress + 1, start_answered_at=now
            )
        )
    return session_store_pb2.DecideWakeResponse(decision=decided)


async def list_waiting(
    store: storage.Storage,
    request: session_store_pb2.ListWaitingSessionsRequest,
    *,
    now: datetime.datetime,
    settings: settings_mod.Settings,
) -> session_store_pb2.ListWaitingSessionsResponse:
    """One page of the sessions that have work and no live lease."""
    after = request.after_session_id if request.HasField('after_session_id') else None
    page = settings.waiting_sessions_page
    waiting = await store.waiting_sessions(now, after_session_id=after, limit=page + 1)
    response = session_store_pb2.ListWaitingSessionsResponse(more=len(waiting) > page)
    for session in waiting[:page]:
        response.sessions.add(session_id=session.session_id, waiting_since=lease.timestamp(session.waiting_since))
    return response
