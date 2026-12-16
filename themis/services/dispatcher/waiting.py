"""The measurement the sweep records: how many sessions have work and no live lease, and how long the oldest has waited.

The deployment's alerts on an Analysis that waits too long for a worker and on a sweep that reports nothing
read these two gauges (docs/design/session-store.md, "What happens when a step fails"), by the names in
`themis/telemetry/operational_names.py`. Every sweep writes both, and writes zero for each when no session
waits, so a sweep that has stopped shows as a series without new points.

The dispatcher's CPU is allocated only while it handles a request, so a meter provider that exports on a
timer would export when the next request happens to arrive. `TelemetryWaitingGauges` exports inside the
sweep's request instead, and a sweep learns whether its measurement was accepted.
"""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import datetime
from collections.abc import Sequence
from typing import override

from opentelemetry import metrics

from themis.rpc import session_store_pb2
from themis.telemetry import metrics as telemetry_metrics
from themis.telemetry import operational_names

# How long the export of one measurement may take.
EXPORT_TIMEOUT = datetime.timedelta(seconds=10)


@dataclasses.dataclass(frozen=True)
class Waiting:
    """What one sweep found waiting.

    Attributes:
        sessions: How many sessions have work and no live lease.
        oldest_wait: How long the one that has waited longest has been in that state; zero when none waits.
    """

    sessions: int
    oldest_wait: datetime.timedelta


def measure(
    sessions: Sequence[session_store_pb2.ListWaitingSessionsResponse.WaitingSession], *, now: datetime.datetime
) -> Waiting:
    """The measurement of a sweep's whole list, read at `now`.

    Raises:
        ValueError: A listed session states no time since which it has waited.
    """
    if not sessions:
        return Waiting(sessions=0, oldest_wait=datetime.timedelta(0))
    if not all(session.HasField('waiting_since') for session in sessions):
        raise ValueError('ListWaitingSessions listed a session without the time since which it has waited')
    earliest = min(session.waiting_since.ToDatetime(tzinfo=datetime.UTC) for session in sessions)
    # The two times come from two clocks, so the earliest can lie a moment ahead of `now`.
    return Waiting(sessions=len(sessions), oldest_wait=max(now - earliest, datetime.timedelta(0)))


class NotExportedError(Exception):
    """A measurement was not accepted by where it is exported to."""


class WaitingGauges(abc.ABC):
    """Where a sweep's measurement goes."""

    @abc.abstractmethod
    async def record(self, measurement: Waiting) -> None:
        """Record the measurement and export it.

        Raises:
            NotExportedError: The export was not accepted.
        """


class TelemetryWaitingGauges(WaitingGauges):
    """The two gauges on one meter, exported through the provider's reader at every record."""

    def __init__(self, meter: metrics.Meter, reader: telemetry_metrics.OneShotReader) -> None:
        """Create the gauges on `meter`.

        Args:
            meter: A meter of the provider that `reader` collects.
            reader: Exports what the gauges were set to.
        """
        self._reader = reader
        self._exporting = asyncio.Lock()
        self._sessions = meter.create_gauge(
            operational_names.SESSIONS_WAITING,
            description='Sessions that have work and no live lease, as of the latest sweep.',
        )
        self._oldest_wait = meter.create_gauge(
            operational_names.SESSIONS_OLDEST_WAIT_SECONDS,
            description='How long the longest-waiting session has had work and no live lease; 0 when none waits.',
        )

    @override
    async def record(self, measurement: Waiting) -> None:
        # One at a time: a flush collects what every `set` before it left, so two sweeps that overlap
        # would otherwise export one measurement and find nothing to export for the other.
        async with self._exporting:
            self._sessions.set(measurement.sessions)
            self._oldest_wait.set(measurement.oldest_wait.total_seconds())
            try:
                # The export blocks on the Telemetry API, so it runs off the event loop.
                await asyncio.to_thread(self._reader.flush, timeout=EXPORT_TIMEOUT)
            except telemetry_metrics.ExportError as e:
                raise NotExportedError(str(e)) from e
