"""A call that waits for its connection, and a deadline of it that says whether the service was reached.

A call made with gRPC's `wait_for_ready` is queued while its channel has no connection, so its deadline covers
establishing the connection as well as the answer. When that deadline passes, gRPC ends the call with
DEADLINE_EXCEEDED and the details "Deadline Exceeded", whether the call was still queued or a reached service did
not answer in time. `call` makes such a call and follows the channel's connectivity over it, to raise the first
case as `ServiceNotReachedError`.

gRPC reports a channel's state to a subscriber when the subscription begins, and again at each change
(`grpc.Channel.subscribe`). `call` subscribes before it makes the call, so the first report is the state gRPC last
knew of the channel at about the time the call began. That state can be older than the call: a channel whose
connection was lost a moment earlier is still reported READY first, and after that IDLE and the states of its
attempts to connect. A first report of READY therefore does not count as a connection of the call when the
channel's last report shows it attempting to connect (CONNECTING or TRANSIENT_FAILURE) and no report after the
first was READY. Without such an attempt, the first READY is the connection the call was sent on: the channel
stays READY, or it goes IDLE when the service closes the connection in good order while it still works on the call.

A queued call is sent at the channel's next attempt to connect that succeeds, and a channel waits between two
attempts for a time that gRPC lets grow to two minutes. `reconnecting_within` gives the options that bound that
wait for a channel.
"""

from __future__ import annotations

from collections.abc import Sequence

import grpc
from google.protobuf import message

from themis.clients.auth import claim as claim_mod

# The states of a channel that has no connection and is asked for one.
_ATTEMPTING_TO_CONNECT = (grpc.ChannelConnectivity.CONNECTING, grpc.ChannelConnectivity.TRANSIENT_FAILURE)


class ServiceNotReachedError(Exception):
    """A call waited for a connection to its service until its deadline, and its channel got none."""


def reconnecting_within(seconds: float) -> tuple[tuple[str, int], ...]:
    """The options of a channel that waits no longer than about `seconds` between two attempts to connect.

    gRPC varies each wait by up to a fifth, so one wait can reach 1.2 times `seconds`. The first wait is a second,
    or the bound where that is less, and the waits grow to the bound. Once an attempt has failed, the channel goes
    on attempting at that rate until it has a connection, whether or not a call waits on it.

    Args:
        seconds: The bound, of 0.1 s or more: gRPC raises a smaller one to 0.1 s.
    """
    return (('grpc.max_reconnect_backoff_ms', round(seconds * 1000)),)


def call[Request: message.Message, Response: message.Message](
    method: grpc.UnaryUnaryMultiCallable[Request, Response],
    request: Request,
    *,
    channel: grpc.Channel,
    service: str,
    timeout: float,
    left_of: float | None = None,
    metadata: claim_mod.Metadata | None = None,
) -> Response:
    """Make one call that waits for its connection within its deadline.

    Args:
        method: The method of a stub on `channel`.
        request: The call's request.
        channel: The channel the stub was built on.
        service: The service the channel leads to, as the error names it.
        timeout: The call's deadline in seconds.
        left_of: The longer deadline that `timeout` is the rest of, for a call that follows others within it. The
            error then states both.
        metadata: The call's metadata.

    Raises:
        ServiceNotReachedError: The call ended with DEADLINE_EXCEEDED, the channel reported a state during it, no
            report after the first was READY, and either the first was not READY or the last was CONNECTING or
            TRANSIENT_FAILURE.
        grpc.RpcError: Every other failure of the call, as gRPC raises it.
    """
    reports: list[grpc.ChannelConnectivity] = []
    note = reports.append
    channel.subscribe(note)
    try:
        return method(request, timeout=timeout, metadata=metadata, wait_for_ready=True)
    except grpc.RpcError as error:
        if not isinstance(error, grpc.Call) or error.code() is not grpc.StatusCode.DEADLINE_EXCEEDED:
            raise
        reported = tuple(reports)
        # gRPC reports the states on a thread of its own: with none reported yet, nothing is known of the channel.
        if not reported or _had_a_connection(reported):
            raise
        within = f'{timeout:.1f} s' if left_of is None else f'the {timeout:.1f} s that were left of {left_of:.1f} s'
        raise ServiceNotReachedError(
            f'{service} could not be reached within {within}: the call waited for a connection, and its channel '
            f'got none (last state {reported[-1].name})'
        ) from error
    finally:
        channel.unsubscribe(note)


def _had_a_connection(reported: Sequence[grpc.ChannelConnectivity]) -> bool:
    """Whether the states a channel reported over a call show a connection that the call had."""
    first, *later = reported
    if grpc.ChannelConnectivity.READY in later:
        return True
    return first is grpc.ChannelConnectivity.READY and reported[-1] not in _ATTEMPTING_TO_CONNECT
