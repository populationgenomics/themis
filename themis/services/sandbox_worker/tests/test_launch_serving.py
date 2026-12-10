"""The handler's side of the file channel's port forward: hand-overs taken, launches served, spans recorded.

A hand-over here is what a handler receives, built from a listener on this machine's loopback and one end of a
socket pair (`local_launch.handed_over`), with the token a test gives it, so no control socket is bound and the
tests run wherever the suite does. The channel is the worker's own over a stand-in for storage (`served_files`),
and a test's own process is the reader. The loop is given a stand-in for the receiving call, which returns or
raises what a test queued.

The tokens are written out in full, with the ids of the W3C Trace Context examples, and are no product of the
codec.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import http.client
import json
import logging
import os
import pathlib
import queue
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping

import pytest
from opentelemetry import trace
from opentelemetry.sdk import resources
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace import export as trace_export
from opentelemetry.sdk.trace.export import in_memory_span_exporter
from postern import forward

from themis.services.sandbox_worker import file_channel, launch_serving, launch_token
from themis.services.sandbox_worker.tests import local_launch, served_files
from themis.telemetry import tracing

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_WAIT_S = 10  # a launch that was not served, or a span that was not recorded, fails a test and never hangs the suite
_NAME = '/data/f-7/s-712/s-712.cram'
_DATA = bytes(range(256)) * 64
_NAMES = b'/data/f-7/s-712/s-712.cram\n'

_TRACE_ID = 0x4BF92F3577B34DA6A3CE929D0E0E4736
_SPAN_ID = 0x00F067AA0BA902B7
_TOKEN = b'themis-launch-1 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'
_OTHER_TRACE_ID = 0x0AF7651916CD43DD8448EB211C80319C
_OTHER_SPAN_ID = 0xB7AD6B7169203331
_OTHER_TOKEN = b'themis-launch-1 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01'
_UNTRACED_TOKEN = b'themis-launch-1 untraced'


class _Clock:
    """The nanoseconds since the epoch, which pass only as a test says.

    Attributes:
        now: The clock's reading.
    """

    def __init__(self) -> None:
        self.now = 1_700_000_000_000_000_000

    def __call__(self) -> int:
        return self.now


@dataclasses.dataclass(frozen=True)
class _Flush:
    """One call of the flush that the launches were given.

    Attributes:
        thread: The thread the call was made on.
        under_a_lock: Whether the call was made with the channel's lock or the launches' lock held.
        spans_ended: How many spans of launches had ended when the call was made.
    """

    thread: threading.Thread
    under_a_lock: bool
    spans_ended: int


class _Flushes:
    """Stands in for the flush of the tracer provider, and keeps every call."""

    def __init__(self, recorded: in_memory_span_exporter.InMemorySpanExporter) -> None:
        self._recorded = recorded
        self._calls: queue.Queue[_Flush] = queue.Queue()
        self.locks: list[threading.Lock] = []

    def __call__(self) -> None:
        held = []
        for lock in self.locks:
            # A lock that this thread holds cannot be taken again, and no other thread is at work on the launch.
            free = lock.acquire(blocking=False)
            if free:
                lock.release()
            held.append(not free)
        self._calls.put(_Flush(threading.current_thread(), any(held), len(_spans(self._recorded))))

    def next(self) -> _Flush:
        """The next call, waited for."""
        return self._calls.get(timeout=_WAIT_S)

    def made(self) -> int:
        """How many calls were made and not yet taken with `next`."""
        return self._calls.qsize()


@dataclasses.dataclass
class _Launch:
    """One launch as its handler and its guest have it.

    Attributes:
        handoff: What the handler receives for the launch.
        port: The loopback port the launch's listener is on.
    """

    handoff: forward.Handoff
    port: int
    _control: socket.socket

    def finish(self) -> None:
        """End the launch as postern does: its control connection closes, and nothing tells the handler besides."""
        self._control.close()

    def closed_by_the_handler(self) -> bool:
        """Whether the handler has closed the launch's listener and its end of the control connection."""
        return self.handoff.listener.fileno() == -1 and self.handoff.control.fileno() == -1


