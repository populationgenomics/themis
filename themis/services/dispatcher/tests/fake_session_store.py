"""Session-store test double: answers the dispatcher's two calls from what a test scripted, and fails any other call.

The adapter the dispatcher runs with is tested against the session store itself (`test_session_store.py`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import override

from themis.rpc import session_store_pb2
from themis.services.dispatcher import session_store


class UnexpectedCallError(AssertionError):
    """The dispatcher made a call that the test did not script."""


class FakeSessionStore(session_store.SessionStore):
    """Answers each call from a script.

    Attributes:
        asked: The session token of each wake decision asked for, in order.
        listed_after: The `after_session_id` of each page asked for, in order.
    """

    def __init__(
        self,
        *,
        decisions: Mapping[str, session_store_pb2.DecideWakeResponse.Decision | Exception] | None = None,
        pages: Sequence[session_store_pb2.ListWaitingSessionsResponse | Exception] = (),
    ) -> None:
        """Script the answers.

        Args:
            decisions: The decision for each session token, or the error that asking for it raises. A
                token outside it is an unexpected call.
            pages: The answer to each request for a page, in order: a page, or the error it raises. A
                request beyond them is an unexpected call.
        """
        self.asked: list[str] = []
        self.listed_after: list[str | None] = []
        self._decisions = dict(decisions or {})
        self._pages = list(pages)

    @override
    async def decide_wake(self, session_token: str) -> session_store_pb2.DecideWakeResponse.Decision:
        self.asked.append(session_token)
        if session_token not in self._decisions:
            raise UnexpectedCallError('a wake decision was asked for a token that the test did not script')
        answer = self._decisions[session_token]
        if isinstance(answer, Exception):
            raise answer
        return answer

    @override
    async def list_waiting_sessions(
        self, *, after_session_id: str | None
    ) -> session_store_pb2.ListWaitingSessionsResponse:
        self.listed_after.append(after_session_id)
        if not self._pages:
            raise UnexpectedCallError(f'a page was asked for that no test scripted, after {after_session_id!r}')
        answer = self._pages.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
