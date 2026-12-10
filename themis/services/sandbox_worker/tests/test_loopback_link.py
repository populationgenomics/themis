"""The link the tests of a late or lost connection dial: what it relays, what it refuses, and what a cut does."""

from __future__ import annotations

import queue
import socket

import grpc
import grpc.aio
import pytest

from themis.services.sandbox_worker.tests import dataset_fakes, loopback_link
from themis.testing import in_process_grpc

_WAIT_S = 10.0


def _nothing(_server: grpc.aio.Server) -> None:
    """A server that accepts connections needs no handler."""


def _refused(link: loopback_link.Link) -> bool:
    """Whether a connection made to `link` now is closed without a byte, as one the link refuses is."""
    host, port = link.target.rsplit(':', 1)
    with socket.create_connection((host, int(port)), timeout=_WAIT_S) as connection:
        try:
            return connection.recv(1) == b''
        except ConnectionResetError:
            return True


def test_a_channel_that_dials_the_link_gets_a_connection_to_the_server_behind_it() -> None:
    with (
        in_process_grpc.serving_in_thread(_nothing) as server,
        loopback_link.to(server) as link,
        grpc.insecure_channel(link.target) as channel,
    ):
        grpc.channel_ready_future(channel).result(timeout=_WAIT_S)


def test_the_link_refuses_as_many_connections_as_it_was_told_and_relays_the_next() -> None:
    with in_process_grpc.serving_in_thread(_nothing) as server, loopback_link.to(server, refusing=2) as link:
        assert _refused(link)
        assert _refused(link)
        with grpc.insecure_channel(link.target) as channel:
            grpc.channel_ready_future(channel).result(timeout=_WAIT_S)


def test_a_cut_closes_the_connection_a_channel_has_and_refuses_the_next() -> None:
    reported: queue.Queue[grpc.ChannelConnectivity] = queue.Queue()
    with (
        in_process_grpc.serving_in_thread(_nothing) as server,
        loopback_link.to(server) as link,
        grpc.insecure_channel(link.target) as channel,
    ):
        grpc.channel_ready_future(channel).result(timeout=_WAIT_S)
        channel.subscribe(reported.put)
        assert reported.get(timeout=_WAIT_S) is grpc.ChannelConnectivity.READY
        link.cut(refusing=None)
        # The channel reports the loss of its connection, and nothing brings it back.
        assert reported.get(timeout=_WAIT_S) is grpc.ChannelConnectivity.IDLE
        assert _refused(link)


def test_a_link_that_cannot_connect_to_its_server_says_so_when_it_is_closed() -> None:
    # The failure is on the link's own thread; the close raises it on the thread of the test.
    with (
        pytest.raises(RuntimeError, match='could not connect to its server'),
        loopback_link.to(dataset_fakes.UNREACHABLE) as link,
    ):
        assert _refused(link)
