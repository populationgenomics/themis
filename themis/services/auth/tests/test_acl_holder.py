"""The one copy of the ACL: refused at start when invalid, swapped whole, kept on failure, refused once stale.

It is read again before an access decision whose last read is overdue, one read at a time. Also: every attempt to load
a version records when it ended and how, for the alert to compare across instances.
"""

from __future__ import annotations

import asyncio
import logging
from typing import override

import pytest
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics import export as metrics_export

from themis.services.auth import acl, acl_holder
from themis.services.auth.tests import harness
from themis.telemetry import operational_names
from themis.testing import in_memory_metrics

_LIMIT = harness.STALENESS_LIMIT_SECONDS
_REFRESH_AFTER = harness.REFRESH_AFTER_SECONDS
_REJECTED = 'acl rejected: '


def _without_project(project_id: str) -> bytes:
    projects = {pid: entry for pid, entry in harness.ACL['projects'].items() if pid != project_id}  # pyright: ignore[reportAttributeAccessIssue]
    return harness.acl_version({**harness.ACL, 'projects': projects})


async def _load(
    backend: harness.Backend, clock: harness.Clock, outcomes: acl_holder.LoadOutcomes | None = None
) -> acl_holder.AclHolder:
    return await acl_holder.AclHolder.load(
        backend.read_acl,
        read_timeout_seconds=harness.READ_TIMEOUT_SECONDS,
        refresh_after_seconds=_REFRESH_AFTER,
        staleness_limit_seconds=_LIMIT,
        clock=clock,
        outcomes=harness.unrecorded() if outcomes is None else outcomes,
    )


