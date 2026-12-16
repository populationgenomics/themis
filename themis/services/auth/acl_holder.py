"""The auth service's one copy of the ACL: loaded at start, read again inside requests, and refused once stale.

The holder loads the ACL when the service starts and refuses to start without a valid version. The
service has no CPU between requests, so nothing reads the ACL on a timer: :meth:`AclHolder.current`
reads the latest version first whenever the latest read of the source started more than
``REFRESH_AFTER_SECONDS`` ago. A version that validates is swapped in whole, so both rpcs answer from one
consistent copy. A version that cannot be read or does not validate leaves the last good copy in force
and is logged at ERROR as ``acl rejected: <reason>``, which names the rule it broke. One read runs at a
time, and a call that needs one while it runs waits for it. Every attempt sets
``themis_auth_acl_attempt_timestamp_seconds`` to the time it ended, labelled with its outcome, so the
alert can tell whether the latest attempt on any instance was refused, and an instance that scales to
zero leaves its last outcome behind. The one attempt that sets nothing is a read that failed after it
stood still on an instance without CPU: it is logged at WARNING and read again by the next decision.
Once the last good copy is older than the staleness limit, :meth:`AclHolder.current` raises
:class:`StaleAclError` until a valid version loads.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from opentelemetry import metrics

from themis.services.auth import acl
from themis.telemetry import operational_names

_logger = logging.getLogger(__name__)

# How long ago the latest read of the source may have started before an access decision reads it again first.
REFRESH_AFTER_SECONDS = 60
# A read that fails this much later than a read can take stood still, on an instance that had no CPU for a time.
_STANDSTILL_MARGIN_SECONDS = 1
# Every rejection's log line starts with this.
REJECTED = 'acl rejected:'

ReadAcl = Callable[[], Awaitable[bytes]]
# Seconds on a monotonic scale; `time.monotonic` in the service.
Clock = Callable[[], float]


class StaleAclError(Exception):
    """The last good copy of the ACL is older than the staleness limit."""


class _RejectedError(Exception):
    """A version of the ACL could not be read or did not validate; the message says which and why."""

    def __init__(self, outcome: operational_names.AclLoadOutcome, reason: str) -> None:
        super().__init__(reason)
        self.outcome = outcome


class LoadOutcomes:
    """The `themis_auth_acl_attempt_timestamp_seconds` gauge over one meter: when each outcome last happened."""

    def __init__(self, meter: metrics.Meter, *, clock: Callable[[], float] = time.time) -> None:
        """Create the gauge on `meter`.

        Args:
            meter: The meter the gauge is created on.
            clock: Returns the Unix time an outcome is set to; the system clock outside tests. Instances compare
                their outcomes by it, so it is wall time, never the holder's monotonic clock.
        """
        self._clock = clock
        self._gauge = meter.create_gauge(
            operational_names.ACL_ATTEMPT,
            description='Unix time of the latest attempt to load the ACL, by outcome: loaded, or why it was refused.',
        )

    def record(self, outcome: operational_names.AclLoadOutcome) -> None:
        """Set `outcome`'s series to now."""
        self._gauge.set(self._clock(), {operational_names.OUTCOME_LABEL: outcome.value})