@dataclasses.dataclass
class _Serving:
    """The launches of one file channel, and what a test reads of them.

    Attributes:
        channel: The channel the launches are served on.
        launches: The launches under test.
        flushes: The calls of the flush the launches were given.
        clock: The clock the launches' spans start and end by.
    """

    channel: file_channel.FileChannel
    launches: launch_serving.Launches
    flushes: _Flushes
    clock: _Clock
    _started: list[_Launch] = dataclasses.field(default_factory=list)

    def launch(self, token: bytes) -> _Launch:
        """A launch that was given `token`, whose hand-over a test gives to the launches."""
        handoff, control = local_launch.handed_over(token=token)
        self._started.append(_Launch(handoff, handoff.listener.getsockname()[1], control))
        return self._started[-1]

    def close(self) -> None:
        """End every launch a test started, and close what a test left open of each."""
        for launch in self._started:
            launch.finish()
        self.launches.close()
        for launch in self._started:
            launch.handoff.close()


@pytest.fixture
def serving(recorded_spans: in_memory_span_exporter.InMemorySpanExporter) -> Iterator[_Serving]:
    with served_files.channel_over({_NAME: _DATA}) as (channel, _):
        flushes, clock = _Flushes(recorded_spans), _Clock()
        launches = launch_serving.Launches(channel, tracer=trace.get_tracer(__name__), flush=flushes, clock=clock)
        flushes.locks = [channel._session.lock, launches._lock]
        held = _Serving(channel, launches, flushes, clock)
        try:
            yield held
        finally:
            held.close()


def _spans(recorded: in_memory_span_exporter.InMemorySpanExporter) -> list[sdk_trace.ReadableSpan]:
    """The spans of launches that have ended."""
    return [span for span in recorded.get_finished_spans() if span.name == 'sandbox.file_requests']


def _ask(port: int, name: str, headers: Mapping[str, str] | None = None) -> tuple[int, bytes]:
    """What a reader on a launch's port is answered for `name`: the status and the body."""
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=_WAIT_S)) as connection:
        connection.request('GET', name, headers=dict(headers or {}))
        response = connection.getresponse()
        return response.status, response.read()


def _read_ten_bytes(port: int) -> None:
    assert _ask(port, _NAME, {'Range': 'bytes=0-9'}) == (206, _DATA[:10])