class _WallClock:
    """A Unix-time source a test advances by hand, apart from the holder's monotonic clock."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _recorded() -> tuple[acl_holder.LoadOutcomes, _WallClock, metrics_export.InMemoryMetricReader]:
    reader = metrics_export.InMemoryMetricReader()
    meter = sdk_metrics.MeterProvider(metric_readers=[reader]).get_meter('themis-test')
    wall = _WallClock()
    return acl_holder.LoadOutcomes(meter, clock=wall), wall, reader


def _outcomes(reader: metrics_export.InMemoryMetricReader) -> dict[str, int | float]:
    """When each outcome last happened, by outcome."""
    series = in_memory_metrics.collected(reader)[operational_names.ACL_ATTEMPT]
    return {dict(labels)[operational_names.OUTCOME_LABEL]: value for labels, value in series.items()}


def _rejections(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith(_REJECTED)]


@pytest.mark.parametrize(
    'content',
    [pytest.param(b'{"format": 2}', id='invalid'), pytest.param(OSError('secret unreachable'), id='unreadable')],
)
def test_the_service_refuses_to_start_without_a_valid_acl(
    content: bytes | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    backend = harness.Backend({}, b'')
    backend.acl = content
    with pytest.raises(SystemExit, match=_REJECTED):
        asyncio.run(_load(backend, harness.Clock()))
    assert [r.levelno for r in _rejections(caplog)] == [logging.ERROR]


def test_a_clean_load_records_when_it_loaded() -> None:
    outcomes, wall, reader = _recorded()
    asyncio.run(_load(harness.Backend({}, harness.acl_version()), harness.Clock(), outcomes))
    assert _outcomes(reader) == {operational_names.AclLoadOutcome.LOADED.value: wall.now}


def test_a_version_refused_at_start_records_why_before_the_service_exits() -> None:
    outcomes, wall, reader = _recorded()
    backend = harness.Backend({}, b'{"format": 2}')
    with pytest.raises(SystemExit):
        asyncio.run(_load(backend, harness.Clock(), outcomes))
    assert _outcomes(reader) == {operational_names.AclLoadOutcome.INVALID.value: wall.now}


def test_a_later_clean_load_is_newer_than_the_refusal_before_it() -> None:
    # The alert holds while a refusal is newer than every clean load; a later clean load is what closes it.
    outcomes, wall, reader = _recorded()

    async def run() -> None:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock, outcomes)
        backend.acl = OSError('secret unreachable')
        wall.now += 60
        clock.advance(_REFRESH_AFTER + 1)
        await holder.current()
        refused = _outcomes(reader)
        assert (
            refused[operational_names.AclLoadOutcome.UNREADABLE.value]
            > refused[operational_names.AclLoadOutcome.LOADED.value]
        )
        backend.acl = harness.acl_version()
        wall.now += 60
        clock.advance(_REFRESH_AFTER + 1)
        await holder.current()

    asyncio.run(run())
    loaded = _outcomes(reader)
    assert (
        loaded[operational_names.AclLoadOutcome.LOADED.value]
        > loaded[operational_names.AclLoadOutcome.UNREADABLE.value]
    )


@pytest.mark.parametrize(
    ('content', 'reason'),
    [
        pytest.param(
            _without_project('asd').replace(b'"format": 1', b'"format": 9'),
            operational_names.AclLoadOutcome.INVALID,
            id='invalid',
        ),
        pytest.param(OSError('secret unreachable'), operational_names.AclLoadOutcome.UNREADABLE, id='unreadable'),
        pytest.param(b'[' * 100_000, operational_names.AclLoadOutcome.INVALID, id='undecodable'),
    ],
)
def test_a_failed_version_keeps_the_last_good_copy_and_is_recorded_and_logged(
    content: bytes | Exception, reason: operational_names.AclLoadOutcome, caplog: pytest.LogCaptureFixture
) -> None:
    outcomes, wall, reader = _recorded()

    async def run() -> acl.Snapshot:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock, outcomes)
        backend.acl = content
        wall.now += 60
        clock.advance(_REFRESH_AFTER + 1)
        return await holder.current()

    assert set(asyncio.run(run()).projects) == {'asd', 'epi'}
    assert [r.levelno for r in _rejections(caplog)] == [logging.ERROR]
    assert _outcomes(reader)[reason.value] == wall.now


def test_the_last_good_copy_serves_until_the_limit_is_passed() -> None:
    async def run() -> None:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = OSError('secret unreachable')

        clock.advance(_LIMIT)
        assert (await holder.current()).projects, 'at the limit, the stale copy still answers'

        clock.advance(1)
        with pytest.raises(acl_holder.StaleAclError):
            await holder.current()

    asyncio.run(run())


def test_a_copy_past_the_limit_is_read_anew_by_the_next_decision_however_recent_the_failed_read() -> None:
    # A copy can pass the limit on an instance that nothing asked for a long time. One failed read then leaves
    # nothing to answer from, so the next decision tries again at once, where a good copy would wait out the minute.
    async def run() -> set[str]:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = OSError('secret unreachable')
        clock.advance(_LIMIT + 1)
        with pytest.raises(acl_holder.StaleAclError):
            await holder.current()
        backend.acl = _without_project('epi')
        return set((await holder.current()).projects)

    assert asyncio.run(run()) == {'asd'}


def test_a_read_of_an_unchanged_valid_version_renews_the_copy() -> None:
    async def run() -> None:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock)
        clock.advance(_LIMIT)
        await holder.current()
        backend.acl = OSError('secret unreachable')
        clock.advance(_LIMIT)
        await holder.current()

    asyncio.run(run())


def test_a_decision_reads_the_latest_version_first_once_the_last_check_is_overdue() -> None:
    async def run() -> list[set[str]]:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = _without_project('epi')
        clock.advance(_REFRESH_AFTER)
        at_the_limit = set((await holder.current()).projects)
        clock.advance(1)
        return [at_the_limit, set((await holder.current()).projects)]

    assert asyncio.run(run()) == [{'asd', 'epi'}, {'asd'}]


def test_a_failed_read_counts_as_a_check_so_the_next_read_waits_for_the_refresh_limit_again() -> None:
    async def run() -> list[set[str]]:
        clock = harness.Clock()
        backend = harness.Backend({}, harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = OSError('secret unreachable')
        clock.advance(_REFRESH_AFTER + 1)
        through_the_failure = set((await holder.current()).projects)
        backend.acl = _without_project('epi')
        clock.advance(_REFRESH_AFTER)
        before_the_next_is_due = set((await holder.current()).projects)
        clock.advance(1)
        return [through_the_failure, before_the_next_is_due, set((await holder.current()).projects)]

    assert asyncio.run(run()) == [{'asd', 'epi'}, {'asd', 'epi'}, {'asd'}]


class _Held(harness.Backend):
    """A backend whose reads after the first wait until a test releases them.

    Attributes:
        reads: How many reads have started, the one at load among them.
        started: Set once a read is waiting.
        release: Set by a test to let the waiting reads return.
    """

    def __init__(self, acl_: bytes) -> None:
        super().__init__({}, acl_)
        self.reads = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    @override
    async def read_acl(self) -> bytes:
        self.reads += 1
        if self.reads > 1:
            self.started.set()
            await self.release.wait()
        return await super().read_acl()


class _FailsOnceHeld(_Held):
    """A held backend whose first held read fails once a test releases it; every other read answers."""

    @override
    async def read_acl(self) -> bytes:
        raw = await super().read_acl()
        if self.reads == 2:
            raise OSError('abandoned on its return')
        return raw


# Bounds a call that waits for a read the test has released: one that hangs fails here.
_AT_ONCE_SECONDS = 5


def test_an_overdue_decision_that_arrives_while_a_read_is_in_flight_waits_for_that_read() -> None:
    async def run() -> tuple[set[str], set[str], int]:
        clock = harness.Clock()
        backend = _Held(harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = _without_project('epi')
        # Long past the limit: an instance that nothing has reached for a while.
        clock.advance(10 * _REFRESH_AFTER)
        first = asyncio.create_task(holder.current())
        await backend.started.wait()
        second = asyncio.create_task(holder.current())
        await asyncio.sleep(0)
        backend.release.set()
        return set((await first).projects), set((await second).projects), backend.reads

    # Two reads: the one at load, and the first decision's. The second decision waited for it and started none.
    assert asyncio.run(run()) == ({'asd'}, {'asd'}, 2)


def test_a_caller_cancelled_while_it_waits_leaves_the_read_to_the_next_caller() -> None:
    async def run() -> tuple[set[str], int]:
        clock = harness.Clock()
        backend = _Held(harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = _without_project('epi')
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        next_decision = asyncio.create_task(holder.current())
        await asyncio.sleep(0)
        backend.release.set()
        return set((await next_decision).projects), backend.reads

    # Two reads: the one at load, and the cancelled caller's, which the next decision found in flight.
    assert asyncio.run(run()) == ({'asd'}, 2)


class _HeldFromItsStart(_Held):
    """A held backend whose reads return the version the source held when they started."""

    @override
    async def read_acl(self) -> bytes:
        at_the_start = self.acl
        await super().read_acl()
        if isinstance(at_the_start, Exception):
            raise at_the_start
        return at_the_start


def test_a_decision_that_waited_for_a_read_that_stood_still_answers_from_a_read_started_after_it_arrived() -> None:
    # An instance has no CPU once its last request has gone, so a read whose caller was cancelled can end minutes
    # after it started, with the version of that time. Its check is dated from its start and is overdue again.
    async def run() -> set[str]:
        clock = harness.Clock()
        backend = _HeldFromItsStart(harness.acl_version())
        holder = await _load(backend, clock)
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        clock.advance(5 * _REFRESH_AFTER)
        backend.acl = _without_project('epi')
        clock.advance(5 * _REFRESH_AFTER)
        decision = asyncio.create_task(holder.current())
        await asyncio.sleep(0)
        assert backend.reads == 2, 'the decision waits for the read that stood still'
        backend.release.set()
        return set((await asyncio.wait_for(decision, _AT_ONCE_SECONDS)).projects)

    assert asyncio.run(run()) == {'asd'}


def test_two_decisions_that_waited_for_a_read_that_stood_still_share_the_one_read_after_it() -> None:
    async def run() -> tuple[set[str], set[str], int]:
        clock = harness.Clock()
        backend = _HeldFromItsStart(harness.acl_version())
        holder = await _load(backend, clock)
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        backend.acl = _without_project('epi')
        clock.advance(10 * _REFRESH_AFTER)
        first = asyncio.create_task(holder.current())
        second = asyncio.create_task(holder.current())
        await asyncio.sleep(0)
        backend.release.set()
        return (
            set((await asyncio.wait_for(first, _AT_ONCE_SECONDS)).projects),
            set((await asyncio.wait_for(second, _AT_ONCE_SECONDS)).projects),
            backend.reads,
        )

    # Three reads: the one at load, the one that stood still, and one for both decisions.
    assert asyncio.run(run()) == ({'asd'}, {'asd'}, 3)


def test_a_read_that_fails_after_standing_still_is_no_check_and_the_decision_reads_again() -> None:
    # Shorter than the refresh limit, longer than a read can take: on its return the read is abandoned as too slow,
    # though the source answers.
    stood_still = harness.READ_TIMEOUT_SECONDS + 20

    async def run() -> tuple[set[str], int]:
        clock = harness.Clock()
        backend = _FailsOnceHeld(harness.acl_version())
        holder = await _load(backend, clock)
        backend.acl = _without_project('epi')
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        clock.advance(stood_still)
        backend.release.set()
        return set((await asyncio.wait_for(holder.current(), _AT_ONCE_SECONDS)).projects), backend.reads

    assert stood_still < _REFRESH_AFTER
    # Three reads: the one at load, the one that failed on its return, and one the decision then started.
    assert asyncio.run(run()) == ({'asd'}, 3)


def test_a_read_that_fails_after_standing_still_is_not_reported_as_a_refusal(caplog: pytest.LogCaptureFixture) -> None:
    # The alert holds while a refusal is newer than every clean load. A ping wakes an instance without a read, so a
    # refusal reported here would hold the alert until the next access decision.
    stood_still = harness.READ_TIMEOUT_SECONDS + 20
    outcomes, wall, reader = _recorded()

    async def run() -> None:
        clock = harness.Clock()
        backend = _FailsOnceHeld(harness.acl_version())
        holder = await _load(backend, clock, outcomes)
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        wall.now += stood_still
        clock.advance(stood_still)
        backend.release.set()
        # The decision waits for the read that stood still, and then reads once more itself.
        await asyncio.wait_for(holder.current(), _AT_ONCE_SECONDS)

    asyncio.run(run())
    assert _rejections(caplog) == []
    assert _outcomes(reader) == {operational_names.AclLoadOutcome.LOADED.value: wall.now}


def test_a_decision_gives_up_reading_after_two_reads_that_fail_late() -> None:
    clock = harness.Clock()

    class _AlwaysFailsLate(harness.Backend):
        """A backend whose reads after the first fail later than a read can take, by the clock."""

        def __init__(self) -> None:
            super().__init__({}, harness.acl_version())
            self.reads = 0

        @override
        async def read_acl(self) -> bytes:
            self.reads += 1
            if self.reads > 1:
                clock.advance(harness.READ_TIMEOUT_SECONDS + 2)
                raise OSError('secret unreachable')
            return await super().read_acl()

    async def run() -> tuple[set[str], int]:
        backend = _AlwaysFailsLate()
        holder = await _load(backend, clock)
        clock.advance(_REFRESH_AFTER + 1)
        return set((await holder.current()).projects), backend.reads

    # Three reads: the one at load and two by the decision, which then answers from the last good copy.
    assert asyncio.run(run()) == ({'asd', 'epi'}, 3)


def test_a_copy_read_later_is_dated_from_the_start_of_its_read() -> None:
    class _UnreadableAfterTheHeldRead(_Held):
        @override
        async def read_acl(self) -> bytes:
            raw = await super().read_acl()
            if self.reads > 2:
                raise OSError('secret unreachable')
            return raw

    async def run() -> None:
        clock = harness.Clock()
        backend = _UnreadableAfterTheHeldRead(harness.acl_version())
        holder = await _load(backend, clock)
        clock.advance(_REFRESH_AFTER + 1)
        cancelled = asyncio.create_task(holder.current())
        await backend.started.wait()
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        # The held read returns a valid version long after it started; the read after it fails.
        clock.advance(_LIMIT + 1)
        backend.release.set()
        with pytest.raises(acl_holder.StaleAclError):
            await asyncio.wait_for(holder.current(), _AT_ONCE_SECONDS)

    asyncio.run(run())


def test_a_read_timeout_not_under_the_refresh_limit_is_refused() -> None:
    async def run() -> None:
        await acl_holder.AclHolder.load(
            harness.Backend({}, harness.acl_version()).read_acl,
            read_timeout_seconds=60,
            refresh_after_seconds=60,
            staleness_limit_seconds=_LIMIT,
            clock=harness.Clock(),
            outcomes=harness.unrecorded(),
        )

    with pytest.raises(ValueError, match='refresh limit'):
        asyncio.run(run())


def test_the_first_copy_is_dated_from_the_start_of_its_read() -> None:
    clock = harness.Clock()

    class _SlowAtStart(harness.Backend):
        """A backend whose first read takes longer than the refresh limit, by the clock."""

        def __init__(self) -> None:
            super().__init__({}, harness.acl_version())
            self._read_before = False

        @override
        async def read_acl(self) -> bytes:
            if not self._read_before:
                self._read_before = True
                clock.advance(_REFRESH_AFTER + 1)
            return await super().read_acl()

    async def run() -> set[str]:
        backend = _SlowAtStart()
        holder = await _load(backend, clock)
        backend.acl = _without_project('epi')
        return set((await holder.current()).projects)

    assert asyncio.run(run()) == {'asd'}


def test_a_read_past_the_timeout_is_abandoned_and_keeps_the_last_good_copy(caplog: pytest.LogCaptureFixture) -> None:
    hang = False
    outcomes, wall, reader = _recorded()

    class _Hanging(harness.Backend):
        @override
        async def read_acl(self) -> bytes:
            if hang:
                await asyncio.Event().wait()
            return await super().read_acl()

    async def run() -> acl.Snapshot:
        nonlocal hang
        clock = harness.Clock()
        holder = await acl_holder.AclHolder.load(
            _Hanging({}, harness.acl_version()).read_acl,
            read_timeout_seconds=0.01,
            refresh_after_seconds=_REFRESH_AFTER,
            staleness_limit_seconds=_LIMIT,
            clock=clock,
            outcomes=outcomes,
        )
        hang = True
        wall.now += 60
        clock.advance(_REFRESH_AFTER + 1)
        return await holder.current()

    assert set(asyncio.run(run()).projects) == {'asd', 'epi'}
    assert [r.levelno for r in _rejections(caplog)] == [logging.ERROR]
    assert _outcomes(reader)[operational_names.AclLoadOutcome.TIMEOUT.value] == wall.now
