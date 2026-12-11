"""A loopback port that a test names before anything listens on it.

A test usually lets a server choose its port and reads the number back. Some tests cannot: the number has to be in a
command, or in a URL, before the listener exists, or the test wants an address that refuses. The obvious way to get
such a number is to bind a socket to port 0, read the port and close the socket. From that moment the port is
nobody's: the system gives it to the next socket that asks for any port, and it uses it as the source port of the
next connection it opens, in this process or in another. A test run on parallel workers opens loopback sockets all
the time, so a port chosen that way is lost often enough to fail a run, with "Address already in use" where the
test then listens on it, or with a stranger's answer where the test expects a refusal.

`held_port` chooses a port that stays the caller's.
"""

from __future__ import annotations

import contextlib
import socket
from collections.abc import Iterator

_LOOPBACK = '127.0.0.1'
# How long the connection that holds the port may take to open, on loopback and within this process.
_HOLD_WITHIN_S = 10.0


@contextlib.contextmanager
def held_port() -> Iterator[int]:
    """A port of this machine's loopback that nothing listens on and that no other socket is given, for the block.

    The port is in use for the whole block by a connection of this process's own: one that was accepted on the
    port before the listener that accepted it was closed. The system does not choose a port that a connection
    uses, for a bind of port 0 or for the source of a connection, and it refuses a bind of the number by a socket
    without `SO_REUSEADDR`. A connection to the port is refused while nothing listens on it, since no listener
    takes it and it is no part of the one that holds the port. A listener can be opened on the port, closed and
    opened again, as that of a server which restarts while its old connections last: with `SO_REUSEADDR`, which
    `socket.create_server` sets. One listener at a time, as on any port.

    Yields:
        The port's number.

    Raises:
        RuntimeError: Another process connected to the port before this one did, so the port is not held.
    """
    with contextlib.ExitStack() as held:
        with socket.create_server((_LOOPBACK, 0)) as first:
            first.settimeout(_HOLD_WITHIN_S)
            port = first.getsockname()[1]
            dialled = held.enter_context(socket.create_connection((_LOOPBACK, port), timeout=_HOLD_WITHIN_S))
            accepted, peer = first.accept()
            held.enter_context(accepted)
            if peer != dialled.getsockname():
                raise RuntimeError(
                    f'a connection from {peer} reached loopback port {port} before the one that was to hold it'
                )
        yield port
