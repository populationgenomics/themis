"""The handler's side of the file channel's port forward: each launch's hand-over served, and its span recorded.

A handler of a port forward receives one hand-over for each launch of a sandbox that has the forward
(`postern.forward`): the launch's listener, the control connection whose end is the launch's, and the token the
launch was given. `receive_until_closed` is the handler's loop, and `Launches` is what it gives each hand-over to.
A hand-over is served on a file channel (`file_channel.FileChannel.serve`) until its launch ends, and several
launches are served at once, each on its own listener.

A handler in a process other than the one that started a launch cannot write on that launch's span. So `Launches`
records what the channel served a launch as a span of its own, `sandbox.file_requests`, with the launch's counts
as its attributes (`file_request_spans`). Its parent is the span that was in progress where the launch started,
which the launch's token names (`launch_token`), so the span lies in the launch's trace as a child of another
process's span. It runs from the receipt of the hand-over to the settling of the launch's counts, and it is marked
failed, with the type of the error, where the launch's listener failed. A launch whose token names no span is
served like any other and leaves no span.

The module needs no `postern.forward.Receiver`: the loop is given the call that receives, and a hand-over is a
`postern.forward.Handoff`, which any listener and any connection make.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from opentelemetry import context as otel_context
from opentelemetry import trace
from postern import forward

from themis.services.sandbox_worker import file_channel, file_request_spans, launch_token, span_failure

_logger = logging.getLogger(__name__)


class Launches:
    """The launches a file channel serves for a handler, each with a span of what it was served.

    The channel is this object's from its construction on: `close` closes it.
    """

    def __init__(
        self,
        channel: file_channel.FileChannel,
        *,
        tracer: trace.Tracer,
        flush: Callable[[], None],
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        """Serve launches on `channel`.

        Args:
            channel: Serves each launch from the listener of the launch's hand-over.
            tracer: Starts each launch's span.
            flush: Exports the spans that have ended, within a bound of its own. It is called once for each
                launch whose span is recording, which the span of a trace that the sampler drops is not. The
                call is made after the span has ended, on that launch's own thread, which holds no lock
                then, so a flush holds up the serving of no other launch. It can hold up another launch's
                flush and `close`: a batch span processor exports under one lock, so the flushes of launches
                that end together run one after the other, and `close` waits for the launches one after the
                other (`file_channel.FileChannel.close`). A flush cannot call `close`, which waits for the
                thread that the flush is called on.
            clock: The nanoseconds since the epoch, by which a launch's span starts and ends.
        """
        self._channel = channel
        self._tracer = tracer
        self._flush = flush
        self._clock = clock
        # Held to read or set `_closed`, and over the start of a launch's serving, so that none starts on a
        # channel that `close` has closed.
        self._lock = threading.Lock()
        self._closed = False
        # Held over the channel's close, so a call of `close` on another thread waits for the one in progress.
        # Re-entrant: a call on the thread that is closing, as from a signal handler, cannot wait for itself.
        self._closing = threading.RLock()

    @property
    def closed(self) -> bool:
        """Whether `close` was called."""
        with self._lock:
            return self._closed

    def take(self, handoff: forward.Handoff) -> None:
        """Serve the launch of `handoff`, which this owns from here on, until the launch ends.

        This returns once the serving has started. A launch whose token is of the traced form leaves a span when
        it has ended, and a launch whose token is untraced or empty leaves none. A hand-over that is taken after
        `close` is closed and not served.

        Raises:
            launch_token.MalformedTokenError: The hand-over's token has none of the forms of a launch token,
                which is a defect of the code that started the launch. The hand-over is closed, and the token's
                length is logged.
            RuntimeError: The thread that takes the launch's connections could not be started. The hand-over is
                closed.
        """
        received = self._clock()
        try:
            token = launch_token.decoded(handoff.token)
        except launch_token.MalformedTokenError as malformed:
            handoff.close()
            _logger.error(
                'a hand-over carried a launch token of %d bytes that has none of the forms of one, and its launch '
                'is not served',
                malformed.length,
            )
            raise
        ended = None if token.parent is None else self._recorded(token.parent, received)
        with self._lock:
            if not self._closed:
                self._channel.serve(handoff, ended=ended)
                return
        handoff.close()
        _logger.warning('a hand-over arrived after the file channel was closed, and its launch is not served')

    def close(self) -> None:
        """Take no further hand-over, and end every launch in progress by closing the channel.

        The span of each launch that has one has ended, and the flush after it has returned, when this returns,
        unless the launch outlasted the channel's wait for it (`file_channel.ServedLaunch.end`). That holds for
        every call: one that is made while another thread's is in progress returns when that one does.
        """
        with self._lock:
            self._closed = True
        with self._closing:
            self._channel.close()

    def _recorded(self, parent: trace.SpanContext, received: int) -> file_channel.Ended:
        """What records the span of a launch once the channel has ended its serving.

        Args:
            parent: The context of the span that was in progress where the launch started.
            received: The clock's reading at the receipt of the launch's hand-over, where the span starts.
        """

        def ended(counts: file_channel.Counts, fault: BaseException | None) -> None:
            span = self._tracer.start_span(
                file_request_spans.SPAN_NAME,
                # An empty context but for the parent: nothing in progress on this thread is the launch's.
                context=trace.set_span_in_context(trace.NonRecordingSpan(parent), otel_context.Context()),
                kind=trace.SpanKind.INTERNAL,
                start_time=received,
            )
            # Read before the span ends: a span that has ended is not recording.
            recording = span.is_recording()
            file_request_spans.record(span, counts)
            if fault is not None:
                span_failure.mark_failed(span, span_failure.type_name(fault))
            span.end(end_time=self._clock())
            if recording:
                self._flush()

        return ended


def receive_until_closed(receive: Callable[[], forward.Handoff], launches: Launches) -> None:
    """Give each hand-over that `receive` returns to `launches`, until `launches` is closed and `receive` fails.

    A control connection that carried no hand-over is logged and passed over: it is one connection's fault, and
    the launches before and after it are served.

    A receiver that is closed raises an `OSError` that nothing tells from one of a receiver that cannot accept:
    closed before the wait it is the receiver's own, and closed during the wait it is whatever the system gave
    the accept. So the loop reads no error number. It goes by `launches.closed` alone, which whoever ends the
    loop has set before the receiver is closed.

    The loop ends no launch. Where an exception ends it, out of `receive` or out of `Launches.take`, the launches
    that were taken before it are still being served, and the caller closes `launches` to end them. A
    `BaseException` that is no `Exception`, as a keyboard interrupt during the wait is, leaves them the same way.

    Args:
        receive: Waits for the next launch's hand-over, as `postern.forward.Receiver.receive` does: it raises
            `postern.forward.HandoffError` for a control connection that carried none, and `OSError` once its
            receiver is closed.
        launches: Takes each hand-over. Whoever ends the loop closes `launches` first and the receiver after it.

    Raises:
        OSError: `receive` failed while `launches` was not closed, whatever the error.
        launch_token.MalformedTokenError: As `Launches.take` raises it.
        RuntimeError: As `Launches.take` raises it.
    """
    while True:
        try:
            handoff = receive()
        except forward.HandoffError as refused:
            _logger.error("a control connection of the file channel's port forward carried no hand-over: %s", refused)
            continue
        except OSError:
            if launches.closed:
                return
            raise
        launches.take(handoff)
