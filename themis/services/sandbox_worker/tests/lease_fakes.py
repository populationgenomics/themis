"""A scripted stand-in for the session store's lease rpcs, as the worker's lease code sees them.

`FakeLeasePort` is a `lease.LeasePort` that answers each call with the next answer a test scripted for that rpc,
and records the call. A call with no answer left fails the call and is kept in `FakeLeasePort.unexpected`, so a
scenario that should not reach the session store shows it. A test can hold the calls of one rpc inside the port
(`FakeLeasePort.hold`) to act while the call is under way.
"""

from __future__ import annotations

import dataclasses
import datetime
import threading
from collections.abc import Sequence
from typing import override

from themis.services.sandbox_worker import lease

# How long a held call waits to be let go before it fails in place of hanging.
WAIT_S = 10.0
# An expiry for a scripted grant or renewal where the test asserts on none.
EXPIRES_AT = datetime.datetime(2031, 5, 17, 9, 30, tzinfo=datetime.UTC)


@dataclasses.dataclass(frozen=True)
class Take:
    """A recorded ``take``."""

    holder: str
    storage_format: int


@dataclasses.dataclass(frozen=True)
class Renew:
    """A recorded ``renew``."""

    epoch: int
    timeout: float


@dataclasses.dataclass(frozen=True)
class Release:
    """A recorded ``release``."""

    epoch: int
    timer: datetime.datetime | None
    workspace_not_saved: str | None


@dataclasses.dataclass(frozen=True)
class StartFailure:
    """A recorded ``record_start_failure``."""

    holder: str
    reason: str
    final: bool


type Call = Take | Renew | Release | StartFailure


class UnexpectedCallError(AssertionError):
    """The code under test made a call that the test scripted no answer for."""


class Hold:
    """The calls of one rpc, kept inside the port until the test lets them go.

    Attributes:
        reached: Set once a call was recorded and waits here.
    """

    def __init__(self) -> None:
        self.reached = threading.Event()
        self._go = threading.Event()

    def let_go(self) -> None:
        """Let the waiting call, and every later one, go on to its answer."""
        self._go.set()

    def wait(self) -> None:
        """Wait to be let go. Called by the port, on the thread of the call.

        Raises:
            UnexpectedCallError: The test did not let the call go within `WAIT_S`.
        """
        self.reached.set()
        if not self._go.wait(WAIT_S):
            raise UnexpectedCallError(f'a held call was not let go within {WAIT_S:g} s')


class FakeLeasePort(lease.LeasePort):
    """A `lease.LeasePort` that gives each call the next scripted answer of its rpc.

    An answer that is an exception is raised. The calls are recorded before they are answered, so a held call is
    in `calls` once its `Hold.reached` is set.

    Attributes:
        calls: Every call in the order it arrived, the ones that had no answer included.
        unexpected: The calls that had no answer left.
    """

    def __init__(
        self,
        *,
        take: Sequence[lease.Grant | lease.Refusal | Exception] = (),
        renew: Sequence[datetime.datetime | Exception] = (),
        release: Sequence[bool | Exception] = (),
        record_start_failure: Sequence[Exception | None] = (),
        journal: list[str] | None = None,
    ) -> None:
        """Script the answers of each rpc, in the order of its calls.

        Args:
            take: What each ``take`` answers.
            renew: What each ``renew`` answers: the new expiry, or what it raises.
            release: What each ``release`` answers: whether the lease is released, or what it raises.
            record_start_failure: What each ``record_start_failure`` does: None to take the record, or what it
                raises.
            journal: A list the port appends the name of each rpc to as it is called, which a test shares with
                another fake to see the order of their calls.
        """
        self.calls: list[Call] = []
        self.unexpected: list[Call] = []
        self._take = list(take)
        self._renew = list(renew)
        self._release = list(release)
        self._record_start_failure = list(record_start_failure)
        self._journal = journal
        self._lock = threading.Lock()
        self._holds: dict[str, Hold] = {}

    def hold(self, rpc: str) -> Hold:
        """Keep every call of `rpc` from now on inside the port until the returned hold lets it go.

        Args:
            rpc: ``take``, ``renew``, ``release`` or ``record_start_failure``.
        """
        held = Hold()
        with self._lock:
            self._holds[rpc] = held
        return held

    def _answer[Answer](self, rpc: str, call: Call, script: list[Answer | Exception]) -> Answer:
        with self._lock:
            self.calls.append(call)
            if self._journal is not None:
                self._journal.append(rpc)
            held = self._holds.get(rpc)
        if held is not None:
            held.wait()
        with self._lock:
            if not script:
                self.unexpected.append(call)
                raise UnexpectedCallError(f'no answer is scripted for {call}')
            answer = script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @override
    def take(self, *, holder: str, storage_format: int) -> lease.Grant | lease.Refusal:
        return self._answer('take', Take(holder, storage_format), self._take)

    @override
    def renew(self, epoch: int, *, timeout: float) -> datetime.datetime:
        return self._answer('renew', Renew(epoch, timeout), self._renew)

    @override
    def release(self, epoch: int, *, timer: datetime.datetime | None, workspace_not_saved: str | None) -> bool:
        return self._answer('release', Release(epoch, timer, workspace_not_saved), self._release)

    @override
    def record_start_failure(self, *, holder: str, reason: str, final: bool) -> None:
        return self._answer('record_start_failure', StartFailure(holder, reason, final), self._record_start_failure)
