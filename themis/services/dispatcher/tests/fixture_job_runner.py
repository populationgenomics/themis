"""Job-runner test double: records the spawns requested, for the dispatcher's route tests.

Kept out of ``job_runner`` so the production module ships no test-only code.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from typing import override

from themis.services.dispatcher import job_runner


class SpawnRefusedError(Exception):
    """The double was told to fail the spawn for this session."""


class FixtureJobRunner(job_runner.JobRunner):
    """Records the spawns requested, and fails or never answers the ones a test names.

    Attributes:
        spawns: The session id and the session token of each spawn that was taken, in order.
        requested: The session id of every spawn that was asked for, taken or not, in order.
    """

    def __init__(
        self,
        *,
        failing_for: Collection[str] = (),
        hanging_for: Collection[str] = (),
        unavailable_for: Collection[str] = (),
        unavailable_once_for: Collection[str] = (),
    ) -> None:
        """Take every spawn but those for the session ids named.

        Args:
            failing_for: The session ids whose spawn raises a failure that no repeat cures.
            hanging_for: The session ids whose spawn never returns.
            unavailable_for: The session ids whose every spawn is refused for now, as the platform
                refuses one with 429 or a 5xx.
            unavailable_once_for: The session ids whose first spawn is refused for now and whose later
                spawns are taken.
        """
        self.spawns: list[tuple[str, str]] = []
        self.requested: list[str] = []
        self._failing_for = frozenset(failing_for)
        self._hanging_for = frozenset(hanging_for)
        self._unavailable_for = frozenset(unavailable_for)
        self._unavailable_once_for = set(unavailable_once_for)

    @override
    async def spawn(self, request: job_runner.SpawnRequest) -> None:
        self.requested.append(request.session_id)
        if request.session_id in self._unavailable_for:
            raise job_runner.SpawnUnavailableError(request.session_id)
        if request.session_id in self._unavailable_once_for:
            self._unavailable_once_for.remove(request.session_id)
            raise job_runner.SpawnUnavailableError(request.session_id)
        if request.session_id in self._failing_for:
            raise SpawnRefusedError(request.session_id)
        if request.session_id in self._hanging_for:
            await asyncio.Event().wait()
        self.spawns.append((request.session_id, request.session_token))