def _wait_until(holds: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + _WAIT_S
    while not holds():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def _counted(span: sdk_trace.ReadableSpan) -> tuple[object, object]:
    """The requests and the bytes that `span` says its launch was served."""
    attributes = span.attributes or {}
    return attributes['themis.sandbox.file_requests.count'], attributes['themis.sandbox.file_requests.size']


class _Receiving:
    """Stands in for `forward.Receiver.receive`: each call returns or raises what a test queued next.

    Attributes:
        waiting: Set once a call has been made, which waits where a test has queued nothing.
    """

    def __init__(self, *outcomes: forward.Handoff | Exception) -> None:
        self.waiting = threading.Event()
        self._outcomes: queue.Queue[forward.Handoff | Exception] = queue.Queue()
        for outcome in outcomes:
            self._outcomes.put(outcome)

    def then(self, outcome: forward.Handoff | Exception) -> None:
        """Have a later call return `outcome`, or raise it."""
        self._outcomes.put(outcome)

    def __call__(self) -> forward.Handoff:
        self.waiting.set()
        # A loop that receives once more than a test queued fails the test here, with `queue.Empty`.
        outcome = self._outcomes.get(timeout=_WAIT_S)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


# The error numbers `forward.Receiver.receive` raises `OSError` with for a receiver that was closed: its own where
# the receiver was closed before the wait, and the system's for the accept where it was closed during the wait.
_CLOSED_BEFORE_THE_WAIT = errno.EBADF
_CLOSED_DURING_THE_WAIT = errno.EINVAL


def _receiver_error(number: int) -> OSError:
    """What a receiving call raises with the error number `number`."""
    return OSError(number, 'raised by the receiver')


def test_a_launch_leaves_one_span_of_what_it_was_served_under_the_span_that_its_token_names(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    launch = serving.launch(_TOKEN)
    # A span of the handler's own is in progress where the hand-over is taken, and it is not the launch's.
    with trace.get_tracer(__name__).start_as_current_span('of the handler'):
        serving.launches.take(launch.handoff)
    assert _ask(launch.port, _NAME, {'Range': 'bytes=0-9'}) == (206, _DATA[:10])
    assert _ask(launch.port, '/data/f-7/s-712/no-such-file')[0] == 404
    assert _ask(launch.port, file_channel.NAMES) == (200, _NAMES)

    launch.finish()
    serving.flushes.next()

    (span,) = _spans(recorded_spans)
    assert span.kind is trace.SpanKind.INTERNAL
    assert span.status.status_code is trace.StatusCode.UNSET
    assert span.context is not None
    assert span.context.trace_id == _TRACE_ID
    assert span.parent is not None
    assert (span.parent.trace_id, span.parent.span_id) == (_TRACE_ID, _SPAN_ID)
    assert span.parent.is_remote
    served = span.attributes or {}
    assert served['themis.sandbox.file_requests.count'] == 3
    assert served['themis.sandbox.file_requests.not_found.count'] == 1
    assert served['themis.sandbox.file_requests.refused.count'] == 0
    assert served['themis.sandbox.file_requests.failed.count'] == 0
    assert served['themis.sandbox.file_requests.size'] == 10 + len(_NAMES)
    assert served['themis.sandbox.file_requests.pieces.count'] == 1
    assert served['themis.sandbox.file_requests.reader_left.count'] == 0
    assert 'error.type' not in served
    assert launch.closed_by_the_handler()


def test_a_launchs_span_runs_from_the_receipt_of_its_hand_over_to_the_settling_of_its_counts(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    launch = serving.launch(_TOKEN)
    serving.clock.now = 1_700_000_000_000_000_000
    serving.launches.take(launch.handoff)
    _read_ten_bytes(launch.port)
    serving.clock.now = 1_700_000_042_500_000_000

    launch.finish()
    serving.flushes.next()

    (span,) = _spans(recorded_spans)
    assert (span.start_time, span.end_time) == (1_700_000_000_000_000_000, 1_700_000_042_500_000_000)


@pytest.mark.parametrize('token', [_UNTRACED_TOKEN, b''], ids=['the untraced token', 'the empty token'])
def test_a_launch_whose_token_names_no_span_is_served_and_leaves_no_span_and_no_log_line(
    serving: _Serving,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
    token: bytes,
) -> None:
    launch = serving.launch(token)
    with caplog.at_level(logging.DEBUG, logger=launch_serving.__name__):
        serving.launches.take(launch.handoff)
        _read_ten_bytes(launch.port)
        launch.finish()
        assert _wait_until(launch.closed_by_the_handler)
        serving.launches.close()

    assert _spans(recorded_spans) == []
    assert serving.flushes.made() == 0
    assert caplog.records == []


def test_a_malformed_token_ends_the_loop_with_its_error_and_its_hand_over_closed_and_is_logged_once(
    serving: _Serving,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    launch = serving.launch(b'themis-launch-1 hunter2')

    with (
        caplog.at_level(logging.DEBUG, logger=launch_serving.__name__),
        pytest.raises(launch_token.MalformedTokenError),
    ):
        launch_serving.receive_until_closed(_Receiving(launch.handoff), serving.launches)

    assert launch.closed_by_the_handler()
    # Nothing serves the launch: its guest finds no listener on the port.
    with pytest.raises(ConnectionError):
        _ask(launch.port, _NAME)
    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    assert '23' in record.getMessage()
    assert 'hunter2' not in record.getMessage()
    assert _spans(recorded_spans) == []
    assert serving.flushes.made() == 0


def test_the_loop_serves_each_hand_over_until_the_launches_are_closed_and_the_receiver_after_them(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    receiving = _Receiving()
    raised: list[BaseException] = []

    def loop() -> None:
        try:
            launch_serving.receive_until_closed(receiving, serving.launches)
        except BaseException as error:  # noqa: BLE001 - handed to the test's own thread, which asserts on it
            raised.append(error)

    looping = threading.Thread(target=loop, daemon=True)
    looping.start()
    first, second = serving.launch(_TOKEN), serving.launch(_OTHER_TOKEN)
    receiving.then(first.handoff)
    _read_ten_bytes(first.port)
    first.finish()
    serving.flushes.next()
    receiving.then(second.handoff)
    _read_ten_bytes(second.port)
    second.finish()
    serving.flushes.next()
    assert looping.is_alive()

    serving.launches.close()
    receiving.then(_receiver_error(_CLOSED_DURING_THE_WAIT))
    looping.join(_WAIT_S)

    assert not looping.is_alive()
    assert raised == []
    assert [_counted(span) for span in _spans(recorded_spans)] == [(1, 10), (1, 10)]


@pytest.mark.parametrize(
    'number',
    [errno.ENOTSOCK, _CLOSED_BEFORE_THE_WAIT, _CLOSED_DURING_THE_WAIT],
    ids=['an error of the socket', 'the error of a receiver closed before the wait', 'and of one closed during it'],
)
def test_a_receiver_that_fails_while_the_launches_are_open_ends_the_loop_with_its_error_whatever_the_error(
    serving: _Serving, number: int
) -> None:
    failure = _receiver_error(number)
    with pytest.raises(OSError, match='raised by the receiver') as raised:
        launch_serving.receive_until_closed(_Receiving(failure), serving.launches)
    assert raised.value is failure


@pytest.mark.parametrize(
    'number',
    [_CLOSED_BEFORE_THE_WAIT, _CLOSED_DURING_THE_WAIT, errno.ENOTSOCK],
    ids=['the error of a receiver closed before the wait', 'the error of one closed during it', 'any other error'],
)
def test_a_receiver_that_fails_once_the_launches_are_closed_ends_the_loop_without_an_error_whatever_the_error(
    serving: _Serving, number: int
) -> None:
    serving.launches.close()
    launch_serving.receive_until_closed(_Receiving(_receiver_error(number)), serving.launches)


def test_a_receiver_that_is_closed_while_the_loop_waits_in_it_ends_the_loop_once_the_launches_were_closed_first(
    serving: _Serving,
) -> None:
    receiving = _Receiving()
    raised: list[BaseException] = []

    def loop() -> None:
        try:
            launch_serving.receive_until_closed(receiving, serving.launches)
        except BaseException as error:  # noqa: BLE001 - handed to the test's own thread, which asserts on it
            raised.append(error)

    looping = threading.Thread(target=loop, daemon=True)
    looping.start()
    assert receiving.waiting.wait(_WAIT_S)

    # In the order of whoever ends the loop: the launches, and the receiver after them.
    serving.launches.close()
    receiving.then(_receiver_error(_CLOSED_DURING_THE_WAIT))
    looping.join(_WAIT_S)

    assert not looping.is_alive()
    assert raised == []


def test_a_control_connection_that_carried_no_hand_over_is_logged_and_the_next_launch_is_served(
    serving: _Serving,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    launch = serving.launch(_TOKEN)
    refused = forward.HandoffError('refused a control connection: malformed port forward handoff')
    # The receiver fails after the launch's hand-over, which is what ends the loop here.
    failure = OSError(errno.ENOTSOCK, 'the receiver failed')

    with (
        caplog.at_level(logging.DEBUG, logger=launch_serving.__name__),
        pytest.raises(OSError, match='the receiver failed'),
    ):
        launch_serving.receive_until_closed(_Receiving(refused, launch.handoff, failure), serving.launches)

    assert [record.levelno for record in caplog.records] == [logging.ERROR]
    _read_ten_bytes(launch.port)
    launch.finish()
    serving.flushes.next()
    assert [_counted(span) for span in _spans(recorded_spans)] == [(1, 10)]


def test_two_launches_at_once_each_leave_a_span_of_their_own_requests_under_their_own_parent(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    one, other = serving.launch(_TOKEN), serving.launch(_OTHER_TOKEN)
    serving.launches.take(one.handoff)
    serving.launches.take(other.handoff)
    # Both are in progress while each is read through.
    _read_ten_bytes(other.port)
    _read_ten_bytes(one.port)
    assert _ask(other.port, file_channel.NAMES) == (200, _NAMES)

    other.finish()
    one.finish()
    serving.flushes.next()
    serving.flushes.next()

    by_parent = {
        (span.parent.trace_id, span.parent.span_id): _counted(span)
        for span in _spans(recorded_spans)
        if span.parent is not None
    }
    assert by_parent == {
        (_TRACE_ID, _SPAN_ID): (1, 10),
        (_OTHER_TRACE_ID, _OTHER_SPAN_ID): (2, 10 + len(_NAMES)),
    }


def test_a_launch_whose_listener_fails_leaves_a_span_marked_failed_with_the_type_of_the_error(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_buffer_space = OSError(errno.ENOBUFS, os.strerror(errno.ENOBUFS))
    launch = serving.launch(_TOKEN)
    serving.launches.take(launch.handoff)

    with local_launch.dialled_before_the_taking_fails(monkeypatch, launch.port, no_buffer_space, timeout=_WAIT_S):
        serving.flushes.next()

    (span,) = _spans(recorded_spans)
    assert span.status.status_code is trace.StatusCode.ERROR
    assert (span.attributes or {})['error.type'] == 'builtins.OSError'
    # No message of the error, which could hold a path or an address.
    assert span.status.description is None
    assert not span.events
    assert _counted(span) == (0, 0)


def test_a_launch_that_had_ended_when_its_hand_over_was_taken_leaves_a_span_of_no_requests(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    launch = serving.launch(_TOKEN)
    launch.finish()

    serving.launches.take(launch.handoff)
    serving.flushes.next()

    (span,) = _spans(recorded_spans)
    assert span.status.status_code is trace.StatusCode.UNSET
    assert _counted(span) == (0, 0)
    assert launch.closed_by_the_handler()


def test_closing_the_launches_ends_a_launch_in_progress_and_its_span_is_recorded_when_the_close_returns(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    launch = serving.launch(_TOKEN)
    serving.launches.take(launch.handoff)
    _read_ten_bytes(launch.port)

    serving.launches.close()

    # Without a wait: the close returned once the launch's span had ended and its flush had returned.
    assert [_counted(span) for span in _spans(recorded_spans)] == [(1, 10)]
    assert serving.flushes.made() == 1
    assert launch.closed_by_the_handler()
    assert serving.launches.closed


def test_a_hand_over_taken_after_the_close_is_closed_and_not_served(
    serving: _Serving, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    launch = serving.launch(_TOKEN)
    assert not serving.launches.closed
    serving.launches.close()

    serving.launches.take(launch.handoff)

    assert launch.closed_by_the_handler()
    with pytest.raises(ConnectionError):
        _ask(launch.port, _NAME)
    assert _spans(recorded_spans) == []
    assert serving.flushes.made() == 0


def test_the_flush_of_a_launchs_span_is_called_once_on_the_launchs_thread_after_the_span_has_ended_under_no_lock(
    serving: _Serving,
) -> None:
    launch = serving.launch(_TOKEN)
    serving.launches.take(launch.handoff)
    _read_ten_bytes(launch.port)

    launch.finish()
    flush = serving.flushes.next()
    serving.launches.close()

    assert flush.spans_ended == 1
    assert not flush.under_a_lock
    assert flush.thread is not threading.current_thread()
    assert serving.flushes.made() == 0


def test_every_close_of_the_launches_returns_only_when_the_first_one_has_waited_for_a_launchs_flush(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    del recorded_spans
    flushing, release = threading.Event(), threading.Event()

    def held_flush() -> None:
        flushing.set()
        release.wait(_WAIT_S)

    with served_files.channel_over({_NAME: _DATA}) as (channel, _):
        launches = launch_serving.Launches(channel, tracer=trace.get_tracer(__name__), flush=held_flush)
        handoff, control = local_launch.handed_over(token=_TOKEN)
        with control:
            launches.take(handoff)
            first = threading.Thread(target=launches.close, daemon=True)
            first.start()
            # The first close has ended the launch and waits for its flush.
            assert flushing.wait(_WAIT_S)
            second = threading.Thread(target=launches.close, daemon=True)
            second.start()
            # Nothing tells a test that a thread waits, so the second close is given a moment in which it would
            # have returned.
            second.join(0.2)
            waiting = [first.is_alive(), second.is_alive()]
            release.set()
            first.join(_WAIT_S)
            second.join(_WAIT_S)

    assert waiting == [True, True]
    assert not first.is_alive()
    assert not second.is_alive()


def test_a_close_during_the_taking_of_a_hand_over_waits_for_the_taking_and_the_loop_ends_without_an_error(
    serving: _Serving, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The taking is held where it starts the launch's serving, which is as far as it gets before a close can
    # come between its look at whether the launches are closed and the start.
    serve = file_channel.FileChannel.serve
    starting, proceed = threading.Event(), threading.Event()

    def held_serve(
        channel: file_channel.FileChannel, handoff: forward.Handoff, *, ended: file_channel.Ended | None = None
    ) -> file_channel.ServedLaunch:
        starting.set()
        proceed.wait(_WAIT_S)
        return serve(channel, handoff, ended=ended)

    monkeypatch.setattr(file_channel.FileChannel, 'serve', held_serve)
    receiving = _Receiving()
    raised: list[BaseException] = []

    def loop() -> None:
        try:
            launch_serving.receive_until_closed(receiving, serving.launches)
        except BaseException as error:  # noqa: BLE001 - handed to the test's own thread, which asserts on it
            raised.append(error)

    looping = threading.Thread(target=loop, daemon=True)
    looping.start()
    launch = serving.launch(_TOKEN)
    receiving.then(launch.handoff)
    assert starting.wait(_WAIT_S)

    closing = threading.Thread(target=serving.launches.close, daemon=True)
    closing.start()
    # Nothing tells a test that a thread waits, so the close is given a moment in which it would have closed the
    # channel under the taking.
    closing.join(0.2)
    waited = closing.is_alive()
    proceed.set()
    closing.join(_WAIT_S)
    receiving.then(_receiver_error(_CLOSED_DURING_THE_WAIT))
    looping.join(_WAIT_S)

    assert waited
    assert not closing.is_alive()
    assert not looping.is_alive()
    assert raised == []
    # The launch was taken before the close, which then ended it.
    assert launch.closed_by_the_handler()
    assert serving.flushes.made() == 1


def _served_at_a_ratio_of_one_half(token: bytes) -> tuple[list[tuple[object, object]], int]:
    """What a launch that was given `token` leaves where half of the traces are recorded.

    The provider is the pipeline's own at that ratio, where the suite's recorder keeps every span.

    Returns:
        The requests and the bytes that each span of the launch says, and how many flushes the launch made.
    """
    exporter = in_memory_span_exporter.InMemorySpanExporter()
    provider = tracing.tracer_provider(resource=resources.Resource.get_empty(), sample_ratio=0.5)
    provider.add_span_processor(trace_export.SimpleSpanProcessor(exporter))
    flushes: list[None] = []
    with served_files.channel_over({_NAME: _DATA}) as (channel, _):
        launches = launch_serving.Launches(
            channel, tracer=provider.get_tracer(__name__), flush=lambda: flushes.append(None)
        )
        handoff, control = local_launch.handed_over(token=token)
        port = handoff.listener.getsockname()[1]
        launches.take(handoff)
        _read_ten_bytes(port)
        control.close()
        # The close returns once the launch's span has ended and the flush after it, if any, has returned.
        launches.close()
    return [_counted(span) for span in exporter.get_finished_spans()], len(flushes)


_UNDER_THE_RATIO_STATED_AS_NOT_SAMPLED = b'themis-launch-1 00-ffffffffffffffff7fffffffffffffff-00f067aa0ba902b7-00'
_OVER_THE_RATIO_STATED_AS_SAMPLED = b'themis-launch-1 00-00000000000000008000000000000000-00f067aa0ba902b7-01'


@pytest.mark.parametrize(
    ('token', 'recorded'),
    [(_UNDER_THE_RATIO_STATED_AS_NOT_SAMPLED, [(1, 10)]), (_OVER_THE_RATIO_STATED_AS_SAMPLED, [])],
    ids=['a trace under the ratio, stated as not sampled', 'a trace over the ratio, stated as sampled'],
)
def test_the_pipelines_sampler_decides_from_the_tokens_trace_id_whether_a_launchs_span_is_recorded(
    token: bytes, recorded: list[tuple[int, int]]
) -> None:
    spans, _ = _served_at_a_ratio_of_one_half(token)
    assert spans == recorded


@pytest.mark.parametrize(
    ('token', 'flushes'),
    [(_UNDER_THE_RATIO_STATED_AS_NOT_SAMPLED, 1), (_OVER_THE_RATIO_STATED_AS_SAMPLED, 0)],
    ids=['a trace that the sampler records', 'a trace that the sampler drops'],
)
def test_a_launch_makes_a_flush_exactly_where_the_sampler_records_its_span(token: bytes, flushes: int) -> None:
    _, made = _served_at_a_ratio_of_one_half(token)
    assert made == flushes


def _kept_out_and_loaded_by(*modules: str) -> list[str]:
    """Which modules of the Anthropic SDK, and whether the worker's own module, a fresh interpreter loads for `modules`.

    The interpreter is this suite's, started in the repository's root and told nothing else, so what it loads is
    what the import of `modules` loads there.
    """
    probe = (
        'import importlib, json, sys\n'
        'for module in sys.argv[1:]:\n'
        '    importlib.import_module(module)\n'
        'kept_out = [name for name in sys.modules\n'
        "            if name.partition('.')[0] == 'anthropic' or name == 'themis.services.sandbox_worker.worker']\n"
        'print(json.dumps(sorted(kept_out)))\n'
    )
    completed = subprocess.run(  # noqa: S603 - the interpreter running this suite, a fixed argv
        [sys.executable, '-c', probe, *modules], cwd=_REPO_ROOT, check=True, capture_output=True, text=True, timeout=60
    )
    return json.loads(completed.stdout)


def test_what_the_handler_of_the_file_channel_imports_loads_neither_the_anthropic_sdk_nor_the_worker() -> None:
    assert (
        _kept_out_and_loaded_by(
            'themis.services.sandbox_worker.launch_serving',
            'themis.services.sandbox_worker.launch_token',
            'themis.services.sandbox_worker.file_request_spans',
            'themis.services.sandbox_worker.file_channel',
        )
        == []
    )


def test_the_check_of_what_an_import_loads_finds_the_sdk_and_the_worker_where_they_are_imported() -> None:
    loaded = _kept_out_and_loaded_by('themis.services.sandbox_worker.worker')
    assert 'anthropic' in loaded
    assert 'themis.services.sandbox_worker.worker' in loaded