class AclHolder:
    """The current snapshot of the ACL, when it last validated and when the source was last read.

    Build one with :meth:`load`.
    """

    def __init__(
        self,
        read: ReadAcl,
        loaded: tuple[acl.Snapshot, float],
        *,
        read_timeout_seconds: float,
        refresh_after_seconds: float,
        staleness_limit_seconds: float,
        clock: Clock,
        outcomes: LoadOutcomes,
    ) -> None:
        if read_timeout_seconds >= refresh_after_seconds:
            # A read that long would end overdue, and a decision would read again without end.
            raise ValueError(
                f'a read may take {read_timeout_seconds:g} s, which is not under the refresh limit of '
                f'{refresh_after_seconds:g} s'
            )
        self._read = read
        self._read_timeout_seconds = read_timeout_seconds
        self._outcomes = outcomes
        # One attribute, so a swap replaces the snapshot and its load time together.
        self._loaded = loaded
        # When the latest read that counts as a check had started: any but one that failed after standing still.
        self._checked_at = loaded[1]
        self._refresh_after_seconds = refresh_after_seconds
        self._staleness_limit_seconds = staleness_limit_seconds
        self._clock = clock
        # The read in flight. A task of its own: the calls that wait for it may be cancelled one by one.
        self._reading: asyncio.Task[None] | None = None

    @classmethod
    async def load(
        cls,
        read: ReadAcl,
        *,
        read_timeout_seconds: float,
        refresh_after_seconds: float,
        staleness_limit_seconds: float,
        clock: Clock,
        outcomes: LoadOutcomes,
    ) -> AclHolder:
        """Read and validate the first version, or refuse to start.

        Args:
            read: Reads the current version of the ACL.
            read_timeout_seconds: How long one read may take before it is abandoned as failed.
            refresh_after_seconds: How long ago the latest read of the source may have started before
                :meth:`current` reads it again first.
            staleness_limit_seconds: How long the last good copy is answered from once versions stop
                validating or being readable.
            clock: The time source the copy's age and the age of the last check are measured on.
            outcomes: Where the outcome of each attempt is recorded.

        Raises:
            SystemExit: The first version cannot be read or does not validate; the message names why.
        """
        try:
            started = clock()
            snapshot = await _validated(read, read_timeout_seconds)
        except _RejectedError as e:
            _report_rejection(e, outcomes)
            raise SystemExit(f'{REJECTED} {e}') from e
        outcomes.record(operational_names.AclLoadOutcome.LOADED)
        return cls(
            read,
            (snapshot, started),
            read_timeout_seconds=read_timeout_seconds,
            refresh_after_seconds=refresh_after_seconds,
            staleness_limit_seconds=staleness_limit_seconds,
            clock=clock,
            outcomes=outcomes,
        )

    async def current(self) -> acl.Snapshot:
        """The snapshot to answer an access decision from.

        If the latest read of the source started longer ago than the refresh limit, the call reads the
        latest version first, or waits for the read in flight, and answers from what that read left in force.
        Where the read it waited for had itself started longer ago than the limit, the call reads once more,
        in one read with the other calls that waited, and answers from that read.
        A copy past the staleness limit is read anew by every call, however recent the last failed read.

        Raises:
            StaleAclError: The last good copy is older than the staleness limit.
        """
        if self._stale() and not self._overdue():
            await self._refresh()
        # Up to two reads: the one in flight when the call arrived may have stood still, on an instance that then
        # got no CPU, and the call follows it with one of its own.
        for _ in range(2):
            if not self._overdue():
                break
            await self._refresh()
        snapshot, loaded_at = self._loaded
        if self._stale():
            raise StaleAclError(
                f'the last valid ACL loaded {self._clock() - loaded_at:.0f} s ago, past the '
                f'{self._staleness_limit_seconds:g} s staleness limit'
            )
        return snapshot

    async def _refresh(self) -> None:
        """Read and validate the current version; swap it in, or keep the last good copy and log why not.

        One read runs at a time: a call that arrives while a read is in flight waits for that read and starts
        none of its own. A caller that is cancelled while it waits leaves the read to the others.
        """
        if self._reading is None:
            self._reading = asyncio.create_task(self._read_once())
        await asyncio.shield(self._reading)

    def _overdue(self) -> bool:
        return self._clock() - self._checked_at > self._refresh_after_seconds

    def _stale(self) -> bool:
        return self._clock() - self._loaded[1] > self._staleness_limit_seconds

    async def _read_once(self) -> None:
        """One read. The copy and the check are dated from its start: what it read is no newer.

        A read that fails after standing still says nothing about the source, so it dates no check, is
        reported as no rejection, and the decision that waited for it reads again.
        """
        started = self._clock()
        try:
            try:
                snapshot = await _validated(self._read, self._read_timeout_seconds)
            except _RejectedError as e:
                if self._clock() - started > self._read_timeout_seconds + _STANDSTILL_MARGIN_SECONDS:
                    _logger.warning('a read of the ACL failed after standing still and counts as no check: %s', e)
                    return
                _report_rejection(e, self._outcomes)
            else:
                self._outcomes.record(operational_names.AclLoadOutcome.LOADED)
                self._loaded = (snapshot, started)
            self._checked_at = started
        finally:
            self._reading = None


async def _validated(read: ReadAcl, timeout_seconds: float) -> acl.Snapshot:
    """The validated version ``read`` returns within ``timeout_seconds``.

    Raises:
        _RejectedError: It could not be read in time or did not validate.
    """
    try:
        raw = await asyncio.wait_for(read(), timeout_seconds)
    except TimeoutError as e:
        raise _RejectedError(
            operational_names.AclLoadOutcome.TIMEOUT, f'no read finished within {timeout_seconds:g} s'
        ) from e
    except Exception as e:  # whatever the source raises: the last good copy has to outlive any read failure
        raise _RejectedError(operational_names.AclLoadOutcome.UNREADABLE, f'it could not be read: {e}') from e
    try:
        return acl.parse(raw)
    except acl.AclError as e:
        raise _RejectedError(operational_names.AclLoadOutcome.INVALID, str(e)) from e


def _report_rejection(rejection: _RejectedError, outcomes: LoadOutcomes) -> None:
    """Record why a version was refused and log it at ERROR, with the source's traceback where the read raised."""
    outcomes.record(rejection.outcome)
    unreadable = rejection.outcome is operational_names.AclLoadOutcome.UNREADABLE
    _logger.error('%s %s', REJECTED, rejection, exc_info=rejection.__cause__ if unreadable else None)
