"""The durations and bounds the session store runs with (docs/design/session-store.md).

Each is a constant of the service, with the reason for its value beside it. The lease, the start
allowance and the start limit are starting values: the design leaves them to be set from measurements of
how long a start and a restore take.
"""

from __future__ import annotations

import dataclasses
import datetime

# A worker's run waits for the lease to expire before the sweep can restart it, so the lease is short. Two
# minutes leaves a worker that renews every minute one renewal that may fail and be repeated.
LEASE_DURATION = datetime.timedelta(minutes=2)

# How often the dispatcher's sweep runs, which is Cloud Scheduler's setting. The service schedules nothing
# by it and reads it only to check the start allowance.
SWEEP_INTERVAL = datetime.timedelta(minutes=5)

# How long after answering "start" the wake decision answers "start pending". A start restores the
# workspace before it takes the lease, which takes minutes. Four minutes is no multiple of the sweep
# interval: a sweep then never arrives at the moment the allowance ends, where the answer would depend
# on which of the two came a fraction of a second earlier.
START_ALLOWANCE = datetime.timedelta(minutes=4)

# Starts without progress after which the wake decision stops answering "start". Three covers a fault of
# the platform that passes, and ends the retries of a start that fails every time within a quarter of an
# hour of sweeps.
START_LIMIT = 3

# How long after a recorded timer its wake-up is delivered. The timer is due when the service's clock has
# reached it, and Cloud Tasks delivers by a clock of its own, so a task scheduled for the timer itself can
# arrive a moment before the timer is due and be answered "no work". Five seconds is far more than two
# synchronised clocks differ by, and little beside a wait that a task sleeps for.
TIMER_WAKE_UP_MARGIN = datetime.timedelta(seconds=5)

# The most rows on one page of a scan, which is the largest `limit` the contract lets a request state.
PAGE_ROWS = 1000

# What the records of one reply may add up to. Rows past the first are added while the sum stays within
# it. Three MiB keeps the page of a scan under gRPC's default of 4 MiB for a received message, unless its
# first row alone is larger. A transcript reply holds more: its paged parts share one such bound, its
# inbound messages have a second, and the records of the conversation and of each document asked for
# come on top. Its reader raises its limit as the writer does.
REPLY_BYTES = 3 * 1024 * 1024

# The largest request the server receives, and so the largest row it can store. A writer sends less: the
# harness's hatch takes a request of at most 4 MiB (`sandbox_worker.harness_hatch.REQUEST_LIMIT_BYTES`), and
# the harness fits an image and splits a group of commits to stay below that.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

# The most sessions on one page of the sweep's list. A page holds a session id and a time per session,
# so 500 of them are a few tens of kilobytes.
WAITING_SESSIONS_PAGE = 500

# How many inbound messages that were acknowledged as failed a transcript read returns, newest kept. The
# workbench shows a curator the last messages that were not delivered, and a session collects few. A failed
# kickoff is returned beside them where it is not among them.
FAILED_INBOUND_SHOWN = 20

# How long one create of a wake-up task may take. A curator's request waits on it, and a failed create
# is answered with a status that asks the web tier to repeat the call.
ENQUEUE_TIMEOUT = datetime.timedelta(seconds=10)


@dataclasses.dataclass(frozen=True)
class Settings:
    """The values the rules run with, held together so that a test can run them with others.

    Raises:
        ValueError: A duration or a bound is not positive, or the start allowance is a multiple of the
            sweep interval.
    """

    lease_duration: datetime.timedelta
    sweep_interval: datetime.timedelta
    start_allowance: datetime.timedelta
    start_limit: int
    timer_wake_up_margin: datetime.timedelta
    page_rows: int
    reply_bytes: int
    waiting_sessions_page: int
    failed_inbound_shown: int

    def __post_init__(self) -> None:
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if value <= (datetime.timedelta(0) if isinstance(value, datetime.timedelta) else 0):
                raise ValueError(f'{field.name} must be positive, got {value!r}')
        if self.start_allowance % self.sweep_interval == datetime.timedelta(0):
            raise ValueError(
                f'the start allowance ({self.start_allowance}) must not be a multiple of the sweep interval '
                f'({self.sweep_interval}): a sweep would arrive at the moment the allowance ends'
            )


SERVICE = Settings(
    lease_duration=LEASE_DURATION,
    sweep_interval=SWEEP_INTERVAL,
    start_allowance=START_ALLOWANCE,
    start_limit=START_LIMIT,
    timer_wake_up_margin=TIMER_WAKE_UP_MARGIN,
    page_rows=PAGE_ROWS,
    reply_bytes=REPLY_BYTES,
    waiting_sessions_page=WAITING_SESSIONS_PAGE,
    failed_inbound_shown=FAILED_INBOUND_SHOWN,
)
