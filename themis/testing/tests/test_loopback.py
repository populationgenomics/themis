"""A held loopback port: it refuses while nothing listens, is listened on again and again, and is no one else's."""

from __future__ import annotations

import errno
import socket

import pytest

from themis.testing import loopback

_WAIT_S = 10.0


def _answered_by(listener: socket.socket, port: int) -> bytes:
    """What a connection to `port` reads when `listener` takes it and sends one byte."""
    with socket.create_connection(('127.0.0.1', port), timeout=_WAIT_S) as dialled:
        listener.settimeout(_WAIT_S)
        taken, _ = listener.accept()
        with taken:
            taken.sendall(b'a')
        return dialled.recv(1)


def test_a_connection_to_a_held_port_is_refused_while_nothing_listens_on_it() -> None:
    with loopback.held_port() as port, pytest.raises(ConnectionRefusedError):
        socket.create_connection(('127.0.0.1', port), timeout=_WAIT_S)


def test_a_listener_on_a_held_port_takes_the_connections_to_it() -> None:
    with loopback.held_port() as port, socket.create_server(('127.0.0.1', port)) as listener:
        assert _answered_by(listener, port) == b'a'


def test_a_held_port_is_listened_on_again_after_its_listener_was_closed() -> None:
    with loopback.held_port() as port:
        with socket.create_server(('127.0.0.1', port)) as first:
            assert _answered_by(first, port) == b'a'
        with socket.create_server(('127.0.0.1', port)) as second:
            assert _answered_by(second, port) == b'a'


def test_a_held_port_refuses_again_once_its_listener_is_closed() -> None:
    with loopback.held_port() as port:
        with socket.create_server(('127.0.0.1', port)) as listener:
            assert _answered_by(listener, port) == b'a'
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(('127.0.0.1', port), timeout=_WAIT_S)


def test_a_socket_that_names_a_held_port_without_reuseaddr_is_not_bound_to_it() -> None:
    with loopback.held_port() as port, socket.socket() as other, pytest.raises(OSError, match='in use') as refused:
        other.bind(('127.0.0.1', port))
    assert refused.value.errno == errno.EADDRINUSE


def test_two_held_ports_are_two_ports() -> None:
    with loopback.held_port() as one, loopback.held_port() as other:
        assert one != other
